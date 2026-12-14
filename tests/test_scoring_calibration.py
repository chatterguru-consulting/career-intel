from pathlib import Path
from shutil import copyfile

import pytest

from career_intel.report import build_report
from career_intel.score import (
    compensation_score,
    default_config,
    parse_opportunity_text,
    score_opportunity,
    target_company_matches,
)
from career_intel.target_companies import load_target_companies, merge_target_companies_into_scoring_config


REPO_ROOT = Path(__file__).resolve().parents[1]


def _opportunity(body: str, **fields):
    values = {
        "title": "Public-Safe Systems Engineer",
        "company": "Example Systems",
        "location": "Remote",
        "remote": "Remote",
        "salary": "$260,000",
        "clearance": "Unknown",
        "opportunity_type": "W-2 job",
    }
    values.update(fields)
    text = f"""# {values["title"]}

Title: {values["title"]}
Company: {values["company"]}
Location: {values["location"]}
Remote: {values["remote"]}
Salary: {values["salary"]}
Clearance: {values["clearance"]}
Opportunity Type: {values["opportunity_type"]}

{body}
"""
    return parse_opportunity_text(text, Path("fake_calibration.md"))


def test_clearance_negation_and_itar_do_not_score_highly():
    no_clearance = _opportunity("No security clearance required.", clearance="No security clearance required")
    itar_only = _opportunity("ITAR eligibility required; no security clearance stated.", clearance="ITAR eligibility required")
    secret = _opportunity("Active Secret clearance required.", clearance="Active Secret clearance required")
    ts_sci = _opportunity("Active TS/SCI clearance required.", clearance="Active TS/SCI clearance required")

    assert score_opportunity(no_clearance, default_config()).score.clearance_leverage <= 45
    assert score_opportunity(itar_only, default_config()).score.clearance_leverage <= 45
    assert score_opportunity(secret, default_config()).score.clearance_leverage >= 80
    assert score_opportunity(ts_sci, default_config()).score.clearance_leverage >= 95


def test_target_company_matching_uses_structured_identity_fields():
    targets_path = REPO_ROOT / "config" / "target_companies.yaml"
    if not targets_path.is_file():
        pytest.skip("Owner-private repo config/target_companies.yaml not present in clean snapshot.")
    target_config = load_target_companies(targets_path)
    config = merge_target_companies_into_scoring_config(default_config(), target_config)
    anduril = _opportunity(
        "Responsibilities: lead autonomy systems engineering.",
        title="Chief Engineer, Intel Systems",
        company="Anduril",
    )
    anduril_industries = _opportunity(
        "Responsibilities: lead autonomy systems engineering.",
        title="Chief Engineer, Intel Systems",
        company="Anduril Industries",
    )
    mtsi = _opportunity(
        "Required Qualifications: proficiency with Microsoft Office.",
        title="Program Support Engineer",
        company="MTSI",
    )
    mtsi_long = _opportunity(
        "Required Qualifications: proficiency with Microsoft Office.",
        title="Program Support Engineer",
        company="Modern Technology Solutions, Inc. (MTSI)",
    )
    rtx = _opportunity("Public-safe role text.", company="RTX")
    collins = _opportunity("Public-safe role text.", company="Collins Aerospace")
    prime_customer = parse_opportunity_text(
        """# Partner Role

Company: Example Small Business
Prime: RTX
Customer: Missile Defense Agency
Location: Remote
Remote: Remote
Salary: $260,000
Clearance: Secret
Opportunity Type: W-2 job

Public-safe role text.
""",
        Path("prime_customer.md"),
    )

    assert target_company_matches(anduril, config) == ["Anduril"]
    assert "Intel" not in target_company_matches(anduril, config)
    assert target_company_matches(anduril_industries, config) == ["Anduril"]
    assert "Intel" not in target_company_matches(anduril_industries, config)
    assert target_company_matches(mtsi, config) == ["MTSI"]
    assert "Microsoft" not in target_company_matches(mtsi, config)
    assert target_company_matches(mtsi_long, config) == ["MTSI"]
    assert "Microsoft" not in target_company_matches(mtsi_long, config)
    assert "RTX / Raytheon" in target_company_matches(rtx, config)
    assert target_company_matches(collins, config) == ["Collins Aerospace"]
    assert "RTX / Raytheon" in target_company_matches(prime_customer, config)
    assert "Missile Defense Agency" in target_company_matches(prime_customer, config)


def test_strategic_scores_use_category_breadth_not_generic_keyword_volume():
    strong = _opportunity(
        """Responsibilities:
- Serve as Chief Engineer for radar, RF, EW, SATCOM, and SDA mission systems.
- Lead systems architecture, modeling, simulation, prototypes, capture, and customer strategy for defense space programs.
""",
        title="Chief Engineer, Defense Space Systems",
    )
    solid = _opportunity(
        """Responsibilities:
- Lead radar and RF systems engineering for defense mission systems.
- Support architecture trades and MBSE documentation.
""",
        title="Principal Radar Systems Engineer",
    )
    ordinary = _opportunity(
        """Responsibilities:
- Perform radar systems engineering tasks for an existing program.
""",
        title="Radar Systems Engineer",
    )
    low = _opportunity(
        """Responsibilities:
- Coordinate program documentation, schedules, and routine office deliverables.
""",
        title="Program Analyst",
    )

    scored = [score_opportunity(item, default_config()).score.strategic_career for item in [strong, solid, ordinary, low]]

    assert scored[0] > scored[1] > scored[2] > scored[3]
    assert scored[0] >= 90
    assert scored[3] <= 25


def test_profile_text_does_not_create_strategic_score_saturation():
    low = _opportunity(
        """Responsibilities:
- Coordinate routine office deliverables and status documentation.
""",
        title="Program Analyst",
    )
    rich_profile = (
        "radar RF EW SATCOM SDA systems architecture modeling simulation defense leadership "
        "proposal capture business development autonomy UAS AI prototype"
    )

    without_profile = score_opportunity(low, default_config())
    with_profile = score_opportunity(low, default_config(), profile_text=rich_profile)

    assert with_profile.score.strategic_career == without_profile.score.strategic_career
    assert with_profile.score.strategic_career <= 25


def test_build_report_strategic_scores_remain_differentiated_with_profile_loaded(tmp_path):
    root = tmp_path
    (root / "config").mkdir()
    (root / "data" / "raw" / "job_posts").mkdir(parents=True)
    (root / "data" / "raw" / "contracting_opportunities").mkdir(parents=True)
    (root / "resumes" / "source").mkdir(parents=True)
    (root / "reports").mkdir()
    demo_config = REPO_ROOT / "examples" / "demo_workspace" / "config"
    copyfile(demo_config / "scoring.yaml", root / "config" / "scoring.yaml")
    copyfile(demo_config / "target_companies.yaml", root / "config" / "target_companies.yaml")
    copyfile(demo_config / "career_preferences.yaml", root / "config" / "career_preferences.yaml")
    copyfile(demo_config / "resume_angles.yaml", root / "config" / "resume_angles.yaml")
    (root / "PROFILE.md").write_text(
        "radar RF EW SATCOM SDA systems architecture modeling simulation defense leadership proposal capture",
        encoding="utf-8",
    )
    (root / "resumes" / "source" / "MASTER_RESUME.md").write_text("public-safe resume evidence", encoding="utf-8")
    (root / "data" / "raw" / "job_posts" / "strong.md").write_text(
        """# Strong Strategic Role

Title: Chief Engineer, Defense Space Systems
Company: Example Systems
Location: Remote
Remote: Remote
Salary: $275,000
Clearance: Secret
Opportunity Type: W-2 job

Responsibilities:
- Serve as Chief Engineer for radar, RF, EW, SATCOM, and SDA mission systems.
- Lead systems architecture, modeling, simulation, prototypes, capture, and customer strategy for defense space programs.
""",
        encoding="utf-8",
    )
    (root / "data" / "raw" / "job_posts" / "low.md").write_text(
        """# Low Strategic Role

Title: Program Analyst
Company: Example Systems
Location: Remote
Remote: Remote
Salary: $275,000
Clearance: Secret
Opportunity Type: W-2 job

Responsibilities:
- Coordinate routine office deliverables and status documentation.
""",
        encoding="utf-8",
    )

    report = build_report(root=root, week="2026-W29")

    assert "| Strategic career value | 100.0 |" in report
    assert "| Strategic career value | 0.0 |" in report


def test_compensation_ranges_use_floor_midpoint_ceiling_and_uncertainty():
    config = default_config()
    high_floor = _opportunity("Public-safe role text.", salary="$254,000 - $336,000")
    broad_range = _opportunity("Public-safe role text.", salary="$150,000 - $300,000")
    below_target = _opportunity("Public-safe role text.", salary="$180,000 - $210,000")
    single_value = _opportunity("Public-safe role text.", salary="$275,000")
    hourly = _opportunity("Public-safe contract role text.", salary="$250/hr", opportunity_type="1099 contract")
    unknown = _opportunity("Public-safe role text.", salary="Unknown")

    scored_high = score_opportunity(high_floor, config)
    scored_broad = score_opportunity(broad_range, config)

    assert scored_high.score.compensation_fit >= 90
    assert scored_broad.score.compensation_fit < scored_high.score.compensation_fit
    assert "Broad range creates uncertainty" in scored_broad.score.compensation_assessment
    assert compensation_score(below_target, config) < compensation_score(high_floor, config)
    assert compensation_score(single_value, config) == 100
    assert compensation_score(hourly, config) >= 95
    assert compensation_score(unknown, config) == 50


def test_section_aware_technical_scoring_weights_responsibilities_highest():
    responsibilities = _opportunity(
        """Responsibilities:
- Design radar, RF, EW, SATCOM, DSP, modeling, simulation, and systems engineering solutions.

Preferred Qualifications:
- Experience with routine documentation.
"""
    )
    preferred_only = _opportunity(
        """Responsibilities:
- Coordinate schedules and documentation for a program office.

Preferred Qualifications:
- Radar, RF, EW, SATCOM, DSP, modeling, simulation, and systems engineering exposure.
"""
    )
    boilerplate = _opportunity(
        """Responsibilities:
- Coordinate schedules and documentation.

About Us:
- We are a defense space company with radar, RF, EW, and SATCOM heritage.
"""
    )
    legacy = _opportunity(
        "Public-safe unstructured posting for radar, RF, EW, SATCOM, DSP, modeling, simulation, and systems engineering."
    )

    scored_responsibilities = score_opportunity(responsibilities, default_config())
    scored_preferred = score_opportunity(preferred_only, default_config())
    scored_boilerplate = score_opportunity(boilerplate, default_config())
    scored_legacy = score_opportunity(legacy, default_config())

    assert scored_responsibilities.score.technical_match > scored_preferred.score.technical_match
    assert scored_preferred.score.technical_match > scored_boilerplate.score.technical_match
    assert scored_boilerplate.score.technical_match < 30
    assert scored_legacy.score.technical_match >= 80


def test_hard_qualification_review_surfaces_recent_sap_and_active_clearance_requirements():
    sap = _opportunity(
        """Required Qualifications:
- 12 months of SAP experience within the last 3 years.
"""
    )
    active_ts_with_evidence = _opportunity(
        """Required Qualifications:
- Active TS/SCI clearance required.
""",
        clearance="Active TS/SCI clearance required",
    )
    active_ts_unknown = _opportunity(
        """Required Qualifications:
- Active TS/SCI clearance required.
""",
        clearance="Active TS/SCI clearance required",
    )
    no_hard_requirement = _opportunity(
        """Responsibilities:
- Perform radar systems engineering and modeling.
""",
        clearance="Secret",
    )

    sap_scored = score_opportunity(sap, default_config())
    supported_ts = score_opportunity(
        active_ts_with_evidence,
        default_config(),
        master_resume_text="Public-safe evidence: active TS/SCI clearance.",
    )
    unknown_ts = score_opportunity(active_ts_unknown, default_config())
    no_gap = score_opportunity(no_hard_requirement, default_config())

    assert sap_scored.score.hard_gap_review_required is True
    assert any("SAP" in note for note in sap_scored.score.potential_hard_gaps)
    assert supported_ts.score.hard_requirement_signals
    assert supported_ts.score.potential_hard_gaps == []
    assert unknown_ts.score.hard_gap_review_required is True
    assert no_gap.score.hard_gap_review_required is False
    assert no_gap.score.potential_hard_gaps == []


def test_hard_requirement_review_does_not_promote_preferred_items_to_mandatory_gaps():
    active_secret_required = _opportunity(
        """Required Qualifications:
- Active Secret clearance required.
""",
        clearance="Active Secret clearance required",
    )
    ts_preferred = _opportunity(
        """Preferred Qualifications:
- Active TS/SCI strongly preferred.
""",
        clearance="Active TS/SCI strongly preferred",
    )
    masters_preferred = _opportunity(
        """Required Qualifications:
- Secret clearance required.

Preferred Qualifications:
- Master's degree preferred.
""",
        clearance="Secret clearance required",
    )
    pmp_preferred_degree_required = _opportunity(
        """Required Qualifications:
- Bachelor's degree required.

Preferred Qualifications:
- PMP preferred.
""",
        clearance="Secret",
    )

    active_secret = score_opportunity(active_secret_required, default_config())
    preferred_ts = score_opportunity(ts_preferred, default_config())
    preferred_masters = score_opportunity(masters_preferred, default_config())
    degree_required = score_opportunity(pmp_preferred_degree_required, default_config())

    assert "Active Secret clearance requirement" in active_secret.score.hard_requirement_signals
    assert preferred_ts.score.hard_requirement_signals == []
    assert all("degree" not in signal.lower() for signal in preferred_masters.score.hard_requirement_signals)
    assert "Mandatory degree requirement" in degree_required.score.hard_requirement_signals
    assert all("certification" not in signal.lower() for signal in degree_required.score.hard_requirement_signals)


def test_generic_sap_evidence_does_not_clear_recent_sap_requirement():
    sap = _opportunity(
        """Required Qualifications:
- 12 months of SAP experience within the last 3 years.
"""
    )

    absent = score_opportunity(sap, default_config())
    generic = score_opportunity(sap, default_config(), master_resume_text="SAP familiarity")
    explicit_recent = score_opportunity(
        sap,
        default_config(),
        master_resume_text="Recent Special Access Program (SAP) experience within the last 3 years.",
    )

    assert absent.score.hard_gap_review_required is True
    assert generic.score.hard_gap_review_required is True
    assert explicit_recent.score.hard_gap_review_required is False
