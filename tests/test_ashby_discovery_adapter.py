import copy
import socket
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

from career_intel.adapters import create_discovery_adapter
from career_intel.adapters.ashby import (
    ASHBY_API_HOST,
    ASHBY_JOB_HOST,
    AshbyPostingsAdapter,
    ashby_candidate_id,
    build_ashby_postings_url,
    map_work_model,
    normalize_ashby_posting,
    opportunity_type_from_employment_type,
    validate_ashby_site,
)
from career_intel.adapters.base import (
    DiscoveryAdapterError,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
)
from career_intel.adapters.http import SafeJsonRedirectHandler, UrlLibJsonTransport
from career_intel.adapters.lever import LeverPostingsAdapter, normalize_lever_posting
from career_intel.cli import main
from career_intel.company_sources import (
    CompanyCareerSource,
    load_company_career_source_registry,
)
from career_intel.discovery import DiscoveryQueue, load_candidate, save_candidate
from career_intel.discovery_scanner import DiscoveryScanPolicyError, scan_company


def _ashby_source(**overrides):
    values = {
        "canonical_company_name": "Reliable Robotics",
        "aliases": ["Reliable Robotics Corporation"],
        "official_careers_url": "https://reliable.co/careers",
        "careers_domain": "reliable.co",
        "discovery_provider": "ashby",
        "application_ats_provider": "ashby",
        "provider_evidence_url": "https://jobs.ashbyhq.com/reliable-robotics",
        "discovery_mode": "structured_api",
        "source_identifier": "reliable-robotics",
        "source_policy_status": "approved_structured_public",
        "source_policy_notes": "Public published postings are retrieved through Ashby's GET-only API.",
        "source_policy_reviewed_at": "2026-07-12",
        "priority": "critical",
        "enabled": True,
        "location_filters": ["remote", "Maryland", "Virginia", "Washington DC"],
        "domain_filters": ["autonomy", "aircraft automation", "radar", "flight test"],
        "notes": "",
    }
    values.update(overrides)
    return CompanyCareerSource(**values)


def _lever_source(**overrides):
    values = {
        "canonical_company_name": "Shield AI",
        "aliases": [],
        "official_careers_url": "https://shield.ai/careers/",
        "careers_domain": "shield.ai",
        "discovery_provider": "lever",
        "application_ats_provider": "lever",
        "provider_evidence_url": "https://jobs.lever.co/shieldai",
        "discovery_mode": "structured_api",
        "source_identifier": "shieldai",
        "source_policy_status": "approved_structured_public",
        "source_policy_notes": "Public published postings are retrieved through Lever's GET-only API.",
        "source_policy_reviewed_at": "2026-07-12",
        "priority": "high",
        "enabled": True,
        "location_filters": ["remote", "Washington DC", "Virginia", "Maryland"],
        "domain_filters": ["autonomy", "UAS", "AI", "systems engineering"],
        "notes": "",
    }
    values.update(overrides)
    return CompanyCareerSource(**values)


def _entry(source):
    return {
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


def _write_registry(root: Path, entries):
    config_dir = root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "company_career_sources.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "companies": entries}, sort_keys=False),
        encoding="utf-8",
    )


def _posting(posting_id="ashby-001", title="Flight Test Systems Engineer", **overrides):
    payload = {
        "id": posting_id,
        "title": title,
        "location": "Mountain View, CA",
        "secondaryLocations": [{"location": "Remote"}, {"location": "Washington, DC"}],
        "department": "Engineering",
        "team": "Flight Test",
        "isRemote": None,
        "workplaceType": "Hybrid",
        "employmentType": "FullTime",
        "descriptionPlain": "Public-safe aircraft automation, systems engineering, radar, RF, and flight test role.",
        "descriptionHtml": "<p>HTML fallback should not be needed.</p>",
        "publishedAt": "2026-06-15T22:34:30.892+00:00",
        "jobUrl": f"https://{ASHBY_JOB_HOST}/reliable-robotics/{posting_id}",
        "applyUrl": f"https://{ASHBY_JOB_HOST}/reliable-robotics/{posting_id}/application",
        "isListed": True,
        "compensation": {
            "compensationTierSummary": "$240K - $300K",
            "scrapeableCompensationSalarySummary": "$240K - $300K",
            "summaryComponents": [
                {
                    "compensationType": "Salary",
                    "interval": "1 YEAR",
                    "currencyCode": "USD",
                    "minValue": 240000,
                    "maxValue": 300000,
                }
            ],
        },
    }
    payload.update(overrides)
    return payload


def _payload(*postings):
    return {"apiVersion": "1", "jobs": list(postings)}


class FakeJsonTransport:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def get_json(self, url, *, timeout_seconds, max_response_bytes, headers):
        self.calls.append(
            {
                "url": url,
                "timeout_seconds": timeout_seconds,
                "max_response_bytes": max_response_bytes,
                "headers": dict(headers),
            }
        )
        if not self.payloads:
            return {"apiVersion": "1", "jobs": []}
        payload = self.payloads.pop(0)
        if isinstance(payload, Exception):
            raise payload
        return copy.deepcopy(payload)


def test_ashby_reports_complete_and_truncated_source_coverage_explicitly():
    complete = AshbyPostingsAdapter(FakeJsonTransport([_payload(_posting())])).discover(
        _ashby_source(), DiscoveryOptions(max_results=5)
    )
    truncated = AshbyPostingsAdapter(FakeJsonTransport([_payload(_posting("one"), _posting("two"))])).discover(
        _ashby_source(), DiscoveryOptions(max_results=1)
    )

    assert complete.coverage_complete is True
    assert complete.coverage_reason == "complete"
    assert truncated.coverage_complete is False
    assert truncated.coverage_reason == "max_results"


def test_ashby_ambiguous_listing_record_is_explicitly_incomplete():
    result = AshbyPostingsAdapter(FakeJsonTransport([_payload(_posting(isListed=None))])).discover(
        _ashby_source(), DiscoveryOptions(max_results=5)
    )

    assert result.coverage_complete is False
    assert result.coverage_reason == "unusable_records"


class FakeHeaders:
    def __init__(self, content_type="application/json"):
        self.content_type = content_type

    def get_content_type(self):
        return self.content_type


class FakeResponse:
    def __init__(self, body, *, url=None, content_type="application/json"):
        self.body = body
        self.url = url or f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics"
        self.headers = FakeHeaders(content_type)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def geturl(self):
        return self.url

    def read(self, size=-1):
        if size is None or size < 0:
            return self.body
        return self.body[:size]


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return self.response


def test_factory_selects_ashby_and_preserves_lever_selection():
    ashby = create_discovery_adapter(_ashby_source(), transport=FakeJsonTransport([]))
    lever = create_discovery_adapter(_lever_source(), transport=FakeJsonTransport([]))

    assert isinstance(ashby, AshbyPostingsAdapter)
    assert isinstance(lever, LeverPostingsAdapter)

    with pytest.raises(DiscoveryAdapterError, match="Unsupported discovery provider"):
        create_discovery_adapter(_ashby_source(discovery_provider="unknown"), transport=FakeJsonTransport([]))

    with pytest.raises(DiscoveryAdapterError, match="Unsupported discovery provider"):
        create_discovery_adapter(
            _ashby_source(discovery_provider="unknown", application_ats_provider="ashby"),
            transport=FakeJsonTransport([]),
        )


def test_ashby_site_and_url_validation():
    assert validate_ashby_site("reliable-robotics") == "reliable-robotics"
    url = build_ashby_postings_url("reliable-robotics")
    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    assert url == f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics?includeCompensation=true"
    assert query["includeCompensation"] == ["true"]

    for unsafe in [
        "",
        "../reliable",
        "reliable/robotics",
        "reliable%2frobotics",
        "reliable\\robotics",
        "bad site",
        "a" * 129,
    ]:
        with pytest.raises(DiscoveryProviderError):
            validate_ashby_site(unsafe)


@pytest.mark.parametrize(
    "url, match",
    [
        (f"http://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics", "HTTPS"),
        ("https://evil.example/posting-api/job-board/reliable-robotics", "allowlisted"),
        (f"https://user:pass@{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics", "credentials"),
        (f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics#frag", "fragment"),
        (f"https://{ASHBY_API_HOST}:444/posting-api/job-board/reliable-robotics", "arbitrary port"),
    ],
)
def test_ashby_http_transport_rejects_unsafe_urls_before_network(url, match):
    opener = FakeOpener(FakeResponse(b'{"apiVersion":"1","jobs":[]}'))
    transport = UrlLibJsonTransport(allowed_hosts={ASHBY_API_HOST}, opener=opener, provider_label="Ashby API")

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(url, timeout_seconds=1, max_response_bytes=1024, headers={})

    assert opener.requests == []


@pytest.mark.parametrize(
    "target, match",
    [
        ("https://evil.example/posting-api/job-board/reliable-robotics", "allowlisted"),
        (f"http://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics", "HTTPS"),
        (f"https://{ASHBY_API_HOST}:444/posting-api/job-board/reliable-robotics", "arbitrary port"),
    ],
)
def test_ashby_redirect_handler_blocks_unsafe_redirects_before_next_request(target, match):
    handler = SafeJsonRedirectHandler({ASHBY_API_HOST}, provider_label="Ashby API")
    request = urllib.request.Request(
        f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics",
        method="GET",
    )

    with pytest.raises(DiscoveryProviderError, match=match):
        handler.redirect_request(request, None, 302, "Found", {}, target)


def test_ashby_http_transport_success_and_bad_responses():
    good = UrlLibJsonTransport(
        allowed_hosts={ASHBY_API_HOST},
        opener=FakeOpener(FakeResponse(b'{"apiVersion":"1","jobs":[]}')),
        provider_label="Ashby API",
    )
    assert good.get_json(
        f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics",
        timeout_seconds=3,
        max_response_bytes=1024,
        headers={},
    ) == {"apiVersion": "1", "jobs": []}

    bad_cases = [
        (FakeResponse(b"{}", content_type="text/plain"), 1024, "Unsupported content type"),
        (FakeResponse(b""), 1024, "empty response"),
        (FakeResponse(b"\xff"), 1024, "valid UTF-8"),
        (FakeResponse(b"{not json"), 1024, "malformed JSON"),
        (FakeResponse(b'"oversize"'), 4, "exceeded configured size"),
    ]
    for response, max_bytes, match in bad_cases:
        transport = UrlLibJsonTransport(
            allowed_hosts={ASHBY_API_HOST},
            opener=FakeOpener(response),
            provider_label="Ashby API",
        )
        with pytest.raises(DiscoveryProviderError, match=match):
            transport.get_json(
                f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics",
                timeout_seconds=3,
                max_response_bytes=max_bytes,
                headers={},
            )


@pytest.mark.parametrize(
    "error, match",
    [
        (TimeoutError(), "timeout"),
        (socket.timeout(), "timeout"),
        (ssl.SSLError("tls"), "TLS"),
        (urllib.error.URLError("dns"), "Network failure"),
    ],
)
def test_ashby_http_transport_maps_network_errors(error, match):
    transport = UrlLibJsonTransport(
        allowed_hosts={ASHBY_API_HOST},
        opener=FakeOpener(error=error),
        provider_label="Ashby API",
    )

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(
            f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics",
            timeout_seconds=3,
            max_response_bytes=1024,
            headers={},
        )


@pytest.mark.parametrize(
    "code, match",
    [
        (400, "client error"),
        (403, "client error"),
        (404, "client error"),
        (429, "rate limit.*Retry-After: 30"),
        (500, "server error"),
    ],
)
def test_ashby_http_transport_maps_http_errors(code, match):
    error = urllib.error.HTTPError(
        f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics",
        code,
        "error",
        {"Retry-After": "30"},
        None,
    )
    transport = UrlLibJsonTransport(
        allowed_hosts={ASHBY_API_HOST},
        opener=FakeOpener(error=error),
        provider_label="Ashby API",
    )

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(
            f"https://{ASHBY_API_HOST}/posting-api/job-board/reliable-robotics",
            timeout_seconds=3,
            max_response_bytes=1024,
            headers={},
        )


def test_ashby_adapter_requires_object_with_jobs_list():
    adapter = AshbyPostingsAdapter(FakeJsonTransport([[]]))
    with pytest.raises(DiscoveryProviderError, match="object was expected"):
        adapter.discover(_ashby_source(), DiscoveryOptions(max_results=1))

    adapter = AshbyPostingsAdapter(FakeJsonTransport([{"apiVersion": "1", "jobs": {}}]))
    with pytest.raises(DiscoveryProviderError, match="jobs list"):
        adapter.discover(_ashby_source(), DiscoveryOptions(max_results=1))


def test_ashby_adapter_accepts_supported_api_version():
    result = AshbyPostingsAdapter(FakeJsonTransport([{"apiVersion": "1", "jobs": []}])).discover(
        _ashby_source(),
        DiscoveryOptions(max_results=1),
    )

    assert result.fetched_count == 0
    assert result.normalized_count == 0
    assert result.warnings == []


@pytest.mark.parametrize(
    "payload, match",
    [
        ({"jobs": []}, "requires apiVersion"),
        ({"apiVersion": 1, "jobs": []}, "apiVersion must be a string"),
        ({"apiVersion": "2", "jobs": []}, "Unsupported Ashby API version"),
    ],
)
def test_ashby_adapter_validates_api_version(payload, match):
    adapter = AshbyPostingsAdapter(FakeJsonTransport([payload]))

    with pytest.raises(DiscoveryProviderError, match=match):
        adapter.discover(_ashby_source(), DiscoveryOptions(max_results=1))


def test_ashby_adapter_skips_malformed_posts_duplicates_and_bounds_results():
    payload = _payload(
        _posting("one"),
        {"id": "missing-title", "isListed": True},
        _posting("one", title="Duplicate"),
        "not an object",
        _posting("two"),
        _posting("three"),
    )
    result = AshbyPostingsAdapter(FakeJsonTransport([payload])).discover(
        _ashby_source(),
        DiscoveryOptions(max_results=2),
    )

    assert result.fetched_count == 6
    assert [candidate.source_external_id for candidate in result.candidates] == ["one", "two"]
    assert "Skipped Ashby posting missing-title because it had no title." in result.warnings
    assert "Skipped duplicate Ashby posting id: one" in result.warnings
    assert "Skipped an Ashby posting because it was not a JSON object." in result.warnings
    assert "Stopped at configured max-results; more Ashby postings may exist." in result.warnings


def test_ashby_adapter_honors_is_listed_boundary_and_preserves_metadata(tmp_path):
    missing_is_listed = _posting("missing-listed")
    del missing_is_listed["isListed"]
    payload = _payload(
        _posting("listed"),
        _posting("direct-link-only", isListed=False),
        missing_is_listed,
        _posting("ambiguous-listed", isListed="true"),
    )

    result = AshbyPostingsAdapter(FakeJsonTransport([payload])).discover(
        _ashby_source(),
        DiscoveryOptions(max_results=10),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == ["listed"]
    assert result.candidates[0].extra_fields["ashby_is_listed"] is True
    assert "Skipped 1 Ashby posting(s) because isListed was false." in result.warnings
    assert "Skipped 2 Ashby posting(s) because isListed was missing or not a boolean." in result.warnings

    _write_registry(tmp_path, [_entry(_ashby_source())])
    write_result = scan_company(
        tmp_path,
        "Reliable Robotics",
        options=DiscoveryOptions(max_results=10),
        write=True,
        transport=FakeJsonTransport([_payload(_posting("direct-link-only", isListed=False))]),
    )

    assert write_result.normalized_count == 0
    assert write_result.written_count == 0
    assert "Skipped 1 Ashby posting(s) because isListed was false." in write_result.warnings
    assert not (tmp_path / "data" / "discovery").exists()


def test_ashby_adapter_only_warns_max_results_when_loop_stops_for_limit():
    fully_consumed = AshbyPostingsAdapter(
        FakeJsonTransport([_payload(_posting("one"), _posting("one", title="Duplicate"), _posting("two"))])
    ).discover(
        _ashby_source(),
        DiscoveryOptions(max_results=2),
    )
    truncated = AshbyPostingsAdapter(
        FakeJsonTransport([_payload(_posting("one"), _posting("two"), _posting("three"))])
    ).discover(
        _ashby_source(),
        DiscoveryOptions(max_results=2),
    )

    assert [candidate.source_external_id for candidate in fully_consumed.candidates] == ["one", "two"]
    assert "Stopped at configured max-results; more Ashby postings may exist." not in fully_consumed.warnings
    assert "Skipped duplicate Ashby posting id: one" in fully_consumed.warnings
    assert [candidate.source_external_id for candidate in truncated.candidates] == ["one", "two"]
    assert "Stopped at configured max-results; more Ashby postings may exist." in truncated.warnings


def test_ashby_normalization_maps_fields_content_urls_and_compensation():
    candidate, warnings = normalize_ashby_posting(
        _posting(
            responsibilitiesPlain="Own public-safe systems integration.",
            requiredQualificationsHtml="<ul><li>Radar systems analysis</li><li>Python modeling</li></ul>",
            benefitsPlain="Public-safe benefits summary.",
        ),
        _ashby_source(),
        site="reliable-robotics",
        retrieved_at="2026-07-12T10:00:00Z",
    )

    assert warnings == []
    assert candidate.candidate_id == ashby_candidate_id("reliable-robotics", "ashby-001")
    assert candidate.source_name == "Ashby/reliable-robotics"
    assert candidate.source_external_id == "ashby-001"
    assert candidate.canonical_source_url == f"https://{ASHBY_JOB_HOST}/reliable-robotics/ashby-001"
    assert candidate.extra_fields["application_url"].endswith("/application")
    assert candidate.source_updated_at == "2026-06-15T22:34:30.892+00:00"
    assert candidate.title == "Flight Test Systems Engineer"
    assert candidate.location == "Mountain View, CA"
    assert candidate.work_model == "Hybrid"
    assert candidate.opportunity_type == "W-2 job"
    assert "USD 240000-300000 1 YEAR Salary" in candidate.compensation_text
    assert "Own public-safe systems integration." in candidate.public_content
    assert "Radar systems analysis" in candidate.public_content
    assert "Benefits" in candidate.public_content
    assert candidate.extra_fields["ashby_department"] == "Engineering"
    assert candidate.extra_fields["ashby_team"] == "Flight Test"
    assert candidate.extra_fields["ashby_all_locations"] == ["Mountain View, CA", "Remote", "Washington, DC"]
    assert candidate.extra_fields["ashby_is_listed"] is True


def test_ashby_normalization_handles_missing_optional_fields_html_fallback_invalid_urls_and_truncation():
    candidate, warnings = normalize_ashby_posting(
        _posting(
            "minimal",
            location="",
            secondaryLocations=[],
            department=None,
            team=None,
            workplaceType=None,
            isRemote=True,
            employmentType="Contract",
            descriptionPlain="",
            descriptionHtml="<p>Autonomy <script>bad()</script><b>systems</b></p>",
            jobUrl="https://evil.example/reliable-robotics/minimal",
            applyUrl=f"https://{ASHBY_JOB_HOST}/other-board/minimal/application",
            compensation=None,
        ),
        _ashby_source(),
        site="reliable-robotics",
        retrieved_at="2026-07-12T10:00:00Z",
    )

    assert candidate.location == "Unknown"
    assert candidate.work_model == "Remote"
    assert candidate.opportunity_type == "unknown"
    assert candidate.canonical_source_url == "https://jobs.ashbyhq.com/reliable-robotics"
    assert "application_url" not in candidate.extra_fields
    assert "Autonomy" in candidate.public_content
    assert "systems" in candidate.public_content
    assert "bad" not in candidate.public_content
    assert "Ignored invalid Ashby jobUrl for posting minimal." in warnings
    assert "Ignored invalid Ashby applyUrl for posting minimal." in warnings

    oversized, oversized_warnings = normalize_ashby_posting(
        _posting("oversized", descriptionPlain="x" * 200_100, compensation=None),
        _ashby_source(),
        site="reliable-robotics",
        retrieved_at="2026-07-12T10:00:00Z",
    )

    assert len(oversized.public_content) == 200_000
    assert "Public content truncated for Ashby posting oversized." in oversized_warnings


@pytest.mark.parametrize(
    "value, is_remote, expected",
    [
        ("Remote", None, "Remote"),
        ("Hybrid", None, "Hybrid"),
        ("OnSite", None, "Onsite"),
        ("on-site", None, "Onsite"),
        ("", True, "Remote"),
        ("", False, "Unknown"),
        ("", None, "Unknown"),
    ],
)
def test_ashby_work_model_mapping(value, is_remote, expected):
    assert map_work_model(value, is_remote=is_remote) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("FullTime", "W-2 job"),
        ("1099", "1099 contract"),
        ("IndependentContractor", "1099 contract"),
        ("PartTime", "unknown"),
        ("Intern", "unknown"),
        ("Contract", "unknown"),
        ("Temporary", "unknown"),
    ],
)
def test_ashby_employment_mapping_is_conservative(value, expected):
    assert opportunity_type_from_employment_type(value) == expected


def test_ashby_identity_is_stable_provider_scoped_and_distinct_from_lever():
    first, _ = normalize_ashby_posting(
        _posting("same-id"),
        _ashby_source(),
        site="reliable-robotics",
        retrieved_at="2026-07-12T10:00:00Z",
    )
    renamed, _ = normalize_ashby_posting(
        _posting("same-id", title="Changed Title"),
        _ashby_source(),
        site="reliable-robotics",
        retrieved_at="2026-07-12T11:00:00Z",
    )
    other_board, _ = normalize_ashby_posting(
        _posting("same-id"),
        _ashby_source(canonical_company_name="Other Board"),
        site="other-board",
        retrieved_at="2026-07-12T10:00:00Z",
    )
    lever, _ = normalize_lever_posting(
        {
            "id": "same-id",
            "text": "Lever Role",
            "categories": {"location": "Remote", "commitment": "Full-time"},
            "hostedUrl": "https://jobs.lever.co/shieldai/same-id",
        },
        _lever_source(),
        retrieved_at="2026-07-12T10:00:00Z",
    )

    assert first.candidate_id == renamed.candidate_id
    assert first.source_external_id == "same-id"
    assert first.candidate_id != other_board.candidate_id
    assert first.candidate_id != lever.candidate_id


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_policy_status": "needs_review"},
        {"enabled": False},
        {"source_identifier": ""},
        {"source_identifier": "bad/site"},
        {"discovery_mode": "public_career_page"},
        {"discovery_provider": "unknown"},
        {"source_policy_reviewed_at": "2025-01-01"},
    ],
)
def test_scanner_blocks_bad_ashby_registry_config(tmp_path, overrides):
    source = _ashby_source(**overrides)
    _write_registry(tmp_path, [_entry(source)])

    with pytest.raises(DiscoveryScanPolicyError):
        scan_company(
            tmp_path,
            "Reliable Robotics",
            options=DiscoveryOptions(max_results=1),
            transport=FakeJsonTransport([_payload(_posting())]),
        )

    assert not (tmp_path / "data" / "discovery").exists()


def test_scanner_dry_run_write_idempotency_and_terminal_states(tmp_path):
    source = _ashby_source()
    _write_registry(tmp_path, [_entry(source)])

    dry_run = scan_company(
        tmp_path,
        "Reliable Robotics",
        options=DiscoveryOptions(max_results=1),
        transport=FakeJsonTransport([_payload(_posting("stable-id"))]),
    )
    assert dry_run.mode == "dry-run"
    assert dry_run.would_add_count == 1
    assert not (tmp_path / "data" / "discovery").exists()

    written = scan_company(
        tmp_path,
        "Reliable Robotics",
        options=DiscoveryOptions(max_results=1),
        write=True,
        transport=FakeJsonTransport([_payload(_posting("stable-id"))]),
    )
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.list_candidates()[0]
    candidate.human_notes = "Keep the human review note."
    save_candidate(candidate, tmp_path / "data" / "discovery" / "inbox" / f"{candidate.candidate_id}.json")

    rerun = scan_company(
        tmp_path,
        "Reliable Robotics",
        options=DiscoveryOptions(max_results=1),
        write=True,
        transport=FakeJsonTransport([_payload(_posting("stable-id", title="Updated title"))]),
    )
    preserved = load_candidate(tmp_path / "data" / "discovery" / "inbox" / f"{candidate.candidate_id}.json")

    assert written.written_count == 1
    assert rerun.written_count == 0
    assert rerun.already_known_count == 1
    assert preserved.title == "Flight Test Systems Engineer"
    assert preserved.human_notes == "Keep the human review note."
    assert not list((tmp_path / "data" / "raw").glob("**/*.md"))

    queue.ensure_dirs()
    for posting_id, status in {
        "rejected-id": "rejected",
        "deferred-id": "deferred",
        "accepted-id": "accepted",
        "duplicate-id": "duplicate",
        "stale-id": "stale",
    }.items():
        candidate, _ = normalize_ashby_posting(
            _posting(posting_id),
            source,
            site="reliable-robotics",
            retrieved_at="2026-07-12T10:00:00Z",
        )
        candidate.discovery_status = status
        if status == "accepted":
            candidate.conflict_review_status = "clear"
        if status == "duplicate":
            candidate.duplicate_of = "cand-existing"
        status_dir = {
            "rejected": "rejected",
            "deferred": "deferred",
            "accepted": "accepted",
            "duplicate": "duplicates",
            "stale": "stale",
        }[status]
        save_candidate(candidate, tmp_path / "data" / "discovery" / status_dir / f"{candidate.candidate_id}.json")

    terminal_rerun = scan_company(
        tmp_path,
        "Reliable Robotics",
        options=DiscoveryOptions(max_results=5),
        write=True,
        transport=FakeJsonTransport(
            [
                _payload(
                    _posting("rejected-id"),
                    _posting("deferred-id"),
                    _posting("accepted-id"),
                    _posting("duplicate-id"),
                    _posting("stale-id"),
                )
            ]
        ),
    )
    assert terminal_rerun.written_count == 0
    assert terminal_rerun.already_known_count == 5


def test_scanner_indexes_candidates_observed_during_current_scan(tmp_path, monkeypatch):
    source = _ashby_source()
    _write_registry(tmp_path, [_entry(source)])
    first, _ = normalize_ashby_posting(
        _posting("same-url-one"),
        source,
        site="reliable-robotics",
        retrieved_at="2026-07-12T10:00:00Z",
    )
    second, _ = normalize_ashby_posting(
        _posting("same-url-two"),
        source,
        site="reliable-robotics",
        retrieved_at="2026-07-12T10:00:00Z",
    )
    duplicate_url = "https://jobs.ashbyhq.com/reliable-robotics/shared-canonical"
    first.canonical_source_url = duplicate_url
    second.canonical_source_url = duplicate_url

    class FakeAdapter:
        def discover(self, source, options):
            return DiscoveryRunResult(
                company=source.canonical_company_name,
                provider="Ashby",
                mode="dry-run" if options.dry_run else "write",
                fetched_count=2,
                normalized_count=2,
                candidates=[first, second],
            )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", lambda source, transport=None: FakeAdapter())

    dry_run = scan_company(tmp_path, "Reliable Robotics")
    assert dry_run.would_add_count == 1
    assert dry_run.already_known_count == 1
    assert dry_run.already_known_candidate_ids == [second.candidate_id]
    assert not (tmp_path / "data" / "discovery").exists()

    written = scan_company(tmp_path, "Reliable Robotics", write=True)
    assert written.written_count == 1
    assert written.already_known_count == 1
    assert written.already_known_candidate_ids == [second.candidate_id]
    assert [candidate.candidate_id for candidate in DiscoveryQueue(tmp_path).list_candidates()] == [first.candidate_id]


def test_scanner_indexes_existing_raw_capture_duplicates(tmp_path, monkeypatch):
    source = _ashby_source()
    _write_registry(tmp_path, [_entry(source)])
    candidate, _ = normalize_ashby_posting(
        _posting("raw-url"),
        source,
        site="reliable-robotics",
        retrieved_at="2026-07-12T10:00:00Z",
    )
    canonical_url = "https://jobs.ashbyhq.com/reliable-robotics/raw-url"
    raw_dir = tmp_path / "data" / "raw" / "job_posts"
    raw_dir.mkdir(parents=True)
    (raw_dir / "existing_capture.md").write_text(
        f"""# Existing Reliable Capture

Title: Existing Reliable Capture
Company: Reliable Robotics
Location: Remote
Remote: Remote
Opportunity Type: W-2 job
Source URL: {canonical_url}?utm_source=local
Discovery Candidate ID: cand-existing-raw
Saved Date: 2026-07-12
Conflict Review: No conflict

Public-safe existing capture.
""",
        encoding="utf-8",
    )

    class FakeAdapter:
        def discover(self, source, options):
            return DiscoveryRunResult(
                company=source.canonical_company_name,
                provider="Ashby",
                mode="dry-run" if options.dry_run else "write",
                fetched_count=1,
                normalized_count=1,
                candidates=[candidate],
            )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", lambda source, transport=None: FakeAdapter())

    dry_run = scan_company(tmp_path, "Reliable Robotics")
    written = scan_company(tmp_path, "Reliable Robotics", write=True)

    assert dry_run.would_add_count == 0
    assert dry_run.already_known_count == 1
    assert written.written_count == 0
    assert written.already_known_count == 1
    assert not (tmp_path / "data" / "discovery").exists()


def test_discovery_scan_cli_reliable_robotics_and_shield_ai_paths(tmp_path, capsys, monkeypatch):
    _write_registry(tmp_path, [_entry(_ashby_source()), _entry(_lever_source())])

    class FakeAdapter:
        def discover(self, source, options):
            if source.discovery_provider == "ashby":
                candidate, _ = normalize_ashby_posting(
                    _posting("cli-ashby"),
                    source,
                    site=source.source_identifier,
                    retrieved_at="2026-07-12T10:00:00Z",
                )
                provider = "Ashby"
            else:
                candidate, _ = normalize_lever_posting(
                    {
                        "id": "cli-lever",
                        "text": "Lever Systems Engineer",
                        "categories": {"location": "Remote", "commitment": "Full-time"},
                        "hostedUrl": "https://jobs.lever.co/shieldai/cli-lever",
                    },
                    source,
                    retrieved_at="2026-07-12T10:00:00Z",
                )
                provider = "Lever"
            return DiscoveryRunResult(
                company=source.canonical_company_name,
                provider=provider,
                mode="dry-run" if options.dry_run else "write",
                fetched_count=1,
                normalized_count=1,
                candidates=[candidate],
            )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", lambda source, transport=None: FakeAdapter())

    assert main(["discovery", "--root", str(tmp_path), "scan", "--company", "Reliable Robotics"]) == 0
    reliable_output = capsys.readouterr().out
    assert "Company: Reliable Robotics" in reliable_output
    assert "Provider: Ashby" in reliable_output
    assert "Mode: dry-run" in reliable_output
    assert not (tmp_path / "data" / "discovery").exists()

    assert main(
        ["discovery", "--root", str(tmp_path), "scan", "--company", "Reliable Robotics", "--write", "--show-all"]
    ) == 0
    write_output = capsys.readouterr().out
    assert "Added to review inbox: 1" in write_output
    assert "ID | Title | Location | Work Model | Employment | Canonical URL" in write_output
    assert "FullTime" in write_output

    assert main(["discovery", "--root", str(tmp_path), "scan", "--company", "Shield AI", "--write", "--show-all"]) == 0
    shield_output = capsys.readouterr().out
    assert "Company: Shield AI" in shield_output
    assert "Provider: Lever" in shield_output
    assert "Full-time" in shield_output

    blocked_root = tmp_path / "blocked"
    _write_registry(blocked_root, [_entry(_ashby_source(source_policy_status="needs_review"))])
    assert main(["discovery", "--root", str(blocked_root), "scan", "--company", "Reliable Robotics"]) == 2
    assert "not approved for live discovery" in capsys.readouterr().err

    class BrokenAdapter:
        def discover(self, source, options):
            raise DiscoveryProviderError("Network failure while contacting Ashby API.")

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", lambda source, transport=None: BrokenAdapter())
    provider_error_root = tmp_path / "provider-error"
    _write_registry(provider_error_root, [_entry(_ashby_source())])
    assert main(["discovery", "--root", str(provider_error_root), "scan", "--company", "Reliable Robotics"]) == 3
    assert "Network failure" in capsys.readouterr().err


def test_committed_registry_includes_approved_ashby_ready_sources():
    repo_root = Path(__file__).resolve().parents[1]
    sources_path = repo_root / "config" / "company_career_sources.yaml"
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    ready = registry.automation_ready_entries()
    reliable = registry.find("Reliable Robotics")
    slingshot = registry.find("Slingshot Aerospace")

    assert [
        entry.canonical_company_name
        for entry in ready
        if entry.discovery_provider == "ashby"
    ] == [
        "Reliable Robotics",
        "Slingshot Aerospace",
    ]
    assert reliable.discovery_provider == "ashby"
    assert reliable.application_ats_provider == "ashby"
    assert reliable.source_identifier == "reliable-robotics"
    assert reliable.source_policy_status == "approved_structured_public"
    assert reliable.provider_evidence_url == "https://jobs.ashbyhq.com/reliable-robotics"
    assert slingshot.discovery_provider == "ashby"
    assert slingshot.application_ats_provider == "ashby"
    assert slingshot.source_identifier == "slingshot-aerospace"
    assert slingshot.source_policy_status == "approved_structured_public"
    assert slingshot.provider_evidence_url == "https://jobs.ashbyhq.com/slingshot-aerospace"
