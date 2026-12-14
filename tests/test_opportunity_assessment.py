from datetime import datetime, timezone
from pathlib import Path

from career_intel.discovery import DiscoveryCandidate
from career_intel.opportunity_assessment import build_opportunity_assessment
from career_intel.qualification_evidence import QualificationEvidenceAnalysis, QualificationRequirementResult

CONFIG = (
    Path(__file__).parents[1]
    / "examples"
    / "demo_workspace"
    / "config"
    / "scoring.yaml"
)


def candidate(**changes):
    value = {"candidate_id": "fake-assessment-001", "source_external_id": "123", "source_name": "Example Defense", "source_type": "public_career_page", "source_policy": "approved_public_page", "canonical_source_url": "https://jobs.example/123", "title": "Principal Radar Engineer", "company": "Example Defense", "location": "Laurel, Maryland", "work_model": "Hybrid", "opportunity_type": "W-2 job", "public_content": "Fake public-safe opening.", "public_content_available": True, "source_updated_at": "2026-08-01T00:00:00+00:00"}
    value.update(changes)
    return DiscoveryCandidate(**value)


def requirement(kind, state, statement, labels=(), anchors=(), cautions=()):
    return QualificationRequirementResult(kind, statement, state, capability_labels=labels, evidence_anchors=anchors, cautions=cautions)


def test_assessment_preserves_required_preferred_and_absence_is_not_a_gap():
    analysis = QualificationEvidenceAnalysis(requirements=(requirement("preferred", "partial_evidence", "Preferred RF work"), requirement("required", "no_configured_evidence", "Required clearance"), requirement("required", "evidence_found", "Required radar", ("Radar systems",), ("PROFILE: radar systems",))))
    assessment = build_opportunity_assessment(candidate(compensation_text="$250,000-$280,000 annual salary"), analysis, config_path=CONFIG, assessed_at=datetime(2026, 8, 8, tzinfo=timezone.utc))
    assert [item.requirement_type for item in assessment.requirements] == ["required", "required", "preferred"]
    assert [item.evidence_label for item in assessment.requirements] == ["Verify", "Direct evidence", "Adjacent evidence"]
    assert assessment.strongest_capabilities == ("Radar systems",)
    assert "genuine gap" not in " ".join(assessment.questions).casefold()
    assert any("Required clearance — Verify" in question for question in assessment.questions)


def test_compensation_keeps_hourly_unknown_and_w2_thresholds_conservative():
    hourly = build_opportunity_assessment(candidate(opportunity_type="1099 contract", compensation_text="$200-$220 per hour"), None, config_path=CONFIG)
    unknown = build_opportunity_assessment(candidate(compensation_text="Competitive compensation"), None, config_path=CONFIG)
    assert hourly.compensation == "Hourly $200–$220/hr (not annualized)"
    assert "Worthwhile" in hourly.compensation_position
    assert unknown.compensation == "Unknown"
    assert unknown.compensation_position.startswith("Unknown")


def test_assessment_reports_location_clearance_and_listing_without_scoring():
    assessment = build_opportunity_assessment(candidate(clearance_text="Active TS/SCI required"), None, config_path=CONFIG, location_reasons=("Hybrid schedule partially offsets a moderate commute.",), matched_seniority=("principal",), assessed_at=datetime(2026, 8, 8, tzinfo=timezone.utc))
    assert "Hybrid schedule partially offsets a moderate commute." in assessment.location_work_model
    assert assessment.clearance_leverage == "Posting clearance requirement: Active TS/SCI required. Candidate clearance: Verify; no current-clearance claim is established."
    assert assessment.listing_confidence.startswith(("High:", "Medium:", "Low:", "Needs Verification:"))
    assert assessment.seniority_fit == "Matched seniority signals: principal"


def test_assessment_exposes_required_and_preferred_coverage_deterministically():
    analysis = QualificationEvidenceAnalysis(
        requirements=(
            requirement("preferred", "partial_evidence", "Preferred RF work"),
            requirement("required", "no_configured_evidence", "Required clearance"),
            requirement(
                "required",
                "evidence_found",
                "Required radar",
                ("Radar systems",),
                ("PROFILE: radar systems",),
            ),
        )
    )
    first = build_opportunity_assessment(
        candidate(compensation_text="$250,000-$280,000 annual salary"),
        analysis,
        config_path=CONFIG,
        assessed_at=datetime(2026, 8, 8, tzinfo=timezone.utc),
    )
    second = build_opportunity_assessment(
        candidate(compensation_text="$250,000-$280,000 annual salary"),
        analysis,
        config_path=CONFIG,
        assessed_at=datetime(2026, 8, 8, tzinfo=timezone.utc),
    )
    assert first == second
    assert first.required_coverage.total == 2
    assert first.required_coverage.direct == 1
    assert first.required_coverage.adjacent == 0
    assert first.required_coverage.verify == 1
    assert first.preferred_coverage.total == 1
    assert first.preferred_coverage.direct == 0
    assert first.preferred_coverage.adjacent == 1
    assert first.preferred_coverage.verify == 0
    assert "Target" in first.compensation_position
    assert "$180,000/$210,000/$245,000" in first.compensation_position


def test_compensation_handles_all_w2_bands_and_unavailable_thresholds():
    below = build_opportunity_assessment(
        candidate(compensation_text="$150,000-$170,000 annual salary"),
        None,
        config_path=CONFIG,
    )
    baseline = build_opportunity_assessment(
        candidate(compensation_text="$185,000-$205,000 annual salary"),
        None,
        config_path=CONFIG,
    )
    target = build_opportunity_assessment(
        candidate(compensation_text="$250,000-$280,000 annual salary"),
        None,
        config_path=CONFIG,
    )
    missing_targets = build_opportunity_assessment(
        candidate(compensation_text="$250,000-$280,000 annual salary"),
        None,
        config_path=CONFIG,
        scoring_targets={},
    )
    assert below.compensation_position.startswith("Below Baseline")
    assert baseline.compensation_position.startswith("Baseline")
    assert target.compensation_position.startswith("Target")
    assert missing_targets.compensation_position == (
        "Unknown; configured compensation thresholds unavailable"
    )
