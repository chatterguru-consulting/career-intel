from pathlib import Path

from career_intel.score import default_config, parse_opportunity_text, score_opportunity


def test_scores_high_fit_remote_radar_job():
    text = """# Senior Radar Systems Engineer

Title: Senior Radar Systems Engineer
Company: Example Defense Systems
Location: Remote / Arlington VA
Remote: Remote
Salary: $260,000 - $285,000
Clearance: Secret
Opportunity Type: W-2 job

Public posting for radar algorithms, phased array AESA, RF systems engineering,
DSP, MATLAB, Python, detection, tracking, modeling, and simulation.
"""
    opportunity = parse_opportunity_text(text, Path("fake_job.md"))
    scored = score_opportunity(opportunity, default_config())

    assert scored.score.total >= 75
    assert scored.score.technical_match >= 90
    assert scored.score.compensation_fit >= 90
    assert scored.score.location_fit >= 90
    assert scored.recommended_action in {"apply now", "tailor resume"}


def test_near_current_w2_compensation_is_not_apply_now():
    text = """# Principal Radar Systems Engineer

Title: Principal Radar Systems Engineer
Company: Example Defense Systems
Location: Remote / Arlington VA
Remote: Remote
Salary: $210,000 - $220,000
Clearance: Secret
Opportunity Type: W-2 job

Public posting for radar algorithms, phased array AESA, RF systems engineering,
DSP, MATLAB, Python, detection, tracking, modeling, and simulation.
"""
    opportunity = parse_opportunity_text(text, Path("near_current_job.md"))
    scored = score_opportunity(opportunity, default_config())

    assert scored.score.compensation_fit < 60
    assert scored.recommended_action != "apply now"


def test_scores_chatterguru_business_lead():
    text = """# Radar EW Prototype Support

Customer: Example Prime
Location: Remote / Maryland
Vehicle: SBIR/STTR
Estimated Value: $300,000
Clearance: Secret
Opportunity Type: SBIR/STTR

Public notice seeking teaming and proposal support for radar, RF, EW,
SATCOM, MBSE, Python modeling, and systems engineering consulting.
"""
    opportunity = parse_opportunity_text(text, Path("fake_contract.md"), default_type="prime subcontracting lead")
    scored = score_opportunity(opportunity, default_config())

    assert scored.opportunity.opportunity_type == "SBIR/STTR"
    assert scored.score.business_development >= 90
    assert scored.recommended_action == "ChatterGuru lead"
