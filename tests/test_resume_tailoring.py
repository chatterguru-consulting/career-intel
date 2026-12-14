from pathlib import Path

from career_intel.resume_tailoring import load_resume_angle_config, tailor_opportunity
from career_intel.score import default_config, parse_opportunity_text, resume_angle, score_opportunity, suggested_headline


REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"
ANGLE_CONFIG = load_resume_angle_config(DEMO_WORKSPACE / "config" / "resume_angles.yaml")

MASTER_EVIDENCE = """
Radar algorithm and performance analysis work at Apex Sensor Systems.
Summit RF Works seeker sensor signal processing modeling simulation MATLAB Python C++.
Northstar Avionics RF electronic-warfare architecture electronic protection anti-jam datalink modeling.
Meridian Space Labs MUOS SATCOM SDA LEO tracking-layer ground mission data processing link-budget coverage MBSE.
Systems engineering SysML architecture requirements interfaces verification integration technical baseline.
Alvarez Systems Consulting founder principal consultant corp-to-corp Meridian Space Labs proposal business-development capability statement.
Technical leadership mentoring multidisciplinary stakeholder proposal capture.
"""


def _tailor(text: str):
    opportunity = parse_opportunity_text(text, Path("fake_opportunity.md"))
    scored = score_opportunity(
        opportunity,
        default_config(),
        master_resume_text=MASTER_EVIDENCE,
        resume_angle_config=ANGLE_CONFIG,
    )
    return scored.tailoring


def test_radar_algorithm_opportunity_selects_radar_with_dsp_secondary():
    tailoring = _tailor(
        """# Senior Radar Algorithm Engineer

Company: Example Defense
Location: Remote
Salary: $275,000
Opportunity Type: W-2 job

Public-safe role for radar algorithms, phased array AESA, detection,
tracking, MATLAB, Python, modeling, simulation, and performance analysis.
"""
    )

    assert tailoring.primary_angle_id == "radar_algorithms"
    assert tailoring.secondary_angle_id == "dsp_modeling_software"
    assert tailoring.contact_profile == "personal_career"
    assert tailoring.evidence_strength == "strong"


def test_score_opportunity_without_explicit_angle_config_selects_supported_radar_angle():
    opportunity = parse_opportunity_text(
        """# Senior Radar Algorithm Engineer

Company: Example Defense
Location: Remote
Salary: $275,000
Opportunity Type: W-2 job

Public-safe role for radar algorithms, phased array AESA, detection,
tracking, MATLAB, Python, modeling, simulation, and performance analysis.
""",
        Path("direct_radar.md"),
    )

    scored = score_opportunity(opportunity, default_config(), master_resume_text=MASTER_EVIDENCE)

    assert scored.tailoring.primary_angle_id == "radar_algorithms"
    assert scored.resume_angle == "Radar Algorithms / Phased Array"
    assert scored.tailoring.primary_angle != "Human Review Required / No Strong Supported Angle"


def test_compatibility_helpers_return_supported_default_results():
    opportunity = parse_opportunity_text(
        """# Principal Radar Systems Engineer

Company: Example Defense
Opportunity Type: W-2 job

Radar algorithms, phased array AESA, detection, tracking, and MATLAB analysis.
""",
        Path("compat_radar.md"),
    )

    angle = resume_angle(["radar", "radar algorithms", "phased array", "detection", "tracking"], opportunity)
    headline = suggested_headline(["radar", "radar algorithms", "phased array"], opportunity)

    assert angle == "Radar Algorithms / Phased Array"
    assert "Radar" in headline
    assert "Human Review" not in angle


def test_rf_ew_opportunity_selects_rf_ew_angle():
    tailoring = _tailor(
        """# Principal RF Electronic Warfare Engineer

Company: Example EW Systems
Location: Maryland
Opportunity Type: W-2 job

Public-safe role for RF systems, electronic warfare, EW modeling,
electronic protection, anti-jam, GNSS, datalink, and integration.
"""
    )

    assert tailoring.primary_angle_id == "rf_ew_ep"
    assert tailoring.contact_profile == "personal_career"
    assert any("EW" in anchor or "electronic" in anchor.lower() for anchor in tailoring.evidence_anchors)


def test_satcom_sda_opportunity_selects_space_ground_angle():
    tailoring = _tailor(
        """# SDA Ground Systems Engineer

Company: Example Space
Location: Remote
Opportunity Type: W-2 job

Public-safe role for SATCOM, MUOS, SDA, LEO ground systems, tracking layer,
mission data processing, link budget trades, satellite coverage, and MBSE.
"""
    )

    assert tailoring.primary_angle_id == "satcom_sda_space"
    assert tailoring.evidence_strength == "strong"
    assert "personal_career" == tailoring.contact_profile


def test_systems_mbse_chief_engineer_opportunity_selects_systems_angle():
    tailoring = _tailor(
        """# Chief Engineer for MBSE Architecture

Company: Example Mission Systems
Location: Northern Virginia
Opportunity Type: W-2 job

Public-safe role for chief engineer, systems engineering, MBSE, SysML,
architecture, requirements, interfaces, verification, integration, technical
baseline, leadership, strategy, and stakeholder communication.
"""
    )

    assert tailoring.primary_angle_id == "systems_mbse_chief"
    assert tailoring.secondary_angle_id == "executive_technical_leadership"
    assert tailoring.contact_profile == "personal_career"


def test_w2_chief_engineer_with_proposal_support_is_personal_career():
    tailoring = _tailor(
        """# Chief Engineer for Mission Architecture

Company: Example Mission Systems
Location: Northern Virginia
Opportunity Type: W-2 job

Public-safe role for chief engineer, systems engineering, MBSE, architecture,
requirements, interfaces, verification, integration, leadership, and proposal
support for customer reviews.
"""
    )

    assert tailoring.primary_angle_id != "chatterguru_business"
    assert tailoring.contact_profile == "personal_career"


def test_w2_business_development_keywords_do_not_select_chatterguru_identity():
    tailoring = _tailor(
        """# Director of Business Development - Defense Systems

Company: Example Defense
Location: Remote
Opportunity Type: W-2 job

Public-safe W-2 leadership role supporting proposal strategy, capture,
consulting-style customer engagement, capability statements, teaming,
subcontract coordination, prime relationships, and technical roadmaps.
"""
    )

    assert tailoring.primary_angle_id != "chatterguru_business"
    assert tailoring.contact_profile == "personal_career"


def test_chatterguru_teaming_opportunity_uses_business_profile():
    tailoring = _tailor(
        """# Public-Safe RF Teaming Lead

Customer: Example Prime
Location: Remote
Vehicle: RFI/RFP
Estimated Value: $150,000
Opportunity Type: RFI/RFP

Public notice seeking subcontract teaming, proposal support, capture help,
capability statement input, radar, RF, EW, space systems, and consulting.
"""
    )

    assert tailoring.primary_angle_id == "chatterguru_business"
    assert tailoring.contact_profile == "chatterguru_business"
    assert any("conflict-of-interest" in note for note in tailoring.human_review_notes)


def test_dsp_modeling_software_adjacent_opportunity_avoids_unsupported_software_claims():
    tailoring = _tailor(
        """# Modeling and Signal Processing Software Engineer

Company: Example Analytics
Location: Remote
Opportunity Type: W-2 job

Public-safe role for DSP, signal processing, MATLAB, Python, C++,
modeling, simulation, data analysis, automation, and prototype tools.
"""
    )

    assert tailoring.primary_angle_id == "dsp_modeling_software"
    assert tailoring.primary_angle == "Engineering Modeling / Simulation / Technical Prototyping"
    assert tailoring.suggested_headline.startswith("Systems Engineer")
    assert tailoring.opening_summary.startswith("Senior systems engineer")
    combined = " ".join(tailoring.capability_themes_to_emphasize + [tailoring.suggested_headline]).lower()
    assert "full-stack" not in combined
    assert "systems engineering" in combined
    assert any("full-stack" in area for area in tailoring.areas_to_deemphasize)


def test_generic_software_role_without_domain_signals_requires_human_review():
    tailoring = _tailor(
        """# Full Stack Software Engineer

Company: Example SaaS
Location: Remote
Opportunity Type: W-2 job

Public posting for full-stack software, web applications, APIs, cloud services,
product features, frontend, backend, and customer workflows.
"""
    )

    assert tailoring.primary_angle_id == "human_review"
    assert tailoring.evidence_strength == "weak"


def test_unrelated_or_weak_evidence_opportunity_requires_human_review():
    tailoring = _tailor(
        """# Customer Success Platform Manager

Company: Example Commercial
Location: Remote
Opportunity Type: W-2 job

Public posting for retail customer success, account renewals, content
marketing, CRM hygiene, and SaaS adoption campaigns.
"""
    )

    assert tailoring.primary_angle_id == "human_review"
    assert tailoring.evidence_strength == "weak"
    assert tailoring.contact_profile == "personal_career"
    assert any("source support" in note or "supported angle" in note for note in tailoring.human_review_notes)


def test_tailoring_engine_can_be_called_directly_without_score():
    opportunity = parse_opportunity_text(
        """# Radar Modeling Role

Company: Example
Opportunity Type: W-2 job

    Radar algorithms, detection, tracking, modeling, and simulation with MATLAB.
""",
        Path("direct.md"),
    )

    tailoring = tailor_opportunity(opportunity, angle_config=ANGLE_CONFIG, evidence_text=MASTER_EVIDENCE)

    assert tailoring.primary_angle_id == "radar_algorithms"
    assert tailoring.suggested_headline


def test_refreshed_aesa_sdr_hfss_and_tooling_anchors_align_with_master_resume():
    master_text = (DEMO_WORKSPACE / "resumes" / "source" / "MASTER_RESUME.md").read_text(
        encoding="utf-8"
    )
    aesa_opp = parse_opportunity_text(
        """# Principal AESA Radar Systems Engineer

Company: Example Defense
Location: Maryland
Opportunity Type: W-2 job

Public-safe role covering AESA phased array, beam steering, beam pattern,
array calibration, G/T, waveform selection, detector performance, and tracker performance.
""",
        Path("fake_aesa.md"),
    )
    sdr_opp = parse_opportunity_text(
        """# Principal RF & SDR Systems Architect

Company: Example EW Systems
Location: Remote
Opportunity Type: W-2 job

Public-safe role covering RF systems, software-defined radio, receiver architecture,
HFSS simulation output analysis, electronic protection, and G/T assessment.
""",
        Path("fake_sdr.md"),
    )

    aesa_tailoring = tailor_opportunity(
        aesa_opp, angle_config=ANGLE_CONFIG, evidence_text=master_text
    )
    sdr_tailoring = tailor_opportunity(
        sdr_opp, angle_config=ANGLE_CONFIG, evidence_text=master_text
    )

    assert aesa_tailoring.primary_angle_id == "radar_algorithms"
    assert aesa_tailoring.evidence_strength == "strong"
    assert any("Apex Sensor Systems" in anchor for anchor in aesa_tailoring.evidence_anchors)
    assert sdr_tailoring.primary_angle_id == "rf_ew_ep"
    assert sdr_tailoring.evidence_strength == "strong"
    assert any("SDR" in anchor for anchor in sdr_tailoring.evidence_anchors)
