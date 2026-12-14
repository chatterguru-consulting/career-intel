"""Tests for generalized consulting lanes, reason tags, and legacy aliases (Slice E1.3a)."""

from __future__ import annotations

import json
from pathlib import Path

from career_intel.dashboard import (
    OPPORTUNITY_LANES as DASHBOARD_LANES,
    filter_opportunities,
    load_dashboard,
    plain_label,
)
from career_intel.discovery import DiscoveryCandidate, DiscoveryQueue, canonical_opportunity_type
from career_intel.discovery_feedback import (
    OPPORTUNITY_LANES as FEEDBACK_LANES,
    REASON_TAGS,
    build_discovery_calibration,
    feedback_record_path,
    get_discovery_feedback,
    validate_feedback_file,
)
from career_intel.lanes import (
    lane_display_name,
    normalize_opportunity_lane,
    normalize_reason_tag,
    normalize_reason_tags,
    reason_tag_display_name,
)
from career_intel.review_actions import OPPORTUNITY_LANE_ORDER, record_feedback
from career_intel.workspace_profile import GeographyProfile, LaneConfig, WorkspaceProfile


def _candidate(candidate_id: str, **overrides) -> DiscoveryCandidate:
    values = {
        "candidate_id": candidate_id,
        "source_external_id": candidate_id,
        "source_name": "Example Public Board",
        "source_type": "structured_public_api",
        "canonical_source_name": "Example Public Board",
        "canonical_source_url": f"https://jobs.example/{candidate_id}",
        "source_policy": "approved_structured_public",
        "title": "Principal Platform Architect",
        "company": "Cedar Cloud Systems",
        "location": "Austin, TX",
        "work_model": "Hybrid",
        "opportunity_type": "W-2 job",
        "public_content": "Distributed systems, cloud architecture, and technical leadership.",
        "public_content_available": True,
        "conflict_review_status": "clear",
        "created_at": "2026-07-20T12:00:00Z",
        "updated_at": "2026-07-20T12:00:00Z",
    }
    values.update(overrides)
    return DiscoveryCandidate(**values)


def test_canonical_lane_and_reason_tag_constants_and_aliases():
    assert FEEDBACK_LANES == {"personal_career", "consulting", "both"}
    assert OPPORTUNITY_LANE_ORDER == ("personal_career", "consulting", "both")
    assert DASHBOARD_LANES == ("personal_career", "consulting", "both", "unknown")
    assert "remote_or_local" in REASON_TAGS
    assert "strategic_consulting_fit" in REASON_TAGS
    assert "remote_or_dmv" not in REASON_TAGS
    assert "strategic_chatterguru_fit" not in REASON_TAGS

    assert normalize_opportunity_lane("chatterguru") == "consulting"
    assert normalize_opportunity_lane("chatterguru_business") == "consulting"
    assert normalize_opportunity_lane("consulting") == "consulting"
    assert normalize_reason_tag("remote_or_dmv") == "remote_or_local"
    assert normalize_reason_tag("strategic_chatterguru_fit") == "strategic_consulting_fit"
    assert normalize_reason_tags(["remote_or_dmv", "remote_or_local", "strategic_chatterguru_fit"]) == [
        "remote_or_local",
        "strategic_consulting_fit",
    ]
    assert plain_label("consulting") == "Consulting"
    assert plain_label("remote_or_local") == "Remote or local"
    assert plain_label("remote_or_dmv") == "Remote or local"
    assert canonical_opportunity_type("consulting lead") == "prime subcontracting lead"
    assert canonical_opportunity_type("chatterguru lead") == "prime subcontracting lead"


def test_legacy_saved_feedback_json_loads_validates_and_calibrates_cleanly(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-legacy-001"))

    # Write a legacy saved feedback JSON directly on disk using historical IDs.
    path = feedback_record_path(tmp_path, candidate.candidate_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy_payload = {
        "schema_version": "1",
        "candidate_id": candidate.candidate_id,
        "judgment": "good_match",
        "opportunity_lane": "chatterguru",
        "reason_tags": ["remote_or_dmv", "strategic_chatterguru_fit"],
        "notes": "Saved before E1.3a.",
        "predicted_band_at_review": "strong_match",
        "relevance_score_at_review": 85.0,
        "created_at": "2026-07-20T12:00:00Z",
        "updated_at": "2026-07-20T12:00:00Z",
    }
    path.write_text(json.dumps(legacy_payload, indent=2), encoding="utf-8")

    validation = validate_feedback_file(path, root=tmp_path)
    assert validation.error_count == 0

    loaded = get_discovery_feedback(tmp_path, candidate.candidate_id)
    assert loaded.opportunity_lane == "consulting"
    assert loaded.reason_tags == ["remote_or_local", "strategic_consulting_fit"]

    calibration = build_discovery_calibration(tmp_path)
    assert calibration.counts_by_lane == {"consulting": 1}
    assert calibration.reason_tag_counts["remote_or_local"] == 1
    assert calibration.reason_tag_counts["strategic_consulting_fit"] == 1

    dashboard = load_dashboard(tmp_path)
    assert dashboard.opportunities[0].opportunity_lane == "consulting"
    # Filtering by either canonical "consulting" or legacy alias "chatterguru" finds the row.
    assert len(filter_opportunities(dashboard.opportunities, opportunity_lanes=["consulting"])) == 1
    assert len(filter_opportunities(dashboard.opportunities, opportunity_lanes=["chatterguru"])) == 1


def test_new_canonical_ids_round_trip_through_review_actions_and_dashboard(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    c1 = queue.add_candidate(_candidate("cand-canon-001"))
    c2 = queue.add_candidate(
        _candidate("cand-biz-002", opportunity_type="prime subcontracting lead")
    )

    result = record_feedback(
        tmp_path,
        c1.candidate_id,
        judgment="good_match",
        opportunity_lane="consulting",
        reason_tags=["remote_or_local", "strategic_consulting_fit"],
        confirmed=True,
        expected_status="new",
        expected_updated_at=c1.updated_at,
    )
    assert result.opportunity_lane == "consulting"
    assert result.reason_tags == ("remote_or_local", "strategic_consulting_fit")

    stored = get_discovery_feedback(tmp_path, c1.candidate_id)
    assert stored.opportunity_lane == "consulting"
    assert stored.reason_tags == ["remote_or_local", "strategic_consulting_fit"]

    dashboard = load_dashboard(tmp_path)
    by_id = {row.candidate_id: row for row in dashboard.opportunities}
    assert by_id[c1.candidate_id].opportunity_lane == "consulting"
    assert by_id[c2.candidate_id].opportunity_lane == "consulting"


def test_profile_driven_lane_and_reason_display_names():
    profile = WorkspaceProfile(
        display_name="Morgan Chen",
        business_name="Chen Systems Advisory LLC",
        geography=GeographyProfile(region_label="Austin Metro"),
        lanes=LaneConfig(
            personal_enabled=True,
            personal_display_name="Full-Time Roles",
            consulting_enabled=True,
            consulting_display_name="Chen Systems Advisory",
        ),
        source_kind="profile_yaml",
    )

    assert lane_display_name("personal_career", profile) == "Full-Time Roles"
    assert lane_display_name("consulting", profile) == "Chen Systems Advisory"
    assert lane_display_name("chatterguru", profile) == "Chen Systems Advisory"
    assert reason_tag_display_name("remote_or_local", profile) == "Remote or Austin Metro"
    assert reason_tag_display_name("remote_or_dmv", profile) == "Remote or Austin Metro"
    assert (
        reason_tag_display_name("strategic_consulting_fit", profile)
        == "Strategic Chen Systems Advisory fit"
    )
    assert lane_display_name("consulting", None) == "Consulting"
    assert reason_tag_display_name("remote_or_local", None) == "Remote or local"
