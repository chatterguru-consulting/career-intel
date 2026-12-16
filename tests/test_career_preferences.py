from datetime import date
from pathlib import Path

from career_intel.career_preferences import DEFAULT_CAREER_PREFERENCES, load_career_preferences_config
from career_intel.report import _has_specific_regional_signal, render_report
from career_intel.score import default_config, location_score, parse_opportunity_text, score_opportunity


# The engine ships no built-in places, so these tests supply their own region.
REGION = {
    "locations": {
        "very_short": ["Oakridge"],
        "nearby": ["Lakeside"],
        "moderate": [
            "Washington DC",
            "District of Columbia",
            "Northern Virginia",
            "Columbia",
            "Mill Creek",
            "Riverdale",
        ],
        "broad_region": ["Maryland", "Virginia"],
        "distant_us": ["San Francisco", "San Francisco Bay Area", "Seattle", "Colorado Springs"],
    }
}


def _region_config():
    return {**default_config(), "career_preferences": REGION}


def _score(location: str, remote: str, body: str = "", opportunity_type: str = "W-2 job"):
    text = f"""# Public-Safe Systems Engineering Role

Company: Example Systems
Location: {location}
Remote: {remote}
Salary: $260,000
Clearance: Secret
Opportunity Type: {opportunity_type}

Public-safe role mentioning radar, RF, MBSE, systems engineering, modeling,
simulation, leadership, and integration.
{body}
"""
    opportunity = parse_opportunity_text(text, Path("fake_preference.md"))
    return score_opportunity(opportunity, _region_config())


def test_fully_remote_w2_role_gets_very_high_commute_lifestyle_score():
    scored = _score("Arlington, Virginia", "Remote")

    assert scored.score.location_fit >= 90
    assert scored.score.location_fit < 100
    assert scored.commute_preference.commute_tier == "remote"
    assert scored.commute_preference.work_model == "remote"
    assert scored.commute_preference.career_path == "personal_w2"
    assert any("Remote work" in reason for reason in scored.commute_preference.reasons)


def test_committed_public_safe_preference_config_loads():
    config_path = (
        Path(__file__).resolve().parents[1]
        / "examples"
        / "demo_workspace"
        / "config"
        / "career_preferences.yaml"
    )
    config = load_career_preferences_config(config_path)

    assert config["scores"]["remote"] == 94
    assert "Oakridge" in config["locations"]["very_short"]
    assert "Riverdale" in config["locations"]["moderate"]
    assert "West Coast Hub" in config["locations"]["distant_us"]
    assert "relocation required" in config["relocation_required_signals"]
    assert "relocation assistance available" in config["relocation_support_signals"]


def test_home_zone_onsite_role_scores_highly_for_short_commute_collaboration():
    scored = _score("Oakridge, Maryland", "Onsite")

    assert scored.opportunity.remote_status == "on-site"
    assert scored.score.location_fit >= 95
    assert scored.commute_preference.commute_tier == "very_short"
    assert any("Very short commute" in reason for reason in scored.commute_preference.reasons)


def test_nearby_role_has_strong_score():
    scored = _score("Lakeside, Maryland", "Onsite")

    assert 80 <= scored.score.location_fit < 90
    assert scored.commute_preference.commute_tier == "nearby"


def test_dc_hybrid_scores_better_than_equivalent_dc_onsite():
    onsite = _score("Washington, DC", "Onsite")
    hybrid = _score("Washington, DC", "Hybrid")

    assert onsite.commute_preference.commute_tier == "moderate"
    assert hybrid.commute_preference.commute_tier == "moderate"
    assert hybrid.score.location_fit > onsite.score.location_fit


def test_dotted_dc_normalizes_to_moderate_tier():
    washington_dc = _score("Washington DC", "Onsite")
    washington_comma_dc = _score("Washington, DC", "Onsite")
    washington_dotted_dc = _score("Washington, D.C.", "Onsite")
    district = _score("District of Columbia", "Onsite")

    assert washington_dc.commute_preference.commute_tier == "moderate"
    assert washington_comma_dc.commute_preference.commute_tier == "moderate"
    assert washington_dotted_dc.commute_preference.commute_tier == "moderate"
    assert district.commute_preference.commute_tier == "moderate"
    assert washington_dotted_dc.score.location_fit == washington_dc.score.location_fit


def test_broad_maryland_does_not_score_like_a_home_zone():
    broad = _score("Maryland", "Onsite")
    local = _score("Oakridge, Maryland", "Onsite")

    assert broad.score.location_fit < local.score.location_fit
    assert broad.score.location_fit <= 60
    assert broad.commute_preference.commute_tier == "unknown"


def test_broad_virginia_and_northern_virginia_do_not_score_as_local():
    broad = _score("Virginia", "Onsite")
    northern = _score("Northern Virginia", "Onsite")
    local = _score("Oakridge, Maryland", "Onsite")

    assert broad.score.location_fit < local.score.location_fit
    assert northern.score.location_fit < local.score.location_fit
    assert broad.score.location_fit <= 60
    assert northern.score.location_fit <= 70


def test_columbia_moderate_commute_is_middle_tier_and_hybrid_helps():
    onsite = _score("Columbia, Maryland", "Onsite")
    hybrid = _score("Columbia, Maryland", "Hybrid")

    assert onsite.commute_preference.commute_tier == "moderate"
    assert 50 <= onsite.score.location_fit <= 70
    assert hybrid.score.location_fit > onsite.score.location_fit
    assert any("Hybrid schedule" in reason for reason in hybrid.commute_preference.reasons)


def test_relocation_required_scores_low_with_human_review_note():
    scored = _score("Colorado Springs, Colorado", "Onsite", "Relocation required for this role.")

    assert scored.score.location_fit <= 20
    assert scored.commute_preference.commute_tier == "relocation"
    assert scored.commute_preference.relocation_required is True
    assert scored.commute_preference.human_review_notes


def test_relocation_assistance_available_is_not_relocation_required():
    scored = _score("Oakridge, Maryland", "Onsite", "Relocation assistance available.")

    assert scored.commute_preference.relocation_required is False
    assert scored.commute_preference.relocation_support_offered is True
    assert scored.commute_preference.commute_tier == "very_short"
    assert scored.score.location_fit >= 90


def test_relocation_required_with_assistance_preserves_support_signal():
    scored = _score(
        "Colorado Springs, Colorado",
        "Onsite",
        "Relocation required; relocation assistance available for an exceptional match.",
    )

    assert scored.commute_preference.relocation_required is True
    assert scored.commute_preference.relocation_support_offered is True
    assert scored.score.location_fit <= 20
    combined_notes = " ".join(scored.commute_preference.human_review_notes)
    assert "Relocation support is offered" in combined_notes


def test_no_relocation_assistance_does_not_set_support_offered():
    scored = _score("Colorado Springs, Colorado", "Onsite", "Relocation required; no relocation assistance is offered.")

    assert scored.commute_preference.relocation_required is True
    assert scored.commute_preference.relocation_support_offered is False
    assert scored.score.location_fit <= 20


def test_no_relocation_required_is_not_relocation_required():
    scored = _score("Oakridge, Maryland", "Onsite", "No relocation required for this position.")

    assert scored.commute_preference.relocation_required is False
    assert scored.commute_preference.commute_tier == "very_short"


def test_remote_sensing_does_not_mean_remote_work():
    text = """# Remote Sensing Radar Algorithms Engineer

Company: Example Sensors
Location: Pasadena, California
Remote: Unknown
Salary: $260,000
Clearance: Secret
Opportunity Type: W-2 job

Public-safe role for remote sensing algorithms, radar, RF, modeling, simulation, and systems engineering.
"""
    opportunity = parse_opportunity_text(text, Path("remote_sensing.md"))
    scored = score_opportunity(opportunity, _region_config())

    assert scored.opportunity.remote_status == "unknown"
    assert scored.commute_preference.work_model == "unknown"
    assert scored.commute_preference.commute_tier == "unknown"
    assert scored.score.location_fit == 50


def test_location_tiering_uses_explicit_location_not_company_or_body_text():
    text = """# DC Power Hardware Engineer

Company: Oakridge Systems
Location: Seattle, Washington
Remote: Onsite
Salary: $260,000
Clearance: Secret
Opportunity Type: W-2 job

Public-safe role mentioning DC power systems, radar, RF, modeling, simulation, and systems engineering.
"""
    opportunity = parse_opportunity_text(text, Path("seattle_hardware.md"))
    scored = score_opportunity(opportunity, _region_config())

    assert scored.commute_preference.commute_tier == "distant"
    assert scored.score.location_fit <= 20
    assert "Oakridge" not in scored.commute_preference.matched_location_signals
    assert "Washington DC" not in scored.commute_preference.matched_location_signals


def test_distant_hybrid_and_onsite_require_relocation_review_but_remote_does_not():
    san_francisco_hybrid = _score("San Francisco Bay Area", "Hybrid")
    seattle_onsite = _score("Seattle, Washington", "Onsite")
    san_francisco_remote = _score("San Francisco, California", "Remote")
    unknown_hybrid = _score("Unknown", "Hybrid")

    assert san_francisco_hybrid.commute_preference.commute_tier == "distant"
    assert san_francisco_hybrid.score.location_fit <= 30
    assert san_francisco_hybrid.commute_preference.relocation_required is False
    assert seattle_onsite.commute_preference.commute_tier == "distant"
    assert seattle_onsite.score.location_fit <= 20
    assert san_francisco_remote.commute_preference.commute_tier == "remote"
    assert san_francisco_remote.score.location_fit >= 90
    assert unknown_hybrid.commute_preference.commute_tier == "unknown"


def test_configured_moderate_zones_are_moderate_not_generic_unknown_or_nearby():
    mill_creek_onsite = _score("Mill Creek, Maryland", "Onsite")
    mill_creek_hybrid = _score("Riverdale / Mill Creek, Maryland", "Hybrid")
    lakeside_hybrid = _score("Lakeside, Maryland", "Hybrid")
    oakridge_onsite = _score("Oakridge, Maryland", "Onsite")

    assert mill_creek_onsite.commute_preference.commute_tier == "moderate"
    assert mill_creek_onsite.score.location_fit < lakeside_hybrid.score.location_fit
    assert mill_creek_onsite.score.location_fit < oakridge_onsite.score.location_fit
    assert mill_creek_hybrid.commute_preference.commute_tier == "moderate"
    assert mill_creek_hybrid.score.location_fit > mill_creek_onsite.score.location_fit


def test_unknown_location_and_work_model_get_neutral_score_with_review_note():
    scored = _score("Unknown", "Unknown")

    assert scored.score.location_fit == 50
    assert scored.commute_preference.commute_tier == "unknown"
    assert scored.commute_preference.work_model == "unknown"
    assert scored.commute_preference.human_review_notes


def test_chatterguru_business_unknown_delivery_is_not_penalized_like_w2_commute():
    business = _score(
        "Unknown",
        "Unknown",
        "Public RFI/RFP seeking ChatterGuru-style proposal, capture, teaming, and consulting support.",
        "RFI/RFP",
    )
    personal = _score("Unknown", "Unknown")

    assert business.commute_preference.career_path == "chatterguru_business"
    assert business.score.location_fit > personal.score.location_fit
    assert business.score.location_fit >= 60
    assert any("Delivery location is unclear" in note for note in business.commute_preference.human_review_notes)


def test_report_includes_commute_lifestyle_score_and_rationale():
    scored = _score("Lakeside, Maryland", "Hybrid")
    report = render_report([scored], week="2026-W27", generated_date=date(2026, 7, 4))

    assert "Commute / lifestyle fit:" in report
    assert "Commute tier: nearby" in report
    assert "Work model: hybrid" in report
    assert "Career path: personal_w2" in report
    assert "Preference rationale:" in report
    assert "| Commute / Lifestyle Fit |" in report


def test_backward_compatibility_location_fit_field_and_function_remain_available():
    scored = _score("Remote", "Remote")

    assert hasattr(scored.score, "location_fit")
    assert location_score(scored.opportunity, _region_config()) == scored.score.location_fit


def test_defaults_contain_no_built_in_places():
    assert not any(DEFAULT_CAREER_PREFERENCES["locations"].values())
    assert default_config()["location_keywords"] == ["remote"]
    for location in ("Oakridge, Maryland", "Austin, Texas"):
        opportunity = _score(location, "Onsite").opportunity
        unconfigured = score_opportunity(opportunity, default_config())
        assert unconfigured.commute_preference.commute_tier == "unknown"
        assert unconfigured.commute_preference.matched_location_signals == []


def test_best_regional_ignores_whole_state_matches_from_the_users_own_config():
    config = {
        **default_config(),
        "career_preferences": {
            "locations": {"very_short": ["Austin"], "broad_region": ["Texas"]}
        },
    }

    def scored(location):
        return score_opportunity(_score(location, "Remote").opportunity, config)

    assert _has_specific_regional_signal(scored("Texas")) is False
    assert _has_specific_regional_signal(scored("Austin, Texas")) is True
    assert _has_specific_regional_signal(scored("Ohio")) is False
