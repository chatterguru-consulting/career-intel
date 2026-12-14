"""Local discovery-feedback sidecars and calibration.

This module intentionally performs no network access. Feedback records live in
ignored local JSON sidecars under ``data/discovery/feedback/`` and stay separate
from discovery candidate lifecycle state.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .company_sources import CompanySourceRegistryError, load_company_career_source_registry
from .discovery import CANDIDATE_ID_RE, DiscoveryCandidate, DiscoveryQueue, DiscoveryQueueError
from .discovery_relevance import (
    DiscoveryRelevanceResult,
    REVIEW_BANDS,
    triage_discovery_candidate,
)
from .lanes import (
    CANONICAL_OPPORTUNITY_LANES,
    CANONICAL_REASON_TAGS,
    is_valid_opportunity_lane,
    normalize_opportunity_lane,
    normalize_reason_tag,
)
from .text_helpers import (
    utc_iso_seconds as _now_iso,
)
from .workspace_config import workspace_career_preferences, workspace_discovery_relevance


DISCOVERY_FEEDBACK_SCHEMA_VERSION = "1"
ABSENT_FEEDBACK_REVISION = "absent"

FEEDBACK_JUDGMENTS = {"good_match", "maybe", "not_relevant"}
OPPORTUNITY_LANES = set(CANONICAL_OPPORTUNITY_LANES)
REASON_TAGS = list(CANONICAL_REASON_TAGS)

ATTENTION_POSITIVE_BANDS = {"strong_match", "possible_match", "stretch_match"}
ATTENTION_NEGATIVE_BANDS = {"low_priority", "insufficient_data"}

FEEDBACK_FIELDS = [
    "schema_version",
    "candidate_id",
    "judgment",
    "opportunity_lane",
    "reason_tags",
    "notes",
    "predicted_band_at_review",
    "relevance_score_at_review",
    "created_at",
    "updated_at",
]


class DiscoveryFeedbackError(RuntimeError):
    """Controlled feedback/calibration failure surfaced without stack traces."""


@dataclass
class DiscoveryFeedbackRecord:
    schema_version: str = DISCOVERY_FEEDBACK_SCHEMA_VERSION
    candidate_id: str = ""
    judgment: str = ""
    opportunity_lane: str = ""
    reason_tags: list[str] = field(default_factory=list)
    notes: str = ""
    predicted_band_at_review: str = ""
    relevance_score_at_review: float = 0.0
    created_at: str = ""
    updated_at: str = ""
    extra_fields: dict[str, Any] = field(default_factory=dict)


@dataclass
class DiscoveryFeedbackValidationIssue:
    severity: str
    code: str
    field: str
    message: str


@dataclass
class DiscoveryFeedbackValidationResult:
    candidate_id: str = ""
    source_path: Path | None = None
    issues: list[DiscoveryFeedbackValidationIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")

    @property
    def status(self) -> str:
        if self.error_count:
            return "error"
        if self.warning_count:
            return "warning"
        return "ok"


@dataclass
class DiscoveryCalibrationRow:
    candidate_id: str
    company: str
    title: str
    human_judgment: str
    opportunity_lane: str
    reason_tags: list[str]
    predicted_band_at_review: str
    relevance_score_at_review: float
    current_band: str
    current_relevance_score: float
    outcome: str


@dataclass
class DiscoveryFeedbackSampleRow:
    candidate_id: str
    band: str
    relevance: float
    company: str
    title: str
    location: str
    work_model: str
    why: str
    reviewed: bool = False


@dataclass
class DiscoveryFeedbackSampleResult:
    inbox_count: int
    population_count: int
    eligible_count: int
    reviewed_count: int
    pending_count: int
    limit: int
    rows: list[DiscoveryFeedbackSampleRow] = field(default_factory=list)
    band_filters: list[str] = field(default_factory=list)
    include_reviewed: bool = False
    warnings: list[str] = field(default_factory=list)
    output_path: Path | None = None

    @property
    def counts_by_band(self) -> dict[str, int]:
        return dict(_ordered_counts((row.band for row in self.rows), order=REVIEW_BANDS))


@dataclass
class DiscoveryFeedbackProgressCount:
    label: str
    total: int = 0
    reviewed: int = 0
    pending: int = 0


@dataclass
class DiscoveryFeedbackProgressResult:
    inbox_count: int
    reviewed_count: int
    pending_count: int
    total_feedback_records: int
    valid_feedback_records: int
    invalid_feedback_records: int
    orphan_feedback_records: int
    band_counts: list[DiscoveryFeedbackProgressCount] = field(default_factory=list)
    company_counts: list[DiscoveryFeedbackProgressCount] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class DiscoveryCalibrationResult:
    total_feedback_records: int
    evaluated_records: int
    orphan_feedback_records: int
    rows: list[DiscoveryCalibrationRow] = field(default_factory=list)
    output_path: Path | None = None

    @property
    def counts_by_judgment(self) -> dict[str, int]:
        return dict(_ordered_counts(row.human_judgment for row in self.rows))

    @property
    def counts_by_lane(self) -> dict[str, int]:
        return dict(_ordered_counts(row.opportunity_lane for row in self.rows))

    @property
    def counts_by_current_band(self) -> dict[str, int]:
        order = ["strong_match", "possible_match", "stretch_match", "low_priority", "insufficient_data"]
        return dict(_ordered_counts((row.current_band for row in self.rows), order=order))

    @property
    def reason_tag_counts(self) -> dict[str, int]:
        tags: list[str] = []
        for row in self.rows:
            tags.extend(row.reason_tags)
        return dict(_ordered_counts(tags, order=REASON_TAGS))

    @property
    def true_positive_count(self) -> int:
        return _outcome_count(self.rows, "true_positive")

    @property
    def false_positive_count(self) -> int:
        return _outcome_count(self.rows, "false_positive")

    @property
    def true_negative_count(self) -> int:
        return _outcome_count(self.rows, "true_negative")

    @property
    def false_negative_count(self) -> int:
        return _outcome_count(self.rows, "false_negative")

    @property
    def maybe_excluded_count(self) -> int:
        return _outcome_count(self.rows, "maybe_excluded")

    @property
    def agreement_count(self) -> int:
        return self.true_positive_count + self.true_negative_count

    @property
    def disagreement_count(self) -> int:
        return self.false_positive_count + self.false_negative_count

    @property
    def precision(self) -> float | None:
        denominator = self.true_positive_count + self.false_positive_count
        if denominator == 0:
            return None
        return self.true_positive_count / denominator

    @property
    def recall(self) -> float | None:
        denominator = self.true_positive_count + self.false_negative_count
        if denominator == 0:
            return None
        return self.true_positive_count / denominator

    @property
    def disagreement_rows(self) -> list[DiscoveryCalibrationRow]:
        return [
            row
            for row in sorted(self.rows, key=_calibration_row_sort_key)
            if row.outcome in {"false_positive", "false_negative"}
        ]


def set_discovery_feedback(
    root: Path,
    candidate_id: str,
    *,
    judgment: str,
    opportunity_lane: str,
    reason_tags: Sequence[str] | None = None,
    notes: str | None = None,
    now: datetime | None = None,
    expected_revision: str | None = None,
) -> DiscoveryFeedbackRecord:
    """Create or update one local feedback sidecar without touching queue state."""
    root = Path(root)
    _require_safe_candidate_id(candidate_id)
    _require_controlled_value("judgment", judgment, FEEDBACK_JUDGMENTS)
    normalized_lane = normalize_opportunity_lane(opportunity_lane)
    _require_controlled_value("opportunity_lane", normalized_lane, OPPORTUNITY_LANES)
    normalized_reasons = _normalize_reason_tags(reason_tags or [])

    queue = DiscoveryQueue(root)
    candidate = queue.get_candidate(candidate_id)
    relevance = _triage_for_feedback(root, candidate)
    timestamp = _now_iso(now)

    existing = None
    path = feedback_record_path(root, candidate_id)
    if path.exists():
        existing = load_feedback_record(path)

    record = DiscoveryFeedbackRecord(
        candidate_id=candidate_id,
        judgment=judgment,
        opportunity_lane=normalized_lane,
        reason_tags=normalized_reasons,
        notes=(existing.notes if notes is None and existing else notes or ""),
        predicted_band_at_review=relevance.band,
        relevance_score_at_review=float(relevance.relevance),
        created_at=existing.created_at if existing else timestamp,
        updated_at=timestamp,
        extra_fields=dict(existing.extra_fields) if existing else {},
    )
    save_feedback_record(root, record, expected_revision=expected_revision)
    return record


def get_discovery_feedback(root: Path, candidate_id: str) -> DiscoveryFeedbackRecord:
    _require_safe_candidate_id(candidate_id)
    path = feedback_record_path(root, candidate_id)
    if not path.exists():
        raise DiscoveryFeedbackError(f"Feedback record not found: {candidate_id}")
    return load_feedback_record(path)


def list_discovery_feedback(root: Path) -> list[DiscoveryFeedbackRecord]:
    return [load_feedback_record(path) for path in feedback_record_paths(root)]


def build_discovery_feedback_sample(
    root: Path,
    *,
    limit: int = 20,
    bands: Sequence[str] | None = None,
    include_reviewed: bool = False,
) -> DiscoveryFeedbackSampleResult:
    """Build a deterministic, read-only feedback labeling worklist."""
    root = Path(root)
    sample_limit = _validate_positive_limit(limit)
    band_filters = _normalize_band_filters(bands or [])
    population = _feedback_population(root)
    filtered = [row for row in population.rows if not band_filters or row.band in band_filters]
    reviewed_count = sum(1 for row in filtered if row.reviewed)
    pending_count = len(filtered) - reviewed_count
    eligible = filtered if include_reviewed else [row for row in filtered if not row.reviewed]
    selected = _balanced_sample_rows(eligible, sample_limit)
    return DiscoveryFeedbackSampleResult(
        inbox_count=len(population.rows),
        population_count=len(filtered),
        eligible_count=len(eligible),
        reviewed_count=reviewed_count,
        pending_count=pending_count,
        limit=sample_limit,
        rows=selected,
        band_filters=band_filters,
        include_reviewed=include_reviewed,
        warnings=population.warnings,
    )


def build_discovery_feedback_progress(root: Path) -> DiscoveryFeedbackProgressResult:
    """Report feedback coverage over the current ignored discovery inbox."""
    root = Path(root)
    population = _feedback_population(root)
    band_counts = _progress_counts(population.rows, lambda row: row.band, order=REVIEW_BANDS)
    company_counts = _progress_counts(population.rows, lambda row: row.company)
    return DiscoveryFeedbackProgressResult(
        inbox_count=len(population.rows),
        reviewed_count=sum(1 for row in population.rows if row.reviewed),
        pending_count=sum(1 for row in population.rows if not row.reviewed),
        total_feedback_records=population.total_feedback_records,
        valid_feedback_records=population.valid_feedback_records,
        invalid_feedback_records=population.invalid_feedback_records,
        orphan_feedback_records=population.orphan_feedback_records,
        band_counts=band_counts,
        company_counts=company_counts,
        warnings=population.warnings,
    )


def save_feedback_record(
    root: Path,
    record: DiscoveryFeedbackRecord,
    *,
    expected_revision: str | None = None,
) -> Path:
    result = validate_feedback_record(record, root=Path(root))
    if result.error_count:
        raise DiscoveryFeedbackError(_format_feedback_validation_errors(result))
    path = feedback_record_path(root, record.candidate_id)
    if expected_revision is not None:
        current_revision = feedback_record_revision(path)
        if current_revision != expected_revision:
            raise DiscoveryFeedbackError(
                "Feedback changed after the page loaded. Refresh the Review Inbox before saving."
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(feedback_record_to_dict(record), indent=2, ensure_ascii=False)
    temp_path.write_text(payload + "\n", encoding="utf-8")
    temp_path.replace(path)
    return path


def feedback_record_revision(path: Path) -> str:
    """Return a content revision without exposing feedback or relying on timestamps."""
    path = Path(path)
    try:
        payload = path.read_bytes()
    except FileNotFoundError:
        return ABSENT_FEEDBACK_REVISION
    except OSError as exc:
        raise DiscoveryFeedbackError(f"Could not read discovery feedback JSON: {path}") from exc
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def load_feedback_record(path: Path) -> DiscoveryFeedbackRecord:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DiscoveryFeedbackError(f"Malformed discovery feedback JSON: {path}") from exc
    except OSError as exc:
        raise DiscoveryFeedbackError(f"Could not read discovery feedback JSON: {path}") from exc
    record = feedback_record_from_dict(data)
    result = validate_feedback_record(record, source_path=path, physical_candidate_id=path.stem)
    if result.error_count:
        raise DiscoveryFeedbackError(_format_feedback_validation_errors(result))
    return record


def feedback_record_to_dict(record: DiscoveryFeedbackRecord) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for field_name in FEEDBACK_FIELDS:
        data[field_name] = getattr(record, field_name)
    for key in sorted(record.extra_fields):
        if key not in data:
            data[key] = record.extra_fields[key]
    return data


def feedback_record_from_dict(data: Mapping[str, Any]) -> DiscoveryFeedbackRecord:
    if not isinstance(data, Mapping):
        raise DiscoveryFeedbackError("Discovery feedback JSON must be an object.")
    known: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for key, value in data.items():
        if key in FEEDBACK_FIELDS:
            known[key] = value
        else:
            extra[str(key)] = value
    for key, value in list(known.items()):
        if key == "reason_tags":
            if isinstance(value, list):
                known[key] = [normalize_reason_tag(str(item)) for item in value]
            elif value in (None, ""):
                known[key] = []
            else:
                known[key] = [normalize_reason_tag(str(value))]
        elif key == "opportunity_lane":
            known[key] = normalize_opportunity_lane("" if value is None else str(value))
        elif key == "relevance_score_at_review":
            try:
                known[key] = float(value)
            except (TypeError, ValueError):
                known[key] = value
        elif value is None:
            known[key] = ""
        else:
            known[key] = str(value)
    record = DiscoveryFeedbackRecord(**known)
    record.extra_fields = extra
    return record


def validate_feedback_records(root: Path) -> list[DiscoveryFeedbackValidationResult]:
    root = Path(root)
    results: list[DiscoveryFeedbackValidationResult] = []
    for path in feedback_record_paths(root):
        result = validate_feedback_file(path, root=root)
        results.append(result)
    return results


def validate_feedback_file(path: Path, *, root: Path | None = None) -> DiscoveryFeedbackValidationResult:
    path = Path(path)
    result = DiscoveryFeedbackValidationResult(source_path=path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        _add_issue(result, "error", "malformed_feedback_file", "file", "Feedback JSON must be valid JSON.")
        return result
    except OSError as exc:
        _add_issue(result, "error", "unreadable_feedback_file", "file", f"Feedback JSON could not be read: {exc}")
        return result
    if not isinstance(data, Mapping):
        _add_issue(result, "error", "feedback_not_object", "file", "Feedback JSON must be an object.")
        return result
    record = feedback_record_from_dict(data)
    result = validate_feedback_record(record, root=root, source_path=path, physical_candidate_id=path.stem)
    return result


def validate_feedback_record(
    record: DiscoveryFeedbackRecord,
    *,
    root: Path | None = None,
    source_path: Path | None = None,
    physical_candidate_id: str | None = None,
) -> DiscoveryFeedbackValidationResult:
    result = DiscoveryFeedbackValidationResult(candidate_id=record.candidate_id, source_path=source_path)
    if record.schema_version != DISCOVERY_FEEDBACK_SCHEMA_VERSION:
        _add_issue(
            result,
            "error",
            "unsupported_feedback_schema_version",
            "schema_version",
            f"Feedback schema_version must be {DISCOVERY_FEEDBACK_SCHEMA_VERSION}.",
        )
    _add_candidate_id_issues(result, record.candidate_id, "candidate_id")
    if physical_candidate_id is not None and record.candidate_id and physical_candidate_id != record.candidate_id:
        _add_issue(
            result,
            "error",
            "feedback_filename_mismatch",
            "candidate_id",
            "Feedback filename must match candidate_id.",
        )
    if record.judgment not in FEEDBACK_JUDGMENTS:
        _add_issue(
            result,
            "error",
            "invalid_feedback_judgment",
            "judgment",
            f"judgment must be one of: {', '.join(sorted(FEEDBACK_JUDGMENTS))}.",
        )
    if not is_valid_opportunity_lane(record.opportunity_lane):
        _add_issue(
            result,
            "error",
            "invalid_opportunity_lane",
            "opportunity_lane",
            f"opportunity_lane must be one of: {', '.join(sorted(OPPORTUNITY_LANES))}.",
        )
    for reason in record.reason_tags:
        if normalize_reason_tag(reason) not in REASON_TAGS:
            _add_issue(
                result,
                "error",
                "invalid_feedback_reason_tag",
                "reason_tags",
                f"reason_tags contains unsupported value: {reason}.",
            )
    if not record.predicted_band_at_review:
        _add_issue(
            result,
            "error",
            "missing_predicted_band_at_review",
            "predicted_band_at_review",
            "predicted_band_at_review is required.",
        )
    elif record.predicted_band_at_review not in REVIEW_BANDS:
        _add_issue(
            result,
            "error",
            "invalid_predicted_band_at_review",
            "predicted_band_at_review",
            f"predicted_band_at_review must be one of: {', '.join(REVIEW_BANDS)}.",
        )
    if not isinstance(record.relevance_score_at_review, (int, float)):
        _add_issue(
            result,
            "error",
            "invalid_relevance_score_at_review",
            "relevance_score_at_review",
            "relevance_score_at_review must be numeric.",
        )
    elif not math.isfinite(float(record.relevance_score_at_review)):
        _add_issue(
            result,
            "error",
            "invalid_relevance_score_at_review",
            "relevance_score_at_review",
            "relevance_score_at_review must be finite.",
        )
    for field_name in ["created_at", "updated_at"]:
        value = getattr(record, field_name)
        if not value:
            _add_issue(result, "error", f"missing_{field_name}", field_name, f"{field_name} is required.")
        elif not _valid_iso_timestamp(value):
            _add_issue(
                result,
                "error",
                f"invalid_{field_name}",
                field_name,
                f"{field_name} must use ISO timestamp format.",
            )
    if root is not None and not result.error_count:
        queue = DiscoveryQueue(root)
        try:
            queue.get_candidate(record.candidate_id)
        except DiscoveryQueueError:
            _add_issue(
                result,
                "warning",
                "orphan_feedback_record",
                "candidate_id",
                "Feedback record does not have a matching discovery candidate.",
            )
    return result


def build_discovery_calibration(root: Path) -> DiscoveryCalibrationResult:
    root = Path(root)
    validation_results = validate_feedback_records(root)
    error_results = [result for result in validation_results if result.error_count]
    if error_results:
        raise DiscoveryFeedbackError("Feedback validation failed. Run `discovery feedback validate` for details.")

    queue = DiscoveryQueue(root)
    records = list_discovery_feedback(root)
    rows: list[DiscoveryCalibrationRow] = []
    orphan_count = 0
    for record in records:
        try:
            candidate = queue.get_candidate(record.candidate_id)
        except DiscoveryQueueError:
            orphan_count += 1
            continue
        relevance = _triage_for_feedback(root, candidate)
        rows.append(_calibration_row(record, relevance))
    rows.sort(key=_calibration_row_sort_key)
    return DiscoveryCalibrationResult(
        total_feedback_records=len(records),
        evaluated_records=len(rows),
        orphan_feedback_records=orphan_count,
        rows=rows,
    )


def render_discovery_calibration_markdown(
    result: DiscoveryCalibrationResult,
    *,
    generated_at: datetime | None = None,
) -> str:
    generated = _now_iso(generated_at)
    lines = [
        "# Discovery Feedback Calibration",
        "",
        f"Generated: {generated}",
        "",
        "These are discovery-triage calibration metrics for human review. They are not final career scoring accuracy.",
        "",
        "## Summary",
        "",
        f"- Feedback records: {result.total_feedback_records}",
        f"- Evaluated records: {result.evaluated_records}",
        f"- Orphan feedback records skipped: {result.orphan_feedback_records}",
        f"- Agreement: {result.agreement_count}",
        f"- Disagreement: {result.disagreement_count}",
        f"- False positives: {result.false_positive_count}",
        f"- False negatives: {result.false_negative_count}",
        f"- Maybe excluded: {result.maybe_excluded_count}",
        f"- Precision: {_metric(result.precision)}",
        f"- Recall: {_metric(result.recall)}",
        "",
        "## Counts",
        "",
        f"- By judgment: {_format_counts(result.counts_by_judgment)}",
        f"- By lane: {_format_counts(result.counts_by_lane)}",
        f"- By current band: {_format_counts(result.counts_by_current_band)}",
        f"- Common reason tags: {_format_counts(result.reason_tag_counts)}",
        "",
        "## Disagreements",
        "",
        "| Outcome | Candidate ID | Human Judgment | Lane | Review Band | Current Band | Current Score | Company | Title | Reasons |",
        "|---|---|---|---|---|---|---:|---|---|---|",
    ]
    if result.disagreement_rows:
        for row in result.disagreement_rows:
            lines.append(_calibration_markdown_row(row))
    else:
        lines.append("| - | - | - | - | - | - | - | No disagreements | - | - |")
    lines.extend(
        [
            "",
            "Feedback files remain local under `data/discovery/feedback/`. This report does not move candidates or change lifecycle state.",
            "",
        ]
    )
    return "\n".join(lines)


def write_discovery_calibration_report(result: DiscoveryCalibrationResult, output_path: Path, root: Path) -> Path:
    path = _safe_feedback_report_path(output_path, root, "Calibration report")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_discovery_calibration_markdown(result), encoding="utf-8")
    result.output_path = path
    return path


def render_discovery_feedback_sample_markdown(
    result: DiscoveryFeedbackSampleResult,
    *,
    generated_at: datetime | None = None,
) -> str:
    generated = _now_iso(generated_at)
    band_filter_text = ", ".join(result.band_filters) if result.band_filters else "all"
    lines = [
        "# Discovery Feedback Sample",
        "",
        f"Generated: {generated}",
        "",
        "This is a deterministic review worklist for collecting local discovery-feedback labels. It does not change queue state.",
        "",
        "## Summary",
        "",
        f"- Inbox candidates: {result.inbox_count}",
        f"- Filtered population: {result.population_count}",
        f"- Eligible candidates: {result.eligible_count}",
        f"- Pending labels: {result.pending_count}",
        f"- Reviewed labels: {result.reviewed_count}",
        f"- Displayed rows: {len(result.rows)}",
        f"- Limit: {result.limit}",
        f"- Band filters: {band_filter_text}",
        f"- Include reviewed: {'yes' if result.include_reviewed else 'no'}",
        "",
        "## Sample",
        "",
        "| Rank | Band | Relevance | Reviewed | Candidate ID | Company | Title | Location | Work Model | Why |",
        "|---:|---|---:|---|---|---|---|---|---|---|",
    ]
    if result.rows:
        for rank, row in enumerate(result.rows, start=1):
            lines.append(_sample_markdown_row(rank, row))
    else:
        lines.append("| - | - | - | - | No eligible candidates | - | - | - | - | - |")
    if result.warnings:
        lines.extend(["", "## Feedback Warnings", ""])
        lines.extend(f"- {_cell(warning)}" for warning in result.warnings)
    lines.extend(
        [
            "",
            "Use `python -m career_intel.cli discovery feedback set <candidate-id> ...` to record an explicit human judgment.",
            "",
        ]
    )
    return "\n".join(lines)


def write_discovery_feedback_sample_report(result: DiscoveryFeedbackSampleResult, output_path: Path, root: Path) -> Path:
    path = _safe_feedback_report_path(output_path, root, "Sample report")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_discovery_feedback_sample_markdown(result), encoding="utf-8")
    result.output_path = path
    return path


def feedback_record_path(root: Path, candidate_id: str) -> Path:
    _require_safe_candidate_id(candidate_id)
    return feedback_directory(root) / f"{candidate_id}.json"


def feedback_record_paths(root: Path) -> list[Path]:
    directory = feedback_directory(root)
    if not directory.exists():
        return []
    return sorted(directory.glob("*.json"))


def feedback_directory(root: Path) -> Path:
    return Path(root) / "data" / "discovery" / "feedback"


@dataclass
class _FeedbackPopulation:
    rows: list[DiscoveryFeedbackSampleRow]
    total_feedback_records: int
    valid_feedback_records: int
    invalid_feedback_records: int
    orphan_feedback_records: int
    warnings: list[str] = field(default_factory=list)


def _feedback_population(root: Path) -> _FeedbackPopulation:
    queue = DiscoveryQueue(root)
    feedback_state = _feedback_review_state(root)
    candidates = queue.list_candidates(status="new") + queue.list_candidates(status="needs_review")
    rows: list[DiscoveryFeedbackSampleRow] = []
    for candidate in candidates:
        relevance = _triage_for_feedback(root, candidate)
        rows.append(_sample_row(relevance, reviewed=candidate.candidate_id in feedback_state["valid_ids"]))
    rows.sort(key=_sample_row_sort_key)
    return _FeedbackPopulation(
        rows=rows,
        total_feedback_records=feedback_state["total"],
        valid_feedback_records=feedback_state["valid"],
        invalid_feedback_records=feedback_state["invalid"],
        orphan_feedback_records=feedback_state["orphan"],
        warnings=feedback_state["warnings"],
    )


def _feedback_review_state(root: Path) -> dict[str, Any]:
    valid_ids: set[str] = set()
    warnings: list[str] = []
    total = 0
    valid = 0
    invalid = 0
    orphan = 0
    for result in validate_feedback_records(root):
        total += 1
        label = result.candidate_id or (result.source_path.as_posix() if result.source_path else "unknown")
        if result.error_count:
            invalid += 1
        else:
            valid += 1
            if result.candidate_id:
                valid_ids.add(result.candidate_id)
        for issue in result.issues:
            if issue.code == "orphan_feedback_record":
                orphan += 1
            warnings.append(f"{label}: [{issue.severity}] {issue.code}: {issue.message}")
    return {
        "valid_ids": valid_ids,
        "warnings": warnings,
        "total": total,
        "valid": valid,
        "invalid": invalid,
        "orphan": orphan,
    }


def _sample_row(relevance: DiscoveryRelevanceResult, *, reviewed: bool) -> DiscoveryFeedbackSampleRow:
    return DiscoveryFeedbackSampleRow(
        candidate_id=relevance.candidate_id,
        band=relevance.band,
        relevance=float(relevance.relevance),
        company=relevance.company,
        title=relevance.title,
        location=relevance.location,
        work_model=relevance.work_model,
        why=relevance.why,
        reviewed=reviewed,
    )


def _balanced_sample_rows(rows: Sequence[DiscoveryFeedbackSampleRow], limit: int) -> list[DiscoveryFeedbackSampleRow]:
    by_band = {
        band: _company_balanced_rows([row for row in rows if row.band == band])
        for band in REVIEW_BANDS
    }
    selected: list[DiscoveryFeedbackSampleRow] = []
    while len(selected) < limit:
        progressed = False
        for band in REVIEW_BANDS:
            band_rows = by_band.get(band, [])
            if not band_rows:
                continue
            selected.append(band_rows.pop(0))
            progressed = True
            if len(selected) >= limit:
                return selected
        if not progressed:
            break
    return selected


def _company_balanced_rows(rows: Sequence[DiscoveryFeedbackSampleRow]) -> list[DiscoveryFeedbackSampleRow]:
    grouped: dict[str, list[DiscoveryFeedbackSampleRow]] = defaultdict(list)
    for row in sorted(rows, key=_sample_row_company_sort_key):
        grouped[row.company.casefold()].append(row)
    companies = sorted(grouped)
    balanced: list[DiscoveryFeedbackSampleRow] = []
    while True:
        progressed = False
        for company in companies:
            company_rows = grouped[company]
            if not company_rows:
                continue
            balanced.append(company_rows.pop(0))
            progressed = True
        if not progressed:
            return balanced


def _progress_counts(
    rows: Sequence[DiscoveryFeedbackSampleRow],
    label_for,
    *,
    order: Sequence[str] | None = None,
) -> list[DiscoveryFeedbackProgressCount]:
    counts: dict[str, DiscoveryFeedbackProgressCount] = {}
    for row in rows:
        label = str(label_for(row) or "Unknown")
        item = counts.setdefault(label, DiscoveryFeedbackProgressCount(label=label))
        item.total += 1
        if row.reviewed:
            item.reviewed += 1
        else:
            item.pending += 1
    if order:
        ordered = [counts[label] for label in order if label in counts]
        remaining = sorted((item for key, item in counts.items() if key not in set(order)), key=_progress_count_sort_key)
        return ordered + remaining
    return sorted(counts.values(), key=_progress_count_sort_key)


def _calibration_row(record: DiscoveryFeedbackRecord, relevance: DiscoveryRelevanceResult) -> DiscoveryCalibrationRow:
    return DiscoveryCalibrationRow(
        candidate_id=record.candidate_id,
        company=relevance.company,
        title=relevance.title,
        human_judgment=record.judgment,
        opportunity_lane=record.opportunity_lane,
        reason_tags=list(record.reason_tags),
        predicted_band_at_review=record.predicted_band_at_review,
        relevance_score_at_review=float(record.relevance_score_at_review),
        current_band=relevance.band,
        current_relevance_score=float(relevance.relevance),
        outcome=_calibration_outcome(record.judgment, relevance.band),
    )


def _calibration_outcome(judgment: str, band: str) -> str:
    attention_positive = band in ATTENTION_POSITIVE_BANDS
    if judgment == "maybe":
        return "maybe_excluded"
    if judgment == "good_match" and attention_positive:
        return "true_positive"
    if judgment == "good_match" and not attention_positive:
        return "false_negative"
    if judgment == "not_relevant" and attention_positive:
        return "false_positive"
    if judgment == "not_relevant" and not attention_positive:
        return "true_negative"
    return "unclassified"


def _triage_for_feedback(root: Path, candidate: DiscoveryCandidate) -> DiscoveryRelevanceResult:
    root = Path(root)
    config = workspace_discovery_relevance(root)
    career_preferences = workspace_career_preferences(root)
    try:
        registry = load_company_career_source_registry(root / "config" / "company_career_sources.yaml")
    except CompanySourceRegistryError:
        registry = None
    return triage_discovery_candidate(
        candidate,
        config=config,
        career_preferences=career_preferences,
        company_registry=registry,
    )


def _require_safe_candidate_id(candidate_id: str) -> None:
    errors: list[str] = []
    if not candidate_id:
        errors.append("candidate_id is required.")
    elif candidate_id != candidate_id.strip():
        errors.append("candidate_id must not contain leading or trailing whitespace.")
    elif not CANDIDATE_ID_RE.fullmatch(candidate_id):
        errors.append("candidate_id must use only letters, numbers, dots, underscores, and hyphens, up to 96 characters.")
    elif ".." in candidate_id:
        errors.append("candidate_id must not contain '..'.")
    if errors:
        raise DiscoveryFeedbackError(f"unsafe_candidate_id: {' '.join(errors)}")


def _add_candidate_id_issues(result: DiscoveryFeedbackValidationResult, candidate_id: str, field_name: str) -> None:
    if not candidate_id:
        _add_issue(result, "error", f"missing_{field_name}", field_name, f"{field_name} is required.")
        return
    if candidate_id != candidate_id.strip():
        _add_issue(result, "error", f"unsafe_{field_name}", field_name, f"{field_name} must not contain whitespace.")
        return
    if not CANDIDATE_ID_RE.fullmatch(candidate_id) or ".." in candidate_id:
        _add_issue(
            result,
            "error",
            f"unsafe_{field_name}",
            field_name,
            f"{field_name} must be filename-safe.",
        )


def _require_controlled_value(field_name: str, value: str, allowed: set[str]) -> None:
    if value not in allowed:
        raise DiscoveryFeedbackError(f"Invalid {field_name}: {value}. Allowed values: {', '.join(sorted(allowed))}.")


def _normalize_reason_tags(reason_tags: Sequence[str]) -> list[str]:
    clean_values = {
        normalize_reason_tag(str(reason).strip())
        for reason in reason_tags
        if str(reason).strip()
    }
    unknown = sorted(clean_values - set(REASON_TAGS))
    if unknown:
        raise DiscoveryFeedbackError(f"Invalid reason tag: {unknown[0]}. Allowed values: {', '.join(REASON_TAGS)}.")
    return [reason for reason in REASON_TAGS if reason in clean_values]


def _valid_iso_timestamp(value: str) -> bool:
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return False
    return True


def _safe_feedback_report_path(output_path: Path, root: Path, label: str) -> Path:
    root_path = Path(root).resolve()
    reports_dir = (root_path / "reports").resolve()
    path = Path(output_path)
    candidate_path = (path if path.is_absolute() else root_path / path).resolve()
    if candidate_path.suffix.casefold() != ".md":
        raise DiscoveryFeedbackError(f"{label} output must be a Markdown .md file under reports/.")
    try:
        reports_dir.relative_to(root_path)
        candidate_path.relative_to(reports_dir)
    except ValueError as exc:
        raise DiscoveryFeedbackError(f"{label} output must be a Markdown .md file under reports/.") from exc
    return candidate_path


def _add_issue(
    result: DiscoveryFeedbackValidationResult,
    severity: str,
    code: str,
    field: str,
    message: str,
) -> None:
    result.issues.append(DiscoveryFeedbackValidationIssue(severity=severity, code=code, field=field, message=message))


def _format_feedback_validation_errors(result: DiscoveryFeedbackValidationResult) -> str:
    errors = [issue for issue in result.issues if issue.severity == "error"]
    if not errors:
        return "Discovery feedback validation failed."
    return "; ".join(f"{issue.code}: {issue.message}" for issue in errors)


def _ordered_counts(values: Sequence[str] | Any, *, order: Sequence[str] | None = None) -> list[tuple[str, int]]:
    counter = Counter(values)
    if order:
        ordered = [(value, counter[value]) for value in order if counter[value]]
        remaining = sorted((value, count) for value, count in counter.items() if value not in set(order))
        return ordered + remaining
    return sorted(counter.items(), key=lambda item: (-item[1], item[0]))


def _outcome_count(rows: Sequence[DiscoveryCalibrationRow], outcome: str) -> int:
    return sum(1 for row in rows if row.outcome == outcome)


def _calibration_row_sort_key(row: DiscoveryCalibrationRow) -> tuple[int, str, str, str]:
    outcome_order = {
        "false_negative": 0,
        "false_positive": 1,
        "true_positive": 2,
        "true_negative": 3,
        "maybe_excluded": 4,
        "unclassified": 5,
    }
    return (
        outcome_order.get(row.outcome, 99),
        row.candidate_id.casefold(),
        row.company.casefold(),
        row.title.casefold(),
    )


def _sample_row_sort_key(row: DiscoveryFeedbackSampleRow) -> tuple[int, str, str, str, str]:
    return (
        REVIEW_BANDS.index(row.band) if row.band in REVIEW_BANDS else len(REVIEW_BANDS),
        row.company.casefold(),
        row.title.casefold(),
        row.candidate_id.casefold(),
        row.location.casefold(),
    )


def _sample_row_company_sort_key(row: DiscoveryFeedbackSampleRow) -> tuple[str, float, str, str]:
    return (row.company.casefold(), -row.relevance, row.title.casefold(), row.candidate_id.casefold())


def _progress_count_sort_key(item: DiscoveryFeedbackProgressCount) -> tuple[int, str]:
    return (-item.total, item.label.casefold())


def _validate_positive_limit(limit: int) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise DiscoveryFeedbackError("Sample limit must be a positive integer.") from exc
    if value < 1:
        raise DiscoveryFeedbackError("Sample limit must be at least 1.")
    return value


def _normalize_band_filters(bands: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    for band in bands:
        clean = str(band).strip()
        if clean not in REVIEW_BANDS:
            raise DiscoveryFeedbackError(f"Invalid review band: {clean}. Allowed values: {', '.join(REVIEW_BANDS)}.")
        if clean not in normalized:
            normalized.append(clean)
    return normalized


def _metric(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.3f}"


def _format_counts(counts: Mapping[str, int]) -> str:
    if not counts:
        return "none"
    return ", ".join(f"{key}={value}" for key, value in counts.items())


def _calibration_markdown_row(row: DiscoveryCalibrationRow) -> str:
    return (
        f"| {_cell(row.outcome)} | {_cell(row.candidate_id)} | {_cell(row.human_judgment)} | "
        f"{_cell(row.opportunity_lane)} | {_cell(row.predicted_band_at_review)} | {_cell(row.current_band)} | "
        f"{row.current_relevance_score:.1f} | {_cell(row.company)} | {_cell(row.title)} | "
        f"{_cell(', '.join(row.reason_tags) or 'none')} |"
    )


def _sample_markdown_row(rank: int, row: DiscoveryFeedbackSampleRow) -> str:
    return (
        f"| {rank} | {_cell(row.band)} | {row.relevance:.1f} | {_cell('yes' if row.reviewed else 'no')} | "
        f"{_cell(row.candidate_id)} | {_cell(row.company)} | {_cell(row.title)} | {_cell(row.location)} | "
        f"{_cell(row.work_model)} | {_cell(row.why)} |"
    )


def _cell(value: object) -> str:
    return str(value).replace("\n", " ").replace("|", "/").strip()
