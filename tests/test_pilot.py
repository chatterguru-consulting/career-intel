from datetime import date
from pathlib import Path

from career_intel.cli import main
from career_intel.pilot import calibration_result, format_validation_results, validate_manual_captures, validate_opportunity_capture
from career_intel.score import default_config, parse_opportunity_text, score_opportunity


def _opportunity(extra_fields: str = "", body: str = "Public-safe role text."):
    text = f"""# Senior Radar Systems Engineer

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
Conflict Review: No conflict
Human Decision: apply now
Employer Quality Review: Positive public employee feedback, needs deeper human review.
{extra_fields}

{body}
"""
    return parse_opportunity_text(text, Path("fake_manual_capture.md"))


def test_manual_capture_fields_are_parsed_and_validated():
    opportunity = _opportunity(
        """Contact: Public recruiting contact
Human Fit Notes: Strong radar and systems fit.
Employer Review Source: Human-saved public review summary
Custom Calibration Field: Keep this arbitrary public-safe note."""
    )

    result = validate_opportunity_capture(opportunity, today=date(2026, 7, 5))

    assert opportunity.fields["source_url"] == "https://example.com/jobs/radar-123"
    assert opportunity.fields["human_decision"] == "apply now"
    assert opportunity.fields["employer_quality_review"].startswith("Positive public")
    assert opportunity.fields["custom_calibration_field"] == "Keep this arbitrary public-safe note."
    assert result.status == "ok"
    assert result.error_count == 0
    assert result.warning_count == 0


def test_validation_flags_invalid_url_and_invalid_date():
    opportunity = _opportunity(
        """Source URL: example.com/jobs/radar-123
Saved Date: 07/05/2026"""
    )

    result = validate_opportunity_capture(opportunity, today=date(2026, 7, 5))
    codes = {issue.code for issue in result.issues}

    assert result.status == "error"
    assert "invalid_source_url" in codes
    assert "invalid_saved_date" in codes


def test_validation_flags_expired_deadline():
    opportunity = _opportunity("Deadline: 2026-07-01")

    result = validate_opportunity_capture(opportunity, today=date(2026, 7, 5))
    codes = {issue.code for issue in result.issues}

    assert result.status == "warning"
    assert "expired_deadline" in codes


def test_validation_flags_missing_and_possible_conflict_review():
    missing = parse_opportunity_text(
        """# Public-Safe Role

Company: Example
Location: Germantown, Maryland
Remote: Hybrid
Opportunity Type: W-2 job
Source URL: https://example.com/job
Saved Date: 2026-07-05
Human Decision: review
""",
        Path("missing_conflict.md"),
    )
    possible = _opportunity("Conflict Review: Possible conflict - needs review")

    missing_codes = {issue.code for issue in validate_opportunity_capture(missing, today=date(2026, 7, 5)).issues}
    possible_codes = {issue.code for issue in validate_opportunity_capture(possible, today=date(2026, 7, 5)).issues}

    assert "missing_conflict_review" in missing_codes
    assert "conflict_review_needs_attention" in possible_codes


def test_calibration_agreement_match_and_mismatch():
    match = score_opportunity(_opportunity("Human Decision: tailor resume"), default_config())
    mismatch = score_opportunity(_opportunity("Human Decision: skip"), default_config())

    match.recommended_action = "tailor resume"
    mismatch.recommended_action = "apply now"

    assert calibration_result(match).agreement == "match"
    assert calibration_result(mismatch).agreement == "mismatch"


def test_invalid_human_decision_is_not_a_calibration_mismatch():
    invalid = score_opportunity(_opportunity("Human Decision: maybe"), default_config())
    invalid.recommended_action = "apply now"

    validation_codes = {issue.code for issue in validate_opportunity_capture(invalid.opportunity).issues}
    calibration = calibration_result(invalid)

    assert "unknown_human_decision" in validation_codes
    assert calibration.human_decision == "maybe"
    assert calibration.agreement == "not reviewed"


def test_folder_default_type_requires_explicit_capture_type(tmp_path):
    job_dir = tmp_path / "data" / "raw" / "job_posts"
    job_dir.mkdir(parents=True)
    (tmp_path / "data" / "raw" / "contracting_opportunities").mkdir(parents=True)
    (job_dir / "fake_missing_type.md").write_text(
        """# Typed By Folder Only

Company: Example
Location: Germantown, Maryland
Remote: Hybrid
Source URL: https://example.com/job
Saved Date: 2026-07-05
Conflict Review: No conflict
Human Decision: review

Public-safe role text.
""",
        encoding="utf-8",
    )

    results = validate_manual_captures(tmp_path, today=date(2026, 7, 5))
    codes = {issue.code for issue in results[0].issues}

    assert results[0].status == "warning"
    assert "missing_explicit_opportunity_type" in codes


def test_source_name_is_not_treated_as_invalid_source_url():
    source_name_only = parse_opportunity_text(
        """# Source Name Only

Company: Example
Location: Germantown, Maryland
Remote: Hybrid
Opportunity Type: W-2 job
Source: LinkedIn
Saved Date: 2026-07-05
Conflict Review: No conflict
Human Decision: review

Public-safe role text.
""",
        Path("source_name_only.md"),
    )
    source_url = parse_opportunity_text(
        """# Source URL

Company: Example
Location: Germantown, Maryland
Remote: Hybrid
Opportunity Type: W-2 job
Source URL: https://example.com/job
Saved Date: 2026-07-05
Conflict Review: No conflict
Human Decision: review

Public-safe role text.
""",
        Path("source_url.md"),
    )

    name_only_codes = {issue.code for issue in validate_opportunity_capture(source_name_only).issues}
    url_codes = {issue.code for issue in validate_opportunity_capture(source_url).issues}

    assert source_name_only.fields["source_name"] == "LinkedIn"
    assert "source_url" not in source_name_only.fields
    assert "invalid_source_url" not in name_only_codes
    assert "missing_source_url" in name_only_codes
    assert source_url.fields["source_url"] == "https://example.com/job"
    assert "invalid_source_url" not in url_codes


def test_validate_manual_captures_returns_structured_results_and_lines(tmp_path):
    job_dir = tmp_path / "data" / "raw" / "job_posts"
    job_dir.mkdir(parents=True)
    (tmp_path / "data" / "raw" / "contracting_opportunities").mkdir(parents=True)
    (job_dir / "fake_sparse.md").write_text(
        """# Sparse Public Opportunity

Company: Example
Location: Unknown
Opportunity Type: W-2 job

Public-safe role text.
""",
        encoding="utf-8",
    )

    results = validate_manual_captures(tmp_path, today=date(2026, 7, 5))
    lines = format_validation_results(results)

    assert len(results) == 1
    assert results[0].warning_count > 0
    assert any("fake_sparse.md" in line for line in lines)
    assert any("missing_source_url" in line for line in lines)


def test_validate_captures_cli_is_validation_only(tmp_path, monkeypatch):
    job_dir = tmp_path / "data" / "raw" / "job_posts"
    job_dir.mkdir(parents=True)
    (tmp_path / "data" / "raw" / "contracting_opportunities").mkdir(parents=True)
    (job_dir / "fake_valid.md").write_text(
        """# Valid Public Opportunity

Company: Example
Location: Germantown, Maryland
Remote: Hybrid
Opportunity Type: W-2 job
Source URL: https://example.com/job
Saved Date: 2026-07-05
Conflict Review: No conflict
Human Decision: review

Public-safe role text.
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["career_intel.cli", "--root", str(tmp_path), "--validate-captures"],
    )

    exit_code = main()

    assert exit_code == 0
    assert not (tmp_path / "reports" / "weekly_report.md").exists()
