import pytest

from career_intel.adapters import create_discovery_adapter
from career_intel.adapters.base import DiscoveryOptions, DiscoveryProviderError
from career_intel.adapters.icims import (
    IcimsIndexRecord,
    IcimsPostingsAdapter,
    IcimsSourceContract,
    icims_candidate_id,
    icims_source_contract,
    normalize_icims_posting,
    validate_icims_job_path,
    validate_icims_request_url,
)
from career_intel.company_sources import (
    CompanyCareerSource,
    load_company_career_source_registry,
    validate_company_source_registry,
)

CONTRACT = IcimsSourceContract()


def _source(**overrides):
    data = {
        "canonical_company_name": "General Dynamics Mission Systems",
        "official_careers_url": "https://gdmissionsystems.com/careers",
        "careers_domain": "gdmissionsystems.com",
        "discovery_provider": "icims",
        "application_ats_provider": "icims",
        "provider_evidence_url": CONTRACT.provider_evidence_url,
        "discovery_mode": "public_career_page",
        "source_identifier": "gdms",
        "source_policy_status": "approved_public_page",
        "source_policy_reviewed_at": "2026-08-08",
        "enabled": True,
    }
    data.update(overrides)
    return CompanyCareerSource(**data)


def _search(*ids):
    return (
        "<html>"
        + "".join(
            f'<a href="/jobs/{i}/radar-engineer/job">Radar Engineer {i}</a>'
            for i in ids
        )
        + "</html>"
    )


def _detail(
    posting_id,
    *,
    canonical=None,
    title=None,
    description="Public role description. Combined Salary Range USD $120,000 - USD $150,000 /Yr.",
):
    return f'<html><head><link rel="canonical" href="{canonical or CONTRACT.job_url(f"/jobs/{posting_id}/radar-engineer/job")}"></head><body><h1>{title or "Radar Engineer " + posting_id}</h1><div class="location">Scottsdale, AZ</div><div class="description">{description}</div></body></html>'


class FakeTransport:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get_html(self, url, **kwargs):
        self.calls.append(url)
        return self.pages[url]


def test_exact_contract_identity_normalization_and_salary():
    path = "/jobs/74103/radar-engineer/job"
    transport = FakeTransport(
        {
            CONTRACT.search_url(): _search("74103"),
            CONTRACT.job_url(path): _detail("74103"),
        }
    )
    result = IcimsPostingsAdapter(transport).discover(
        _source(), DiscoveryOptions(max_results=5, max_pages=2)
    )
    assert result.coverage.complete is False
    assert result.coverage.reason == "not_reported"
    assert result.candidates[0].candidate_id == icims_candidate_id("74103")
    assert result.candidates[0].canonical_source_url == CONTRACT.job_url(path)
    assert (
        result.candidates[0].location == "Scottsdale, AZ"
        and result.candidates[0].compensation_text
        == "Combined Salary Range USD $120,000 - USD $150,000 /Yr."
    )
    assert all("apply" not in url for url in transport.calls)


@pytest.mark.parametrize(
    "url",
    [
        "http://careers-gdms.icims.com/jobs/search?branding=live&ss=1&searchkeyword=",
        "https://evil.example/jobs/1/a/job",
        "https://careers-gdms.icims.com/jobs/1/a/job?apply=1",
        "https://careers-gdms.icims.com/jobs/search?ss=1&branding=live&searchkeyword=",
    ],
)
def test_hostile_or_malformed_urls_are_rejected(url):
    with pytest.raises(DiscoveryProviderError):
        validate_icims_request_url(url, CONTRACT)


@pytest.mark.parametrize(
    "path",
    [
        "/jobs/1/a/job",
        "/jobs/x/a/job",
        "/jobs/1/../job",
        "https://careers-gdms.icims.com/jobs/1/a/job",
        "/talentcommunity/1",
    ],
)
def test_job_path_is_exact(path):
    if path == "/jobs/1/a/job":
        assert validate_icims_job_path(path)[1] == "1"
    else:
        with pytest.raises(DiscoveryProviderError):
            validate_icims_job_path(path)


def test_cap_duplicate_and_detail_error_are_typed_partial():
    a = "/jobs/1/radar-engineer/job"
    b = "/jobs/2/radar-engineer/job"
    transport = FakeTransport(
        {
            CONTRACT.search_url(): _search("1", "1", "2"),
            CONTRACT.job_url(a): _detail("1"),
            CONTRACT.job_url(b): _detail("2", title="Wrong"),
        }
    )
    result = IcimsPostingsAdapter(transport).discover(
        _source(), DiscoveryOptions(max_results=5, max_pages=1)
    )
    assert (
        result.coverage.reason == "detail_errors"
        or result.coverage.reason == "unusable_records"
    )
    assert len(result.candidates) == 1
    capped = IcimsPostingsAdapter(
        FakeTransport(
            {
                CONTRACT.search_url(): _search(*map(str, range(1, 30))),
                CONTRACT.job_url(a): _detail("1"),
            }
        )
    ).discover(_source(), DiscoveryOptions(max_results=1, max_pages=1))
    assert capped.coverage.reason == "max_results"


def test_unverified_paging_never_fetches_or_infers_a_final_page():
    path = "/jobs/1/radar-engineer/job"
    first = _search("1") + '<a rel="next" href="/jobs/search?page=2">Next</a>'
    transport = FakeTransport(
        {CONTRACT.search_url(): first, CONTRACT.job_url(path): _detail("1")}
    )

    result = IcimsPostingsAdapter(transport).discover(
        _source(), DiscoveryOptions(max_results=5, max_pages=20)
    )

    assert result.coverage.complete is False
    assert result.coverage.reason == "not_reported"
    assert transport.calls == [CONTRACT.search_url(), CONTRACT.job_url(path)]


def test_mixed_valid_and_malformed_job_shaped_link_is_never_complete():
    path = "/jobs/1/radar-engineer/job"
    page = _search("1") + '<a href="/jobs/not-an-id/hostile/job">Ignored nav</a>'
    transport = FakeTransport(
        {CONTRACT.search_url(): page, CONTRACT.job_url(path): _detail("1")}
    )

    result = IcimsPostingsAdapter(transport).discover(_source(), DiscoveryOptions())

    assert result.coverage.complete is False
    assert result.coverage.reason == "unusable_records"
    assert len(result.candidates) == 1


def test_late_gdms_salary_and_public_content_limit_are_preserved():
    record = IcimsIndexRecord(
        "74103", "/jobs/74103/radar-engineer/job", "Radar Engineer 74103"
    )
    late_salary = (
        "x" * 2_500 + " Combined Salary Range USD $200,000 - USD $240,000 /Yr."
    )
    candidate, warnings = normalize_icims_posting(
        _detail("74103", description=late_salary),
        record,
        _source(),
        CONTRACT,
        "2026-08-08T00:00:00+00:00",
    )
    assert len(candidate.public_content) > 2_000
    assert (
        candidate.compensation_text
        == "Combined Salary Range USD $200,000 - USD $240,000 /Yr."
    )
    assert warnings == []

    oversized, warnings = normalize_icims_posting(
        _detail("74103", description="x" * 200_001),
        record,
        _source(),
        CONTRACT,
        "2026-08-08T00:00:00+00:00",
    )
    assert len(oversized.public_content) == 200_000
    assert warnings == ["Public content truncated for iCIMS posting 74103."]


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        (
            "This is an on-site schedule with 1-2 remote days per week. #LI-Hybrid",
            "Hybrid",
        ),
        ("This is a fully remote role in the United States.", "Remote"),
        ("This is an on-site role; telework not available.", "Onsite"),
    ],
)
def test_work_model_uses_conservative_public_evidence(description, expected):
    record = IcimsIndexRecord(
        "74103", "/jobs/74103/radar-engineer/job", "Radar Engineer 74103"
    )
    candidate, _ = normalize_icims_posting(
        _detail("74103", description=description),
        record,
        _source(),
        CONTRACT,
        "2026-08-08T00:00:00+00:00",
    )

    assert candidate.work_model == expected


def test_work_model_checks_a_strong_marker_after_field_limit():
    record = IcimsIndexRecord(
        "74103", "/jobs/74103/radar-engineer/job", "Radar Engineer 74103"
    )
    candidate, _ = normalize_icims_posting(
        _detail("74103", description=("x" * 2_500) + " This is a fully remote role."),
        record,
        _source(),
        CONTRACT,
        "2026-08-08T00:00:00+00:00",
    )

    assert candidate.work_model == "Remote"


def test_source_contract_factory_registry_and_batch_ready():
    assert icims_source_contract(_source()) == CONTRACT
    assert isinstance(
        create_discovery_adapter(_source(), transport=FakeTransport({})),
        IcimsPostingsAdapter,
    )
    sources_path = __import__("pathlib").Path("config/company_career_sources.yaml")
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    gdms = registry.find("GDMS")
    assert gdms.is_automation_ready and gdms.discovery_provider == "icims"
    assert not validate_company_source_registry(registry).error_count


def test_contract_rejects_drifted_registry_values():
    for changed in (
        {"source_identifier": "other"},
        {
            "provider_evidence_url": "https://careers-gdms.icims.com/jobs/search?branding=live&ss=1&searchkeyword=x"
        },
        {"official_careers_url": "https://careers-gdms.icims.com/"},
    ):
        with pytest.raises(DiscoveryProviderError):
            icims_source_contract(_source(**changed))
