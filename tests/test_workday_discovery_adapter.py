from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

from career_intel.adapters import create_discovery_adapter
from career_intel.adapters.base import (
    DiscoveryOptions,
    DiscoveryProviderError,
)
from career_intel.adapters.workday import (
    RejectWorkdayRedirectHandler,
    UrlLibWorkdayTransport,
    WorkdayPostingsAdapter,
    WorkdaySourceContract,
    normalize_workday_posting,
    validate_workday_detail_api_url,
    validate_workday_external_path,
    validate_workday_search_payload,
    validate_workday_search_url,
    validated_workday_job_url,
    workday_candidate_id,
    workday_source_contract,
    workday_work_model,
)
from career_intel.company_sources import CompanyCareerSource
from career_intel.compensation import analyze_candidate_compensation
from career_intel.discovery import DiscoveryQueue
from career_intel.discovery_preview import load_discovery_source_options
from career_intel.discovery_scanner import DiscoveryScanner

CONTRACT = WorkdaySourceContract(
    host="example.wd5.myworkdayjobs.com",
    tenant="example",
    site="External",
)


def _source(**overrides) -> CompanyCareerSource:
    values = {
        "canonical_company_name": "Example Aerospace",
        "aliases": [],
        "official_careers_url": "https://www.example.test/careers",
        "careers_domain": "www.example.test",
        "discovery_provider": "workday",
        "application_ats_provider": "workday",
        "provider_evidence_url": "https://example.wd5.myworkdayjobs.com/External",
        "discovery_mode": "structured_api",
        "source_identifier": "example",
        "source_policy_status": "approved_structured_public",
        "source_policy_notes": (
            "Fake public-safe Workday source; provider domain differs from "
            "the official careers domain."
        ),
        "source_policy_reviewed_at": "2026-07-28",
        "priority": "critical",
        "enabled": True,
        "location_filters": ["Virginia", "Maryland", "Washington DC", "remote"],
        "domain_filters": ["radar", "RF", "systems engineering"],
        "notes": "",
    }
    values.update(overrides)
    return CompanyCareerSource(**values)


def _index(
    posting_id: str,
    *,
    title: str = "Principal Radar Systems Engineer",
    location: str = "Chantilly, VA",
):
    return {
        "title": title,
        "externalPath": f"/job/{location.replace(', ', '-').replace(' ', '-')}/{posting_id}",
        "locationsText": location,
        "postedOn": "Posted 2 Days Ago",
        "bulletFields": [posting_id.rsplit("_", 1)[-1]],
    }


def _detail(index_record, **overrides):
    posting_id = index_record["externalPath"].rsplit("/", 1)[-1]
    values = {
        "id": "fake-workday-internal-id",
        "jobPostingId": posting_id,
        "jobReqId": posting_id.rsplit("_", 1)[-1],
        "title": index_record["title"],
        "location": index_record["locationsText"],
        "posted": True,
        "postedOn": index_record["postedOn"],
        "startDate": "2026-07-26",
        "timeType": "Full time",
        "externalUrl": CONTRACT.canonical_job_url(index_record["externalPath"]),
        "jobPostingSiteId": CONTRACT.site,
        "canApply": True,
        "jobDescription": (
            "<p>Lead public-safe radar and RF systems engineering.</p>"
            "<p>Salary range: $210,000 - $260,000 annually.</p>"
        ),
    }
    values.update(overrides)
    return {
        "hiringOrganization": {"name": "Example Aerospace", "url": ""},
        "jobPostingInfo": values,
        "userAuthenticated": False,
    }


class FakeWorkdayTransport:
    def __init__(self, pages=None, details=None, detail_errors=None):
        self.pages = dict(pages or {})
        self.details = dict(details or {})
        self.detail_errors = dict(detail_errors or {})
        self.post_calls = []
        self.get_calls = []

    def post_json(
        self,
        url,
        payload,
        *,
        timeout_seconds,
        max_response_bytes,
        headers,
    ):
        self.post_calls.append(
            (url, dict(payload), timeout_seconds, max_response_bytes, dict(headers))
        )
        offset = payload["offset"]
        value = self.pages[offset]
        if isinstance(value, Exception):
            raise value
        return value

    def get_json(
        self,
        url,
        *,
        timeout_seconds,
        max_response_bytes,
        headers,
    ):
        self.get_calls.append((url, timeout_seconds, max_response_bytes, dict(headers)))
        if url in self.detail_errors:
            raise self.detail_errors[url]
        return self.details[url]


class FakeHeaders:
    def __init__(self, content_type="application/json"):
        self.content_type = content_type

    def get_content_type(self):
        return self.content_type


class FakeResponse:
    def __init__(
        self,
        payload,
        *,
        url,
        content_type="application/json",
    ):
        self.payload = payload
        self.url = url
        self.headers = FakeHeaders(content_type)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def geturl(self):
        return self.url

    def read(self, limit):
        return self.payload[:limit]


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return self.response


def _search_page(total, postings):
    return {"total": total, "jobPostings": postings, "facets": []}


def _transport_for(*indexes):
    pages = {0: _search_page(len(indexes), list(indexes))}
    details = {
        CONTRACT.detail_api_url(index["externalPath"]): _detail(index)
        for index in indexes
    }
    return FakeWorkdayTransport(pages=pages, details=details)


def _write_registry(root: Path, source: CompanyCareerSource):
    root.joinpath("config").mkdir(parents=True)
    payload = {
        "schema_version": "1",
        "companies": [
            {
                "canonical_company_name": source.canonical_company_name,
                "aliases": source.aliases,
                "official_careers_url": source.official_careers_url,
                "careers_domain": source.careers_domain,
                "discovery_provider": source.discovery_provider,
                "application_ats_provider": source.application_ats_provider,
                "provider_evidence_url": source.provider_evidence_url,
                "discovery_mode": source.discovery_mode,
                "source_identifier": source.source_identifier,
                "source_policy_status": source.source_policy_status,
                "source_policy_notes": source.source_policy_notes,
                "source_policy_reviewed_at": source.source_policy_reviewed_at,
                "priority": source.priority,
                "enabled": source.enabled,
                "location_filters": source.location_filters,
                "domain_filters": source.domain_filters,
                "notes": source.notes,
            }
        ],
    }
    root.joinpath("config", "company_career_sources.yaml").write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )


def test_source_contract_uses_exact_verified_host_tenant_and_site():
    contract = workday_source_contract(_source())

    assert contract == CONTRACT
    assert contract.search_url == (
        "https://example.wd5.myworkdayjobs.com/" "wday/cxs/example/External/jobs"
    )
    assert contract.detail_api_url(
        "/job/Chantilly-VA/Principal-Radar-Engineer_R0001"
    ) == (
        "https://example.wd5.myworkdayjobs.com/wday/cxs/example/External/"
        "job/Chantilly-VA/Principal-Radar-Engineer_R0001"
    )


@pytest.mark.parametrize(
    "source",
    [
        _source(source_identifier="../example"),
        _source(source_identifier="different"),
        _source(
            provider_evidence_url=(
                "https://example.wd5.myworkdayjobs.com.evil.test/External"
            )
        ),
        _source(
            provider_evidence_url=(
                "https://user:pass@example.wd5.myworkdayjobs.com/External"
            )
        ),
        _source(
            provider_evidence_url=(
                "https://example.wd5.myworkdayjobs.com:8443/External"
            )
        ),
        _source(
            provider_evidence_url=(
                "https://example.wd5.myworkdayjobs.com/en-US/External"
            )
        ),
        _source(
            provider_evidence_url=("https://example.wd5.myworkdayjobs.com//External")
        ),
        _source(
            provider_evidence_url=(
                "https://example.wd5.myworkdayjobs.com/External?tenant=evil"
            )
        ),
        _source(
            provider_evidence_url=(
                "https://example.wd5.myworkdayjobs.com/External#fragment"
            )
        ),
    ],
)
def test_source_contract_rejects_unverified_or_confused_components(source):
    with pytest.raises(DiscoveryProviderError):
        workday_source_contract(source)


@pytest.mark.parametrize(
    "path",
    [
        "https://example.wd5.myworkdayjobs.com/External/job/fake",
        "/apply/Chantilly-VA/fake",
        "/job/../fake",
        "/job/Chantilly-VA/fake?query=1",
        "/job/Chantilly-VA/fake#fragment",
        "/job/Chantilly-VA/fake%2fextra",
        "/job/Chantilly%20VA/fake",
        "/job/Chantilly-VA%0d%0aHeader/fake",
        "/job//Chantilly-VA/fake",
        "/job/Chantilly-VA/fake/",
        r"/job/Chantilly-VA/fake\extra",
    ],
)
def test_external_path_rejects_urls_application_paths_and_traversal(path):
    with pytest.raises(DiscoveryProviderError, match="Workday"):
        validate_workday_external_path(path)


def test_fixed_search_payload_and_urls_reject_arbitrary_requests():
    valid = {
        "appliedFacets": {},
        "limit": 20,
        "offset": 40,
        "searchText": "",
    }

    assert validate_workday_search_payload(valid) == valid
    validate_workday_search_url(CONTRACT.search_url, CONTRACT)
    validate_workday_detail_api_url(
        CONTRACT.detail_api_url("/job/Chantilly-VA/Fake_R0001"),
        CONTRACT,
    )

    with pytest.raises(DiscoveryProviderError):
        validate_workday_search_url(
            "https://example.wd5.myworkdayjobs.com/wday/cxs/example/External/apply",
            CONTRACT,
        )
    with pytest.raises(DiscoveryProviderError):
        validate_workday_detail_api_url(
            "https://example.wd5.myworkdayjobs.com/"
            "wday/cxs/example/External/apply/Fake_R0001",
            CONTRACT,
        )
    for changed in (
        {**valid, "searchText": "radar"},
        {**valid, "appliedFacets": {"State": ["fake"]}},
        {**valid, "limit": 21},
        {**valid, "offset": 1},
        {**valid, "cookie": "not allowed"},
    ):
        with pytest.raises(DiscoveryProviderError):
            validate_workday_search_payload(changed)


def test_transport_constructs_exact_public_post_without_credentials_or_cookies():
    payload = _search_page(0, [])
    response = FakeResponse(
        json.dumps(payload).encode(),
        url=CONTRACT.search_url,
    )
    opener = FakeOpener(response=response)
    transport = UrlLibWorkdayTransport(CONTRACT, opener=opener)

    result = transport.post_json(
        CONTRACT.search_url,
        {
            "appliedFacets": {},
            "limit": 20,
            "offset": 0,
            "searchText": "",
        },
        timeout_seconds=7,
        max_response_bytes=5000,
        headers={"Accept": "application/json", "User-Agent": "fake-public-agent"},
    )

    assert result == payload
    request, timeout = opener.requests[0]
    assert request.method == "POST"
    assert timeout == 7
    assert json.loads(request.data) == {
        "appliedFacets": {},
        "limit": 20,
        "offset": 0,
        "searchText": "",
    }
    header_names = {name.casefold() for name in request.headers}
    assert "authorization" not in header_names
    assert "cookie" not in header_names
    assert request.get_header("Content-type") == "application/json"


def test_default_transport_disables_environment_proxies_and_cookie_state():
    transport = UrlLibWorkdayTransport(CONTRACT)
    handlers = transport.opener.handlers
    proxy_handlers = [
        handler
        for handler in handlers
        if isinstance(handler, urllib.request.ProxyHandler)
    ]

    assert proxy_handlers == []
    assert not any(
        isinstance(handler, urllib.request.HTTPCookieProcessor) for handler in handlers
    )
    assert any(
        isinstance(handler, RejectWorkdayRedirectHandler) for handler in handlers
    )


def test_transport_get_is_limited_to_public_detail_path():
    path = "/job/Chantilly-VA/Fake-Radar_R0001"
    detail_url = CONTRACT.detail_api_url(path)
    payload = _detail(_index("Fake-Radar_R0001"))
    opener = FakeOpener(
        response=FakeResponse(json.dumps(payload).encode(), url=detail_url)
    )
    transport = UrlLibWorkdayTransport(CONTRACT, opener=opener)

    assert (
        transport.get_json(
            detail_url,
            timeout_seconds=5,
            max_response_bytes=5000,
            headers={"Accept": "application/json", "User-Agent": "fake"},
        )
        == payload
    )
    assert opener.requests[0][0].method == "GET"

    with pytest.raises(DiscoveryProviderError):
        transport.get_json(
            "https://example.wd5.myworkdayjobs.com/"
            "wday/cxs/example/External/apply/Fake-Radar_R0001",
            timeout_seconds=5,
            max_response_bytes=5000,
            headers={"Accept": "application/json"},
        )


def test_transport_rejects_sensitive_headers_redirects_and_oversized_content():
    response = FakeResponse(b"{}", url=CONTRACT.search_url)
    transport = UrlLibWorkdayTransport(CONTRACT, opener=FakeOpener(response=response))

    with pytest.raises(DiscoveryProviderError, match="headers"):
        transport.post_json(
            CONTRACT.search_url,
            {
                "appliedFacets": {},
                "limit": 20,
                "offset": 0,
                "searchText": "",
            },
            timeout_seconds=5,
            max_response_bytes=5000,
            headers={"Cookie": "secret"},
        )

    with pytest.raises(DiscoveryProviderError, match="redirect"):
        RejectWorkdayRedirectHandler().redirect_request(
            None,
            None,
            302,
            "Found",
            {},
            "https://evil.test/jobs",
        )

    oversized = FakeResponse(b"x" * 11, url=CONTRACT.search_url)
    transport = UrlLibWorkdayTransport(CONTRACT, opener=FakeOpener(response=oversized))
    with pytest.raises(DiscoveryProviderError, match="size"):
        transport.post_json(
            CONTRACT.search_url,
            {
                "appliedFacets": {},
                "limit": 20,
                "offset": 0,
                "searchText": "",
            },
            timeout_seconds=5,
            max_response_bytes=10,
            headers={"Accept": "application/json"},
        )


@pytest.mark.parametrize(
    "error, message",
    [
        (TimeoutError(), "timeout"),
        (socket.timeout(), "timeout"),
        (ssl.SSLError(), "TLS"),
        (urllib.error.URLError("fake"), "Network failure"),
        (
            urllib.error.HTTPError(
                CONTRACT.search_url,
                429,
                "rate",
                {},
                None,
            ),
            "rate limit",
        ),
        (
            urllib.error.HTTPError(
                CONTRACT.search_url,
                503,
                "server",
                {},
                None,
            ),
            "server error",
        ),
    ],
)
def test_transport_surfaces_controlled_network_errors_without_response_body(
    error,
    message,
):
    transport = UrlLibWorkdayTransport(CONTRACT, opener=FakeOpener(error=error))

    with pytest.raises(DiscoveryProviderError, match=message):
        transport.post_json(
            CONTRACT.search_url,
            {
                "appliedFacets": {},
                "limit": 20,
                "offset": 0,
                "searchText": "",
            },
            timeout_seconds=5,
            max_response_bytes=5000,
            headers={"Accept": "application/json"},
        )


def test_adapter_prefers_domain_and_dmv_matches_before_provider_fallback():
    california = _index(
        "General-Software-Engineer_R0001",
        title="General Software Engineer",
        location="Los Angeles, CA",
    )
    dmv_radar = _index(
        "Space-Based-Radar-Architect_R0002",
        title="Space-Based Radar Architect",
        location="Chantilly, VA",
    )
    remote_rf = _index(
        "Principal-RF-Engineer_R0003",
        title="Principal RF Engineer",
        location="Remote",
    )
    transport = _transport_for(california, dmv_radar, remote_rf)
    adapter = WorkdayPostingsAdapter(transport)

    result = adapter.discover(_source(), DiscoveryOptions(max_results=1))

    assert result.normalized_count == 1
    assert result.candidates[0].title == "Space-Based Radar Architect"
    assert result.candidates[0].location == "Chantilly, VA"
    assert result.coverage_complete is False
    assert result.coverage_reason == "max_results"


def test_adapter_normalizes_public_detail_salary_and_stable_identity():
    index_record = _index("Space-Based-Radar-Architect_R015843")
    transport = _transport_for(index_record)
    adapter = WorkdayPostingsAdapter(transport)

    result = adapter.discover(_source(), DiscoveryOptions(max_results=5))
    candidate = result.candidates[0]

    assert result.coverage_complete is True
    assert result.coverage_reason == "complete"
    assert candidate.candidate_id == workday_candidate_id(
        CONTRACT,
        "Space-Based-Radar-Architect_R015843",
    )
    assert candidate.source_external_id == "Space-Based-Radar-Architect_R015843"
    assert candidate.source_name == "Workday/example/External"
    assert candidate.canonical_source_url == (
        "https://example.wd5.myworkdayjobs.com/External/"
        "job/Chantilly-VA/Space-Based-Radar-Architect_R015843"
    )
    assert candidate.company == "Example Aerospace"
    assert candidate.opportunity_type == "W-2 job"
    assert "$210,000 - $260,000 annually" in candidate.public_content
    assert candidate.extra_fields["workday_requisition_id"] == "R015843"
    assert candidate.extra_fields["workday_hiring_organization"] == (
        "Example Aerospace"
    )
    assert "application_url" not in candidate.extra_fields
    compensation = analyze_candidate_compensation(candidate)
    assert compensation.status == "posted"
    assert compensation.annual_floor == 210_000
    assert compensation.annual_ceiling == 260_000


@pytest.mark.parametrize(
    "location, description, expected",
    [
        ("Remote - United States", "", "Remote"),
        ("Hybrid - Chantilly, VA", "Work on site three days.", "Hybrid"),
        ("Chantilly, VA", "This is a 100% on-site role.", "Onsite"),
        ("United States", "This position is fully remote.", "Remote"),
        ("Chantilly, VA", "Build remote sensing algorithms.", "Unknown"),
        (
            "United States",
            "Remote position with required on-site laboratory testing.",
            "Unknown",
        ),
    ],
)
def test_work_model_requires_explicit_unambiguous_public_evidence(
    location,
    description,
    expected,
):
    assert workday_work_model(location, description) == expected


def test_adapter_uses_bounded_index_lookahead_and_reports_partial_coverage():
    pages = {}
    details = {}
    all_indexes = []
    for number in range(60):
        index_record = _index(
            f"Fake-Role-{number}_R{number:04d}",
            title=(
                "Principal Radar Engineer"
                if number == 35
                else f"General Engineer {number}"
            ),
            location="Chantilly, VA" if number == 35 else "Los Angeles, CA",
        )
        all_indexes.append(index_record)
        details[CONTRACT.detail_api_url(index_record["externalPath"])] = _detail(
            index_record
        )
    pages[0] = _search_page(60, all_indexes[:20])
    # Verified Workday tenants report the board total only on page zero and
    # use total=0 on later nonempty pages.
    pages[20] = _search_page(0, all_indexes[20:40])
    transport = FakeWorkdayTransport(pages=pages, details=details)

    result = WorkdayPostingsAdapter(transport).discover(
        _source(),
        DiscoveryOptions(max_results=1),
    )

    assert [call[1]["offset"] for call in transport.post_calls] == [0, 20]
    assert all(call[1]["limit"] == 20 for call in transport.post_calls)
    assert result.candidates[0].title == "Principal Radar Engineer"
    assert result.coverage_complete is False
    assert result.coverage_reason == "index_lookahead"
    assert any("index lookahead" in warning for warning in result.warnings)


def test_adapter_rejects_zero_total_with_nonempty_first_page():
    index_record = _index("Principal-Radar_R0001")
    transport = FakeWorkdayTransport(
        pages={0: _search_page(0, [index_record])},
    )

    with pytest.raises(
        DiscoveryProviderError,
        match="first-page postings with a zero reported total",
    ):
        WorkdayPostingsAdapter(transport).discover(
            _source(),
            DiscoveryOptions(max_results=5),
        )


def test_adapter_isolates_detail_failure_and_never_claims_complete_coverage():
    first = _index("Radar-One_R0001")
    second = _index("Radar-Two_R0002")
    details = {
        CONTRACT.detail_api_url(first["externalPath"]): _detail(first),
    }
    errors = {
        CONTRACT.detail_api_url(second["externalPath"]): DiscoveryProviderError(
            "fake controlled detail failure"
        )
    }
    transport = FakeWorkdayTransport(
        pages={0: _search_page(2, [first, second])},
        details=details,
        detail_errors=errors,
    )

    result = WorkdayPostingsAdapter(transport).discover(
        _source(),
        DiscoveryOptions(max_results=5),
    )

    assert result.normalized_count == 1
    assert result.coverage_complete is False
    assert result.coverage_reason == "detail_errors"
    assert "fake controlled detail failure" in " ".join(result.warnings)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"total": "2", "jobPostings": []},
        {"total": -1, "jobPostings": []},
        {"total": 1},
        {"total": 1, "jobPostings": ["not an object"]},
        {"total": 1_000_001, "jobPostings": []},
    ],
)
def test_adapter_rejects_malformed_search_schema(payload):
    transport = FakeWorkdayTransport(pages={0: payload})

    with pytest.raises(DiscoveryProviderError):
        WorkdayPostingsAdapter(transport).discover(
            _source(),
            DiscoveryOptions(max_results=5),
        )


@pytest.mark.parametrize(
    "change",
    [
        {"userAuthenticated": True},
        {"jobPostingInfo": None},
        {"jobPostingInfo.posted": False},
        {"jobPostingInfo.jobPostingId": "Different_R9999"},
        {"jobPostingInfo.jobPostingSiteId": "Different"},
        {"jobPostingInfo.externalUrl": "https://evil.test/job/fake"},
    ],
)
def test_normalization_rejects_mismatched_or_nonpublic_detail(change):
    index_record = _index("Principal-Radar_R0001")
    raw = _detail(index_record)
    for key, value in change.items():
        if key.startswith("jobPostingInfo."):
            raw["jobPostingInfo"][key.split(".", 1)[1]] = value
        else:
            raw[key] = value

    with pytest.raises(DiscoveryProviderError):
        normalize_workday_posting(
            raw,
            index_record,
            _source(),
            contract=CONTRACT,
            external_path=index_record["externalPath"],
            retrieved_at="2026-07-28T12:00:00Z",
        )


def test_validated_job_url_requires_exact_host_site_path_and_posting_identity():
    path = "/job/Chantilly-VA/Principal-Radar_R0001"
    expected = CONTRACT.canonical_job_url(path)

    assert (
        validated_workday_job_url(expected, contract=CONTRACT, external_path=path)
        == expected
    )
    for value in (
        "https://evil.test/External/job/Chantilly-VA/Principal-Radar_R0001",
        (
            "https://example.wd5.myworkdayjobs.com/"
            "Different/job/Chantilly-VA/Principal-Radar_R0001"
        ),
        (
            "https://example.wd5.myworkdayjobs.com/"
            "External/job/Chantilly-VA/Different_R9999"
        ),
        expected + "?application=true",
    ):
        assert (
            validated_workday_job_url(
                value,
                contract=CONTRACT,
                external_path=path,
            )
            == ""
        )


def test_factory_scanner_preview_and_explicit_write_reuse_provider_neutral_flow(
    tmp_path,
):
    source = _source()
    _write_registry(tmp_path, source)
    index_record = _index("Principal-Radar_R0001")
    transport = _transport_for(index_record)

    adapter = create_discovery_adapter(source, transport=transport)
    assert isinstance(adapter, WorkdayPostingsAdapter)

    preview = DiscoveryScanner(tmp_path, transport=transport).scan(
        source.canonical_company_name,
        options=DiscoveryOptions(max_results=5),
        write=False,
    )
    assert preview.mode == "dry-run"
    assert preview.written_count == 0
    assert DiscoveryQueue(tmp_path).list_candidates() == []

    write_transport = _transport_for(index_record)
    written = DiscoveryScanner(tmp_path, transport=write_transport).scan(
        source.canonical_company_name,
        options=DiscoveryOptions(max_results=5),
        write=True,
    )
    assert written.mode == "write"
    assert written.written_count == 1
    assert len(DiscoveryQueue(tmp_path).list_candidates()) == 1

    options = load_discovery_source_options(tmp_path)
    assert [(item.company, item.provider) for item in options] == [
        ("Example Aerospace", "Workday")
    ]


def test_committed_workday_sources_are_distinct_and_bluehalo_is_not_scanned():
    root = Path(__file__).resolve().parents[1]
    if not (root / "config" / "company_career_sources.yaml").is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    scanner = DiscoveryScanner(root)
    sources = scanner.automation_ready_sources()
    workday_sources = [
        source for source in sources if source.discovery_provider == "workday"
    ]

    assert [
        (source.canonical_company_name, source.source_identifier)
        for source in workday_sources
    ] == [
        ("Aerospace Corporation", "aero"),
        ("AeroVironment", "avav"),
    ]
    assert all(source.canonical_company_name != "BlueHalo" for source in sources)
