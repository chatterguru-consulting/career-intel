"""Tests for plain-language ranking explanations and confirmed criteria suggestions (Slice E2.4)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from career_intel.career_preferences import (
    career_preferences_from_profile,
    evaluate_commute_lifestyle,
)
from career_intel.models import Opportunity
from career_intel.qualification_evidence import (
    QualificationEvidenceAnalysis,
    QualificationRequirementResult,
)
from career_intel.ranking_explanation import (
    RankingExplanationError,
    apply_criteria_suggestion,
    explain_opportunity_ranking,
    suggest_criteria_adjustments,
)
from career_intel.score import score_opportunity, scoring_config_from_profile
from career_intel.workspace_profile import (
    CompensationTargets,
    GeographyProfile,
    WorkspaceProfile,
    load_workspace_profile,
    save_workspace_profile,
)


def _austin_profile() -> WorkspaceProfile:
    return WorkspaceProfile(
        display_name="Devon Park",
        target_role_families=("Staff Platform Engineer",),
        domains=("Python", "PostgreSQL", "Kubernetes", "Distributed Systems"),
        geography=GeographyProfile(
            region_label="Austin Metro",
            home_zones=("Austin",),
            nearby_zones=("Round Rock",),
            target_states=("TX",),
            remote_preference="remote_first",
        ),
        compensation=CompensationTargets(
            w2_baseline=175_000,
            w2_min=195_000,
            w2_target=230_000,
        ),
        source_kind="profile_yaml",
    )


def _score_with_profile(tmp_path: Path, profile: WorkspaceProfile, opp: Opportunity):
    prefs = career_preferences_from_profile(profile)
    cfg = scoring_config_from_profile(profile)
    cfg["career_preferences"] = prefs
    scored = score_opportunity(opp, cfg)
    scored.commute_preference = evaluate_commute_lifestyle(opp, prefs)
    return scored


def test_explanation_matches_rule_based_breakdown_for_strong_and_weak_roles(tmp_path):
    profile = _austin_profile()

    strong_opp = Opportunity(
        source_path=tmp_path / "strong.md",
        title="Staff Platform Engineer",
        company="Cedar Cloud",
        location="Remote (US)",
        remote_status="remote",
        salary_range="$220,000 - $245,000",
        clearance="",
        opportunity_type="W-2 job",
        text="Responsibilities:\nLead Python, PostgreSQL, Kubernetes, and distributed systems architecture.\n",
    )
    strong_scored = _score_with_profile(tmp_path, profile, strong_opp)
    qual_analysis = QualificationEvidenceAnalysis(
        requirements=(
            QualificationRequirementResult(
                requirement_type="required",
                statement="Python distributed systems",
                evidence_state="evidence_found",
            ),
            QualificationRequirementResult(
                requirement_type="required",
                statement="5+ years Kubernetes",
                evidence_state="verification_required",
            ),
        )
    )

    strong_exp = explain_opportunity_ranking(
        strong_scored, profile=profile, qualification_analysis=qual_analysis
    )
    assert strong_exp.total_score == round(strong_scored.score.total, 1)
    # $220k-$245k against a $195k floor and $230k target: the whole range clears
    # the floor, but its lower end is under the target.
    assert any(
        "Clears your pay floor ($195,000) but does not all reach your target ($230,000)" in s
        for s in strong_exp.strengths
    )
    assert any("Matches remote work preference" in s for s in strong_exp.strengths)
    assert any("1 of 2 required qualification(s) need human verification" in t for t in strong_exp.tradeoffs)
    assert "Strong fit" in strong_exp.headline or "Possible fit" in strong_exp.headline

    unposted_weak_opp = Opportunity(
        source_path=tmp_path / "weak.md",
        title="Operations Clerk",
        company="Faraway Co",
        location="Miami, FL",
        remote_status="on-site",
        salary_range="",
        clearance="",
        opportunity_type="W-2 job",
        text="Relocation required. Manage daily clerical intake.",
    )
    weak_scored = _score_with_profile(tmp_path, profile, unposted_weak_opp)
    weak_exp = explain_opportunity_ranking(weak_scored, profile=profile)
    assert any("Pay is not posted" in u for u in weak_exp.unknowns)
    assert any("relocation" in t.casefold() for t in weak_exp.tradeoffs)
    assert any("Low overlap" in t for t in weak_exp.tradeoffs)


def test_criteria_suggestions_never_modify_disk_without_confirmation(tmp_path):
    profile = _austin_profile()
    profile_path = save_workspace_profile(profile, tmp_path / "profile.yaml")
    before_bytes = profile_path.read_bytes()

    opp = Opportunity(
        source_path=tmp_path / "job.md",
        title="Staff Data Engineer",
        company="Cedar Cloud",
        location="Georgetown, TX",
        remote_status="hybrid",
        salary_range="$185,000 - $195,000",
        clearance="",
        opportunity_type="W-2 job",
        text="Build Python and DuckDB pipelines.",
    )
    scored = _score_with_profile(tmp_path, profile, opp)

    loc_suggestions = suggest_criteria_adjustments(
        "location_acceptable", profile=profile, scored=scored
    )
    assert len(loc_suggestions) == 1
    assert loc_suggestions[0].field_path == "geography.nearby_zones"
    assert "Georgetown" in loc_suggestions[0].after_value

    # Unconfirmed apply must fail and leave profile.yaml untouched byte-for-byte.
    with pytest.raises(RankingExplanationError, match="Explicit confirmation"):
        apply_criteria_suggestion(tmp_path, loc_suggestions[0], confirmed=False)
    assert profile_path.read_bytes() == before_bytes

    # Confirmed apply updates profile.yaml atomically.
    updated = apply_criteria_suggestion(tmp_path, loc_suggestions[0], confirmed=True)
    assert "Georgetown" in updated.geography.nearby_zones
    assert "Georgetown" in load_workspace_profile(tmp_path).geography.nearby_zones

    # Test lowering pay floor, adding domain, and adding dealbreaker.
    pay_sug = suggest_criteria_adjustments("pay_too_strict", profile=updated)[0]
    assert pay_sug.after_value == 180_000
    updated = apply_criteria_suggestion(tmp_path, pay_sug, confirmed=True)
    assert updated.compensation.w2_min == 180_000

    skill_sug = suggest_criteria_adjustments(
        "missing_skill_interest", profile=updated, custom_value="DuckDB"
    )[0]
    updated = apply_criteria_suggestion(tmp_path, skill_sug, confirmed=True)
    assert "DuckDB" in updated.domains

    deal_sug = suggest_criteria_adjustments(
        "dealbreaker_hit", profile=updated, custom_value="24/7 primary on-call"
    )[0]
    updated = apply_criteria_suggestion(tmp_path, deal_sug, confirmed=True)
    assert "24/7 primary on-call" in updated.dealbreakers


def test_additional_feedback_signals_and_serialization(tmp_path):
    profile = _austin_profile()
    save_workspace_profile(profile, tmp_path / "profile.yaml")

    # Raising w2_min above w2_target automatically keeps w2_target >= w2_min.
    raise_sug = suggest_criteria_adjustments("pay_too_low", profile=profile, custom_value=250_000)[0]
    assert raise_sug.to_dict()["field_path"] == "compensation.w2_min"
    updated = apply_criteria_suggestion(tmp_path, raise_sug, confirmed=True)
    assert updated.compensation.w2_min == 250_000
    assert updated.compensation.w2_target == 250_000

    # wrong_location with a city adds to distant_zones; without a city switches to remote_only.
    distant_sug = suggest_criteria_adjustments(
        "wrong_location", profile=updated, custom_value="Miami"
    )[0]
    updated = apply_criteria_suggestion(tmp_path, distant_sug, confirmed=True)
    assert "Miami" in updated.geography.distant_zones

    remote_sug = suggest_criteria_adjustments("wrong_location", profile=updated)[0]
    assert remote_sug.field_path == "geography.remote_preference"
    assert remote_sug.after_value == "remote_only"
    updated = apply_criteria_suggestion(tmp_path, remote_sug, confirmed=True)
    assert updated.geography.remote_preference == "remote_only"

    # Unsupported signal raises controlled error.
    with pytest.raises(RankingExplanationError, match="Unsupported feedback signal"):
        suggest_criteria_adjustments("not_a_real_signal", profile=updated)

    # RankingExplanation.to_dict returns structured JSON-serializable breakdown.
    opp = Opportunity(
        source_path=tmp_path / "job.md",
        title="Staff Platform Engineer",
        company="Cedar Cloud",
        location="Remote",
        remote_status="remote",
        salary_range="$260,000",
        clearance="",
        opportunity_type="W-2 job",
        text="Python, PostgreSQL, Kubernetes.",
    )
    scored = _score_with_profile(tmp_path, updated, opp)
    exp_dict = explain_opportunity_ranking(scored, profile=updated).to_dict()
    assert exp_dict["total_score"] == round(scored.score.total, 1)
    assert isinstance(exp_dict["dimensions"], list) and len(exp_dict["dimensions"]) >= 4


def _w2_opp(tmp_path: Path, salary: str, *, remote_status: str = "remote") -> Opportunity:
    return Opportunity(
        source_path=tmp_path / "pay.md",
        title="Staff Platform Engineer",
        company="Cedar Cloud",
        location="Remote (US)",
        remote_status=remote_status,
        salary_range=salary,
        clearance="",
        opportunity_type="W-2 job",
        text="Python, PostgreSQL, Kubernetes.",
    )


def _pay_dim(exp):
    return next(d for d in exp.dimensions if d.dimension == "pay")


@pytest.mark.parametrize(
    ("salary", "stance", "fragment"),
    [
        ("$240,000 - $250,000", "strength", "Meets your pay target ($230,000)"),
        ("$200,000", "strength", "Clears your pay floor ($195,000) but is below your target"),
        # The midpoint clears the floor, so the score can sit above 75, but the
        # lower end does not: the explanation must not say the floor is cleared.
        ("$185,000 - $245,000", "tradeoff", "Only part of the posted range"),
        ("$150,000 - $160,000", "tradeoff", "falls below your pay floor ($195,000)"),
    ],
)
def test_pay_explanation_compares_the_posted_range_to_real_figures(tmp_path, salary, stance, fragment):
    profile = _austin_profile()
    scored = _score_with_profile(tmp_path, profile, _w2_opp(tmp_path, salary))
    dim = _pay_dim(explain_opportunity_ranking(scored, profile=profile))
    assert dim.stance == stance
    assert fragment in dim.summary
    assert dim.score == scored.score.compensation_fit


def test_pay_explanation_without_profile_uses_the_scorer_bands(tmp_path):
    profile = _austin_profile()
    below = _score_with_profile(tmp_path, profile, _w2_opp(tmp_path, "$150,000"))
    assert below.score.compensation_fit < 75
    dim = _pay_dim(explain_opportunity_ranking(below))
    # Without the profile it cannot know a floor exists, so it reports the score.
    assert dim.stance == "tradeoff" and "scores 42.9/100 for pay fit" in dim.summary

    unparseable = _score_with_profile(tmp_path, profile, _w2_opp(tmp_path, "Competitive"))
    dim = _pay_dim(explain_opportunity_ranking(unparseable, profile=profile))
    assert dim.stance == "unknown"


def test_pay_explanation_never_quotes_w2_figures_for_hourly_rates(tmp_path):
    profile = _austin_profile()
    opp = _w2_opp(tmp_path, "$95/hr")
    opp.opportunity_type = "Contract"
    scored = _score_with_profile(tmp_path, profile, opp)
    dim = _pay_dim(explain_opportunity_ranking(scored, profile=profile))
    assert "rate" in dim.summary
    assert "195,000" not in dim.summary and "230,000" not in dim.summary


def test_stale_suggestion_is_refused_instead_of_undoing_a_newer_change(tmp_path):
    profile = _austin_profile()
    save_workspace_profile(profile, tmp_path / "profile.yaml")
    first = suggest_criteria_adjustments("missing_skill_interest", profile=profile, custom_value="DuckDB")[0]
    second = suggest_criteria_adjustments("missing_skill_interest", profile=profile, custom_value="Rust")[0]
    apply_criteria_suggestion(tmp_path, first, confirmed=True)
    before = (tmp_path / "profile.yaml").read_bytes()
    with pytest.raises(RankingExplanationError, match="has changed since this suggestion"):
        apply_criteria_suggestion(tmp_path, second, confirmed=True)
    assert (tmp_path / "profile.yaml").read_bytes() == before
    assert "DuckDB" in load_workspace_profile(tmp_path).domains


def test_apply_writes_back_to_config_profile_without_creating_a_shadow_copy(tmp_path):
    profile = _austin_profile()
    config_path = tmp_path / "config" / "profile.yaml"
    config_path.parent.mkdir()
    save_workspace_profile(profile, config_path)
    sug = suggest_criteria_adjustments("dealbreaker_hit", profile=profile, custom_value="Weekend shifts")[0]
    apply_criteria_suggestion(tmp_path, sug, confirmed=True)
    assert not (tmp_path / "profile.yaml").exists()
    assert "Weekend shifts" in load_workspace_profile(tmp_path).dealbreakers


def test_wrong_location_for_a_local_zone_removes_it_from_that_zone(tmp_path):
    profile = _austin_profile()
    save_workspace_profile(profile, tmp_path / "profile.yaml")
    sug = suggest_criteria_adjustments("wrong_location", profile=profile, custom_value="round rock")[0]
    assert sug.field_path == "geography.nearby_zones"
    assert sug.after_value == []
    updated = apply_criteria_suggestion(tmp_path, sug, confirmed=True)
    assert updated.geography.nearby_zones == ()


def test_pay_suggestions_refuse_wrong_direction_and_invented_floors(tmp_path):
    profile = _austin_profile()
    with pytest.raises(RankingExplanationError, match="must be below"):
        suggest_criteria_adjustments("pay_too_strict", profile=profile, custom_value=210_000)
    with pytest.raises(RankingExplanationError, match="must be above"):
        suggest_criteria_adjustments("pay_too_low", profile=profile, custom_value=190_000)
    with pytest.raises(RankingExplanationError, match="whole number"):
        suggest_criteria_adjustments("pay_too_low", profile=profile, custom_value="lots")

    no_floor = WorkspaceProfile(source_kind="profile_yaml")
    with pytest.raises(RankingExplanationError, match="No W-2 floor is set"):
        suggest_criteria_adjustments("pay_too_low", profile=no_floor)
    assert suggest_criteria_adjustments("pay_too_strict", profile=no_floor) == ()

    raise_sug = suggest_criteria_adjustments("pay_too_low", profile=profile, custom_value=250_000)[0]
    assert "W-2 target also rises" in raise_sug.summary


def test_pay_with_no_thresholds_configured_is_unknown_not_below_floor(tmp_path):
    bare = WorkspaceProfile(source_kind="profile_yaml")
    scored = _score_with_profile(tmp_path, bare, _w2_opp(tmp_path, "$150,000"))
    dim = _pay_dim(explain_opportunity_ranking(scored, profile=bare))
    assert dim.stance == "unknown"
    assert "No pay floor or target is configured" in dim.summary
    assert "below" not in _pay_dim(explain_opportunity_ranking(scored)).summary


def test_short_commute_under_remote_only_is_a_tradeoff_matching_the_score(tmp_path):
    profile = replace(
        _austin_profile(),
        geography=replace(_austin_profile().geography, remote_preference="remote_only"),
    )
    opp = Opportunity(
        source_path=tmp_path / "onsite.md",
        title="Staff Platform Engineer",
        company="Cedar Cloud",
        location="Round Rock, TX",
        remote_status="on-site",
        salary_range="$200,000",
        clearance="",
        opportunity_type="W-2 job",
        text="Python services, onsite.",
    )
    scored = _score_with_profile(tmp_path, profile, opp)
    assert scored.score.location_fit < 60
    loc = next(d for d in explain_opportunity_ranking(scored, profile=profile).dimensions if d.dimension == "location")
    assert loc.stance == "tradeoff"


def test_wrong_location_removes_the_zone_that_actually_matched(tmp_path):
    profile = replace(
        _austin_profile(),
        geography=replace(_austin_profile().geography, nearby_zones=("Round Rock",)),
    )
    save_workspace_profile(profile, tmp_path / "profile.yaml")
    opp = Opportunity(
        source_path=tmp_path / "north.md",
        title="Staff Platform Engineer",
        company="Cedar Cloud",
        location="North Round Rock, TX",
        remote_status="hybrid",
        salary_range="$200,000",
        clearance="",
        opportunity_type="W-2 job",
        text="Python services.",
    )
    scored = _score_with_profile(tmp_path, profile, opp)
    sug = suggest_criteria_adjustments("wrong_location", profile=profile, scored=scored)[0]
    assert sug.suggestion_id == "remove_local_zone"
    assert sug.after_value == []
    updated = apply_criteria_suggestion(tmp_path, sug, confirmed=True)
    rescored = _score_with_profile(tmp_path, updated, opp)
    assert rescored.commute_preference.commute_tier not in {"very_short", "nearby"}


@pytest.mark.parametrize(
    ("location", "city"),
    [
        ("Hybrid - Arlington, VA", "Arlington"),
        ("Onsite: Plano, TX", "Plano"),
        ("Remote - US", ""),
        ("Remote (US)", ""),
        ("Georgetown, TX", "Georgetown"),
    ],
)
def test_city_extraction_drops_work_model_words(location, city):
    from career_intel.ranking_explanation import _extract_city_token

    assert _extract_city_token(location) == city


def test_wrong_location_never_blames_a_zone_that_only_matches_inside_a_word(tmp_path):
    profile = _austin_profile()
    opp = Opportunity(
        source_path=tmp_path / "ohio.md",
        title="Staff Platform Engineer",
        company="Cedar Cloud",
        location="Austintown, OH",
        remote_status="on-site",
        salary_range="$200,000",
        clearance="",
        opportunity_type="W-2 job",
        text="Python services.",
    )
    scored = _score_with_profile(tmp_path, profile, opp)
    assert scored.commute_preference.commute_tier not in {"very_short", "nearby"}
    sugs = suggest_criteria_adjustments("wrong_location", profile=profile, scored=scored)
    assert all(s.suggestion_id != "remove_local_zone" for s in sugs)
    assert sugs and sugs[0].after_value[-1] == "Austintown"


def test_wrong_location_on_a_remote_role_suggests_nothing(tmp_path):
    profile = _austin_profile()
    scored = _score_with_profile(tmp_path, profile, _w2_opp(tmp_path, "$200,000"))
    assert suggest_criteria_adjustments("wrong_location", profile=profile, scored=scored) == ()


def test_pay_thresholds_from_scoring_config_are_not_called_unconfigured(tmp_path):
    bare = WorkspaceProfile(source_kind="profile_yaml")
    opp = _w2_opp(tmp_path, "$150,000")
    cfg = scoring_config_from_profile(bare)
    cfg["targets"] = {**cfg["targets"], "w2_min": 100_000, "w2_target": 140_000}
    scored = score_opportunity(opp, cfg)
    assert scored.score.compensation_fit == 100.0
    dim = _pay_dim(explain_opportunity_ranking(scored, profile=bare))
    assert "not configured" not in dim.summary.casefold()
    assert dim.stance == "strength"
