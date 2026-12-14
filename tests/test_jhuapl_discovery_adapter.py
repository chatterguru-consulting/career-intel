from __future__ import annotations

from career_intel.adapters import create_discovery_adapter
from career_intel.adapters.base import DiscoveryOptions, DiscoveryProviderError
from career_intel.adapters.jhuapl import (
    JhuaplPostingsAdapter,
    JhuaplSourceContract,
    normalize_jhuapl_posting,
    validate_jhuapl_request_url,
)
from career_intel.company_sources import CompanyCareerSource


def source(**changes):
    value = {
        "canonical_company_name": "Johns Hopkins APL",
        "official_careers_url": "https://careers.jhuapl.edu/",
        "careers_domain": "careers.jhuapl.edu",
        "discovery_provider": "jhuapl",
        "application_ats_provider": "icims",
        "provider_evidence_url": "https://careers.jhuapl.edu/api/jobs?page=1&limit=10",
        "discovery_mode": "structured_api",
        "source_identifier": "jhuapl",
        "source_policy_status": "approved_structured_public",
        "source_policy_notes": "Fake public-safe JHU APL contract.",
        "source_policy_reviewed_at": "2026-08-08",
        "enabled": True,
    }
    value.update(changes)
    return CompanyCareerSource(**value)


class FakeTransport:
    def __init__(self, values):
        self.values = values
        self.calls = []

    def get_json(self, url, **kwargs):
        self.calls.append(url)
        return self.values[url]


def record(req_id="12345"):
    return {
        "data": {
            "req_id": req_id,
            "slug": req_id,
            "short_location": "Laurel, MD",
            "title": "Fake Radar Role",
        },
    }


def detail(req_id="12345"):
    return {
        "req_id": req_id,
        "slug": req_id,
        "title": "Fake Radar Role",
        "full_location": "Laurel, Maryland",
        "description": "<p>Fake public-safe radar systems role.</p> Minimum Rate $150,000 Annually. Maximum Rate $190,000 Annually. Occasional telework.",
        "apply_url": "https://careers-jhuapl.icims.com/jobs/12345/apply",
    }


def test_bounded_listing_closure_normalizes_public_detail_without_apply_url():
    contract = JhuaplSourceContract()
    transport = FakeTransport(
        {
            contract.index_url(1): {"jobs": [record()], "count": 1, "totalCount": 1},
            contract.detail_url("12345"): detail(),
            contract.index_url(2): {"jobs": [], "count": 1, "totalCount": 1},
        }
    )
    result = JhuaplPostingsAdapter(transport).discover(
        source(), DiscoveryOptions(max_pages=2, max_results=5)
    )
    assert result.coverage_complete is True
    assert (
        result.candidates[0].canonical_source_url
        == "https://careers.jhuapl.edu/jobs/12345"
    )
    assert result.candidates[0].extra_fields["jhuapl_slug"] == "12345"
    assert result.candidates[0].location == "Laurel, Maryland"
    assert result.candidates[0].work_model == "Hybrid"
    assert "<p>" not in result.candidates[0].public_content
    assert "Minimum Rate $150,000 Annually" in result.candidates[0].compensation_text
    assert "icims.com" not in result.candidates[0].canonical_source_url
    assert all("apply" not in url for url in transport.calls)


def test_page_cap_and_detail_failure_are_typed_incomplete():
    contract = JhuaplSourceContract()
    capped = JhuaplPostingsAdapter(
        FakeTransport(
            {
                contract.index_url(1): {
                    "jobs": [record()],
                    "count": 1,
                    "totalCount": 1,
                },
                contract.detail_url("12345"): detail(),
            }
        )
    ).discover(source(), DiscoveryOptions(max_pages=1, max_results=5))
    assert capped.coverage_reason == "max_pages"
    failed = JhuaplPostingsAdapter(
        FakeTransport(
            {
                contract.index_url(1): {
                    "jobs": [record()],
                    "count": 1,
                    "totalCount": 1,
                },
                contract.detail_url("12345"): None,
                contract.index_url(2): {"jobs": [], "count": 1, "totalCount": 1},
            }
        )
    ).discover(source(), DiscoveryOptions(max_pages=2, max_results=5))
    assert failed.coverage_reason == "detail_errors"


def test_malformed_listing_element_is_controlled_incomplete():
    contract = JhuaplSourceContract()
    result = JhuaplPostingsAdapter(
        FakeTransport(
            {
                contract.index_url(1): {"jobs": ["bad"], "count": 1, "totalCount": 1},
                contract.index_url(2): {"jobs": [], "count": 1, "totalCount": 1},
            }
        )
    ).discover(source(), DiscoveryOptions(max_pages=2, max_results=5))
    assert result.coverage_reason == "unstable_total"


def test_total_mismatch_and_conservative_work_model_are_incomplete_or_unknown():
    contract = JhuaplSourceContract()
    mismatch = JhuaplPostingsAdapter(
        FakeTransport(
            {
                contract.index_url(1): {
                    "jobs": [record()],
                    "count": 2,
                    "totalCount": 2,
                },
                contract.detail_url("12345"): detail(),
                contract.index_url(2): {"jobs": [], "count": 2, "totalCount": 2},
            }
        )
    ).discover(source(), DiscoveryOptions(max_pages=2, max_results=5))
    assert mismatch.coverage_reason == "unstable_total"
    role = detail()
    role["description"] = "Remote sensing and hybrid search architectures."
    candidate = normalize_jhuapl_posting(
        record(), role, source(), contract, "2026-08-08T00:00:00+00:00"
    )
    assert candidate.work_model == "Unknown"


def test_contract_rejects_old_icims_and_arbitrary_queries():
    with __import__("pytest").raises(DiscoveryProviderError):
        validate_jhuapl_request_url(
            "https://careers-jhuapl.icims.com/jobs/search", JhuaplSourceContract()
        )
    with __import__("pytest").raises(DiscoveryProviderError):
        validate_jhuapl_request_url(
            "https://careers.jhuapl.edu/api/jobs?page=1&limit=11",
            JhuaplSourceContract(),
        )
    with __import__("pytest").raises(DiscoveryProviderError):
        normalize_jhuapl_posting(
            record(),
            {**detail(), "slug": "other"},
            source(),
            JhuaplSourceContract(),
            "2026-08-08T00:00:00+00:00",
        )


def test_factory_only_registers_the_current_source():
    assert isinstance(
        create_discovery_adapter(source(), FakeTransport({})), JhuaplPostingsAdapter
    )
