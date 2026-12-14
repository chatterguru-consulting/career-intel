import copy
import socket
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

from career_intel.adapters import create_discovery_adapter
from career_intel.adapters.base import (
    DiscoveryAdapterError,
    DiscoveryOptions,
    DiscoveryProviderError,
)
from career_intel.adapters.greenhouse import (
    GREENHOUSE_API_HOST,
    GreenhousePostingsAdapter,
    build_greenhouse_job_url,
    build_greenhouse_jobs_url,
    greenhouse_candidate_id,
    map_work_model,
    normalize_greenhouse_posting,
    validate_greenhouse_board_token,
    validate_greenhouse_posting_id,
    validated_greenhouse_job_url,
)
from career_intel.adapters.http import SafeJsonRedirectHandler, UrlLibJsonTransport
from career_intel.company_sources import (
    CompanyCareerSource,
    CompanyCareerSourceRegistry,
    load_company_career_source_registry,
    reconcile_company_sources,
    validate_company_source_registry,
)
from career_intel.compensation import analyze_candidate_compensation
from career_intel.discovery import DiscoveryQueue, load_candidate, save_candidate
from career_intel.discovery_scanner import DiscoveryScanner, scan_company

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPANDED_GREENHOUSE_SOURCES = [
    ("Anduril", "andurilindustries", "www.anduril.com"),
    ("Astranis", "astranis", "www.astranis.com"),
    ("BlackSky", "blacksky", "blacksky.com"),
    ("IonQ", "ionq", "www.ionq.com"),
    ("Terran Orbital", "terranorbitalcorporation", "terranorbital.com"),
]


def _greenhouse_source(**overrides):
    values = {
        "canonical_company_name": "LeoLabs",
        "aliases": ["LeoLabs Inc"],
        "official_careers_url": "https://leolabs.space/careers/",
        "careers_domain": "leolabs.space",
        "discovery_provider": "greenhouse",
        "application_ats_provider": "greenhouse",
        "provider_evidence_url": "https://job-boards.greenhouse.io/leolabsinc",
        "discovery_mode": "structured_api",
        "source_identifier": "leolabsinc",
        "source_policy_status": "approved_structured_public",
        "source_policy_notes": "Fake public-safe Greenhouse source for tests.",
        "source_policy_reviewed_at": "2026-07-16",
        "priority": "critical",
        "enabled": True,
        "location_filters": ["remote", "Maryland", "Virginia", "Washington DC"],
        "domain_filters": ["radar", "RF", "tracking", "space domain awareness"],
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


def _posting(posting_id="1001", title="Principal Radar Systems Engineer", **overrides):
    payload = {
        "id": posting_id,
        "title": title,
        "location": {"name": "Remote - United States"},
        "updated_at": "2026-07-15T18:30:00-04:00",
        "first_published": "2026-07-10T12:00:00Z",
        "absolute_url": f"https://job-boards.greenhouse.io/leolabsinc/jobs/{posting_id}",
        "content": (
            "<p>Fake public-safe radar, RF, tracking, and systems engineering role.</p>"
            "<ul><li>Python modeling</li><li>Technical leadership</li></ul>"
        ),
        "departments": [
            {
                "id": 11,
                "name": "Engineering",
                "parent_id": 2,
                "parent_name": "Technology",
            }
        ],
        "offices": [{"id": 21, "name": "United States", "location": "Remote"}],
        "metadata": [
            {
                "id": 31,
                "name": "Workplace Type",
                "value": "Remote",
                "value_type": "single_select",
            },
            {
                "id": 32,
                "name": "Business Area",
                "value": ["Space Safety"],
                "value_type": "multi_select",
            },
        ],
        "requisition_id": "REQ-1001",
        "internal_job_id": 501,
        "language": "en",
    }
    payload.update(overrides)
    return payload


def _payload(*postings):
    return {"jobs": list(postings), "meta": {"total": len(postings)}}


def _index_posting(posting):
    if not isinstance(posting, dict):
        return posting
    result = copy.deepcopy(posting)
    for key in (
        "content",
        "departments",
        "offices",
        "first_published",
        "pay_input_ranges",
    ):
        result.pop(key, None)
    return result


def _discovery_payloads(*postings):
    return [
        _payload(*(_index_posting(posting) for posting in postings)),
        *(copy.deepcopy(posting) for posting in postings),
    ]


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
        payload = self.payloads.pop(0) if self.payloads else {"jobs": []}
        if isinstance(payload, Exception):
            raise payload
        return copy.deepcopy(payload)


def test_greenhouse_reports_complete_and_truncated_source_coverage_explicitly():
    complete = GreenhousePostingsAdapter(
        FakeJsonTransport(_discovery_payloads(_posting()))
    ).discover(_greenhouse_source(), DiscoveryOptions(max_results=5))
    truncated = GreenhousePostingsAdapter(
        FakeJsonTransport(_discovery_payloads(_posting("1001"), _posting("1002")))
    ).discover(_greenhouse_source(), DiscoveryOptions(max_results=1))

    assert complete.coverage_complete is True
    assert complete.coverage_reason == "complete"
    assert truncated.coverage_complete is False
    assert truncated.coverage_reason == "max_results"


@pytest.mark.parametrize(
    "company, board_token, careers_domain", EXPANDED_GREENHOUSE_SOURCES
)
def test_expanded_greenhouse_sources_use_the_existing_bounded_contract(
    company,
    board_token,
    careers_domain,
):
    transport = FakeJsonTransport(
        _discovery_payloads(
            _posting(
                absolute_url=f"https://job-boards.greenhouse.io/{board_token}/jobs/1001",
            )
        )
    )
    source = _greenhouse_source(
        canonical_company_name=company,
        aliases=[],
        official_careers_url=f"https://{careers_domain}/careers",
        careers_domain=careers_domain,
        provider_evidence_url=f"https://job-boards.greenhouse.io/{board_token}",
        source_identifier=board_token,
        source_policy_reviewed_at="2026-07-25",
    )

    result = GreenhousePostingsAdapter(transport).discover(
        source,
        DiscoveryOptions(max_results=5, timeout_seconds=7, max_response_bytes=4096),
    )

    assert result.company == company
    assert result.coverage_complete is True
    assert [candidate.company for candidate in result.candidates] == [company]
    assert [candidate.source_name for candidate in result.candidates] == [
        f"Greenhouse/{board_token}"
    ]
    assert transport.calls == [
        {
            "url": f"https://{GREENHOUSE_API_HOST}/v1/boards/{board_token}/jobs",
            "timeout_seconds": 7,
            "max_response_bytes": 4096,
            "headers": {
                "Accept": "application/json",
                "User-Agent": "ChatterGuruCareerIntel/0.1 (+https://www.chatterguru.com/index.html)",
            },
        },
        {
            "url": (
                f"https://{GREENHOUSE_API_HOST}/v1/boards/{board_token}/"
                "jobs/1001?pay_transparency=true"
            ),
            "timeout_seconds": 7,
            "max_response_bytes": 4096,
            "headers": {
                "Accept": "application/json",
                "User-Agent": "ChatterGuruCareerIntel/0.1 (+https://www.chatterguru.com/index.html)",
            },
        },
    ]


def test_greenhouse_unusable_record_is_explicitly_incomplete():
    result = GreenhousePostingsAdapter(
        FakeJsonTransport([_payload({"title": "Missing public identity"})])
    ).discover(_greenhouse_source(), DiscoveryOptions(max_results=5))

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
        self.url = url or f"https://{GREENHOUSE_API_HOST}/v1/boards/leolabsinc/jobs"
        self.headers = FakeHeaders(content_type)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def geturl(self):
        return self.url

    def read(self, size=-1):
        return self.body if size is None or size < 0 else self.body[:size]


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


def test_factory_selects_greenhouse_by_discovery_provider():
    adapter = create_discovery_adapter(
        _greenhouse_source(), transport=FakeJsonTransport([])
    )

    assert isinstance(adapter, GreenhousePostingsAdapter)

    with pytest.raises(DiscoveryAdapterError, match="Unsupported discovery provider"):
        create_discovery_adapter(
            _greenhouse_source(
                discovery_provider="unknown", application_ats_provider="greenhouse"
            ),
            transport=FakeJsonTransport([]),
        )


def test_greenhouse_board_token_posting_id_and_endpoints_are_strict():
    assert validate_greenhouse_board_token("leolabsinc") == "leolabsinc"
    assert validate_greenhouse_posting_id("1001") == "1001"
    index_url = build_greenhouse_jobs_url("leolabsinc")
    detail_url = build_greenhouse_job_url("leolabsinc", "1001")

    assert index_url == f"https://{GREENHOUSE_API_HOST}/v1/boards/leolabsinc/jobs"
    assert parse_qs(urlparse(index_url).query) == {}
    assert detail_url == (
        f"https://{GREENHOUSE_API_HOST}/v1/boards/leolabsinc/"
        "jobs/1001?pay_transparency=true"
    )
    assert parse_qs(urlparse(detail_url).query) == {"pay_transparency": ["true"]}

    for unsafe in [
        "",
        "../leolabsinc",
        "leo/labs",
        "leo\\labs",
        "leo%2flabs",
        "leo%5clabs",
        "user:pass@leolabsinc",
        "leolabsinc#fragment",
        "leolabsinc:443",
        "bad token",
        "a" * 129,
    ]:
        with pytest.raises(
            DiscoveryProviderError, match="Invalid Greenhouse source identifier"
        ):
            validate_greenhouse_board_token(unsafe)
    for unsafe in [
        "",
        "../1001",
        "10/01",
        "10\\01",
        "10%2f01",
        "10%5c01",
        "user:pass@1001",
        "1001#fragment",
        "1001:443",
        "bad id",
        "a" * 129,
        True,
        {"id": "1001"},
    ]:
        with pytest.raises(
            DiscoveryProviderError, match="Invalid Greenhouse posting id"
        ):
            validate_greenhouse_posting_id(unsafe)


@pytest.mark.parametrize(
    "url, match",
    [
        (f"http://{GREENHOUSE_API_HOST}/v1/boards/leolabsinc/jobs", "HTTPS"),
        ("https://evil.example/v1/boards/leolabsinc/jobs", "allowlisted"),
        (
            f"https://user:pass@{GREENHOUSE_API_HOST}/v1/boards/leolabsinc/jobs",
            "credentials",
        ),
        (f"https://{GREENHOUSE_API_HOST}/v1/boards/leolabsinc/jobs#frag", "fragment"),
        (
            f"https://{GREENHOUSE_API_HOST}:444/v1/boards/leolabsinc/jobs",
            "arbitrary port",
        ),
    ],
)
def test_greenhouse_transport_rejects_unsafe_urls_before_network(url, match):
    opener = FakeOpener(FakeResponse(b'{"jobs":[]}'))
    transport = UrlLibJsonTransport(
        allowed_hosts={GREENHOUSE_API_HOST},
        opener=opener,
        provider_label="Greenhouse API",
    )

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(url, timeout_seconds=1, max_response_bytes=1024, headers={})

    assert opener.requests == []


@pytest.mark.parametrize(
    "target, match",
    [
        ("https://evil.example/v1/boards/leolabsinc/jobs", "allowlisted"),
        (f"http://{GREENHOUSE_API_HOST}/v1/boards/leolabsinc/jobs", "HTTPS"),
        (
            f"https://{GREENHOUSE_API_HOST}:444/v1/boards/leolabsinc/jobs",
            "arbitrary port",
        ),
    ],
)
def test_greenhouse_redirect_handler_blocks_unsafe_redirects(target, match):
    handler = SafeJsonRedirectHandler(
        {GREENHOUSE_API_HOST}, provider_label="Greenhouse API"
    )
    request = urllib.request.Request(
        build_greenhouse_jobs_url("leolabsinc"),
        method="GET",
    )

    with pytest.raises(DiscoveryProviderError, match=match):
        handler.redirect_request(request, None, 302, "Found", {}, target)


def test_greenhouse_transport_validates_final_url_before_reading_payload():
    response = FakeResponse(
        b'{"jobs":[]}', url="https://evil.example/v1/boards/leolabsinc/jobs"
    )
    transport = UrlLibJsonTransport(
        allowed_hosts={GREENHOUSE_API_HOST},
        opener=FakeOpener(response),
        provider_label="Greenhouse API",
    )

    with pytest.raises(DiscoveryProviderError, match="allowlisted"):
        transport.get_json(
            build_greenhouse_jobs_url("leolabsinc"),
            timeout_seconds=3,
            max_response_bytes=1024,
            headers={},
        )


def test_greenhouse_transport_is_get_only_bounded_and_maps_errors():
    opener = FakeOpener(FakeResponse(b'{"jobs":[]}'))
    transport = UrlLibJsonTransport(
        allowed_hosts={GREENHOUSE_API_HOST},
        opener=opener,
        provider_label="Greenhouse API",
    )
    result = transport.get_json(
        build_greenhouse_jobs_url("leolabsinc"),
        timeout_seconds=3,
        max_response_bytes=1024,
        headers={"Accept": "application/json"},
    )

    request, timeout = opener.requests[0]
    assert result == {"jobs": []}
    assert request.get_method() == "GET"
    assert timeout == 3
    assert request.get_header("Authorization") is None
    assert request.get_header("Cookie") is None

    oversize = UrlLibJsonTransport(
        allowed_hosts={GREENHOUSE_API_HOST},
        opener=FakeOpener(FakeResponse(b'"oversize"')),
        provider_label="Greenhouse API",
    )
    with pytest.raises(DiscoveryProviderError, match="exceeded configured size"):
        oversize.get_json(
            build_greenhouse_jobs_url("leolabsinc"),
            timeout_seconds=3,
            max_response_bytes=4,
            headers={},
        )

    timeout_transport = UrlLibJsonTransport(
        allowed_hosts={GREENHOUSE_API_HOST},
        opener=FakeOpener(error=socket.timeout()),
        provider_label="Greenhouse API",
    )
    with pytest.raises(DiscoveryProviderError, match="timeout"):
        timeout_transport.get_json(
            build_greenhouse_jobs_url("leolabsinc"),
            timeout_seconds=3,
            max_response_bytes=1024,
            headers={},
        )


@pytest.mark.parametrize(
    "payload, match",
    [
        ([], "object was expected"),
        ({}, "jobs list"),
        ({"jobs": {}}, "jobs list"),
    ],
)
def test_greenhouse_adapter_requires_object_with_jobs_list(payload, match):
    with pytest.raises(DiscoveryProviderError, match=match):
        GreenhousePostingsAdapter(FakeJsonTransport([payload])).discover(
            _greenhouse_source(),
            DiscoveryOptions(max_results=1),
        )


def test_greenhouse_multi_job_normalization_and_option_propagation():
    transport = FakeJsonTransport(
        _discovery_payloads(
            _posting("1001"),
            _posting(
                "1002",
                title="Systems Integration Engineer",
                location={"name": "Boulder, CO"},
                metadata=[],
            ),
        )
    )
    result = GreenhousePostingsAdapter(transport).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=10, timeout_seconds=7, max_response_bytes=4096),
    )

    assert result.fetched_count == 2
    assert result.normalized_count == 2
    assert result.provider == "Greenhouse"
    assert [candidate.source_external_id for candidate in result.candidates] == [
        "1001",
        "1002",
    ]
    assert result.candidates[0].work_model == "Remote"
    assert result.candidates[1].work_model == "Unknown"
    assert transport.calls == [
        {
            "url": build_greenhouse_jobs_url("leolabsinc"),
            "timeout_seconds": 7.0,
            "max_response_bytes": 4096,
            "headers": {
                "Accept": "application/json",
                "User-Agent": "ChatterGuruCareerIntel/0.1 (+https://www.chatterguru.com/index.html)",
            },
        },
        {
            "url": build_greenhouse_job_url("leolabsinc", "1001"),
            "timeout_seconds": 7.0,
            "max_response_bytes": 4096,
            "headers": {
                "Accept": "application/json",
                "User-Agent": "ChatterGuruCareerIntel/0.1 (+https://www.chatterguru.com/index.html)",
            },
        },
        {
            "url": build_greenhouse_job_url("leolabsinc", "1002"),
            "timeout_seconds": 7.0,
            "max_response_bytes": 4096,
            "headers": {
                "Accept": "application/json",
                "User-Agent": "ChatterGuruCareerIntel/0.1 (+https://www.chatterguru.com/index.html)",
            },
        },
    ]


def test_greenhouse_large_index_prioritizes_hints_and_bounds_detail_requests():
    postings = (
        _posting(
            "general",
            title="Corporate Counsel",
            location={"name": "Costa Mesa, CA"},
            metadata=[],
        ),
        _posting(
            "radar-local",
            title="Principal Radar Engineer",
            location={"name": "Rockville, Maryland"},
            metadata=[],
        ),
        _posting(
            "remote-rf",
            title="Senior RF Systems Engineer",
            location={"name": "Remote - United States"},
            metadata=[],
        ),
        _posting(
            "tracking-distant",
            title="Tracking Algorithms Engineer",
            location={"name": "Costa Mesa, CA"},
            metadata=[],
        ),
        _posting(
            "remote-hr",
            title="Human Resources Director",
            location={"name": "Remote - United States"},
            metadata=[],
        ),
    )
    transport = FakeJsonTransport(
        [
            _payload(*(_index_posting(posting) for posting in postings)),
            postings[1],
            postings[2],
            postings[3],
        ]
    )

    result = GreenhousePostingsAdapter(transport).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=3),
    )

    assert result.fetched_count == 5
    assert result.normalized_count == 3
    assert result.coverage_complete is False
    assert result.coverage_reason == "max_results"
    assert [candidate.source_external_id for candidate in result.candidates] == [
        "radar-local",
        "remote-rf",
        "tracking-distant",
    ]
    assert [call["url"] for call in transport.calls] == [
        build_greenhouse_jobs_url("leolabsinc"),
        build_greenhouse_job_url("leolabsinc", "radar-local"),
        build_greenhouse_job_url("leolabsinc", "remote-rf"),
        build_greenhouse_job_url("leolabsinc", "tracking-distant"),
    ]


def test_greenhouse_preselection_balances_domain_and_dmv_location_only_matches():
    both = _posting(
        "radar-local",
        title="Principal Radar Engineer",
        location={"name": "Rockville, Maryland"},
        metadata=[],
    )
    domain_only = _posting(
        "tracking-distant",
        title="Tracking Algorithms Engineer",
        location={"name": "Costa Mesa, CA"},
        metadata=[],
    )
    another_domain_only = _posting(
        "rf-distant",
        title="RF Systems Engineer",
        location={"name": "Costa Mesa, CA"},
        metadata=[],
    )
    location_only = _posting(
        "local-different-wording",
        title="Chief Engineer",
        location={"name": "Washington, District of Columbia"},
        metadata=[],
    )
    transport = FakeJsonTransport(
        [
            _payload(
                *(
                    _index_posting(posting)
                    for posting in (
                        both,
                        domain_only,
                        another_domain_only,
                        location_only,
                    )
                )
            ),
            both,
            domain_only,
            location_only,
        ]
    )

    result = GreenhousePostingsAdapter(transport).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=3),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == [
        "radar-local",
        "tracking-distant",
        "local-different-wording",
    ]
    assert len(transport.calls) == 4


@pytest.mark.parametrize(
    "location",
    [
        "Baltimore, MD",
        "Arlington, VA",
        "Washington, D.C.",
        "Washington, District of Columbia",
    ],
)
def test_greenhouse_preselection_recognizes_dmv_location_aliases(location):
    local = _posting(
        "local",
        title="Chief Engineer",
        location={"name": location},
        metadata=[],
    )
    distant = _posting(
        "distant",
        title="Corporate Counsel",
        location={"name": "Costa Mesa, CA"},
        metadata=[],
    )
    transport = FakeJsonTransport(
        [
            _payload(_index_posting(distant), _index_posting(local)),
            local,
        ]
    )

    result = GreenhousePostingsAdapter(transport).discover(
        _greenhouse_source(domain_filters=[]),
        DiscoveryOptions(max_results=1),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == [
        "local"
    ]


def test_greenhouse_preselection_does_not_treat_negative_remote_metadata_as_remote():
    distant = _posting(
        "distant",
        title="Corporate Counsel",
        location={"name": "Costa Mesa, CA"},
        metadata=[
            {
                "name": "Remote Eligible",
                "value": "No",
                "value_type": "single_select",
            }
        ],
    )
    local = _posting(
        "local",
        title="Chief Engineer",
        location={"name": "Arlington, VA"},
        metadata=[],
    )
    transport = FakeJsonTransport(
        [
            _payload(_index_posting(distant), _index_posting(local)),
            local,
        ]
    )

    result = GreenhousePostingsAdapter(transport).discover(
        _greenhouse_source(domain_filters=[]),
        DiscoveryOptions(max_results=1),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == [
        "local"
    ]


def test_greenhouse_hint_priority_keeps_unmatched_fallback_records():
    fallback = _posting(
        "fallback",
        title="Manufacturing Engineer",
        location={"name": "Wichita, Kansas"},
        metadata=[],
    )
    relevant = _posting(
        "relevant",
        title="Radar Systems Engineer",
        location={"name": "Remote - United States"},
        metadata=[],
    )
    transport = FakeJsonTransport(
        [
            _payload(_index_posting(fallback), _index_posting(relevant)),
            relevant,
            fallback,
        ]
    )

    result = GreenhousePostingsAdapter(transport).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=2),
    )

    assert result.coverage_complete is True
    assert [candidate.source_external_id for candidate in result.candidates] == [
        "relevant",
        "fallback",
    ]


def test_greenhouse_detail_failure_is_isolated_and_marks_partial_coverage():
    first = _posting("first")
    second = _posting("second")
    transport = FakeJsonTransport(
        [
            _payload(_index_posting(first), _index_posting(second)),
            DiscoveryProviderError("controlled fake timeout"),
            second,
        ]
    )

    result = GreenhousePostingsAdapter(transport).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=2),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == [
        "second"
    ]
    assert result.coverage_complete is False
    assert result.coverage_reason == "detail_errors"
    assert any(
        "Could not retrieve Greenhouse posting first: controlled fake timeout"
        in warning
        for warning in result.warnings
    )


@pytest.mark.parametrize(
    ("detail", "message"),
    [
        ([], "was not a JSON object"),
        (_posting("different"), "response id did not match"),
    ],
)
def test_greenhouse_rejects_invalid_or_mismatched_detail_payload(detail, message):
    indexed = _posting("selected")
    result = GreenhousePostingsAdapter(
        FakeJsonTransport(
            [
                _payload(_index_posting(indexed)),
                detail,
            ]
        )
    ).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=1),
    )

    assert result.normalized_count == 0
    assert result.coverage_complete is False
    assert result.coverage_reason == "detail_errors"
    assert any(message in warning for warning in result.warnings)


def test_greenhouse_normalization_preserves_provenance_and_public_metadata():
    candidate, warnings = normalize_greenhouse_posting(
        _posting("1001"),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )

    assert warnings == []
    assert candidate.candidate_id == greenhouse_candidate_id("leolabsinc", "1001")
    assert candidate.source_name == "Greenhouse/leolabsinc"
    assert candidate.source_external_id == "1001"
    assert (
        candidate.canonical_source_url
        == "https://job-boards.greenhouse.io/leolabsinc/jobs/1001"
    )
    assert candidate.lead_source_url == "https://job-boards.greenhouse.io/leolabsinc"
    assert candidate.adapter_name == "greenhouse_postings"
    assert candidate.source_updated_at == "2026-07-15T18:30:00-04:00"
    assert candidate.location == "Remote - United States"
    assert candidate.work_model == "Remote"
    assert candidate.opportunity_type == "unknown"
    assert candidate.compensation_text == ""
    assert candidate.clearance_text == ""
    assert "radar, RF, tracking" in candidate.public_content
    assert "Python modeling" in candidate.public_content
    assert candidate.extra_fields["greenhouse_departments"] == [
        {
            "id": "11",
            "name": "Engineering",
            "parent_id": "2",
            "parent_name": "Technology",
        }
    ]
    assert candidate.extra_fields["greenhouse_offices"] == [
        {"id": "21", "name": "United States", "location": "Remote"}
    ]
    assert candidate.extra_fields["greenhouse_requisition_id"] == "REQ-1001"
    assert candidate.extra_fields["greenhouse_internal_job_id"] == "501"
    assert candidate.extra_fields["greenhouse_language"] == "en"
    assert "application_url" not in candidate.extra_fields


def test_greenhouse_pay_transparency_feeds_conservative_compensation_analysis():
    candidate, warnings = normalize_greenhouse_posting(
        _posting(
            "pay-1001",
            pay_input_ranges=[
                {
                    "min_cents": 19_100_000,
                    "max_cents": 25_300_000,
                    "currency_type": "USD",
                    "title": "Annual Salary Range",
                    "blurb": "Fake public pay-transparency statement.",
                },
                {
                    "min_cents": 8_000,
                    "max_cents": 12_000,
                    "currency_type": "USD",
                    "title": "Hourly Pay Range",
                },
            ],
        ),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )
    analysis = analyze_candidate_compensation(candidate)

    assert warnings == []
    assert candidate.compensation_text == (
        "Annual Salary Range: USD $191,000 - $253,000\n"
        "Hourly Pay Range: USD $80 - $120"
    )
    assert candidate.extra_fields["greenhouse_pay_input_ranges"] == [
        {
            "min_cents": 19_100_000,
            "max_cents": 25_300_000,
            "currency_type": "USD",
            "title": "Annual Salary Range",
            "blurb": "Fake public pay-transparency statement.",
        },
        {
            "min_cents": 8_000,
            "max_cents": 12_000,
            "currency_type": "USD",
            "title": "Hourly Pay Range",
        },
    ]
    assert analysis.annual_floor == 191_000
    assert analysis.annual_ceiling == 253_000
    assert analysis.hourly_floor == 80
    assert analysis.hourly_ceiling == 120


def test_greenhouse_pay_transparency_preserves_currency_and_skips_bad_ranges():
    candidate, warnings = normalize_greenhouse_posting(
        _posting(
            "pay-1002",
            pay_input_ranges=[
                {
                    "min_cents": 15_000_000,
                    "max_cents": 20_000_000,
                    "currency_type": "CAD",
                    "title": "Canada Salary Range",
                },
                {
                    "min_cents": 30_000_000,
                    "max_cents": 20_000_000,
                    "currency_type": "USD",
                    "title": "Reversed",
                },
                {
                    "min_cents": True,
                    "max_cents": 20_000_000,
                    "currency_type": "USD",
                },
                "not an object",
            ],
        ),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )
    analysis = analyze_candidate_compensation(candidate)

    assert candidate.compensation_text == ("Canada Salary Range: CAD 150,000 - 200,000")
    assert candidate.extra_fields["greenhouse_pay_input_ranges"] == [
        {
            "min_cents": 15_000_000,
            "max_cents": 20_000_000,
            "currency_type": "CAD",
            "title": "Canada Salary Range",
        }
    ]
    assert analysis.annual_floor is None
    assert analysis.annual_ceiling is None
    assert any("non-USD" in warning for warning in analysis.warnings)
    assert "Ignored 3 invalid Greenhouse pay range(s) for posting pay-1002." in warnings


@pytest.mark.parametrize("pay_value", [None, [], {"min_cents": 1}])
def test_greenhouse_missing_or_invalid_pay_does_not_invent_compensation(pay_value):
    candidate, warnings = normalize_greenhouse_posting(
        _posting("pay-missing", pay_input_ranges=pay_value),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )

    assert candidate.compensation_text == ""
    assert candidate.extra_fields["greenhouse_pay_input_ranges"] == []
    if isinstance(pay_value, dict):
        assert any("invalid Greenhouse pay transparency" in item for item in warnings)
    else:
        assert warnings == []


def test_greenhouse_html_conversion_content_bounds_and_timestamp_validation():
    candidate, warnings = normalize_greenhouse_posting(
        _posting(
            "1003",
            content="&lt;p&gt;Radar &amp; RF&lt;/p&gt;<script>private_bad()</script>"
            + ("x" * 200_100),
            updated_at="not-a-date",
            first_published="also-not-a-date",
        ),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )

    assert len(candidate.public_content) == 200_000
    assert "Radar & RF" in candidate.public_content
    assert "private_bad" not in candidate.public_content
    assert candidate.source_updated_at == ""
    assert "Public content truncated for Greenhouse posting 1003." in warnings
    assert "Ignored invalid Greenhouse updated_at for posting 1003." in warnings
    assert "Ignored invalid Greenhouse first_published for posting 1003." in warnings


def test_greenhouse_html_conversion_does_not_reintroduce_double_encoded_tags():
    candidate, warnings = normalize_greenhouse_posting(
        _posting(
            "1005",
            content=(
                "&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;"
                "<p>Fake public-safe radar content.</p>"
            ),
        ),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )

    assert warnings == []
    assert "<script>" not in candidate.public_content
    assert "</script>" not in candidate.public_content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in candidate.public_content
    assert "Fake public-safe radar content." in candidate.public_content


@pytest.mark.parametrize(
    "location, metadata, expected",
    [
        ("Remote", [], "Remote"),
        ("Remote - United States", [], "Remote"),
        ("Hybrid - Colorado", [], "Hybrid"),
        ("On-site, Colorado", [], "Onsite"),
        ("Remote Sensing Office, Colorado", [], "Unknown"),
        ("Boulder, CO", [{"name": "Workplace Type", "value": "Remote"}], "Remote"),
        (
            "Boulder, CO",
            [{"name": "Business Area", "value": "Remote Sensing"}],
            "Unknown",
        ),
        ("Remote", [{"name": "Workplace Type", "value": "Hybrid"}], "Unknown"),
    ],
)
def test_greenhouse_work_model_mapping_is_explicit_and_conservative(
    location, metadata, expected
):
    assert map_work_model(location, metadata=metadata) == expected


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://job-boards.greenhouse.io/leolabsinc/jobs/1001", True),
        ("https://boards.greenhouse.io/leolabsinc/jobs/1001", True),
        ("https://leolabs.space/careers/?gh_jid=1001", True),
        ("http://job-boards.greenhouse.io/leolabsinc/jobs/1001", False),
        ("https://evil.example/leolabsinc/jobs/1001", False),
        ("https://user:pass@job-boards.greenhouse.io/leolabsinc/jobs/1001", False),
        ("https://job-boards.greenhouse.io/leolabsinc/jobs/1001#apply", False),
        ("https://job-boards.greenhouse.io:444/leolabsinc/jobs/1001", False),
        ("https://job-boards.greenhouse.io/other/jobs/1001", False),
        ("https://job-boards.greenhouse.io/leolabsinc/jobs/9999", False),
        ("https://job-boards.greenhouse.io/leolabsinc%2fjobs/1001", False),
    ],
)
def test_greenhouse_canonical_job_url_validation(url, expected):
    assert (
        bool(
            validated_greenhouse_job_url(
                url,
                source=_greenhouse_source(),
                board_token="leolabsinc",
                posting_id="1001",
            )
        )
        is expected
    )


def test_invalid_payload_url_is_ignored_with_warning():
    candidate, warnings = normalize_greenhouse_posting(
        _posting("1004", absolute_url="https://evil.example/leolabsinc/jobs/1004"),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )

    assert candidate.canonical_source_url == ""
    assert candidate.lead_source_url == "https://job-boards.greenhouse.io/leolabsinc"
    assert "Ignored invalid Greenhouse absolute_url for posting 1004." in warnings


def test_greenhouse_identity_is_stable_and_provider_board_scoped():
    first, _ = normalize_greenhouse_posting(
        _posting("same-id"),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T12:00:00Z",
    )
    renamed, _ = normalize_greenhouse_posting(
        _posting("same-id", title="Changed title"),
        _greenhouse_source(),
        board_token="leolabsinc",
        retrieved_at="2026-07-16T13:00:00Z",
    )
    other_board = greenhouse_candidate_id("other-board", "same-id")

    assert first.candidate_id == renamed.candidate_id
    assert first.candidate_id != other_board


def test_greenhouse_adapter_skips_malformed_duplicates_and_warns_on_truncation():
    payload = _payload(
        _posting("one"),
        {"id": "missing-title"},
        _posting("one", title="Duplicate"),
        "not an object",
        {"title": "Missing ID"},
        {"id": {"bad": "shape"}, "title": "Malformed ID"},
        {"id": "malformed-title", "title": ["Not", "text"]},
        _posting("two"),
        _posting("three"),
    )
    result = GreenhousePostingsAdapter(
        FakeJsonTransport(
            [
                payload,
                _posting("one"),
                _posting("two"),
            ]
        )
    ).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=2),
    )

    assert result.fetched_count == 9
    assert [candidate.source_external_id for candidate in result.candidates] == [
        "one",
        "two",
    ]
    assert (
        "Skipped Greenhouse posting missing-title because it had no title."
        in result.warnings
    )
    assert "Skipped duplicate Greenhouse posting id: one" in result.warnings
    assert (
        "Skipped a Greenhouse posting because it was not a JSON object."
        in result.warnings
    )
    assert "Skipped a Greenhouse posting because it had no id." in result.warnings
    assert (
        "Skipped Greenhouse posting malformed-title because it had no title."
        in result.warnings
    )
    assert (
        "Stopped at configured max-results; more Greenhouse postings may exist."
        in result.warnings
    )


def test_greenhouse_max_results_warning_only_when_unprocessed_jobs_remain():
    exact = GreenhousePostingsAdapter(
        FakeJsonTransport(_discovery_payloads(_posting("one"), _posting("two")))
    ).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=2),
    )
    truncated = GreenhousePostingsAdapter(
        FakeJsonTransport(
            _discovery_payloads(
                _posting("one"),
                _posting("two"),
                _posting("three"),
            )
        )
    ).discover(
        _greenhouse_source(),
        DiscoveryOptions(max_results=2),
    )

    assert not any("max-results" in warning for warning in exact.warnings)
    assert any("max-results" in warning for warning in truncated.warnings)


def test_greenhouse_scanner_dry_run_write_and_idempotent_rescan(tmp_path):
    source = _greenhouse_source()
    _write_registry(tmp_path, [_entry(source)])

    dry_run = scan_company(
        tmp_path,
        "LeoLabs",
        options=DiscoveryOptions(max_results=1),
        transport=FakeJsonTransport(_discovery_payloads(_posting("stable-id"))),
    )
    assert dry_run.mode == "dry-run"
    assert dry_run.would_add_count == 1
    assert not (tmp_path / "data" / "discovery").exists()

    written = scan_company(
        tmp_path,
        "LeoLabs",
        options=DiscoveryOptions(max_results=1),
        write=True,
        transport=FakeJsonTransport(_discovery_payloads(_posting("stable-id"))),
    )
    candidate = DiscoveryQueue(tmp_path).list_candidates()[0]
    candidate.human_notes = "Preserve this human note."
    candidate_path = (
        tmp_path / "data" / "discovery" / "inbox" / f"{candidate.candidate_id}.json"
    )
    save_candidate(candidate, candidate_path)

    rerun = scan_company(
        tmp_path,
        "LeoLabs",
        options=DiscoveryOptions(max_results=1),
        write=True,
        transport=FakeJsonTransport(
            _discovery_payloads(_posting("stable-id", title="Changed title"))
        ),
    )
    preserved = load_candidate(candidate_path)

    assert written.written_count == 1
    assert rerun.written_count == 0
    assert rerun.already_known_count == 1
    assert preserved.title == "Principal Radar Systems Engineer"
    assert preserved.human_notes == "Preserve this human note."
    assert not list((tmp_path / "data" / "raw").glob("**/*.md"))


def test_committed_leolabs_source_is_ready_reconciled_and_selected_by_scan_all(
    tmp_path, monkeypatch
):
    sources_path = REPO_ROOT / "config" / "company_career_sources.yaml"
    targets_path = REPO_ROOT / "config" / "target_companies.yaml"
    if not sources_path.is_file() or not targets_path.is_file():
        pytest.skip("Owner-private repo config files not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    validation = validate_company_source_registry(registry, today=date(2026, 7, 16))
    target_config = yaml.safe_load(
        targets_path.read_text(encoding="utf-8")
    )
    reconciliation = reconcile_company_sources(
        target_config, registry, validation=validation
    )
    leolabs = registry.find("LeoLabs")

    assert validation.error_count == 0
    assert leolabs.is_automation_ready is True
    assert leolabs.discovery_provider == "greenhouse"
    assert leolabs.application_ats_provider == "greenhouse"
    assert leolabs.source_identifier == "leolabsinc"
    assert (
        leolabs.provider_evidence_url == "https://job-boards.greenhouse.io/leolabsinc"
    )
    assert "LeoLabs" in reconciliation.matched_target_companies
    assert "LeoLabs" in reconciliation.automation_ready_companies
    assert len(registry.automation_ready_entries(validation)) == 18

    calls = []

    class EmptyAdapter:
        def discover(self, source, options):
            calls.append((source.canonical_company_name, source.discovery_provider))
            return GreenhousePostingsAdapter(
                FakeJsonTransport([{"jobs": []}])
            ).discover(
                replace(source, source_identifier="fake-board"),
                options,
            )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda source, transport=None: EmptyAdapter(),
    )
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "company_career_sources.yaml").write_text(
        (REPO_ROOT / "config" / "company_career_sources.yaml").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=1)
    )

    assert result.selected_count == 18
    assert calls == [
        ("Aerospace Corporation", "workday"),
        ("Anduril", "greenhouse"),
        ("Astranis", "greenhouse"),
        ("BlackSky", "greenhouse"),
        ("CesiumAstro", "lever"),
        ("General Dynamics Mission Systems", "icims"),
        ("IonQ", "greenhouse"),
        ("Johns Hopkins APL", "jhuapl"),
        ("LeoLabs", "greenhouse"),
        ("Leonardo DRS", "successfactors"),
        ("Reliable Robotics", "ashby"),
        ("SES Space & Defense", "successfactors"),
        ("Slingshot Aerospace", "ashby"),
        ("Terran Orbital", "greenhouse"),
        ("Thales Defense & Security", "successfactors"),
        ("AeroVironment", "workday"),
        ("Palantir", "lever"),
        ("Shield AI", "lever"),
    ]


def test_incomplete_leolabs_policy_evidence_is_not_automation_ready():
    sources_path = REPO_ROOT / "config" / "company_career_sources.yaml"
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    leolabs = registry.find("LeoLabs")
    incomplete = CompanyCareerSourceRegistry(
        schema_version="1",
        companies=[replace(leolabs, provider_evidence_url="")],
    )

    validation = validate_company_source_registry(incomplete, today=date(2026, 7, 16))

    assert validation.error_count > 0
    assert incomplete.automation_ready_entries(validation) == []
