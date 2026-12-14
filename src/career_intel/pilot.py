"""Manual opportunity pilot helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, List, Sequence

from .models import Opportunity, ScoredOpportunity
from .score import parse_opportunity_file


CORE_CAPTURE_FIELDS = ["source_url", "saved_date", "conflict_review"]
OPTIONAL_CAPTURE_FIELDS = [
    "posted_date",
    "deadline",
    "contact",
    "human_decision",
    "human_fit_notes",
    "employer_quality_review",
    "employer_review_source",
]
VALID_HUMAN_DECISIONS = {
    "apply now",
    "tailor resume",
    "network first",
    "save for later",
    "skip",
    "chatterguru lead",
    "review",
}


@dataclass
class ValidationIssue:
    severity: str
    code: str
    field: str
    message: str


@dataclass
class OpportunityValidationResult:
    source_path: Path
    issues: List[ValidationIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")

    @property
    def info_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "info")

    @property
    def status(self) -> str:
        if self.error_count:
            return "error"
        if self.warning_count:
            return "warning"
        return "ok"


@dataclass
class PilotCalibrationResult:
    machine_action: str
    human_decision: str
    agreement: str


def validate_opportunity_capture(
    opportunity: Opportunity,
    today: date | None = None,
) -> OpportunityValidationResult:
    """Validate one manually saved opportunity capture without fetching URLs."""
    current_date = today or date.today()
    result = OpportunityValidationResult(source_path=opportunity.source_path)

    if opportunity.company == "Unknown":
        _add(result, "error", "missing_company", "company", "Company is missing or could not be parsed.")
    if opportunity.location == "Unknown":
        _add(
            result,
            "warning",
            "missing_location",
            "location",
            "Location is missing or ambiguous; commute/lifestyle scoring will need human review.",
        )
    if opportunity.opportunity_type == "unknown":
        _add(
            result,
            "warning",
            "missing_opportunity_type",
            "opportunity_type",
            "Opportunity Type is missing; career-vs-ChatterGuru sectioning may need human review.",
        )
    if not _has_explicit_opportunity_type(opportunity):
        _add(
            result,
            "warning",
            "missing_explicit_opportunity_type",
            "opportunity_type",
            "Opportunity Type or Vehicle is not explicit; inferred folder default should be confirmed.",
        )
    if opportunity.remote_status == "unknown":
        _add(result, "warning", "missing_work_model", "remote", "Remote/work-model field is missing or ambiguous.")

    _validate_core_fields(opportunity, result)
    _validate_dates(opportunity, result, current_date)
    _validate_human_decision(opportunity, result)

    if not opportunity.fields.get("employer_quality_review"):
        _add(
            result,
            "info",
            "missing_employer_quality_review",
            "employer_quality_review",
            "Employer Quality Review is optional but useful for pilot calibration.",
        )
    return result


def calibration_result(item: ScoredOpportunity) -> PilotCalibrationResult:
    """Compare machine action with optional human pilot decision."""
    human = item.opportunity.fields.get("human_decision", "").strip()
    if not human:
        return PilotCalibrationResult(
            machine_action=item.recommended_action,
            human_decision="Not reviewed",
            agreement="not reviewed",
        )
    machine_normalized = normalize_decision(item.recommended_action)
    human_normalized = normalize_decision(human)
    if human_normalized not in VALID_HUMAN_DECISIONS:
        return PilotCalibrationResult(
            machine_action=item.recommended_action,
            human_decision=human,
            agreement="not reviewed",
        )
    agreement = "match" if machine_normalized == human_normalized else "mismatch"
    return PilotCalibrationResult(machine_action=item.recommended_action, human_decision=human, agreement=agreement)


def normalize_decision(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", value.strip().lower()).strip()
    return normalized


def validate_manual_captures(root: Path, today: date | None = None) -> List[OpportunityValidationResult]:
    """Validate ignored local manual captures without fetching external sources."""
    return [validate_opportunity_capture(opportunity, today=today) for opportunity in _load_manual_captures(root)]


def format_validation_results(results: Sequence[OpportunityValidationResult]) -> List[str]:
    """Format validation results for CLI output."""
    if not results:
        return ["No local manual opportunity captures found in data/raw/job_posts or data/raw/contracting_opportunities."]

    lines: List[str] = []
    for result in results:
        lines.append(f"{result.source_path.as_posix()}: {result.status}")
        if result.issues:
            for issue in result.issues:
                lines.append(f"- [{issue.severity}] {issue.code}: {issue.message}")
        else:
            lines.append("- [info] capture_ok: Capture has the recommended pilot metadata fields.")
    totals = validation_totals(results)
    lines.append(
        "Totals: {files} files, {errors} errors, {warnings} warnings, {info} info".format(
            files=totals["files"],
            errors=totals["errors"],
            warnings=totals["warnings"],
            info=totals["info"],
        )
    )
    return lines


def validation_totals(results: Sequence[OpportunityValidationResult]) -> dict[str, int]:
    return {
        "files": len(results),
        "errors": sum(result.error_count for result in results),
        "warnings": sum(result.warning_count for result in results),
        "info": sum(result.info_count for result in results),
    }


def has_validation_errors(results: Sequence[OpportunityValidationResult]) -> bool:
    return any(result.error_count for result in results)


def _validate_core_fields(opportunity: Opportunity, result: OpportunityValidationResult) -> None:
    source_url = opportunity.fields.get("source_url", "").strip()
    if not source_url:
        _add(result, "warning", "missing_source_url", "source_url", "Source URL is recommended for pilot traceability.")
    elif not _valid_url(source_url):
        _add(result, "error", "invalid_source_url", "source_url", "Source URL must start with http:// or https://.")

    if not opportunity.fields.get("saved_date", "").strip():
        _add(result, "warning", "missing_saved_date", "saved_date", "Saved Date is recommended for pilot tracking.")

    conflict = opportunity.fields.get("conflict_review", "").strip()
    if not conflict:
        _add(result, "warning", "missing_conflict_review", "conflict_review", "Conflict Review is required for human review.")
    elif _conflict_needs_attention(conflict):
        _add(
            result,
            "warning",
            "conflict_review_needs_attention",
            "conflict_review",
            f"Conflict Review needs attention: {conflict}.",
        )


def _validate_dates(opportunity: Opportunity, result: OpportunityValidationResult, today: date) -> None:
    for field_name in ["saved_date", "posted_date", "deadline"]:
        value = opportunity.fields.get(field_name, "").strip()
        if not value:
            continue
        parsed = _parse_iso_date(value)
        if parsed is None:
            _add(result, "error", f"invalid_{field_name}", field_name, f"{_field_label(field_name)} must use YYYY-MM-DD format.")
            continue
        if field_name == "deadline" and parsed < today:
            _add(result, "warning", "expired_deadline", "deadline", f"Deadline has passed: {value}.")


def _validate_human_decision(opportunity: Opportunity, result: OpportunityValidationResult) -> None:
    decision = opportunity.fields.get("human_decision", "").strip()
    if not decision:
        _add(
            result,
            "info",
            "awaiting_human_decision",
            "human_decision",
            "Human Decision is not yet recorded for pilot calibration.",
        )
        return
    normalized = normalize_decision(decision)
    if normalized not in VALID_HUMAN_DECISIONS:
        _add(
            result,
            "warning",
            "unknown_human_decision",
            "human_decision",
            "Human Decision should be one of: apply now, tailor resume, network first, save for later, skip, ChatterGuru lead, review.",
        )


def _load_manual_captures(root: Path) -> Iterable[Opportunity]:
    root = Path(root)
    job_dir = root / "data" / "raw" / "job_posts"
    contracting_dir = root / "data" / "raw" / "contracting_opportunities"
    for path in sorted(job_dir.glob("*.md")):
        yield parse_opportunity_file(path, default_type="W-2 job")
    for path in sorted(contracting_dir.glob("*.md")):
        yield parse_opportunity_file(path, default_type="prime subcontracting lead")


def _add(result: OpportunityValidationResult, severity: str, code: str, field_name: str, message: str) -> None:
    result.issues.append(ValidationIssue(severity=severity, code=code, field=field_name, message=message))


def _has_explicit_opportunity_type(opportunity: Opportunity) -> bool:
    return bool(opportunity.fields.get("opportunity_type") or opportunity.fields.get("vehicle"))


def _valid_url(value: str) -> bool:
    return bool(re.match(r"^https?://[^\s]+$", value.strip()))


def _parse_iso_date(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _conflict_needs_attention(value: str) -> bool:
    normalized = value.strip().lower()
    safe_values = {"no conflict", "none", "cleared", "reviewed", "reviewed - no conflict", "n/a", "not applicable"}
    if normalized in safe_values:
        return False
    return any(term in normalized for term in ["review", "possible", "conflict", "needs", "unknown"])


def _field_label(field_name: str) -> str:
    return field_name.replace("_", " ").title()
