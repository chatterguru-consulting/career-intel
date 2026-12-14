"""Tests for profile-driven commute, relevance, and opportunity scoring (Slice E1.2c)."""

from __future__ import annotations

from pathlib import Path

from career_intel.career_preferences import (
    career_preferences_from_profile,
    evaluate_commute_lifestyle,
    load_career_preferences_config,
    load_career_preferences_for_workspace,
)
from career_intel.discovery import DiscoveryCandidate
from career_intel.discovery_relevance import (
    load_discovery_relevance_for_workspace,
    triage_discovery_candidate,
)
from career_intel.models import Opportunity
from career_intel.score import (
    compensation_assessment,
    load_scoring_config,
    load_scoring_config_for_workspace,
    parse_opportunity_file,
    score_opportunity,
)
from career_intel.workspace_profile import (
    CompensationTargets,
    GeographyProfile,
    LaneConfig,
    WorkspaceProfile,
    save_workspace_profile,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"


def _opp(
    source_path: Path,
    *,
    title: str = "Engineer",
    company: str = "Example Corp",
    location: str = "Remote",
    remote_status: str = "remote",
    salary_range: str = "",
    clearance: str = "",
    opportunity_type: str = "W-2 job",
    text: str = "",
) -> Opportunity:
    return Opportunity(
        source_path=source_path,
        title=title,
        company=company,
        location=location,
        remote_status=remote_status,
        salary_range=salary_range,
        clearance=clearance,
        opportunity_type=opportunity_type,
        text=text,
    )


def _software_austin_profile() -> WorkspaceProfile:
    return WorkspaceProfile(
        display_name="Devon Park",
        target_role_families=("Staff Platform Engineer", "Principal Data Engineer"),
        domains=("Python", "PostgreSQL", "Kubernetes", "Distributed Systems", "Kafka"),
        geography=GeographyProfile(
            region_label="Austin Metro",
            home_zones=("Austin",),
            nearby_zones=("Round Rock", "Cedar Park"),
            moderate_zones=("San Marcos",),
            long_zones=("San Antonio",),
            broad_region_zones=("Texas",),
            distant_zones=("Seattle", "New York"),
            target_states=("TX",),
            remote_preference="remote_first",
        ),
        compensation=CompensationTargets(
            w2_baseline=175000,
            w2_min=195000,
            w2_target=230000,
        ),
        lanes=LaneConfig(personal_enabled=True, consulting_enabled=False),
        source_kind="profile_yaml",
    )


def test_non_dmv_profile_drives_commute_scoring_and_relevance_without_defense_or_dmv_leakage(
    tmp_path,
):
    profile = _software_austin_profile()
    save_workspace_profile(profile, tmp_path / "profile.yaml")

    prefs = load_career_preferences_for_workspace(tmp_path)
    assert prefs["locations"]["very_short"] == ["Austin"]
    assert "Arlington" not in prefs["locations"]["moderate"]
    assert "Bethesda" not in prefs["locations"]["nearby"]

    scoring_cfg = load_scoring_config_for_workspace(tmp_path)
    assert scoring_cfg["targets"]["w2_min"] == 195000
    assert scoring_cfg["targets"]["w2_target"] == 230000
    assert scoring_cfg["weights"]["clearance_leverage"] == 0
    assert scoring_cfg["weights"]["business_development"] == 0
    assert "radar" not in [k.casefold() for k in scoring_cfg["technical_keywords"]]

    scoring_cfg["career_preferences"] = prefs

    sw_opp = _opp(
        tmp_path / "sw.md",
        title="Staff Platform Engineer",
        company="Cedar Cloud Systems",
        location="Austin, TX",
        remote_status="hybrid",
        salary_range="$210,000 - $245,000",
        opportunity_type="W-2 job",
        text=(
            "Responsibilities:\n"
            "Build distributed systems in Python and PostgreSQL on Kubernetes with Kafka pipelines.\n"
        ),
    )
    radar_opp = _opp(
        tmp_path / "radar.md",
        title="Principal AESA Radar Engineer",
        company="Apex Sensor Systems",
        location="Arlington, VA",
        remote_status="onsite",
        salary_range="$210,000 - $245,000",
        opportunity_type="W-2 job",
        text="Responsibilities:\nDesign AESA phased-array radar waveforms and RF seekers.\n",
    )

    sw_commute = evaluate_commute_lifestyle(sw_opp, prefs)
    arlington_commute = evaluate_commute_lifestyle(radar_opp, prefs)
    assert sw_commute.commute_tier == "very_short"
    assert sw_commute.score >= 95
    assert arlington_commute.commute_tier == "unknown"
    assert arlington_commute.score < sw_commute.score

    sw_scored = score_opportunity(sw_opp, scoring_cfg)
    radar_scored = score_opportunity(radar_opp, scoring_cfg)
    assert sw_scored.score.technical_match > 50
    assert sw_scored.score.compensation_fit >= 85
    assert radar_scored.score.technical_match == 0
    assert sw_scored.score.total > radar_scored.score.total

    rel_cfg = load_discovery_relevance_for_workspace(tmp_path)
    sw_cand = DiscoveryCandidate(
        candidate_id="cand-sw-1",
        title="Staff Platform Engineer",
        company="Cedar Cloud Systems",
        location="Austin, TX",
        work_model="Hybrid",
        compensation_text="$210,000 - $245,000",
        public_content="Distributed systems, Python, PostgreSQL, Kubernetes, and Kafka.",
        public_content_available=True,
    )
    radar_cand = DiscoveryCandidate(
        candidate_id="cand-rf-1",
        title="Principal AESA Radar Engineer",
        company="Apex Sensor Systems",
        location="Seattle, WA",
        work_model="Onsite",
        public_content="AESA phased-array radar, RF seekers, electronic warfare.",
        public_content_available=True,
    )
    sw_triage = triage_discovery_candidate(sw_cand, config=rel_cfg, career_preferences=prefs)
    radar_triage = triage_discovery_candidate(
        radar_cand, config=rel_cfg, career_preferences=prefs
    )
    assert sw_triage.band in {"strong_match", "possible_match"}
    assert sw_triage.relevance > radar_triage.relevance
    assert len(sw_triage.matched_domains) >= 3
    assert radar_triage.matched_domains == []


def test_empty_workspace_uses_neutral_defaults_and_honest_pay_score(tmp_path):
    prefs = load_career_preferences_for_workspace(tmp_path)
    assert all(zones == [] for zones in prefs["locations"].values())

    scoring_cfg = load_scoring_config_for_workspace(tmp_path)
    assert scoring_cfg["technical_keywords"] == []
    assert scoring_cfg["targets"]["w2_current_baseline"] == 0
    assert scoring_cfg["targets"]["w2_min"] == 0
    assert scoring_cfg["targets"]["w2_target"] == 0
    assert scoring_cfg["preferred_companies"] == []

    rel_cfg = load_discovery_relevance_for_workspace(tmp_path)
    assert rel_cfg["domain_groups"] == {}
    assert rel_cfg["distant_us_terms"] == []

    opp = _opp(
        tmp_path / "job.md",
        title="Engineer",
        salary_range="$150,000 - $170,000",
        opportunity_type="W-2 job",
        text="General role.",
    )
    comp = compensation_assessment(opp, scoring_cfg)
    assert comp.score == 50.0


def test_demo_workspace_legacy_compatibility_is_identical():
    opp_path = DEMO_WORKSPACE / "data" / "raw" / "job_posts" / "01_apex_principal_aesa_radar.md"
    opp = parse_opportunity_file(opp_path)

    legacy_cfg = load_scoring_config(DEMO_WORKSPACE / "config" / "scoring.yaml")
    legacy_cfg["career_preferences"] = load_career_preferences_config(
        DEMO_WORKSPACE / "config" / "career_preferences.yaml"
    )
    workspace_cfg = load_scoring_config_for_workspace(DEMO_WORKSPACE)
    workspace_cfg["career_preferences"] = load_career_preferences_for_workspace(DEMO_WORKSPACE)

    legacy_scored = score_opportunity(opp, legacy_cfg)
    workspace_scored = score_opportunity(opp, workspace_cfg)
    assert workspace_scored.score == legacy_scored.score


def test_remote_only_profile_prefers_remote_over_onsite(tmp_path):
    remote_profile = WorkspaceProfile(
        display_name="Taylor Brooks",
        geography=GeographyProfile(
            region_label="Remote US",
            home_zones=("Denver",),
            remote_preference="remote_only",
        ),
        source_kind="profile_yaml",
    )
    prefs = career_preferences_from_profile(remote_profile)
    remote_opp = _opp(
        tmp_path / "r.md",
        title="Engineer",
        location="United States",
        remote_status="remote",
        opportunity_type="W-2 job",
    )
    onsite_opp = _opp(
        tmp_path / "o.md",
        title="Engineer",
        location="Denver, CO",
        remote_status="on-site",
        opportunity_type="W-2 job",
    )
    assert evaluate_commute_lifestyle(remote_opp, prefs).score == 100
    assert evaluate_commute_lifestyle(onsite_opp, prefs).score <= 40
