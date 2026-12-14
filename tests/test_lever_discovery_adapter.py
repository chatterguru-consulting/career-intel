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
from career_intel.adapters.base import (
    DiscoveryAdapterError,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
)
from career_intel.adapters.greenhouse import GreenhousePostingsAdapter
from career_intel.adapters.http import SafeLeverRedirectHandler, UrlLibJsonTransport
from career_intel.adapters.lever import (
    LEVER_JOB_HOST,
    LeverPostingsAdapter,
    build_lever_board_url,
    build_lever_postings_url,
    normalize_lever_posting,
    opportunity_type_from_commitment,
    validated_lever_job_url,
    validate_lever_site,
)
from career_intel.cli import main
from career_intel.company_sources import CompanyCareerSource, load_company_career_source_registry
from career_intel.discovery import (
    DiscoveryQueue,
    load_candidate,
    save_candidate,
)
from career_intel.discovery_scanner import DiscoveryScanPolicyError, scan_company


def _source(**overrides):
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
        "source_policy_notes": "Public published postings are retrieved through Lever's documented GET-only API.",
        "source_policy_reviewed_at": "2026-07-12",
        "priority": "high",
        "enabled": True,
        "location_filters": ["remote", "Washington DC", "Virginia", "Maryland"],
        "domain_filters": ["autonomy", "UAS", "AI", "systems engineering"],
        "notes": "",
    }
    values.update(overrides)
    return CompanyCareerSource(**values)


def _source_entry(**overrides):
    source = _source(**overrides)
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


def _posting(posting_id="lever-001", title="Principal Radar Systems Engineer", **overrides):
    payload = {
        "id": posting_id,
        "text": title,
        "categories": {
            "location": "Remote / Washington DC Metro",
            "allLocations": ["Remote / Washington DC Metro"],
            "commitment": "Full-time",
            "team": "Engineering",
            "department": "Autonomy",
        },
        "country": "US",
        "descriptionPlain": "Public-safe radar, RF, autonomy, systems engineering, Python, and modeling role.",
        "description": "<p>HTML fallback should not be needed.</p>",
        "openingPlain": "Opening summary.",
        "additionalPlain": "Additional public-safe details.",
        "hostedUrl": f"https://jobs.lever.co/shieldai/{posting_id}",
        "applyUrl": f"https://jobs.lever.co/shieldai/{posting_id}/apply",
        "workplaceType": "remote",
        "salaryRange": {
            "currency": "USD",
            "interval": "annually",
            "min": 240000,
            "max": 300000,
        },
        "salaryDescriptionPlain": "Fictional public compensation range.",
    }
    for key, value in overrides.items():
        if key == "categories" and isinstance(value, dict):
            payload["categories"] = {**payload["categories"], **value}
        else:
            payload[key] = value
    return payload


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
            return []
        payload = self.payloads.pop(0)
        if isinstance(payload, Exception):
            raise payload
        return copy.deepcopy(payload)


def test_lever_reports_complete_and_truncated_source_coverage_explicitly():
    complete = LeverPostingsAdapter(FakeJsonTransport([[_posting()], []])).discover(
        _source(), DiscoveryOptions(max_results=5)
    )
    truncated = LeverPostingsAdapter(FakeJsonTransport([[_posting("one"), _posting("two")]])).discover(
        _source(), DiscoveryOptions(max_results=1)
    )

    assert complete.coverage_complete is True
    assert complete.coverage_reason == "complete"
    assert truncated.coverage_complete is False
    assert truncated.coverage_reason == "max_results"


def test_lever_page_cap_is_explicitly_incomplete():
    result = LeverPostingsAdapter(FakeJsonTransport([[_posting()]])).discover(
        _source(), DiscoveryOptions(max_results=5, page_size=1, max_pages=1)
    )

    assert result.coverage_complete is False
    assert result.coverage_reason == "max_pages"


def test_lever_unusable_record_is_explicitly_incomplete():
    result = LeverPostingsAdapter(FakeJsonTransport([[{"text": "Missing public identity"}]])).discover(
        _source(), DiscoveryOptions(max_results=5)
    )

    assert result.coverage_complete is False
    assert result.coverage_reason == "unusable_records"


class FakeHeaders:
    def __init__(self, content_type="application/json"):
        self.content_type = content_type

    def get_content_type(self):
        return self.content_type


class FakeResponse:
    def __init__(self, body, *, url="https://api.lever.co/v0/postings/shieldai", content_type="application/json"):
        self.body = body
        self.url = url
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


def test_factory_uses_discovery_provider_not_application_provider():
    adapter = create_discovery_adapter(_source(application_ats_provider="workday"), transport=FakeJsonTransport([]))

    assert isinstance(adapter, LeverPostingsAdapter)

    greenhouse = create_discovery_adapter(
        _source(discovery_provider="greenhouse", application_ats_provider="workday"),
        transport=FakeJsonTransport([]),
    )

    assert isinstance(greenhouse, GreenhousePostingsAdapter)

    with pytest.raises(DiscoveryAdapterError, match="Unsupported discovery provider"):
        create_discovery_adapter(
            _source(discovery_provider="unknown", application_ats_provider="lever"),
            transport=FakeJsonTransport([]),
        )


def test_lever_site_and_url_validation():
    assert validate_lever_site("shieldai") == "shieldai"
    assert build_lever_board_url("shieldai") == "https://jobs.lever.co/shieldai"
    url = build_lever_postings_url("shieldai", skip=100, limit=25)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    assert url.startswith("https://api.lever.co/v0/postings/shieldai?")
    assert query["mode"] == ["json"]
    assert query["skip"] == ["100"]
    assert query["limit"] == ["25"]

    for unsafe in ["", "../shieldai", "shieldai/jobs", "shieldai%2fjobs", "shieldai\\jobs", "bad site"]:
        with pytest.raises(DiscoveryProviderError):
            validate_lever_site(unsafe)


@pytest.mark.parametrize(
    "url, application, expected",
    [
        ("https://jobs.lever.co/shieldai/lever-001", False, True),
        ("https://jobs.lever.co/shieldai/lever-001/", False, True),
        ("https://jobs.lever.co/shieldai/lever-001/apply", True, True),
        ("http://jobs.lever.co/shieldai/lever-001", False, False),
        ("https://evil.example/shieldai/lever-001", False, False),
        ("https://user:pass@jobs.lever.co/shieldai/lever-001", False, False),
        ("https://jobs.lever.co/shieldai/lever-001#apply", False, False),
        ("https://jobs.lever.co:444/shieldai/lever-001", False, False),
        ("https://jobs.lever.co:bad/shieldai/lever-001", False, False),
        ("https://jobs.lever.co/other/lever-001", False, False),
        ("https://jobs.lever.co/shieldai/other", False, False),
        ("https://jobs.lever.co/shieldai%2flever-001", False, False),
        ("https://jobs.lever.co/shieldai/lever-001/apply", False, False),
    ],
)
def test_lever_public_job_url_validation(url, application, expected):
    assert bool(
        validated_lever_job_url(
            url,
            site="shieldai",
            posting_id="lever-001",
            application=application,
        )
    ) is expected


def test_invalid_payload_urls_fall_back_to_verified_board_with_warnings():
    candidate, warnings = normalize_lever_posting(
        _posting(
            "unsafe-url",
            hostedUrl="https://evil.example/shieldai/unsafe-url",
            applyUrl=f"https://{LEVER_JOB_HOST}:444/shieldai/unsafe-url/apply#form",
        ),
        _source(),
        retrieved_at="2026-07-12T10:00:00Z",
    )

    assert candidate.canonical_source_url == "https://jobs.lever.co/shieldai"
    assert candidate.extra_fields["lever_hosted_url"] == ""
    assert candidate.extra_fields["lever_apply_url"] == ""
    assert "application_url" not in candidate.extra_fields
    assert "Ignored invalid Lever hostedUrl for posting unsafe-url." in warnings
    assert "Ignored invalid Lever applyUrl for posting unsafe-url." in warnings


@pytest.mark.parametrize(
    "url, match",
    [
        ("http://api.lever.co/v0/postings/shieldai", "HTTPS"),
        ("https://evil.example/v0/postings/shieldai", "allowlisted"),
        ("https://user:pass@api.lever.co/v0/postings/shieldai", "credentials"),
        ("https://api.lever.co/v0/postings/shieldai#frag", "fragment"),
        ("https://api.lever.co:444/v0/postings/shieldai", "arbitrary port"),
        ("https://api.lever.co:bad/v0/postings/shieldai", "invalid port"),
    ],
)
def test_http_transport_rejects_unsafe_urls_before_network(url, match):
    opener = FakeOpener(FakeResponse(b"[]"))
    transport = UrlLibJsonTransport(opener=opener)

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(url, timeout_seconds=1, max_response_bytes=1024, headers={})

    assert opener.requests == []


def test_http_transport_success_and_final_url_validation():
    good = UrlLibJsonTransport(opener=FakeOpener(FakeResponse(b'[{"id": "1"}]')))

    assert good.get_json(
        "https://api.lever.co/v0/postings/shieldai",
        timeout_seconds=3,
        max_response_bytes=1024,
        headers={"Accept": "application/json"},
    ) == [{"id": "1"}]

    redirect = UrlLibJsonTransport(
        opener=FakeOpener(FakeResponse(b"[]", url="https://evil.example/v0/postings/shieldai"))
    )
    with pytest.raises(DiscoveryProviderError, match="allowlisted"):
        redirect.get_json(
            "https://api.lever.co/v0/postings/shieldai",
            timeout_seconds=3,
            max_response_bytes=1024,
            headers={},
        )


@pytest.mark.parametrize(
    "target, match",
    [
        ("https://evil.example/v0/postings/shieldai", "allowlisted"),
        ("http://api.lever.co/v0/postings/shieldai", "HTTPS"),
        ("https://api.lever.co:444/v0/postings/shieldai", "arbitrary port"),
    ],
)
def test_redirect_handler_rejects_disallowed_targets_before_returning_next_request(target, match):
    handler = SafeLeverRedirectHandler({"api.lever.co"})
    request = urllib.request.Request("https://api.lever.co/v0/postings/shieldai", method="GET")

    with pytest.raises(DiscoveryProviderError, match=match):
        handler.redirect_request(request, None, 302, "Found", {}, target)


def test_redirect_handler_allows_valid_lever_redirect_target():
    handler = SafeLeverRedirectHandler({"api.lever.co"})
    request = urllib.request.Request("https://api.lever.co/v0/postings/shieldai", method="GET")

    redirected = handler.redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://api.lever.co/v0/postings/shieldai?mode=json&skip=100&limit=100",
    )

    assert redirected.full_url == "https://api.lever.co/v0/postings/shieldai?mode=json&skip=100&limit=100"


@pytest.mark.parametrize(
    "response, max_bytes, match",
    [
        (FakeResponse(b"[]", content_type="text/plain"), 1024, "Unsupported content type"),
        (FakeResponse(b""), 1024, "empty response"),
        (FakeResponse(b"\xff"), 1024, "valid UTF-8"),
        (FakeResponse(b"{not json"), 1024, "malformed JSON"),
        (FakeResponse(b'"oversize"'), 4, "exceeded configured size"),
    ],
)
def test_http_transport_rejects_bad_responses(response, max_bytes, match):
    transport = UrlLibJsonTransport(opener=FakeOpener(response))

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(
            "https://api.lever.co/v0/postings/shieldai",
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
def test_http_transport_maps_network_errors(error, match):
    transport = UrlLibJsonTransport(opener=FakeOpener(error=error))

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(
            "https://api.lever.co/v0/postings/shieldai",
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
        (503, "server error"),
    ],
)
def test_http_transport_maps_http_errors(code, match):
    error = urllib.error.HTTPError(
        "https://api.lever.co/v0/postings/shieldai",
        code,
        "error",
        {"Retry-After": "30"},
        None,
    )
    transport = UrlLibJsonTransport(opener=FakeOpener(error=error))

    with pytest.raises(DiscoveryProviderError, match=match):
        transport.get_json(
            "https://api.lever.co/v0/postings/shieldai",
            timeout_seconds=3,
            max_response_bytes=1024,
            headers={},
        )


def test_pagination_bounds_max_results_and_deduplicates_ids():
    transport = FakeJsonTransport(
        [
            [_posting("one"), _posting("two")],
            [_posting("three")],
            [_posting("four")],
        ]
    )
    adapter = LeverPostingsAdapter(transport)

    result = adapter.discover(_source(), DiscoveryOptions(max_results=3, page_size=2))

    assert result.fetched_count == 3
    assert result.normalized_count == 3
    assert [candidate.source_external_id for candidate in result.candidates] == ["one", "two", "three"]
    first_query = parse_qs(urlparse(transport.calls[0]["url"]).query)
    second_query = parse_qs(urlparse(transport.calls[1]["url"]).query)
    assert first_query["skip"] == ["0"]
    assert first_query["limit"] == ["2"]
    assert second_query["skip"] == ["2"]
    assert second_query["limit"] == ["1"]
    assert "Stopped at configured max-results; more Lever postings may exist." in result.warnings

    duplicate_transport = FakeJsonTransport([[_posting("dup"), _posting("dup")], []])
    duplicate_result = LeverPostingsAdapter(duplicate_transport).discover(_source(), DiscoveryOptions(page_size=2))

    assert duplicate_result.normalized_count == 1
    assert "Skipped duplicate Lever posting id: dup" in duplicate_result.warnings


def test_pagination_does_not_skip_after_duplicate_on_near_cap_page():
    transport = FakeJsonTransport(
        [
            [_posting("one"), _posting("two")],
            [_posting("one")],
            [_posting("three")],
        ]
    )
    result = LeverPostingsAdapter(transport).discover(
        _source(),
        DiscoveryOptions(max_results=3, page_size=2, max_pages=4),
    )
    skips = [parse_qs(urlparse(call["url"]).query)["skip"][0] for call in transport.calls]

    assert [candidate.source_external_id for candidate in result.candidates] == ["one", "two", "three"]
    assert skips == ["0", "2", "3"]
    assert "Skipped duplicate Lever posting id: one" in result.warnings
    assert "Stopped at configured max-results; more Lever postings may exist." in result.warnings


def test_pagination_warnings_for_max_pages_but_not_short_or_empty_final_pages():
    empty_final = FakeJsonTransport([[_posting("one")], []])
    empty_result = LeverPostingsAdapter(empty_final).discover(_source(), DiscoveryOptions(page_size=1, max_pages=5))

    assert empty_result.normalized_count == 1
    assert len(empty_final.calls) == 2
    assert empty_result.warnings == []

    short_final = FakeJsonTransport([[_posting("one")]])
    short_result = LeverPostingsAdapter(short_final).discover(
        _source(),
        DiscoveryOptions(page_size=2, max_pages=5, max_results=10),
    )

    assert short_result.normalized_count == 1
    assert short_result.warnings == []

    max_pages = FakeJsonTransport([[_posting("one")], [_posting("two")], [_posting("three")]])
    max_pages_result = LeverPostingsAdapter(max_pages).discover(
        _source(),
        DiscoveryOptions(page_size=1, max_pages=2, max_results=10),
    )

    assert max_pages_result.normalized_count == 2
    assert len(max_pages.calls) == 2
    assert "Stopped at configured max-pages; more Lever postings may exist." in max_pages_result.warnings


def test_lever_adapter_requires_json_list_payload():
    adapter = LeverPostingsAdapter(FakeJsonTransport([{"not": "a list"}]))

    with pytest.raises(DiscoveryProviderError, match="list was expected"):
        adapter.discover(_source(), DiscoveryOptions(max_results=1))


def test_normalization_maps_lever_fields_and_stable_candidate_id():
    source = _source()
    candidate, warnings = normalize_lever_posting(_posting(), source, retrieved_at="2026-07-12T10:00:00Z")
    renamed, _ = normalize_lever_posting(
        _posting(title="Retitled Radar Systems Engineer"),
        source,
        retrieved_at="2026-07-12T11:00:00Z",
    )

    assert warnings == []
    assert candidate.candidate_id == renamed.candidate_id
    assert candidate.source_name == "Lever"
    assert candidate.source_type == "structured_public_api"
    assert candidate.source_policy == "approved_structured_public"
    assert candidate.source_external_id == "lever-001"
    assert candidate.canonical_source_name == "Shield AI / Lever"
    assert candidate.canonical_source_url == "https://jobs.lever.co/shieldai/lever-001"
    assert candidate.adapter_name == "lever_postings"
    assert candidate.title == "Principal Radar Systems Engineer"
    assert candidate.company == "Shield AI"
    assert candidate.location == "Remote / Washington DC Metro"
    assert candidate.work_model == "Remote"
    assert candidate.opportunity_type == "W-2 job"
    assert "USD 240000-300000 annually" in candidate.compensation_text
    assert "Fictional public compensation range" in candidate.compensation_text
    assert candidate.extra_fields["lever_commitment"] == "Full-time"
    assert candidate.extra_fields["lever_team"] == "Engineering"
    assert candidate.extra_fields["lever_department"] == "Autonomy"
    assert candidate.extra_fields["lever_country"] == "US"
    assert candidate.extra_fields["lever_apply_url"].endswith("/apply")
    assert candidate.extra_fields["application_url"].endswith("/apply")
    assert candidate.public_content_available is True


def test_normalization_handles_locations_work_models_html_and_truncation():
    no_primary_location = _posting(
        "all-locations",
        categories={
            "location": "",
            "allLocations": ["San Diego, CA", "Dallas, TX"],
            "commitment": "Contractor",
        },
        workplaceType="on-site",
    )
    candidate, warnings = normalize_lever_posting(no_primary_location, _source(), retrieved_at="2026-07-12T10:00:00Z")

    assert warnings == []
    assert candidate.location == "San Diego, CA, Dallas, TX"
    assert candidate.work_model == "Onsite"
    assert candidate.opportunity_type == "unknown"

    html_only = _posting(
        "html-only",
        descriptionPlain="",
        openingPlain="",
        additionalPlain="",
        description="<p>Radar <script>doBad()</script><b>systems</b></p>",
        workplaceType="unspecified",
        categories={"commitment": "Internship"},
    )
    html_candidate, _ = normalize_lever_posting(html_only, _source(), retrieved_at="2026-07-12T10:00:00Z")

    assert "Radar" in html_candidate.public_content
    assert "systems" in html_candidate.public_content
    assert "doBad" not in html_candidate.public_content
    assert html_candidate.work_model == "Unknown"
    assert html_candidate.opportunity_type == "unknown"

    oversized = _posting("oversized", descriptionPlain="x" * 200_100, openingPlain="", additionalPlain="")
    oversized_candidate, oversized_warnings = normalize_lever_posting(
        oversized,
        _source(),
        retrieved_at="2026-07-12T10:00:00Z",
    )

    assert len(oversized_candidate.public_content) == 200_000
    assert "Public content truncated for Lever posting oversized." in oversized_warnings


def test_normalization_includes_lever_lists_even_with_plain_description():
    candidate, warnings = normalize_lever_posting(
        _posting(
            "with-lists",
            descriptionPlain="Introductory public-safe role summary.",
            lists=[
                {
                    "text": "Requirements",
                    "content": "<ul><li>Radar systems engineering</li><li>RF modeling and simulation</li></ul>",
                },
                {
                    "text": "Benefits",
                    "content": "<p>Public-safe benefits summary.</p>",
                },
            ],
        ),
        _source(),
        retrieved_at="2026-07-12T10:00:00Z",
    )

    assert warnings == []
    assert "Introductory public-safe role summary." in candidate.public_content
    assert "Requirements" in candidate.public_content
    assert "Radar systems engineering" in candidate.public_content
    assert "RF modeling and simulation" in candidate.public_content
    assert "Benefits" in candidate.public_content


@pytest.mark.parametrize(
    "commitment, expected",
    [
        ("Full-time", "W-2 job"),
        ("1099 consultant", "1099 contract"),
        ("Independent contractor", "1099 contract"),
        ("Independent consultant", "1099 contract"),
        ("Contract", "unknown"),
        ("Contractor", "unknown"),
        ("Temporary", "unknown"),
        ("Internship", "unknown"),
        ("Part-time", "unknown"),
    ],
)
def test_opportunity_type_from_commitment_is_conservative(commitment, expected):
    assert opportunity_type_from_commitment(commitment) == expected


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_policy_status": "needs_review"},
        {"enabled": False},
        {"source_identifier": ""},
        {"discovery_provider": "unknown"},
        {"discovery_mode": "public_career_page"},
        {"source_policy_status": "approved_public_page", "discovery_mode": "public_career_page"},
        {"source_policy_reviewed_at": "2025-01-01"},
    ],
)
def test_scanner_blocks_sources_that_are_not_automation_ready(tmp_path, overrides):
    _write_registry(tmp_path, [_source_entry(**overrides)])

    with pytest.raises(DiscoveryScanPolicyError):
        scan_company(
            tmp_path,
            "Shield AI",
            options=DiscoveryOptions(max_results=1),
            transport=FakeJsonTransport([[_posting()]]),
        )

    assert not (tmp_path / "data" / "discovery").exists()


def test_scanner_dry_run_write_and_idempotent_rerun(tmp_path):
    _write_registry(tmp_path, [_source_entry()])
    options = DiscoveryOptions(max_results=1)

    dry_run = scan_company(
        tmp_path,
        "Shield AI",
        options=options,
        transport=FakeJsonTransport([[_posting("stable-id")]]),
    )

    assert dry_run.mode == "dry-run"
    assert dry_run.would_add_count == 1
    assert dry_run.written_count == 0
    assert not (tmp_path / "data" / "discovery").exists()

    written = scan_company(
        tmp_path,
        "Shield AI",
        options=options,
        write=True,
        transport=FakeJsonTransport([[_posting("stable-id")]]),
    )
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.list_candidates()[0]
    candidate.human_notes = "Human review notes survive rediscovery."
    save_candidate(candidate, tmp_path / "data" / "discovery" / "inbox" / f"{candidate.candidate_id}.json")

    rerun = scan_company(
        tmp_path,
        "Shield AI",
        options=options,
        write=True,
        transport=FakeJsonTransport([[_posting("stable-id", title="Updated title")]]),
    )
    preserved = load_candidate(tmp_path / "data" / "discovery" / "inbox" / f"{candidate.candidate_id}.json")

    assert written.written_count == 1
    assert rerun.written_count == 0
    assert rerun.already_known_count == 1
    assert preserved.title == "Principal Radar Systems Engineer"
    assert preserved.human_notes == "Human review notes survive rediscovery."
    assert not list((tmp_path / "data" / "raw").glob("**/*.md"))


def test_scanner_does_not_requeue_terminal_or_deferred_candidates(tmp_path):
    _write_registry(tmp_path, [_source_entry()])
    queue = DiscoveryQueue(tmp_path)
    queue.ensure_dirs()
    statuses = {
        "rejected-id": "rejected",
        "deferred-id": "deferred",
        "accepted-id": "accepted",
    }
    for posting_id, status in statuses.items():
        candidate, _ = normalize_lever_posting(
            _posting(posting_id),
            _source(),
            retrieved_at="2026-07-12T10:00:00Z",
        )
        candidate.discovery_status = status
        if status == "accepted":
            candidate.conflict_review_status = "clear"
            candidate.opportunity_type = "W-2 job"
        status_dir = {
            "rejected": "rejected",
            "deferred": "deferred",
            "accepted": "accepted",
        }[status]
        save_candidate(candidate, tmp_path / "data" / "discovery" / status_dir / f"{candidate.candidate_id}.json")

    result = scan_company(
        tmp_path,
        "Shield AI",
        options=DiscoveryOptions(max_results=3),
        write=True,
        transport=FakeJsonTransport([[_posting("rejected-id"), _posting("deferred-id"), _posting("accepted-id")]]),
    )

    assert result.written_count == 0
    assert result.already_known_count == 3
    assert len(queue.list_candidates(status="rejected")) == 1
    assert len(queue.list_candidates(status="deferred")) == 1
    assert len(queue.list_candidates(status="accepted")) == 1


def test_discovery_scan_cli_dry_run_write_show_all_and_errors(tmp_path, capsys, monkeypatch):
    _write_registry(tmp_path, [_source_entry()])
    captured_options = []

    class FakeAdapter:
        provider_name = "lever"
        adapter_version = "test"

        def discover(self, source, options):
            captured_options.append(options)
            candidate, _ = normalize_lever_posting(
                _posting("cli-id"),
                source,
                retrieved_at="2026-07-12T10:00:00Z",
            )
            return DiscoveryRunResult(
                company=source.canonical_company_name,
                provider="Lever",
                mode="dry-run" if options.dry_run else "write",
                fetched_count=1,
                normalized_count=1,
                candidates=[candidate],
            )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", lambda source, transport=None: FakeAdapter())

    assert main(["discovery", "--root", str(tmp_path), "scan", "--company", "Shield AI", "--max-results", "1"]) == 0
    dry_output = capsys.readouterr().out
    assert "Mode: dry-run" in dry_output
    assert "Would add: 1" in dry_output
    assert "No queue files were written" in dry_output
    assert captured_options[-1].max_results == 1

    assert main(
        ["discovery", "--root", str(tmp_path), "scan", "--company", "Shield AI", "--write", "--show-all"]
    ) == 0
    write_output = capsys.readouterr().out
    assert "Mode: write" in write_output
    assert "Added to review inbox: 1" in write_output
    assert "ID | Title | Location | Work Model | Employment | Canonical URL" in write_output
    assert "Full-time" in write_output
    assert len(DiscoveryQueue(tmp_path).list_candidates()) == 1

    blocked_root = tmp_path / "blocked"
    _write_registry(blocked_root, [_source_entry(source_policy_status="needs_review")])
    assert main(["discovery", "--root", str(blocked_root), "scan", "--company", "Shield AI"]) == 2
    assert "not approved for live discovery" in capsys.readouterr().err

    class BrokenAdapter:
        def discover(self, source, options):
            raise DiscoveryProviderError("Network failure while contacting Lever API.")

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", lambda source, transport=None: BrokenAdapter())
    provider_error_root = tmp_path / "provider-error"
    _write_registry(provider_error_root, [_source_entry()])
    assert main(["discovery", "--root", str(provider_error_root), "scan", "--company", "Shield AI"]) == 3
    assert "Network failure" in capsys.readouterr().err


def test_committed_registry_keeps_shield_ai_as_lever_ready_source():
    repo_root = Path(__file__).resolve().parents[1]
    sources_path = repo_root / "config" / "company_career_sources.yaml"
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    ready = registry.automation_ready_entries()
    shield = registry.find("Shield AI")

    assert "Shield AI" in [entry.canonical_company_name for entry in ready]
    assert shield.discovery_provider == "lever"
    assert shield.application_ats_provider == "lever"
    assert shield.source_identifier == "shieldai"
    assert shield.source_policy_status == "approved_structured_public"
    assert shield.provider_evidence_url == "https://jobs.lever.co/shieldai"
