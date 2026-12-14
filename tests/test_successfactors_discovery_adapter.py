from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from career_intel.adapters import create_discovery_adapter
from career_intel.adapters.base import DiscoveryOptions, DiscoveryProviderError
from career_intel.adapters.successfactors import (
    RejectSuccessFactorsRedirectHandler,
    SuccessFactorsIndexRecord,
    SuccessFactorsPostingsAdapter,
    SuccessFactorsSourceContract,
    UrlLibSuccessFactorsTransport,
    normalize_successfactors_posting,
    parse_successfactors_search_page,
    successfactors_candidate_id,
    successfactors_source_contract,
    successfactors_work_model,
    validate_successfactors_detail_url,
    validate_successfactors_job_path,
    validate_successfactors_search_url,
)
from career_intel.company_sources import CompanyCareerSource
from career_intel.compensation import analyze_candidate_compensation
from career_intel.discovery_preview import load_discovery_source_options
from career_intel.discovery_scanner import DiscoveryScanner, DiscoveryScanPolicyError
from career_intel.listing_confidence import assess_listing_confidence

CONTRACT = SuccessFactorsSourceContract(
    host="careers.sessd.com",
    source_identifier="sessd",
)
LEONARDO_DRS_CONTRACT = SuccessFactorsSourceContract(
    host="careers.leonardodrs.com",
    source_identifier="leonardodrs",
)


def _source(**overrides) -> CompanyCareerSource:
    values = {
        "canonical_company_name": "Example Space & Defense",
        "aliases": [],
        "official_careers_url": "https://careers.sessd.com/",
        "careers_domain": "careers.sessd.com",
        "discovery_provider": "successfactors",
        "application_ats_provider": "successfactors",
        "provider_evidence_url": "https://careers.sessd.com/search/",
        "discovery_mode": "public_career_page",
        "source_identifier": "sessd",
        "source_policy_status": "approved_public_page",
        "source_policy_notes": "Fake public-safe SuccessFactors source for tests.",
        "source_policy_reviewed_at": "2026-07-31",
        "priority": "critical",
        "enabled": True,
        "location_filters": ["Virginia", "Maryland", "Washington DC", "remote"],
        "domain_filters": ["radar", "RF", "space systems", "systems engineering"],
        "notes": "",
    }
    values.update(overrides)
    return CompanyCareerSource(**values)


def _record(
    posting_id: str,
    *,
    title: str = "Principal Radar Systems Engineer",
    location: str = "Reston, VA, US, 20191",
    department: str = "Engineering",
    facility: str = "Example Space",
) -> SuccessFactorsIndexRecord:
    slug = title.replace("&", "%26").replace(",", "%2C").replace(" ", "-")
    return SuccessFactorsIndexRecord(
        title=title,
        path=f"/job/Reston-{slug}-VA-20191/{posting_id}/",
        posting_id=posting_id,
        location=location,
        posted_text="Jul 30, 2026",
        department=department,
        facility=facility,
    )


def _search_html(records, *, start=1, total=None):
    records = list(records)
    total = len(records) if total is None else total
    end = start + len(records) - 1 if records else 0
    rows = []
    for record in records:
        rows.append(f"""
            <tr class="data-row">
              <td class="colTitle"><span class="jobTitle hidden-phone">
                <a class="jobTitle-link" href="{record.path}">{record.title}</a>
              </span></td>
              <td class="colLocation"><span class="jobLocation">{record.location}</span></td>
              <td><span class="jobDate">{record.posted_text}</span></td>
              <td><span class="jobDepartment">{record.department}</span></td>
              <td><span class="jobFacility">{record.facility}</span></td>
            </tr>
            """)
    return f"""
    <html><body>
      <span class="paginationLabel">Results <b>{start} – {end}</b> of <b>{total}</b></span>
      <table id="searchresults"><tbody>{''.join(rows)}</tbody></table>
    </body></html>
    """


def _detail_html(
    record: SuccessFactorsIndexRecord,
    *,
    title: str | None = None,
    canonical_url: str | None = None,
    date_posted: str = "Thu Jul 30 07:00:00 UTC 2026",
    location: str = "Reston, VA, US, 20191",
    work_arrangement: str = "Hybrid",
    description: str = (
        "Lead fake public-safe radar and RF systems engineering. "
        "The annual pay range is $210,000 - $260,000 USD with a 10% target "
        "incentive compensation plan."
    ),
    include_scope: bool = True,
):
    scope = (
        'itemscope="itemscope" itemtype="http://schema.org/JobPosting"'
        if include_scope
        else ""
    )
    canonical_url = canonical_url or CONTRACT.canonical_job_url(record.path)
    return f"""
    <html><head><link rel="canonical" href="{canonical_url}"></head><body>
      <div class="jobDisplayShell" {scope}>
        <meta itemprop="datePosted" content="{date_posted}">
        <meta itemprop="hiringOrganization" content="Example Space &amp; Defense">
        <span itemprop="jobLocation"><span itemprop="address">
          <meta itemprop="addressLocality" content="Reston">
          <meta itemprop="addressRegion" content="VA">
          <meta itemprop="addressCountry" content="US">
          <meta itemprop="postalCode" content="20191">
        </span></span>
        <h1><span itemprop="title" data-careersite-propertyid="title">{title or record.title}</span></h1>
        <span class="joblayouttoken-label">Location:</span>
        <span data-careersite-propertyid="location">{location}</span>
        <span class="joblayouttoken-label">Work Arrangement:</span>
        <span data-careersite-propertyid="customfield1">{work_arrangement}</span>
        <span class="joblayouttoken-label">Job ID:</span>
        <span data-careersite-propertyid="adcode">FAKE-101</span>
        <span itemprop="description" data-careersite-propertyid="description">
          <div class="jobdescription"><p>{description}</p></div>
        </span>
        <a class="apply" href="/talentcommunity/apply/{record.posting_id}/">Apply</a>
      </div>
    </body></html>
    """


class FakeHtmlTransport:
    def __init__(self, pages=None, errors=None):
        self.pages = dict(pages or {})
        self.errors = dict(errors or {})
        self.calls = []

    def get_html(
        self,
        url,
        *,
        timeout_seconds,
        max_response_bytes,
        headers,
    ):
        self.calls.append((url, timeout_seconds, max_response_bytes, dict(headers)))
        if url in self.errors:
            raise self.errors[url]
        return self.pages[url]


class FakeHeaders:
    def __init__(self, content_type="text/html"):
        self.content_type = content_type

    def get_content_type(self):
        return self.content_type


class FakeResponse:
    def __init__(self, payload, *, url, content_type="text/html"):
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


def _transport_for(*records):
    search_url = CONTRACT.search_url()
    pages = {search_url: _search_html(records)}
    pages.update(
        {
            CONTRACT.canonical_job_url(record.path): _detail_html(record)
            for record in records
        }
    )
    return FakeHtmlTransport(pages)


def _write_registry(root: Path, sources):
    root.joinpath("config").mkdir(parents=True, exist_ok=True)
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
            for source in sources
        ],
    }
    root.joinpath("config", "company_career_sources.yaml").write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )


def test_source_contract_uses_only_the_exact_approved_employer_host():
    assert successfactors_source_contract(_source()) == CONTRACT
    assert CONTRACT.search_url() == (
        "https://careers.sessd.com/search/"
        "?q=&sortColumn=referencedate&sortDirection=desc"
    )
    assert CONTRACT.search_url(25).endswith("&startrow=25")


def test_leonardo_drs_source_contract_uses_its_exact_public_host_and_identifier():
    source = _source(
        canonical_company_name="Leonardo DRS",
        official_careers_url="https://careers.leonardodrs.com/",
        careers_domain="careers.leonardodrs.com",
        provider_evidence_url="https://careers.leonardodrs.com/search/",
        source_identifier="leonardodrs",
    )

    assert successfactors_source_contract(source) == LEONARDO_DRS_CONTRACT
    assert LEONARDO_DRS_CONTRACT.search_url(25) == (
        "https://careers.leonardodrs.com/search/"
        "?q=&sortColumn=referencedate&sortDirection=desc&startrow=25"
    )
    record = _record("1403604500")
    assert LEONARDO_DRS_CONTRACT.canonical_job_url(record.path) == (
        "https://careers.leonardodrs.com" + record.path
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_identifier": "sessd"},
        {"careers_domain": "careers.sessd.com"},
        {"provider_evidence_url": "https://careers.sessd.com/search/"},
    ],
)
def test_leonardo_drs_source_contract_rejects_mixed_approved_components(overrides):
    source_values = {
        "canonical_company_name": "Leonardo DRS",
        "official_careers_url": "https://careers.leonardodrs.com/",
        "careers_domain": "careers.leonardodrs.com",
        "provider_evidence_url": "https://careers.leonardodrs.com/search/",
        "source_identifier": "leonardodrs",
    }
    source_values.update(overrides)
    source = _source(**source_values)
    with pytest.raises(DiscoveryProviderError, match="SuccessFactors"):
        successfactors_source_contract(source)


@pytest.mark.parametrize(
    "source",
    [
        _source(discovery_provider="custom"),
        _source(discovery_mode="structured_api"),
        _source(source_policy_status="approved_structured_public"),
        _source(source_identifier="different"),
        _source(provider_evidence_url="https://careers.sessd.com.evil.test/search/"),
        _source(provider_evidence_url="https://user:pass@careers.sessd.com/search/"),
        _source(provider_evidence_url="https://careers.sessd.com:8443/search/"),
        _source(provider_evidence_url="https://careers.sessd.com/search/?q=radar"),
        _source(provider_evidence_url="https://careers.sessd.com/search/#fragment"),
        _source(careers_domain="example.test"),
        _source(official_careers_url="https://example.test/careers"),
    ],
)
def test_source_contract_rejects_unapproved_or_confused_components(source):
    with pytest.raises(DiscoveryProviderError, match="SuccessFactors"):
        successfactors_source_contract(source)


def test_search_url_accepts_only_fixed_empty_query_and_bounded_startrow():
    validate_successfactors_search_url(CONTRACT.search_url(), CONTRACT)
    assert validate_successfactors_search_url(CONTRACT.search_url(25), CONTRACT) == 25

    for url in (
        "https://careers.sessd.com/search/?q=radar&sortColumn=referencedate&sortDirection=desc",
        "https://careers.sessd.com/search/?sortColumn=referencedate&sortDirection=desc&q=",
        "https://careers.sessd.com/search/?q=&sortColumn=title&sortDirection=desc",
        "https://careers.sessd.com/search/?q=&sortColumn=referencedate&sortDirection=asc",
        "https://careers.sessd.com/search/?q=&sortColumn=referencedate&sortDirection=desc&startrow=0",
        "https://careers.sessd.com/search/?q=&sortColumn=referencedate&sortDirection=desc&startrow=10001",
        "https://careers.sessd.com/talentcommunity/?q=&sortColumn=referencedate&sortDirection=desc",
        "https://careers.thalesdsi.com/search/?q=&sortColumn=referencedate&sortDirection=desc",
    ):
        with pytest.raises(DiscoveryProviderError):
            validate_successfactors_search_url(url, CONTRACT)


@pytest.mark.parametrize(
    "path",
    [
        "/talentcommunity/apply/123/",
        "/applybutton/123/",
        "/preapply/123/",
        "/services/123/",
        "/job/Fake-Role/not-numeric/",
        "/job/../123/",
        "/job/Fake%2FRole/123/",
        "/job/Fake-Role/123",
        "/job/Fake-Role/123/?apply=true",
        "https://careers.sessd.com/job/Fake-Role/123/",
    ],
)
def test_job_path_rejects_application_paths_traversal_and_arbitrary_urls(path):
    with pytest.raises(DiscoveryProviderError, match="SuccessFactors"):
        validate_successfactors_job_path(path)


def test_detail_url_accepts_encoded_public_slug_and_numeric_identity():
    path = "/job/Reston-Chief-Engineer%2C-RF-%26-EW-VA-20191/1403604500/"
    assert validate_successfactors_job_path(path) == (path, "1403604500")
    assert validate_successfactors_detail_url(
        CONTRACT.canonical_job_url(path), CONTRACT
    ) == (path, "1403604500")


def test_search_parser_accepts_html_escaped_ampersand_in_public_job_slug():
    record = _record(
        "1403604500",
        title="Principal RF Ground Systems & Anchor Station Engineer",
    )
    page = parse_successfactors_search_page(
        _search_html([record]).replace("-&-", "-&amp;-"),
        expected_startrow=0,
    )

    assert page.records[0].path == record.path


def test_transport_constructs_get_without_credentials_cookies_or_redirects():
    url = CONTRACT.search_url()
    response = FakeResponse(b"<html>fake</html>", url=url)
    opener = FakeOpener(response=response)
    transport = UrlLibSuccessFactorsTransport(CONTRACT, opener=opener)

    assert (
        transport.get_html(
            url,
            timeout_seconds=7,
            max_response_bytes=5000,
            headers={"Accept": "text/html", "User-Agent": "fake-public-agent"},
        )
        == "<html>fake</html>"
    )
    request, timeout = opener.requests[0]
    assert request.method == "GET"
    assert timeout == 7
    assert {name.casefold() for name in request.headers}.isdisjoint(
        {"authorization", "cookie"}
    )

    default_transport = UrlLibSuccessFactorsTransport(CONTRACT)
    assert not any(
        isinstance(handler, urllib.request.HTTPCookieProcessor)
        for handler in default_transport.opener.handlers
    )
    assert any(
        isinstance(handler, RejectSuccessFactorsRedirectHandler)
        for handler in default_transport.opener.handlers
    )


def test_transport_rejects_redirect_content_type_size_and_arbitrary_headers():
    url = CONTRACT.search_url()
    redirected = UrlLibSuccessFactorsTransport(
        CONTRACT,
        opener=FakeOpener(
            response=FakeResponse(
                b"<html></html>",
                url="https://careers.sessd.com/talentcommunity/",
            )
        ),
    )
    with pytest.raises(DiscoveryProviderError, match="redirected"):
        redirected.get_html(
            url,
            timeout_seconds=5,
            max_response_bytes=500,
            headers={"Accept": "text/html"},
        )

    wrong_type = UrlLibSuccessFactorsTransport(
        CONTRACT,
        opener=FakeOpener(
            response=FakeResponse(b"{}", url=url, content_type="application/json")
        ),
    )
    with pytest.raises(DiscoveryProviderError, match="content type"):
        wrong_type.get_html(
            url,
            timeout_seconds=5,
            max_response_bytes=500,
            headers={"Accept": "text/html"},
        )

    oversized = UrlLibSuccessFactorsTransport(
        CONTRACT,
        opener=FakeOpener(response=FakeResponse(b"x" * 11, url=url)),
    )
    with pytest.raises(DiscoveryProviderError, match="size limit"):
        oversized.get_html(
            url,
            timeout_seconds=5,
            max_response_bytes=10,
            headers={"Accept": "text/html"},
        )

    with pytest.raises(DiscoveryProviderError, match="headers"):
        redirected.get_html(
            url,
            timeout_seconds=5,
            max_response_bytes=500,
            headers={"Cookie": "not-allowed"},
        )


def test_redirect_handler_rejects_before_a_second_request():
    handler = RejectSuccessFactorsRedirectHandler()
    request = urllib.request.Request(CONTRACT.search_url())

    with pytest.raises(DiscoveryProviderError, match="redirects are not permitted"):
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://careers.sessd.com/talentcommunity/",
        )


def test_search_parser_reads_only_server_rendered_result_rows_and_pagination():
    records = [
        _record("1400000001"),
        _record("1400000002", title="RF Integration Lead"),
    ]
    page = parse_successfactors_search_page(
        _search_html(records, start=26, total=40),
        expected_startrow=25,
    )

    assert page.start == 26
    assert page.end == 27
    assert page.total == 40
    assert page.records == tuple(records)


@pytest.mark.parametrize(
    "html",
    [
        '<span class="paginationLabel">Results 1 – 1 of 1</span>',
        '<table id="searchresults"></table>',
        (
            '<span class="paginationLabel">Results 1 – 2 of 2</span>'
            '<table id="searchresults"><tr class="data-row">'
            '<a class="jobTitle-link" href="/job/Fake/1/">Fake</a>'
            "</tr></table>"
        ),
    ],
)
def test_search_parser_rejects_missing_or_incoherent_public_contract(html):
    with pytest.raises(DiscoveryProviderError):
        parse_successfactors_search_page(html, expected_startrow=0)


def test_adapter_prioritizes_combined_then_balanced_domain_and_location_hints():
    records = [
        _record("1", title="Finance Analyst", location="Austin, TX"),
        _record("2", title="Principal Radar Engineer", location="Austin, TX"),
        _record("3", title="Executive Assistant", location="Reston, VA"),
        _record("4", title="RF Systems Lead", location="Reston, VA"),
    ]
    transport = _transport_for(*records)

    result = SuccessFactorsPostingsAdapter(transport).discover(
        _source(),
        DiscoveryOptions(max_results=3),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == [
        "4",
        "2",
        "3",
    ]
    assert result.coverage_complete is False
    assert result.coverage_reason == "max_results"
    assert len(transport.calls) == 4
    assert all("talentcommunity" not in call[0] for call in transport.calls)


def test_adapter_paginates_search_sequentially_and_reports_complete_coverage():
    first = [_record("1"), _record("2", title="RF Integration Lead")]
    second = [_record("3", title="Space Systems Lead")]
    pages = {
        CONTRACT.search_url(): _search_html(first, start=1, total=3),
        CONTRACT.search_url(2): _search_html(second, start=3, total=3),
    }
    for record in [*first, *second]:
        pages[CONTRACT.canonical_job_url(record.path)] = _detail_html(record)
    transport = FakeHtmlTransport(pages)

    result = SuccessFactorsPostingsAdapter(transport).discover(
        _source(),
        DiscoveryOptions(max_results=5),
    )

    assert result.fetched_count == 3
    assert result.normalized_count == 3
    assert result.coverage_complete is True
    assert result.coverage_reason == "complete"
    assert [call[0] for call in transport.calls[:2]] == [
        CONTRACT.search_url(),
        CONTRACT.search_url(2),
    ]


def test_duplicate_numeric_identity_is_skipped_and_reports_unusable_coverage():
    first = _record("1400000001")
    duplicate = _record(
        "1400000001",
        title="Updated Fake Radar Systems Engineer",
    )
    transport = FakeHtmlTransport(
        {
            CONTRACT.search_url(): _search_html([first, duplicate]),
            CONTRACT.canonical_job_url(first.path): _detail_html(first),
        }
    )

    result = SuccessFactorsPostingsAdapter(transport).discover(
        _source(),
        DiscoveryOptions(max_results=5),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == [
        "1400000001"
    ]
    assert result.coverage_complete is False
    assert result.coverage_reason == "unusable_records"
    assert any(
        "duplicate SuccessFactors posting identity" in warning
        for warning in result.warnings
    )
    assert [call[0] for call in transport.calls] == [
        CONTRACT.search_url(),
        CONTRACT.canonical_job_url(first.path),
    ]


def test_detail_failure_is_isolated_and_never_requests_application_path():
    good = _record("1")
    bad = _record("2", title="RF Integration Lead")
    transport = _transport_for(good, bad)
    transport.errors[CONTRACT.canonical_job_url(bad.path)] = DiscoveryProviderError(
        "Controlled fake detail failure."
    )

    result = SuccessFactorsPostingsAdapter(transport).discover(
        _source(),
        DiscoveryOptions(max_results=5),
    )

    assert [candidate.source_external_id for candidate in result.candidates] == ["1"]
    assert result.coverage_complete is False
    assert result.coverage_reason == "detail_errors"
    assert any(
        "Controlled fake detail failure" in warning for warning in result.warnings
    )
    assert all(
        not any(
            blocked in call[0]
            for blocked in (
                "/talentcommunity/",
                "/applybutton/",
                "/preapply/",
                "/services/",
            )
        )
        for call in transport.calls
    )


@pytest.mark.parametrize(
    "detail",
    [
        lambda record: _detail_html(record, title="Different Fake Title"),
        lambda record: _detail_html(
            record,
            canonical_url="https://careers.sessd.com/job/Different/999/",
        ),
        lambda record: _detail_html(record, include_scope=False),
        lambda record: _detail_html(record, description=""),
    ],
)
def test_detail_normalization_rejects_identity_or_public_schema_mismatch(detail):
    record = _record("1400000001")
    with pytest.raises(DiscoveryProviderError):
        normalize_successfactors_posting(
            detail(record),
            record,
            _source(),
            contract=CONTRACT,
            retrieved_at="2026-07-31T12:00:00Z",
        )


def test_normalization_preserves_public_pay_date_work_model_and_provenance():
    record = _record("1400000001")
    candidate, warnings = normalize_successfactors_posting(
        _detail_html(record),
        record,
        _source(),
        contract=CONTRACT,
        retrieved_at="2026-07-31T12:00:00Z",
    )

    assert warnings == []
    assert candidate.candidate_id == successfactors_candidate_id(CONTRACT, "1400000001")
    assert candidate.source_type == "public_career_page"
    assert candidate.source_policy == "approved_public_page"
    assert candidate.canonical_source_url == CONTRACT.canonical_job_url(record.path)
    assert candidate.source_updated_at == "2026-07-30"
    assert candidate.location == "Reston, VA, US, 20191"
    assert candidate.work_model == "Hybrid"
    assert candidate.extra_fields["successfactors_requisition_id"] == "FAKE-101"

    compensation = analyze_candidate_compensation(candidate)
    assert compensation.annual_floor == 210_000
    assert compensation.annual_ceiling == 260_000
    assert compensation.has_bonus is True

    confidence = assess_listing_confidence(
        candidate,
        verified_job_url=candidate.canonical_source_url,
        assessed_at=datetime(2026, 7, 31, 13, 0, tzinfo=timezone.utc),
    )
    assert confidence.level == "high"
    assert confidence.evidence[0] == "Official employer public career page"
    assert "Official structured public source" not in confidence.evidence
    assert confidence.source_date_kind == "published"


def test_leonardo_drs_like_fake_public_index_and_detail_normalize():
    record = _record("1400000099", title="Principal Radar Systems Engineer")
    source = _source(
        canonical_company_name="Leonardo DRS",
        official_careers_url="https://careers.leonardodrs.com/",
        careers_domain="careers.leonardodrs.com",
        provider_evidence_url="https://careers.leonardodrs.com/search/",
        source_identifier="leonardodrs",
    )
    page = parse_successfactors_search_page(_search_html([record]), expected_startrow=0)
    candidate, warnings = normalize_successfactors_posting(
        _detail_html(
            record,
            canonical_url=LEONARDO_DRS_CONTRACT.canonical_job_url(record.path),
        ),
        page.records[0],
        source,
        contract=LEONARDO_DRS_CONTRACT,
        retrieved_at="2026-08-08T12:00:00Z",
    )

    assert warnings == []
    assert candidate.canonical_source_url == LEONARDO_DRS_CONTRACT.canonical_job_url(
        record.path
    )
    assert candidate.source_name == "SuccessFactors/careers.leonardodrs.com"
    assert candidate.extra_fields["successfactors_source_identifier"] == "leonardodrs"


def test_normalization_preserves_text_across_html_void_elements():
    record = _record("1400000001")
    candidate, warnings = normalize_successfactors_posting(
        _detail_html(
            record,
            description=(
                "Lead fake radar modeling.<br>Validate clutter and trackers."
                "<br/>Prototype public-safe C++ algorithms."
            ),
        ),
        record,
        _source(),
        contract=CONTRACT,
        retrieved_at="2026-07-31T12:00:00Z",
    )

    assert warnings == []
    assert "Lead fake radar modeling." in candidate.public_content
    assert "Validate clutter and trackers." in candidate.public_content
    assert "Prototype public-safe C++ algorithms." in candidate.public_content


@pytest.mark.parametrize(
    ("explicit", "location", "description", "expected"),
    [
        ("Remote", "Reston, VA", "", "Remote"),
        ("Hybrid", "Reston, VA", "", "Hybrid"),
        ("On-site", "Reston, VA", "", "Onsite"),
        ("", "Reston, VA", "Hybrid working environment", "Hybrid"),
        ("", "Reston, VA", "No public work arrangement stated", "Unknown"),
    ],
)
def test_work_model_requires_explicit_public_evidence(
    explicit, location, description, expected
):
    assert successfactors_work_model(explicit, location, description) == expected


def test_factory_scanner_and_find_jobs_accept_only_supported_public_page_pair(
    tmp_path,
):
    source = _source()
    record = _record("1400000001")
    _write_registry(tmp_path, [source])
    transport = _transport_for(record)

    adapter = create_discovery_adapter(source, transport=transport)
    assert isinstance(adapter, SuccessFactorsPostingsAdapter)

    result = DiscoveryScanner(tmp_path, transport=transport).scan(
        source.canonical_company_name,
        options=DiscoveryOptions(max_results=5),
    )
    assert result.normalized_count == 1
    assert [
        (item.company, item.provider)
        for item in load_discovery_source_options(tmp_path)
    ] == [("Example Space & Defense", "Successfactors")]

    unsupported = replace(
        source,
        canonical_company_name="Unsupported Public Page",
        discovery_provider="greenhouse",
        application_ats_provider="greenhouse",
        source_identifier="fake-board",
    )
    _write_registry(tmp_path, [unsupported])
    with pytest.raises(DiscoveryScanPolicyError, match="not implemented"):
        DiscoveryScanner(tmp_path).scan(unsupported.canonical_company_name)


def test_successfactors_structured_policy_pair_is_not_silently_enabled(tmp_path):
    source = replace(
        _source(),
        discovery_mode="structured_api",
        source_policy_status="approved_structured_public",
    )
    _write_registry(tmp_path, [source])

    with pytest.raises(DiscoveryScanPolicyError, match="not implemented"):
        DiscoveryScanner(tmp_path).scan(source.canonical_company_name)


def test_committed_successfactors_sources_are_distinct_and_automation_ready():
    root = Path(__file__).resolve().parents[1]
    if not (root / "config" / "company_career_sources.yaml").is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    scanner = DiscoveryScanner(root)
    sources = [
        source
        for source in scanner.automation_ready_sources()
        if source.discovery_provider == "successfactors"
    ]

    assert [
        (
            source.canonical_company_name,
            source.source_identifier,
            source.source_policy_status,
        )
        for source in sources
    ] == [
        ("Leonardo DRS", "leonardodrs", "approved_public_page"),
        ("SES Space & Defense", "sessd", "approved_public_page"),
        ("Thales Defense & Security", "thalesdsi", "approved_public_page"),
    ]


def test_http_errors_are_sanitized_without_response_body():
    url = CONTRACT.search_url()
    error = urllib.error.HTTPError(
        url,
        429,
        "too many requests with private fake body",
        {"Retry-After": "9"},
        None,
    )
    transport = UrlLibSuccessFactorsTransport(
        CONTRACT,
        opener=FakeOpener(error=error),
    )

    with pytest.raises(DiscoveryProviderError) as captured:
        transport.get_html(
            url,
            timeout_seconds=5,
            max_response_bytes=500,
            headers={"Accept": "text/html"},
        )
    assert "HTTP 429" in str(captured.value)
    assert "Retry-After: 9" in str(captured.value)
    assert "private fake body" not in str(captured.value)
