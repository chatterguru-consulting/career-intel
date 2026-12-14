"""Framework-independent dashboard presentation models."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .company_sources import (
    CompanySourceRegistryError,
    load_company_career_source_registry,
)
from .compensation import analyze_candidate_compensation
from .discovery import (
    INTAKE_STATUSES,
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
)
from .discovery_feedback import (
    ABSENT_FEEDBACK_REVISION,
    DiscoveryFeedbackError,
    DiscoveryFeedbackRecord,
    feedback_record_paths,
    feedback_record_revision,
    load_feedback_record,
)
from .discovery_relevance import (
    REVIEW_BANDS,
    DiscoveryRelevanceConfigError,
    DiscoveryRelevanceResult,
    triage_discovery_candidate,
)
from .discovery_weekly import (
    CHANGE_CLASSIFICATIONS,
    DiscoveryWeeklyError,
    WeeklyRunRecord,
    load_weekly_run_record,
)
from .discovery_workspace import search_terms, text_matches_terms
from .models import BUSINESS_TYPES, CAREER_TYPES
from .opportunity_assessment import OpportunityAssessment, build_opportunity_assessment
from .qualification_evidence import (
    QualificationEvidenceAnalysis,
    QualificationEvidenceError,
    QualificationRequirementResult,
    analyze_candidate_qualifications,
    default_qualification_evidence_catalog,
    load_qualification_evidence_catalog,
    qualification_review_order_key,
)
from .lanes import (
    DASHBOARD_OPPORTUNITY_LANES,
    normalize_opportunity_lane,
)
from .text_helpers import (
    controlled_message,
)
from .workspace_config import workspace_career_preferences, workspace_discovery_relevance, workspace_scoring_config

QUEUE_STATUS_ORDER = (
    "new",
    "needs_review",
    "deferred",
    "accepted",
    "rejected",
    "duplicate",
    "stale",
)
OPPORTUNITY_LANES = DASHBOARD_OPPORTUNITY_LANES
OPPORTUNITY_SORTS = (
    "relevance_desc",
    "relevance_asc",
    "required_evidence_review",
    "annual_ceiling_evidence_desc",
    "annual_ceiling_desc",
    "annual_midpoint_desc",
    "annual_floor_desc",
    "hourly_ceiling_desc",
    "company_asc",
    "title_asc",
    "location_asc",
    "queue_status_asc",
)
MAX_PUBLIC_PREVIEW = 4000

PLAIN_LABELS = {
    "accepted": "Accepted",
    "accept_promote": "Accept & promote",
    "both": "Both",
    "candidate_id": "Internal record ID",
    "chatterguru": "Consulting",
    "consulting": "Consulting",
    "deferred": "Deferred",
    "defer": "Defer",
    "duplicate": "Duplicate",
    "good_match": "Good match",
    "indeterminate": "Indeterminate",
    "insufficient_data": "Insufficient data",
    "low_priority": "Low priority",
    "needs_review": "Needs review",
    "new": "New",
    "not_relevant": "Not relevant",
    "personal_career": "Personal career",
    "potential_new": "Potential new",
    "possible_match": "Possible match",
    "possible_repost": "Possible repost",
    "possibly_closed": "Possibly closed",
    "rejected": "Rejected",
    "reject": "Reject",
    "requeue": "Requeue",
    "stale": "Stale",
    "stretch_match": "Stretch match",
    "strong_match": "Strong match",
    "already_known": "Already known",
    "provider_error": "Provider error",
    "policy_error": "Policy error",
    "success_with_warnings": "Success with warnings",
    "unchanged": "Unchanged",
    "unknown": "Not recorded",
    "updated": "Updated",
    "wrong_location": "Wrong location",
    "wrong_seniority": "Wrong seniority",
    "wrong_discipline": "Wrong discipline",
    "incidental_keyword_match": "Incidental keyword match",
    "compensation_too_low": "Compensation too low",
    "clearance_mismatch": "Clearance mismatch",
    "strong_domain_fit": "Strong domain fit",
    "strong_transferable_fit": "Strong transferable fit",
    "technical_leadership": "Technical leadership",
    "evidence_found": "Evidence found",
    "partial_evidence": "Partial evidence",
    "verification_required": "Current verification required",
    "no_configured_evidence": "No configured evidence",
    "remote_or_local": "Remote or local",
    "remote_or_dmv": "Remote or local",
    "strategic_consulting_fit": "Strategic consulting fit",
    "strategic_chatterguru_fit": "Strategic consulting fit",
    "other": "Other",
}


@dataclass(frozen=True)
class DashboardNotice:
    severity: str
    message: str


@dataclass(frozen=True)
class OpportunityView:
    candidate_id: str
    title: str
    company: str
    location: str
    work_model: str
    relevance_band: str
    relevance_score: float | None
    queue_status: str
    source_url: str
    source_name: str
    opportunity_lane: str
    opportunity_type: str
    compensation: str
    clearance: str
    public_preview: str
    compensation_status: str = "unknown"
    compensation_source: str = ""
    annual_compensation_floor: float | None = None
    annual_compensation_midpoint: float | None = None
    annual_compensation_ceiling: float | None = None
    hourly_compensation_floor: float | None = None
    hourly_compensation_midpoint: float | None = None
    hourly_compensation_ceiling: float | None = None
    compensation_has_bonus: bool = False
    compensation_has_equity: bool = False
    compensation_warnings: tuple[str, ...] = ()
    qualification_analysis_available: bool = False
    qualification_required_count: int = 0
    qualification_preferred_count: int = 0
    qualification_unresolved_required_count: int = 0
    qualification_requirements: tuple[QualificationRequirementResult, ...] = ()
    qualification_warnings: tuple[str, ...] = ()
    candidate_updated_at: str = ""
    # ``candidate_updated_at`` changes on every queue move, so posting-age
    # signals use the first-discovered and provider source dates instead.
    discovered_at: str = ""
    source_updated_at: str = ""
    conflict_review_status: str = ""
    feedback_judgment: str = ""
    feedback_revision: str = ABSENT_FEEDBACK_REVISION
    feedback_reason_tags: tuple[str, ...] = ()
    relevance_reasons: tuple[str, ...] = ()
    matched_domains: tuple[str, ...] = ()
    matched_seniority: tuple[str, ...] = ()
    location_signals: tuple[str, ...] = ()
    caution_signals: tuple[str, ...] = ()
    assessment: OpportunityAssessment | None = None

    @property
    def display_label(self) -> str:
        location = f" - {self.location}" if self.location and self.location != "Unknown" else ""
        return f"{self.title} | {self.company}{location}"


@dataclass(frozen=True)
class WeeklySourceHealthView:
    company: str
    provider: str
    status: str
    coverage_complete: bool
    coverage_reason: str
    baseline_status: str
    baseline_advanced: bool
    warning_count: int
    error_category: str


@dataclass(frozen=True)
class WeeklyObservationView:
    classification: str
    company: str
    candidate_id: str
    title: str
    location: str
    canonical_url: str
    reason: str
    previous_candidate_id: str = ""


@dataclass(frozen=True)
class WeeklyRunView:
    generated_at: str
    mode: str
    selected_count: int
    completed_count: int
    complete_count: int
    incomplete_count: int
    failed_count: int
    change_counts: Mapping[str, int]
    queue_counts: Mapping[str, int]
    queue_backlog: Mapping[str, int]
    source_health: tuple[WeeklySourceHealthView, ...] = ()
    observations: tuple[WeeklyObservationView, ...] = ()
    record_name: str = ""


@dataclass(frozen=True)
class DashboardViewModel:
    opportunities: tuple[OpportunityView, ...]
    backlog_counts: Mapping[str, int]
    shortlist_counts: Mapping[str, int]
    latest_weekly: WeeklyRunView | None
    notices: tuple[DashboardNotice, ...] = ()
    next_steps: tuple[str, ...] = ()

    @property
    def opportunity_count(self) -> int:
        return len(self.opportunities)


@dataclass(frozen=True)
class GlossaryItem:
    term: str
    definition: str


HELP_GLOSSARY = (
    GlossaryItem("Opportunity discovery", "Checks approved public company sources and normalizes potential opportunities for review."),
    GlossaryItem("Potential new", "A public posting in the current preview that is not already represented in the local queue or promoted captures. It remains unsaved until you explicitly select and confirm it."),
    GlossaryItem("Already known", "A public posting that matches a local queue record, promoted capture, or another provider identity or canonical URL already encountered in this preview."),
    GlossaryItem("Incomplete coverage", "The source returned only a bounded partial result, so missing postings cannot be interpreted as closed."),
    GlossaryItem("Review inbox", "The local holding area for newly discovered opportunities that still require a human decision."),
    GlossaryItem("Save to Review Inbox", "Copies only your selected jobs from the completed in-memory preview into the local review queue. It does not search again, apply, accept, score, or promote."),
    GlossaryItem("Internal record ID", "A stable technical identifier used to keep one local opportunity record distinct from another."),
    GlossaryItem("Relevance feedback", "Your opinion about whether the shortlist ranking was useful. It never changes the opportunity's queue status."),
    GlossaryItem("Queue decision", "Your separate lifecycle choice to defer, reject, mark duplicate, requeue, or accept and promote an opportunity."),
    GlossaryItem("Accept & promote", "Validates the opportunity and creates its ignored local Markdown capture for the formal scoring workflow. It does not tailor a resume, contact anyone, or apply."),
    GlossaryItem("Relevance score", "A lightweight review-priority signal based on public role, domain, location, and seniority evidence."),
    GlossaryItem("Listing confidence", "A separate public-evidence check for an official source, stable job identity, verified job-specific link, source date, and contingent or pipeline language. It is not a prediction of an interview, offer, or hire."),
    GlossaryItem("Qualification evidence", "A public-safe resume anchor that may be relevant to one explicit posting requirement. It is not a qualified/unqualified decision, and exact scope still requires human review."),
    GlossaryItem("Final opportunity score", "The deeper score applied after an opportunity is promoted into the formal career-intelligence workflow."),
    GlossaryItem("Dry run", "A preview that may read approved public sources but does not add queue records or advance comparison baselines."),
    GlossaryItem("Write mode", "An explicit operation that may add new review records and advance complete weekly baselines."),
    GlossaryItem("Weekly comparison baseline", "The last successful complete source snapshot used to identify public posting changes."),
    GlossaryItem("New", "The opportunity identity was not present in the saved comparison baseline."),
    GlossaryItem("Updated", "The same opportunity identity remains, but its normalized public fields changed."),
    GlossaryItem("Unchanged", "The opportunity identity and normalized public fields match the saved baseline."),
    GlossaryItem("Possibly closed", "The opportunity was absent from a later successful complete scan; a human should verify closure."),
    GlossaryItem("Possible repost", "A new identity strongly resembles a previously missing opportunity without being merged automatically."),
    GlossaryItem("Indeterminate", "Coverage or source health was insufficient to draw a conservative change conclusion."),
)


def plain_label(value: str) -> str:
    """Return a stable plain-language label for internal workflow values."""
    key = str(value or "").strip()
    return PLAIN_LABELS.get(key, key.replace("_", " ").strip().title() or "Unknown")


DASHBOARD_INPUT_DIRECTORIES = (("config",), ("data", "discovery"))


def dashboard_input_fingerprint(root: Path, *, today: date | None = None) -> tuple[Any, ...]:
    """Return a cheap fingerprint of every local input that ``load_dashboard`` reads.

    The fingerprint lists the relative path, size, and modification time of each
    file under ``config/`` and ``data/discovery/`` plus the local date, because
    listing-confidence wording depends on how old a posting is. Any saved queue
    decision, feedback record, weekly run, or configuration edit changes it, so a
    UI can reuse one computed model until something on disk actually changes.
    """
    root = Path(root).resolve()
    entries: list[tuple[str, int, int]] = []
    for parts in DASHBOARD_INPUT_DIRECTORIES:
        base = root.joinpath(*parts)
        if not base.is_dir():
            continue
        stack = [base]
        while stack:
            directory = stack.pop()
            try:
                scanned = list(os.scandir(directory))
            except OSError:
                continue
            for entry in scanned:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                        continue
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                relative = Path(entry.path).relative_to(root).as_posix()
                entries.append((relative, info.st_size, info.st_mtime_ns))
    entries.sort()
    return ((today or date.today()).isoformat(), tuple(entries))


def load_dashboard(root: Path) -> DashboardViewModel:
    """Load one read-only dashboard model without creating workflow state."""
    root = Path(root).resolve()
    notices: list[DashboardNotice] = []
    candidates = _load_candidates(root, notices)
    feedback, feedback_revisions = _load_feedback_summaries(root, notices)
    relevance = _load_relevance(root, candidates, notices)
    qualifications = _load_qualifications(root, candidates, notices)
    scoring_config_path = root / "config" / "scoring.yaml"
    scoring_targets = _load_scoring_targets(scoring_config_path, root, notices)
    opportunities = tuple(
        _opportunity_view(
            candidate,
            relevance.get(candidate.candidate_id),
            qualifications.get(candidate.candidate_id),
            feedback.get(candidate.candidate_id),
            feedback_revisions.get(candidate.candidate_id, ABSENT_FEEDBACK_REVISION),
            scoring_config_path,
            scoring_targets=scoring_targets,
        )
        for candidate in candidates
    )
    opportunities = tuple(filter_opportunities(opportunities))

    backlog_counts = {status: 0 for status in QUEUE_STATUS_ORDER}
    for candidate in candidates:
        backlog_counts[candidate.discovery_status] = backlog_counts.get(candidate.discovery_status, 0) + 1

    shortlist_counts = {band: 0 for band in REVIEW_BANDS}
    for candidate in candidates:
        result = relevance.get(candidate.candidate_id)
        if candidate.discovery_status in INTAKE_STATUSES and result is not None:
            shortlist_counts[result.band] = shortlist_counts.get(result.band, 0) + 1

    weekly, weekly_notices = load_latest_weekly_run(root)
    notices.extend(weekly_notices)
    next_steps = _next_steps(opportunities, backlog_counts, shortlist_counts, weekly)
    return DashboardViewModel(
        opportunities=opportunities,
        backlog_counts=backlog_counts,
        shortlist_counts=shortlist_counts,
        latest_weekly=weekly,
        notices=tuple(notices),
        next_steps=next_steps,
    )


def filter_opportunities(
    opportunities: Sequence[OpportunityView],
    *,
    companies: Iterable[str] | None = None,
    queue_statuses: Iterable[str] | None = None,
    relevance_bands: Iterable[str] | None = None,
    location_query: str = "",
    work_models: Iterable[str] | None = None,
    opportunity_lanes: Iterable[str] | None = None,
    sort_by: str = "relevance_desc",
    text_query: str = "",
) -> list[OpportunityView]:
    """Apply deterministic UI filters without depending on Streamlit.

    ``text_query`` keeps rows whose title, company, location, public text,
    matched domains, or relevance reasons contain every search term.
    """
    if sort_by not in OPPORTUNITY_SORTS:
        raise ValueError(f"Unsupported opportunity sort: {sort_by}")
    company_filter = _filter_set(companies)
    status_filter = _filter_set(queue_statuses)
    band_filter = _filter_set(relevance_bands)
    work_filter = _filter_set(work_models)
    lane_filter = (
        {
            _norm(normalize_opportunity_lane(value, allow_unknown=True))
            for value in opportunity_lanes
            if str(value).strip()
        }
        if opportunity_lanes is not None
        else set()
    )
    location = _norm(location_query)
    terms = search_terms(text_query)

    rows = [
        row
        for row in opportunities
        if (not company_filter or _norm(row.company) in company_filter)
        and (not status_filter or _norm(row.queue_status) in status_filter)
        and (not band_filter or _norm(row.relevance_band) in band_filter)
        and (not work_filter or _norm(row.work_model) in work_filter)
        and (not lane_filter or _norm(row.opportunity_lane) in lane_filter)
        and (not location or location in _norm(row.location))
        and (not terms or _row_matches_terms(row, terms))
    ]
    return sorted(rows, key=lambda row: _opportunity_sort_key(row, sort_by))


def _row_matches_terms(row: OpportunityView, terms: tuple[str, ...]) -> bool:
    return text_matches_terms(
        [
            row.title,
            row.company,
            row.location,
            row.clearance,
            row.public_preview,
            *row.matched_domains,
            *row.relevance_reasons,
        ],
        terms,
    )


def load_latest_weekly_run(root: Path) -> tuple[WeeklyRunView | None, list[DashboardNotice]]:
    """Load the newest valid ignored weekly run and report every invalid record."""
    root = Path(root).resolve()
    notices: list[DashboardNotice] = []
    logs_dir = root / "data" / "discovery" / "logs"
    if not logs_dir.exists():
        return None, notices

    valid: list[tuple[WeeklyRunRecord, Path]] = []
    for path in sorted(logs_dir.glob("weekly-*.json")):
        try:
            valid.append((load_weekly_run_record(path), path))
        except DiscoveryWeeklyError as exc:
            notices.append(
                DashboardNotice(
                    "error",
                    f"Weekly history record {path.name} could not be loaded: {_controlled_message(exc, root)}",
                )
            )
    if not valid:
        return None, notices
    record, path = max(valid, key=lambda item: (item[0].generated_at, item[1].name))
    return _weekly_run_view(record, path.name, notices), notices


def _load_candidates(root: Path, notices: list[DashboardNotice]) -> list[DiscoveryCandidate]:
    try:
        return DiscoveryQueue(root).list_candidates()
    except (DiscoveryQueueError, OSError) as exc:
        notices.append(DashboardNotice("error", f"The local review queue could not be loaded: {_controlled_message(exc, root)}"))
        return []


def _load_feedback_summaries(
    root: Path,
    notices: list[DashboardNotice],
) -> tuple[dict[str, DiscoveryFeedbackRecord], dict[str, str]]:
    records: dict[str, DiscoveryFeedbackRecord] = {}
    revisions: dict[str, str] = {}
    for path in feedback_record_paths(root):
        try:
            revisions[path.stem] = feedback_record_revision(path)
        except DiscoveryFeedbackError as exc:
            notices.append(
                DashboardNotice(
                    "warning",
                    f"Feedback metadata {path.name} could not be fingerprinted and will not be overwritten: "
                    f"{_controlled_message(exc, root)}",
                )
            )
            continue
        try:
            record = load_feedback_record(path)
        except DiscoveryFeedbackError as exc:
            notices.append(
                DashboardNotice(
                    "warning",
                    f"Feedback metadata {path.name} could not be loaded; its private notes were not displayed: "
                    f"{_controlled_message(exc, root)}",
                )
            )
            continue
        records[record.candidate_id] = record
        if record.candidate_id != path.stem:
            revisions[record.candidate_id] = revisions.pop(path.stem)
    return records, revisions


def _load_relevance(
    root: Path,
    candidates: Sequence[DiscoveryCandidate],
    notices: list[DashboardNotice],
) -> dict[str, DiscoveryRelevanceResult]:
    if not candidates:
        return {}
    try:
        config = workspace_discovery_relevance(root)
        preferences = workspace_career_preferences(root)
    except (DiscoveryRelevanceConfigError, OSError, ValueError) as exc:
        notices.append(DashboardNotice("error", f"Relevance triage could not be loaded: {_controlled_message(exc, root)}"))
        return {}

    registry = None
    registry_path = root / "config" / "company_career_sources.yaml"
    if registry_path.exists():
        try:
            registry = load_company_career_source_registry(registry_path)
        except CompanySourceRegistryError as exc:
            notices.append(
                DashboardNotice(
                    "warning",
                    f"Company-source context could not be loaded; relevance remains available without it: "
                    f"{_controlled_message(exc, root)}",
                )
            )

    results: dict[str, DiscoveryRelevanceResult] = {}
    for candidate in candidates:
        try:
            results[candidate.candidate_id] = triage_discovery_candidate(
                candidate,
                config=config,
                career_preferences=preferences,
                company_registry=registry,
            )
        except DiscoveryRelevanceConfigError as exc:
            notices.append(
                DashboardNotice(
                    "error",
                    f"Relevance could not be calculated for internal record {candidate.candidate_id}: "
                    f"{_controlled_message(exc, root)}",
                )
            )
    return results


def _load_qualifications(
    root: Path,
    candidates: Sequence[DiscoveryCandidate],
    notices: list[DashboardNotice],
) -> dict[str, QualificationEvidenceAnalysis]:
    if not candidates:
        return {}
    catalog_path = root / "config" / "qualification_evidence.yaml"
    try:
        catalog = (
            load_qualification_evidence_catalog(catalog_path)
            if catalog_path.exists()
            else default_qualification_evidence_catalog()
        )
    except QualificationEvidenceError as exc:
        notices.append(
            DashboardNotice(
                "error",
                "Qualification evidence could not be loaded: "
                f"{_controlled_message(exc, root)}",
            )
        )
        return {}

    results: dict[str, QualificationEvidenceAnalysis] = {}
    for candidate in candidates:
        try:
            results[candidate.candidate_id] = analyze_candidate_qualifications(
                candidate,
                catalog,
            )
        except Exception as exc:  # noqa: BLE001 - isolate one public analysis failure.
            notices.append(
                DashboardNotice(
                    "warning",
                    "Qualification evidence is unavailable for internal record "
                    f"{candidate.candidate_id}: {_controlled_message(exc, root)}",
                )
            )
    return results


def _load_scoring_targets(
    config_path: Path, root: Path, notices: list[DashboardNotice]
) -> Mapping[str, Any]:
    try:
        targets = workspace_scoring_config(root).get("targets", {})
    except (OSError, ValueError, TypeError) as exc:
        notices.append(
            DashboardNotice(
                "warning",
                "Configured compensation thresholds are unavailable: "
                f"{_controlled_message(exc, root)}",
            )
        )
        return {}
    return targets if isinstance(targets, Mapping) else {}


def _opportunity_view(
    candidate: DiscoveryCandidate,
    relevance: DiscoveryRelevanceResult | None,
    qualification: QualificationEvidenceAnalysis | None,
    feedback: DiscoveryFeedbackRecord | None,
    feedback_revision: str,
    assessment_config: Path,
    *,
    scoring_targets: Mapping[str, Any] | None = None,
) -> OpportunityView:
    work_model = relevance.work_model if relevance is not None else _work_model(candidate.work_model)
    compensation = analyze_candidate_compensation(candidate)
    assessment = build_opportunity_assessment(
        candidate,
        qualification,
        config_path=assessment_config,
        scoring_targets=scoring_targets,
        location_reasons=tuple(relevance.reasons) if relevance else (),
        matched_seniority=tuple(relevance.matched_seniority) if relevance else (),
    )
    return OpportunityView(
        candidate_id=candidate.candidate_id,
        title=_display_text(candidate.title, "Unknown"),
        company=_display_text(relevance.company if relevance else candidate.company, "Unknown"),
        location=_display_text(candidate.location, "Unknown"),
        work_model=work_model,
        relevance_band=relevance.band if relevance else "unavailable",
        relevance_score=relevance.relevance if relevance else None,
        queue_status=candidate.discovery_status,
        source_url=_public_source_url(candidate),
        source_name=_display_text(candidate.canonical_source_name or candidate.source_name, "Unknown"),
        opportunity_lane=_opportunity_lane(
            candidate,
            feedback.opportunity_lane if feedback is not None else "",
        ),
        opportunity_type=_display_text(candidate.opportunity_type, "Unknown"),
        compensation=_display_text(candidate.compensation_text, "Not stated"),
        clearance=_display_text(candidate.clearance_text, "Not stated"),
        public_preview=_public_preview(candidate),
        compensation_status=compensation.status,
        compensation_source=compensation.source_field,
        annual_compensation_floor=compensation.annual_floor,
        annual_compensation_midpoint=compensation.annual_midpoint,
        annual_compensation_ceiling=compensation.annual_ceiling,
        hourly_compensation_floor=compensation.hourly_floor,
        hourly_compensation_midpoint=compensation.hourly_midpoint,
        hourly_compensation_ceiling=compensation.hourly_ceiling,
        compensation_has_bonus=compensation.has_bonus,
        compensation_has_equity=compensation.has_equity,
        compensation_warnings=compensation.warnings,
        qualification_analysis_available=qualification is not None,
        qualification_required_count=(
            len(qualification.required) if qualification is not None else 0
        ),
        qualification_preferred_count=(
            len(qualification.preferred) if qualification is not None else 0
        ),
        qualification_unresolved_required_count=(
            qualification.unresolved_required_count
            if qualification is not None
            else 0
        ),
        qualification_requirements=(
            qualification.requirements if qualification is not None else ()
        ),
        qualification_warnings=(
            qualification.warnings if qualification is not None else ()
        ),
        candidate_updated_at=candidate.updated_at,
        discovered_at=candidate.discovered_at,
        source_updated_at=candidate.source_updated_at,
        conflict_review_status=candidate.conflict_review_status,
        feedback_judgment=feedback.judgment if feedback is not None else "",
        feedback_revision=feedback_revision,
        feedback_reason_tags=tuple(feedback.reason_tags) if feedback is not None else (),
        relevance_reasons=tuple(relevance.reasons) if relevance else (),
        matched_domains=tuple(relevance.matched_domains) if relevance else (),
        matched_seniority=tuple(relevance.matched_seniority) if relevance else (),
        location_signals=tuple(relevance.location_signals) if relevance else (),
        caution_signals=tuple(relevance.caution_signals) if relevance else (),
        assessment=assessment,
    )


def _weekly_run_view(
    record: WeeklyRunRecord,
    record_name: str,
    notices: list[DashboardNotice],
) -> WeeklyRunView:
    sources: list[WeeklySourceHealthView] = []
    observations: list[WeeklyObservationView] = []
    for index, raw in enumerate(record.source_records, start=1):
        company = _text(raw.get("company")) or f"Unknown source {index}"
        sources.append(
            WeeklySourceHealthView(
                company=company,
                provider=_text(raw.get("provider")) or "Unknown",
                status=_text(raw.get("status")) or "unknown",
                coverage_complete=raw.get("coverage_complete") is True,
                coverage_reason=_text(raw.get("coverage_reason")) or "not reported",
                baseline_status=_text(raw.get("baseline_status")) or "not reported",
                baseline_advanced=raw.get("baseline_advanced") is True,
                warning_count=_nonnegative_int(raw.get("warning_count")),
                error_category=_text(raw.get("error_category")),
            )
        )
        raw_observations = raw.get("observations", [])
        if not isinstance(raw_observations, list):
            notices.append(DashboardNotice("warning", f"Weekly source {company} has invalid saved observations."))
            continue
        for observation in raw_observations:
            if not isinstance(observation, Mapping):
                notices.append(DashboardNotice("warning", f"Weekly source {company} has an invalid observation entry."))
                continue
            classification = _text(observation.get("classification"))
            if classification not in CHANGE_CLASSIFICATIONS:
                notices.append(DashboardNotice("warning", f"Weekly source {company} has an unknown change classification."))
                continue
            observations.append(
                WeeklyObservationView(
                    classification=classification,
                    company=_text(observation.get("company")) or company,
                    candidate_id=_text(observation.get("candidate_id")),
                    title=_text(observation.get("title")) or "Unknown",
                    location=_text(observation.get("location")) or "Unknown",
                    canonical_url=_safe_http_url(_text(observation.get("canonical_url"))),
                    reason=_text(observation.get("reason")) or "No reason recorded.",
                    previous_candidate_id=_text(observation.get("previous_candidate_id")),
                )
            )

    change_order = {value: index for index, value in enumerate(CHANGE_CLASSIFICATIONS)}
    sources.sort(key=lambda item: (_norm(item.company), _norm(item.provider)))
    observations.sort(
        key=lambda item: (
            change_order[item.classification],
            _norm(item.company),
            _norm(item.title),
            item.candidate_id.casefold(),
        )
    )
    return WeeklyRunView(
        generated_at=record.generated_at,
        mode=record.mode,
        selected_count=record.selected_count,
        completed_count=record.completed_count,
        complete_count=max(0, record.completed_count - record.incomplete_count),
        incomplete_count=record.incomplete_count,
        failed_count=record.failed_count,
        change_counts={name: record.change_counts.get(name, 0) for name in CHANGE_CLASSIFICATIONS},
        queue_counts=dict(record.queue_counts),
        queue_backlog=dict(record.queue_backlog),
        source_health=tuple(sources),
        observations=tuple(observations),
        record_name=record_name,
    )


def _next_steps(
    opportunities: Sequence[OpportunityView],
    backlog: Mapping[str, int],
    shortlist: Mapping[str, int],
    weekly: WeeklyRunView | None,
) -> tuple[str, ...]:
    if not opportunities:
        return ("Add public opportunities through the existing discovery workflow, then return here to review them.",)
    steps: list[str] = []
    if shortlist.get("strong_match", 0):
        steps.append("Open Review Inbox, start with strong matches, and record feedback separately from each queue decision.")
    elif shortlist.get("possible_match", 0):
        steps.append("Review possible matches first, focusing on role quality, compensation, and strategic upside.")
    intake_count = sum(backlog.get(status, 0) for status in INTAKE_STATUSES)
    if intake_count:
        steps.append(f"Work through {intake_count} inbox record{'s' if intake_count != 1 else ''} that still need review.")
    if weekly and (weekly.change_counts.get("new", 0) or weekly.change_counts.get("updated", 0)):
        steps.append("Inspect the latest new and updated postings before older unchanged records.")
    if not steps:
        steps.append("Review the current opportunity details and verify any uncertain public information before acting.")
    return tuple(steps[:3])


def _opportunity_sort_key(row: OpportunityView, sort_by: str) -> tuple[Any, ...]:
    tie = (_norm(row.company), _norm(row.title), row.candidate_id.casefold())
    score = row.relevance_score
    qualification = qualification_review_order_key(
        analysis_available=row.qualification_analysis_available,
        required_count=row.qualification_required_count,
        unresolved_required_count=row.qualification_unresolved_required_count,
    )
    annual_ceiling = row.annual_compensation_ceiling
    if sort_by == "relevance_desc":
        return (score is None, -(score or 0.0), _band_index(row.relevance_band), *tie)
    if sort_by == "relevance_asc":
        return (score is None, score or 0.0, _band_index(row.relevance_band), *tie)
    if sort_by == "required_evidence_review":
        return (
            *qualification,
            annual_ceiling is None,
            -(annual_ceiling or 0.0),
            score is None,
            -(score or 0.0),
            *tie,
        )
    if sort_by == "annual_ceiling_evidence_desc":
        return (
            annual_ceiling is None,
            -(annual_ceiling or 0.0),
            *qualification,
            score is None,
            -(score or 0.0),
            *tie,
        )
    compensation_value = {
        "annual_ceiling_desc": row.annual_compensation_ceiling,
        "annual_midpoint_desc": row.annual_compensation_midpoint,
        "annual_floor_desc": row.annual_compensation_floor,
        "hourly_ceiling_desc": row.hourly_compensation_ceiling,
    }.get(sort_by)
    if sort_by in {
        "annual_ceiling_desc",
        "annual_midpoint_desc",
        "annual_floor_desc",
        "hourly_ceiling_desc",
    }:
        return (
            compensation_value is None,
            -(compensation_value or 0.0),
            score is None,
            -(score or 0.0),
            *tie,
        )
    if sort_by == "company_asc":
        return (*tie,)
    if sort_by == "title_asc":
        return (_norm(row.title), _norm(row.company), row.candidate_id.casefold())
    if sort_by == "location_asc":
        return (_norm(row.location), _norm(row.company), _norm(row.title), row.candidate_id.casefold())
    return (_status_index(row.queue_status), *tie)


def _opportunity_lane(candidate: DiscoveryCandidate, feedback_lane: str) -> str:
    normalized = normalize_opportunity_lane(feedback_lane, allow_unknown=True)
    if normalized in OPPORTUNITY_LANES and normalized != "unknown":
        return normalized
    if candidate.opportunity_type in BUSINESS_TYPES:
        return "consulting"
    if candidate.opportunity_type in CAREER_TYPES:
        return "personal_career"
    return "unknown"


def _public_preview(candidate: DiscoveryCandidate) -> str:
    if candidate.public_content_available and candidate.public_content.strip():
        value = candidate.public_content
    else:
        value = candidate.short_excerpt
    return str(value or "No public-content preview is available.").strip()[:MAX_PUBLIC_PREVIEW]


def _public_source_url(candidate: DiscoveryCandidate) -> str:
    for value in (candidate.canonical_source_url, candidate.lead_source_url):
        safe = _safe_http_url(value)
        if safe:
            return safe
    return ""


def _safe_http_url(value: str) -> str:
    text = str(value or "").strip()
    try:
        parsed = urlparse(text)
    except ValueError:
        return ""
    return (
        text
        if parsed.scheme in {"http", "https"}
        and parsed.netloc
        and parsed.username is None
        and parsed.password is None
        else ""
    )


def _work_model(value: str) -> str:
    normalized = _norm(value)
    if "remote" in normalized:
        return "remote"
    if "hybrid" in normalized:
        return "hybrid"
    if normalized in {"on site", "onsite", "on-site"}:
        return "onsite"
    return "unknown"


def _filter_set(values: Iterable[str] | None) -> set[str]:
    return {_norm(value) for value in (values or []) if str(value or "").strip()}


def _band_index(value: str) -> int:
    return REVIEW_BANDS.index(value) if value in REVIEW_BANDS else len(REVIEW_BANDS)


def _status_index(value: str) -> int:
    return QUEUE_STATUS_ORDER.index(value) if value in QUEUE_STATUS_ORDER else len(QUEUE_STATUS_ORDER)


def _controlled_message(exc: Exception, root: Path) -> str:
    return controlled_message(
        exc, fallback="Controlled local-state error.", root=root
    )


def _nonnegative_int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _text(value: Any) -> str:
    return str(value or "").replace("\r", " ").replace("\n", " ").strip()[:500]


def _display_text(value: Any, fallback: str) -> str:
    text = _text(value)
    return text or fallback


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().replace("_", " ").split())
