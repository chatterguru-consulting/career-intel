from datetime import date
from pathlib import Path
from shutil import copyfile

from career_intel.report import build_report, render_report
from career_intel.score import default_config, parse_opportunity_text, score_opportunity


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPO_ROOT / "examples" / "public_safe_opportunities"


def test_build_report_with_fake_inputs(tmp_path):
    root = tmp_path
    (root / "config").mkdir()
    (root / "data" / "raw" / "job_posts").mkdir(parents=True)
    (root / "data" / "raw" / "contracting_opportunities").mkdir(parents=True)
    (root / "resumes" / "source").mkdir(parents=True)
    (root / "reports").mkdir()
    (root / "PROFILE.md").write_text("Radar systems engineering, RF, SATCOM, SDA, DSP, MBSE", encoding="utf-8")
    (root / "config" / "scoring.yaml").write_text("", encoding="utf-8")
    copyfile(
        REPO_ROOT / "examples" / "demo_workspace" / "config" / "resume_angles.yaml",
        root / "config" / "resume_angles.yaml",
    )
    (root / "resumes" / "source" / "MASTER_RESUME.md").write_text(
        "Radar RF EW SATCOM SDA LEO DSP MATLAB Python MBSE systems engineering ChatterGuru Consulting proposal",
        encoding="utf-8",
    )

    (root / "data" / "raw" / "job_posts" / "fake_job.md").write_text(
        """# Principal RF Space Systems Engineer

Company: Example Space Systems
Location: Remote
Salary: $210,000 - $245,000
Clearance: Top Secret
Opportunity Type: W-2 job

Public posting mentioning RF, SATCOM, SDA, LEO, DSP, Python, MBSE, systems engineering, and leadership.
""",
        encoding="utf-8",
    )
    (root / "data" / "raw" / "contracting_opportunities" / "fake_lead.md").write_text(
        """# EW Proposal Support

Customer: Example Prime
Location: Washington DC
Estimated Value: $125,000
Vehicle: RFI/RFP

Public RFI for proposal, capture, subcontract, RF, EW, radar, and systems engineering support.
""",
        encoding="utf-8",
    )

    report = build_report(root=root, week="2026-W27", generated_date=date(2026, 7, 3))

    assert "Weekly Career & ChatterGuru Opportunity Intelligence" in report
    assert "Principal RF Space Systems Engineer" in report
    assert "EW Proposal Support" in report
    assert "Career Opportunities" in report
    assert "ChatterGuru Business Opportunities" in report
    assert "Manual Pilot Calibration" in report
    assert "Input Quality / Review Queue" in report
    assert "**Resume Tailoring**" in report
    assert "Commute / lifestyle fit:" in report
    assert "| Commute / Lifestyle Fit |" in report
    assert "- Primary resume angle:" in report
    assert "- Contact profile:" in report
    assert (root / "reports" / "weekly_report.md").exists()


def test_public_safe_fixtures_generate_formatted_report(tmp_path):
    root = tmp_path
    job_dir = root / "data" / "raw" / "job_posts"
    contracting_dir = root / "data" / "raw" / "contracting_opportunities"
    job_dir.mkdir(parents=True)
    contracting_dir.mkdir(parents=True)
    (root / "resumes" / "source").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "reports").mkdir()
    (root / "PROFILE.md").write_text("Radar RF EW SATCOM SDA DSP MBSE systems engineering", encoding="utf-8")
    (root / "config" / "scoring.yaml").write_text("", encoding="utf-8")
    copyfile(
        REPO_ROOT / "examples" / "demo_workspace" / "config" / "resume_angles.yaml",
        root / "config" / "resume_angles.yaml",
    )
    (root / "resumes" / "source" / "MASTER_RESUME.md").write_text(
        "Radar RF EW SATCOM SDA LEO DSP MATLAB Python MBSE systems engineering ChatterGuru Consulting proposal",
        encoding="utf-8",
    )

    copyfile(FIXTURE_ROOT / "job_posts" / "fake_radar_satcom_role.md", job_dir / "fake_radar_satcom_role.md")
    copyfile(
        FIXTURE_ROOT / "contracting_opportunities" / "fake_teaming_lead.md",
        contracting_dir / "fake_teaming_lead.md",
    )

    report = build_report(root=root, week="2026-W27", generated_date=date(2026, 7, 3))

    assert "Opportunities reviewed: 2 total, 1 career, 1 ChatterGuru business" in report
    assert "Principal Radar RF SATCOM Systems Engineer" in report
    assert "Public-Safe RF EW Teaming Lead" in report
    assert "## Career Opportunities" in report
    assert "## ChatterGuru Business Opportunities" in report
    assert "## Manual Pilot Calibration" in report
    assert "## Opportunity Details" in report
    assert "| Score Dimension | Score |" in report
    assert "| Commute / Lifestyle Fit |" in report
    assert "- Preference rationale:" in report
    assert "- Recommended action:" in report
    assert "- Source path:" in report
    assert "- Opening positioning summary:" in report
    assert "- Evidence anchors:" in report
    assert "- Human-review notes:" in report
    assert "fake_radar_satcom_role.md" in report
    assert "fake_teaming_lead.md" in report


def test_w2_business_development_keywords_stay_in_career_section():
    text = """# W-2 Chief Engineer Business Development Role

Company: Example Defense Systems
Location: Germantown, Maryland
Remote: Hybrid
Salary: $260,000
Clearance: Secret
Opportunity Type: W-2 job

Public-safe role mentioning proposal, capture, business development, teaming,
consulting, capability statement support, radar, RF, MBSE, and systems engineering.
"""
    opportunity = parse_opportunity_text(text, Path("fake_w2_bd.md"))
    scored = score_opportunity(opportunity, default_config())
    report = render_report([scored], week="2026-W27", generated_date=date(2026, 7, 5))

    career_section = report.split("## Career Opportunities", 1)[1].split("## ChatterGuru Business Opportunities", 1)[0]
    business_section = report.split("## ChatterGuru Business Opportunities", 1)[1].split("## Opportunity Details", 1)[0]

    assert "W-2 Chief Engineer Business Development Role" in career_section
    assert "W-2 Chief Engineer Business Development Role" not in business_section


def test_best_regional_ignores_body_text_false_positive():
    text = """# DC Power Hardware Engineer

Company: Example Hardware
Location: Seattle, Washington
Remote: Onsite
Salary: $260,000
Clearance: Secret
Opportunity Type: W-2 job

Public-safe role mentioning DC power, a Virginia customer, a Maryland office,
radar, RF, MBSE, and systems engineering.
"""
    opportunity = parse_opportunity_text(text, Path("fake_false_regional.md"))
    scored = score_opportunity(opportunity, default_config())
    report = render_report([scored], week="2026-W27", generated_date=date(2026, 7, 5))

    assert "- Best DC/MD/VA fit: None found" in report


def test_report_includes_manual_pilot_capture_fields():
    text = """# Senior Radar Systems Engineer

Title: Senior Radar Systems Engineer
Company: Example Defense Systems
Location: Germantown, Maryland
Remote: Hybrid
Salary: $240,000 - $280,000
Clearance: Secret
Opportunity Type: W-2 job

Source URL: https://example.com/jobs/radar-123
Saved Date: 2026-07-05
Posted Date: 2026-07-01
Deadline: 2026-08-01
Contact: Public recruiting contact
Conflict Review: Needs review
Human Decision: Apply now
Human Fit Notes: Strong radar and systems fit; review management and role scope.
Employer Quality Review: Positive public employee feedback, needs deeper human review.
Employer Review Source: Human-saved public review summary

Public-safe role mentioning radar, RF, MBSE, systems engineering, modeling, and simulation.
"""
    opportunity = parse_opportunity_text(text, Path("fake_manual_capture.md"))
    scored = score_opportunity(opportunity, default_config())
    report = render_report([scored], week="2026-W27", generated_date=date(2026, 7, 5))

    assert "- Source URL: https://example.com/jobs/radar-123" in report
    assert "- Human decision: Apply now" in report
    assert "- Employer quality review: Positive public employee feedback, needs deeper human review." in report
    assert "| Example Defense Systems / Senior Radar Systems Engineer |" in report
    assert "| match |" in report or "| mismatch |" in report
    assert "- Pilot validation status:" in report
    assert "- Machine/human agreement:" in report
    assert "- Compensation assessment:" in report
    assert "- Technical assessment:" in report
    assert "- Hard requirement signals:" in report
    assert "- Potential hard gaps:" in report


def test_report_surfaces_calibration_mismatch_and_validation_queue():
    text = """# Expired Deadline Role

Title: Expired Deadline Role
Company: Example Defense Systems
Location: Germantown, Maryland
Remote: Hybrid
Salary: $240,000 - $280,000
Clearance: Secret
Opportunity Type: W-2 job
Source URL: https://example.com/jobs/radar-456
Saved Date: 2026-07-05
Deadline: 2026-07-01
Conflict Review: Needs review
Human Decision: skip
Employer Quality Review: Mixed public employee feedback, needs review.

Public-safe role mentioning radar, RF, MBSE, systems engineering, modeling, and simulation.
"""
    opportunity = parse_opportunity_text(text, Path("fake_mismatch.md"))
    scored = score_opportunity(opportunity, default_config())
    scored.recommended_action = "apply now"

    report = render_report([scored], week="2026-W27", generated_date=date(2026, 7, 5))

    assert "- Machine/human mismatches: 1" in report
    assert "- Conflict reviews needing attention: 1" in report
    assert "- Expired deadlines: 1" in report
    assert "| skip | mismatch |" in report
    assert "Deadline has passed" in report
    assert "Machine action `apply now` differs from human decision `skip`." in report


def test_report_does_not_count_invalid_human_decision_as_mismatch():
    text = """# Invalid Human Decision Role

Title: Invalid Human Decision Role
Company: Example Defense Systems
Location: Germantown, Maryland
Remote: Hybrid
Salary: $240,000 - $280,000
Clearance: Secret
Opportunity Type: W-2 job
Source URL: https://example.com/jobs/radar-789
Saved Date: 2026-07-05
Conflict Review: No conflict
Human Decision: maybe
Employer Quality Review: Positive public employee feedback, needs review.

Public-safe role mentioning radar, RF, MBSE, systems engineering, modeling, and simulation.
"""
    opportunity = parse_opportunity_text(text, Path("fake_invalid_decision.md"))
    scored = score_opportunity(opportunity, default_config())
    scored.recommended_action = "apply now"

    report = render_report([scored], week="2026-W27", generated_date=date(2026, 7, 5))

    assert "- Opportunities awaiting human decision: 1" in report
    assert "- Machine/human mismatches: 0" in report
    assert "| maybe | not reviewed |" in report
    assert "Machine action `apply now` differs from human decision `maybe`." not in report
