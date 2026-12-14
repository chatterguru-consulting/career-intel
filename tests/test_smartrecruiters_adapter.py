"""Fixture tests for SmartRecruiters public job-board adapter (Slice E3.6)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from career_intel.adapters import (
    create_discovery_adapter,
    is_supported_discovery_contract,
    is_supported_discovery_provider,
)
from career_intel.adapters.base import (
    DiscoveryCoverageCause,
    DiscoveryOptions,
    DiscoveryProviderError,
)
from career_intel.adapters.smartrecruiters import (
    SmartRecruitersPostingsAdapter,
    validate_smartrecruiters_company,
)
from career_intel.company_sources import CompanyCareerSource
from career_intel.listing_confidence import assess_listing_confidence


def _source(identifier: str = "NorthstarRobotics") -> CompanyCareerSource:
    return CompanyCareerSource(
        canonical_company_name="Northstar Robotics",
        careers_domain="jobs.smartrecruiters.com",
        official_careers_url="https://jobs.smartrecruiters.com/NorthstarRobotics",
        discovery_provider="smartrecruiters",
        discovery_mode="structured_api",
        source_policy_status="approved_structured_public",
        source_identifier=identifier,
        provider_evidence_url="https://jobs.smartrecruiters.com/NorthstarRobotics",
    )


class _FixtureTransport:
    def __init__(self, pages: list[object]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def get_json(self, url: str, *, timeout_seconds: float, max_response_bytes: int, headers=None):
        idx = len(self.calls)
        self.calls.append(url)
        return self.pages[idx]


def test_smartrecruiters_paginated_discovery_and_factory_registration():
    assert is_supported_discovery_provider("smartrecruiters") is True
    assert is_supported_discovery_contract(
        "smartrecruiters", "structured_api", "approved_structured_public"
    ) is True

    transport = _FixtureTransport(
        [
            {
                "totalFound": 3,
                "content": [
                    {
                        "id": "sr-101",
                        "name": "Staff Perception Engineer",
                        "releasedDate": "2026-06-10T12:00:00Z",
                        "location": {"city": "Austin", "region": "TX", "country": "us", "remote": True},
                        "department": {"label": "Autonomy"},
                        "typeOfEmployment": {"label": "Full-time"},
                    },
                    {
                        "id": "sr-102",
                        "name": "Principal Systems Advisor",
                        "releasedDate": "2026-06-11T12:00:00Z",
                        "location": {"city": "Boston", "region": "MA", "country": "us", "remote": False},
                        "department": {"label": "Advisory"},
                        "typeOfEmployment": {"label": "Contract"},
                    },
                ],
            },
            {
                "totalFound": 3,
                "content": [
                    {
                        "id": "sr-103",
                        "name": "Senior Robotics Software Engineer",
                        "releasedDate": "2026-06-12T12:00:00Z",
                        "location": {"city": "Seattle", "region": "WA", "country": "us", "remote": False},
                        "department": {"label": "Platform"},
                        "typeOfEmployment": {"label": "Full-time"},
                    }
                ],
            },
        ]
    )
    adapter = create_discovery_adapter(_source(), transport=transport)
    assert isinstance(adapter, SmartRecruitersPostingsAdapter)

    result = adapter.discover(_source(), DiscoveryOptions(page_size=2, max_pages=5, max_results=50))
    assert result.coverage.complete is True
    assert result.coverage.cause == DiscoveryCoverageCause.COMPLETE
    assert result.fetched_count == 3
    assert result.normalized_count == 3
    assert len(transport.calls) == 2
    assert result.candidates[0].work_model == "remote"
    assert result.candidates[1].opportunity_type == "consulting"
    assert result.candidates[0].canonical_source_url == "https://jobs.smartrecruiters.com/NorthstarRobotics/sr-101"


def test_smartrecruiters_page_cap_max_results_and_malformed_payloads():
    # Page cap stops cleanly with MAX_PAGES coverage cause.
    page_cap_transport = _FixtureTransport(
        [
            {
                "totalFound": 10,
                "content": [
                    {"id": "sr-1", "name": "Role 1", "location": {"city": "Austin", "country": "us"}},
                    {"id": "sr-2", "name": "Role 2", "location": {"city": "Austin", "country": "us"}},
                ],
            }
        ]
    )
    adapter = SmartRecruitersPostingsAdapter(page_cap_transport)
    res_pages = adapter.discover(_source(), DiscoveryOptions(page_size=2, max_pages=1, max_results=50))
    assert res_pages.coverage.complete is False
    assert res_pages.coverage.cause == DiscoveryCoverageCause.MAX_PAGES

    # Malformed records are skipped with warnings and UNUSABLE_RECORDS coverage.
    bad_record_transport = _FixtureTransport(
        [
            {
                "totalFound": 3,
                "content": [
                    "not-an-object",
                    {"id": "sr-missing-title"},
                    {"id": "sr-ok", "name": "Valid Engineer", "location": {"remote": True}},
                ],
            }
        ]
    )
    res_bad = SmartRecruitersPostingsAdapter(bad_record_transport).discover(
        _source(), DiscoveryOptions(page_size=10, max_pages=2)
    )
    assert res_bad.normalized_count == 1
    assert res_bad.coverage.complete is False
    assert res_bad.coverage.cause == DiscoveryCoverageCause.UNUSABLE_RECORDS

    # Invalid top-level payload or invalid company identifier fails fast.
    with pytest.raises(DiscoveryProviderError, match="content list"):
        SmartRecruitersPostingsAdapter(_FixtureTransport([{"totalFound": 1}])).discover(
            _source(), DiscoveryOptions()
        )
    with pytest.raises(DiscoveryProviderError, match="Invalid SmartRecruiters"):
        validate_smartrecruiters_company("../evil")


def _posting(posting_id: str, **extra) -> dict:
    record = {"id": posting_id, "name": f"Role {posting_id}", "location": {"city": "Austin"}}
    record.update(extra)
    return record


def test_provider_ignoring_offset_is_not_reported_complete():
    # Every request returns the first page again; the scan must stop and stay incomplete.
    repeated_page = {"totalFound": 4, "content": [_posting("sr-1"), _posting("sr-2")]}
    transport = _FixtureTransport([repeated_page, repeated_page, repeated_page])
    result = SmartRecruitersPostingsAdapter(transport).discover(
        _source(), DiscoveryOptions(page_size=2, max_pages=3, max_results=50)
    )
    assert result.normalized_count == 2
    assert result.coverage.complete is False
    assert result.coverage.cause == DiscoveryCoverageCause.UNSTABLE_TOTAL
    assert len(transport.calls) == 2
    assert any("ignoring the offset" in warning for warning in result.warnings)


def test_partly_repeated_page_is_not_reported_complete():
    transport = _FixtureTransport(
        [
            {"totalFound": 3, "content": [_posting("sr-1"), _posting("sr-2")]},
            {"totalFound": 3, "content": [_posting("sr-2")]},
        ]
    )
    result = SmartRecruitersPostingsAdapter(transport).discover(
        _source(), DiscoveryOptions(page_size=2, max_pages=5, max_results=50)
    )
    assert result.normalized_count == 2
    assert result.coverage.complete is False
    assert result.coverage.cause == DiscoveryCoverageCause.UNSTABLE_TOTAL


@pytest.mark.parametrize(
    "posting_url",
    [
        "https://user:pw@jobs.smartrecruiters.com/NorthstarRobotics/sr-7",
        "https://jobs.smartrecruiters.com/NorthstarRobotics/sr-7#frag",
        "https://jobs.smartrecruiters.com:8443/NorthstarRobotics/sr-7",
        "https://jobs.smartrecruiters.com/NorthstarRobotics/..%2Fsr-7",
        "https://jobs.smartrecruiters.com/NorthstarRobotics/../OtherCo/sr-7",
        "https://jobs.smartrecruiters.com/OtherCo/sr-7",
        "https://jobs.smartrecruiters.com/NorthstarRobotics/sr-8",
        "https://jobs.smartrecruiters.com/NorthstarRobotics",
        "http://jobs.smartrecruiters.com/NorthstarRobotics/sr-7",
        "https://jobs.smartrecruiters.com.example.com/NorthstarRobotics/sr-7",
    ],
)
def test_unsafe_or_mismatched_posting_urls_fall_back_with_warning(posting_url):
    transport = _FixtureTransport([{"totalFound": 1, "content": [_posting("sr-7", postingUrl=posting_url)]}])
    result = SmartRecruitersPostingsAdapter(transport).discover(_source(), DiscoveryOptions())
    assert result.normalized_count == 1
    assert (
        result.candidates[0].canonical_source_url
        == "https://jobs.smartrecruiters.com/NorthstarRobotics/sr-7"
    )
    assert any("Ignored invalid SmartRecruiters postingUrl" in w for w in result.warnings)


@pytest.mark.parametrize(
    "posting_url",
    [
        "https://jobs.smartrecruiters.com/NorthstarRobotics/sr-7",
        "https://jobs.smartrecruiters.com/northstarrobotics/sr-7-senior-robotics-engineer",
    ],
)
def test_matching_posting_urls_are_kept(posting_url):
    transport = _FixtureTransport([{"totalFound": 1, "content": [_posting("sr-7", postingUrl=posting_url)]}])
    result = SmartRecruitersPostingsAdapter(transport).discover(_source(), DiscoveryOptions())
    assert result.candidates[0].canonical_source_url == posting_url
    assert not any("postingUrl" in w for w in result.warnings)


def test_bad_released_date_is_cleared_with_warning_and_posting_kept():
    transport = _FixtureTransport(
        [{"totalFound": 1, "content": [_posting("sr-9", releasedDate="last Tuesday")]}]
    )
    result = SmartRecruitersPostingsAdapter(transport).discover(_source(), DiscoveryOptions())
    assert result.normalized_count == 1
    assert result.coverage.complete is True
    candidate = result.candidates[0]
    assert candidate.source_updated_at == ""
    assert candidate.extra_fields["smartrecruiters_released_date"] == ""
    assert any("Ignored invalid SmartRecruiters releasedDate" in w for w in result.warnings)


def test_released_date_counts_as_public_posting_date():
    transport = _FixtureTransport(
        [{"totalFound": 1, "content": [_posting("sr-10", releasedDate="2026-07-01T15:00:00Z")]}]
    )
    candidate = SmartRecruitersPostingsAdapter(transport).discover(
        _source(), DiscoveryOptions()
    ).candidates[0]
    # Drop the generic update field so only the provider-specific date can supply the answer.
    candidate.source_updated_at = ""
    assessment = assess_listing_confidence(
        candidate,
        verified_job_url=candidate.canonical_source_url,
        assessed_at=datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc),
    )
    assert assessment.source_date_kind == "published"
    assert assessment.age_days == 22
