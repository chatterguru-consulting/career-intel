from datetime import datetime, timezone

import pytest

from career_intel.discovery import (
    DiscoveryCandidate,
    candidate_to_dict,
    ensure_candidate_id,
)
from career_intel.listing_confidence import assess_listing_confidence

ASSESSED_AT = datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc)


def _candidate(
    *,
    content: str = "Fake public-safe radar systems engineering opportunity.",
    source_updated_at: str = "",
) -> DiscoveryCandidate:
    candidate = DiscoveryCandidate(
        source_external_id="fake-job-100",
        source_name="Fake ATS",
        source_type="structured_public_api",
        lead_source_name="Example Defense / Fake ATS",
        lead_source_url="https://jobs.example/example-defense",
        canonical_source_name="Example Defense / Fake ATS",
        canonical_source_url="https://jobs.example/example-defense/fake-job-100",
        adapter_name="fake_listing_confidence_adapter",
        adapter_version="1",
        discovered_at="2026-07-23T12:00:00Z",
        source_updated_at=source_updated_at,
        retrieved_at="2026-07-23T12:00:00Z",
        source_policy="approved_structured_public",
        title="Principal Radar Systems Engineer",
        company="Example Defense",
        location="Rockville, Maryland",
        work_model="Hybrid",
        opportunity_type="W-2 job",
        short_excerpt=content,
        public_content=content,
        public_content_available=True,
        conflict_review_status="needs review",
    )
    ensure_candidate_id(candidate)
    return candidate


def test_recent_official_identified_listing_has_high_confidence():
    candidate = _candidate()
    candidate.extra_fields["greenhouse_first_published"] = "2026-07-01T15:00:00Z"

    result = assess_listing_confidence(
        candidate,
        verified_job_url=candidate.canonical_source_url,
        assessed_at=ASSESSED_AT,
    )

    assert result.level == "high"
    assert result.source_date_kind == "published"
    assert result.age_days == 22
    assert result.warning_codes == ()
    assert result.evidence == (
        "Official structured public source",
        "Stable provider job identity",
        "Verified public job link",
        "Public job description available",
        "Public posting date is 22 days old",
    )


def test_official_listing_without_public_date_is_medium_and_requires_verification():
    candidate = _candidate()

    result = assess_listing_confidence(
        candidate,
        verified_job_url=candidate.canonical_source_url,
        assessed_at=ASSESSED_AT,
    )

    assert result.level == "medium"
    assert result.source_date == ""
    assert result.age_days is None
    assert result.warning_codes == ("posting_date_unavailable",)


@pytest.mark.parametrize(
    ("content", "warning_code"),
    [
        (
            "This position is contingent upon contract award.",
            "contingent_award",
        ),
        (
            "This position is contingent upon successful award of the contract.",
            "contingent_award",
        ),
        (
            "This position is subject to award of the task order.",
            "contingent_award",
        ),
        (
            "This role is subject to funding availability.",
            "pending_funding",
        ),
        (
            "This position is pending customer approval.",
            "customer_approval",
        ),
        (
            "This is an evergreen requisition for radar engineers.",
            "evergreen_posting",
        ),
        (
            "This posting is for future opportunities on our sensor team.",
            "future_opportunity",
        ),
        (
            "Submit a general application to join our engineering organization.",
            "general_application",
        ),
        (
            "We are building a pipeline of candidates for later radar work.",
            "candidate_pipeline",
        ),
    ],
)
def test_material_public_posting_language_is_visible_and_lowers_confidence(
    content,
    warning_code,
):
    candidate = _candidate(content=content)
    candidate.extra_fields["ashby_published_at"] = "2026-07-10T12:00:00Z"

    result = assess_listing_confidence(
        candidate,
        verified_job_url=candidate.canonical_source_url,
        assessed_at=ASSESSED_AT,
    )

    assert result.level == "low"
    assert warning_code in result.warning_codes
    assert result.warnings


@pytest.mark.parametrize(
    "content",
    [
        "The company recently won a contract award supporting radar modernization.",
        "This position is not contingent on contract award and is fully funded.",
        "This role is not subject to funding approval.",
        "Employment is contingent upon award of the required security clearance.",
        "The offer is contingent on successful award of the required certification.",
    ],
)
def test_generic_award_language_and_explicit_negation_do_not_create_false_warning(
    content,
):
    candidate = _candidate(content=content)
    candidate.extra_fields["greenhouse_first_published"] = "2026-07-15T12:00:00Z"

    result = assess_listing_confidence(
        candidate,
        verified_job_url=candidate.canonical_source_url,
        assessed_at=ASSESSED_AT,
    )

    assert "contingent_award" not in result.warning_codes
    assert "pending_funding" not in result.warning_codes
    assert result.level == "high"


def test_old_and_malformed_source_dates_are_conservative():
    old = _candidate(source_updated_at="2025-12-01T12:00:00Z")
    malformed = _candidate(source_updated_at="not-a-date")

    old_result = assess_listing_confidence(
        old,
        verified_job_url=old.canonical_source_url,
        assessed_at=ASSESSED_AT,
    )
    malformed_result = assess_listing_confidence(
        malformed,
        verified_job_url=malformed.canonical_source_url,
        assessed_at=ASSESSED_AT,
    )

    assert old_result.level == "low"
    assert "older_posting" in old_result.warning_codes
    assert malformed_result.level == "medium"
    assert malformed_result.warning_codes == ("posting_date_unavailable",)


def test_assessment_does_not_mutate_exact_candidate_payload():
    candidate = _candidate(source_updated_at="2026-07-20T12:00:00Z")
    before = candidate_to_dict(candidate)

    assess_listing_confidence(
        candidate,
        verified_job_url=candidate.canonical_source_url,
        assessed_at=ASSESSED_AT,
    )

    assert candidate_to_dict(candidate) == before
