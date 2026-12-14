"""Framework-independent, dry-run-only discovery preview service."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .adapters.ashby import ASHBY_JOB_HOST
from .adapters.base import (
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    DiscoveryAdapterError,
    DiscoveryOptions,
)
from .adapters.greenhouse import GREENHOUSE_PUBLIC_JOB_HOSTS
from .adapters.lever import LEVER_JOB_HOST
from .company_sources import (
    CompanySourceRegistryError,
    load_company_career_source_registry,
)
from .compensation import analyze_candidate_compensation
from .discovery import (
    DiscoveryCandidate,
    DiscoveryQueueError,
    candidate_from_dict,
    candidate_to_dict,
    validate_candidate,
)
from .discovery_relevance import (
    REVIEW_BANDS,
    DiscoveryRelevanceConfigError,
    DiscoveryRelevanceResult,
    triage_discovery_candidate,
)
from .discovery_scanner import (
    BatchDiscoveryResult,
    CompanyDiscoveryOutcome,
    DiscoveryScanError,
    DiscoveryScanner,
)
from .listing_confidence import (
    ListingConfidenceResult,
    assess_listing_confidence,
)
from .qualification_evidence import (
    QualificationEvidenceAnalysis,
    QualificationEvidenceCatalog,
    QualificationEvidenceError,
    QualificationRequirementResult,
    analyze_candidate_qualifications,
    default_qualification_evidence_catalog,
    load_qualification_evidence_catalog,
    qualification_review_order_key,
)
from .text_helpers import (
    controlled_message,
    norm_space as _norm,
    unsafe_url_path as _unsafe_url_path,
)
from .workspace_config import workspace_career_preferences, workspace_discovery_relevance

DEFAULT_PREVIEW_MAX_RESULTS = 25
DEFAULT_PREVIEW_MAX_WORKERS = 4
MAX_PREVIEW_RESULTS = 100
MAX_PUBLIC_PREVIEW = 3000
DISCOVERY_PREVIEW_SORTS = (
    "fit_desc",
    "required_evidence_review",
    "annual_ceiling_evidence_desc",
    "annual_ceiling_desc",
    "annual_midpoint_desc",
    "annual_floor_desc",
    "hourly_ceiling_desc",
)
PROVIDER_JOB_HOSTS = {
    "ashby": {ASHBY_JOB_HOST},
    "greenhouse": GREENHOUSE_PUBLIC_JOB_HOSTS,
    "lever": {LEVER_JOB_HOST},
}


class DiscoveryPreviewError(RuntimeError):
    """Controlled discovery-preview error suitable for the local UI."""


@dataclass(frozen=True)
class DiscoverySourceOption:
    company: str
    provider: str
    priority: str
    source_identifier: str = ""
    official_careers_url: str = ""
    careers_domain: str = ""
    provider_evidence_url: str = ""

    @property
    def display_label(self) -> str:
        return f"{self.company} | {self.provider}"


@dataclass(frozen=True)
class DiscoveryProgressView:
    company: str
    provider: str
    status: str
    completed: int
    total: int


@dataclass(frozen=True)
class DiscoverySourceOutcomeView:
    company: str
    provider: str
    priority: str
    status: str
    fetched_count: int
    normalized_count: int
    potential_new_count: int
    already_known_count: int
    warning_count: int
    warnings: tuple[str, ...]
    error: str
    coverage_complete: bool
    coverage_reason: str
    cache_used: bool = False
    cached_at: str = ""


@dataclass(frozen=True)
class DiscoveryCandidatePreview:
    candidate_id: str
    disposition: str
    title: str
    company: str
    location: str
    work_model: str
    compensation: str
    source_url: str
    public_preview: str
    fit_score: float | None = None
    fit_band: str = "unavailable"
    fit_reasons: tuple[str, ...] = ()
    listing_confidence: str = "unavailable"
    listing_evidence: tuple[str, ...] = ()
    listing_warning_codes: tuple[str, ...] = ()
    listing_warnings: tuple[str, ...] = ()
    listing_source_date: str = ""
    listing_source_date_kind: str = ""
    listing_age_days: int | None = None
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

    @property
    def display_label(self) -> str:
        location = f" - {self.location}" if self.location != "Unknown" else ""
        return f"{self.title} | {self.company}{location}"


@dataclass(frozen=True)
class DiscoveryPreviewResult:
    result_id: str
    generated_at: str
    mode: str
    selected_count: int
    completed_count: int
    failed_count: int
    fetched_count: int
    normalized_count: int
    potential_new_count: int
    already_known_count: int
    warning_count: int
    max_results: int
    timeout_seconds: float
    sources: tuple[DiscoverySourceOutcomeView, ...]
    candidates: tuple[DiscoveryCandidatePreview, ...]
    analysis_notices: tuple[str, ...] = ()
    preview_kind: str = "approved_source_scan"
    candidate_payloads: tuple[DiscoveryCandidate, ...] = field(
        default=(), repr=False, compare=False
    )

    @property
    def cached_source_count(self) -> int:
        return sum(source.cache_used for source in self.sources)


@dataclass(frozen=True)
class _AnalysisContext:
    root: Path
    relevance_config: Mapping[str, Any] | None
    career_preferences: Mapping[str, Any]
    company_registry: object | None
    qualification_catalog: QualificationEvidenceCatalog | None
    notices: tuple[str, ...] = ()


def load_discovery_source_options(
    root: Path,
    *,
    scanner: DiscoveryScanner | None = None,
) -> tuple[DiscoverySourceOption, ...]:
    """Load the exact source set that the existing scanner considers ready."""
    resolved_root = Path(root).resolve()
    active_scanner = scanner or DiscoveryScanner(resolved_root)
    try:
        sources = active_scanner.automation_ready_sources()
    except (DiscoveryScanError, DiscoveryAdapterError, OSError, ValueError) as exc:
        raise DiscoveryPreviewError(
            "Approved public sources could not be loaded: "
            + _controlled_message(exc, resolved_root)
        ) from exc
    return tuple(
        DiscoverySourceOption(
            company=_display_text(source.canonical_company_name, "Unknown"),
            provider=_display_text(source.discovery_provider, "unknown").title(),
            priority=_display_text(source.priority, "unknown"),
            source_identifier=_display_text(source.source_identifier, ""),
            official_careers_url=_display_text(source.official_careers_url, ""),
            careers_domain=_display_text(source.careers_domain, ""),
            provider_evidence_url=_display_text(source.provider_evidence_url, ""),
        )
        for source in sources
    )


def run_discovery_preview(
    root: Path,
    selected_companies: Sequence[str],
    *,
    max_results: int = DEFAULT_PREVIEW_MAX_RESULTS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    confirmed: bool = False,
    progress_callback: Callable[[DiscoveryProgressView], None] | None = None,
    scanner: DiscoveryScanner | None = None,
    max_workers: int = DEFAULT_PREVIEW_MAX_WORKERS,
) -> DiscoveryPreviewResult:
    """Contact selected approved sources without writing any workflow state."""
    resolved_root = Path(root).resolve()
    if not resolved_root.is_dir():
        raise DiscoveryPreviewError("The selected repository root does not exist.")
    if confirmed is not True:
        raise DiscoveryPreviewError(
            "Confirm that this preview may contact the selected approved public sources."
        )

    active_scanner = scanner or DiscoveryScanner(resolved_root)
    source_options = load_discovery_source_options(
        resolved_root, scanner=active_scanner
    )
    if not source_options:
        raise DiscoveryPreviewError("No automation-ready public sources are available.")

    selected = _validated_selection(selected_companies, source_options)
    options = _preview_options(max_results=max_results, timeout_seconds=timeout_seconds)

    def report_progress(
        outcome: CompanyDiscoveryOutcome, completed: int, total: int
    ) -> None:
        if progress_callback is None:
            return
        progress_callback(
            DiscoveryProgressView(
                company=_display_text(outcome.company, "Unknown"),
                provider=_display_text(outcome.provider, "Unknown"),
                status=_display_text(outcome.status, "unknown"),
                completed=completed,
                total=total,
            )
        )

    try:
        batch = active_scanner.scan_all(
            options=options,
            write=False,
            included_companies=set(selected),
            progress_callback=report_progress,
            max_workers=max_workers,
            update_last_good=True,
            use_last_good_fallback=True,
        )
    except (
        DiscoveryScanError,
        DiscoveryAdapterError,
        DiscoveryQueueError,
        OSError,
        ValueError,
    ) as exc:
        raise DiscoveryPreviewError(
            "The discovery preview could not run: "
            + _controlled_message(exc, resolved_root)
        ) from exc

    if batch.selection_error:
        raise DiscoveryPreviewError(
            _controlled_message(batch.selection_error, resolved_root)
        )
    if batch.mode != "dry-run" or batch.written_count or batch.failed_write_count:
        raise DiscoveryPreviewError(
            "The scanner returned an invalid non-preview result; no result was displayed."
        )
    return _preview_result(batch, options, source_options, root=resolved_root)


def load_cached_discovery_preview(
    root: Path,
    selected_companies: Sequence[str],
    *,
    max_results: int = DEFAULT_PREVIEW_MAX_RESULTS,
    scanner: DiscoveryScanner | None = None,
) -> DiscoveryPreviewResult | None:
    """Build a current analysis view from local last-good data without network."""
    resolved_root = Path(root).resolve()
    if not resolved_root.is_dir():
        raise DiscoveryPreviewError("The selected repository root does not exist.")
    active_scanner = scanner or DiscoveryScanner(resolved_root)
    source_options = load_discovery_source_options(
        resolved_root,
        scanner=active_scanner,
    )
    if not source_options:
        return None
    selected = _validated_selection(selected_companies, source_options)
    options = _preview_options(
        max_results=max_results,
        timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
    )
    try:
        batch = active_scanner.load_last_good(
            options=options,
            included_companies=set(selected),
        )
    except (
        DiscoveryScanError,
        DiscoveryAdapterError,
        DiscoveryQueueError,
        OSError,
        ValueError,
    ) as exc:
        raise DiscoveryPreviewError(
            "Cached discovery results could not be loaded: "
            + _controlled_message(exc, resolved_root)
        ) from exc
    if batch.selection_error:
        raise DiscoveryPreviewError(
            _controlled_message(batch.selection_error, resolved_root)
        )
    if not batch.outcomes:
        return None
    return _preview_result(
        batch,
        options,
        source_options,
        root=resolved_root,
        preview_kind="approved_source_cache",
    )


def _validated_selection(
    selected_companies: Sequence[str],
    sources: Sequence[DiscoverySourceOption],
) -> tuple[str, ...]:
    requested = {
        _norm(value): _display_text(value, "Unknown")
        for value in selected_companies
        if str(value or "").strip()
    }
    if not requested:
        raise DiscoveryPreviewError("Select at least one approved public source.")
    available = {_norm(source.company): source.company for source in sources}
    unknown = sorted(
        (requested[key] for key in set(requested) - set(available)),
        key=str.casefold,
    )
    if unknown:
        raise DiscoveryPreviewError(
            "The selected source is no longer approved or available: "
            + ", ".join(unknown)
        )
    return tuple(
        source.company for source in sources if _norm(source.company) in requested
    )


def _preview_options(*, max_results: int, timeout_seconds: float) -> DiscoveryOptions:
    if isinstance(max_results, bool):
        raise DiscoveryPreviewError(
            "Maximum results per company must be a whole number."
        )
    try:
        parsed_results = int(max_results)
    except (TypeError, ValueError) as exc:
        raise DiscoveryPreviewError(
            "Maximum results per company must be a whole number."
        ) from exc
    if isinstance(max_results, float) and not max_results.is_integer():
        raise DiscoveryPreviewError(
            "Maximum results per company must be a whole number."
        )
    if not 1 <= parsed_results <= MAX_PREVIEW_RESULTS:
        raise DiscoveryPreviewError(
            f"Maximum results per company must be between 1 and {MAX_PREVIEW_RESULTS}."
        )

    if isinstance(timeout_seconds, bool):
        raise DiscoveryPreviewError("Request timeout must be a number of seconds.")
    try:
        parsed_timeout = float(timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise DiscoveryPreviewError(
            "Request timeout must be a number of seconds."
        ) from exc
    if not 1 <= parsed_timeout <= MAX_TIMEOUT_SECONDS:
        raise DiscoveryPreviewError(
            f"Request timeout must be between 1 and {int(MAX_TIMEOUT_SECONDS)} seconds."
        )

    try:
        return DiscoveryOptions(
            max_results=parsed_results,
            timeout_seconds=parsed_timeout,
            max_response_bytes=DEFAULT_MAX_RESPONSE_BYTES,
            dry_run=True,
        )
    except DiscoveryAdapterError as exc:
        raise DiscoveryPreviewError(_controlled_message(exc, Path("."))) from exc


def _preview_result(
    batch: BatchDiscoveryResult,
    options: DiscoveryOptions,
    sources: Sequence[DiscoverySourceOption],
    *,
    root: Path,
    preview_kind: str = "approved_source_scan",
) -> DiscoveryPreviewResult:
    now = datetime.now(timezone.utc)
    source_views = tuple(_source_outcome_view(outcome) for outcome in batch.outcomes)
    source_by_company = {_norm(source.company): source for source in sources}
    analysis = _load_analysis_context(root)
    analysis_notices = list(analysis.notices)
    candidate_entries: list[DiscoveryCandidatePreview] = []
    for outcome in batch.outcomes:
        for candidate in outcome.candidates:
            candidate_entries.append(
                _candidate_preview(
                    candidate,
                    outcome,
                    source_by_company.get(_norm(outcome.company)),
                    analysis=analysis,
                    assessed_at=now,
                    notices=analysis_notices,
                )
            )
    candidate_entries = list(
        sort_discovery_candidate_previews(candidate_entries, sort_by="fit_desc")
    )
    candidate_payloads = tuple(
        candidate_from_dict(candidate_to_dict(candidate))
        for outcome in batch.outcomes
        for candidate in outcome.candidates
    )
    return DiscoveryPreviewResult(
        result_id=now.strftime("%Y%m%dT%H%M%S%fZ"),
        generated_at=now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        mode=batch.mode,
        selected_count=batch.selected_count,
        completed_count=batch.completed_count,
        failed_count=batch.failed_count,
        fetched_count=batch.fetched_count,
        normalized_count=batch.normalized_count,
        potential_new_count=batch.would_add_count,
        already_known_count=batch.already_known_count,
        warning_count=batch.warning_count,
        max_results=options.max_results,
        timeout_seconds=options.timeout_seconds,
        sources=source_views,
        candidates=tuple(candidate_entries),
        analysis_notices=tuple(_unique_text(analysis_notices)),
        preview_kind=preview_kind,
        candidate_payloads=candidate_payloads,
    )


def _load_analysis_context(root: Path) -> _AnalysisContext:
    notices: list[str] = []
    try:
        relevance_config = workspace_discovery_relevance(root)
    except (DiscoveryRelevanceConfigError, OSError, TypeError, ValueError) as exc:
        relevance_config = None
        notices.append(
            "Fit ranking is unavailable because its public-safe configuration "
            f"could not be loaded: {_controlled_message(exc, root)}"
        )

    try:
        career_preferences = workspace_career_preferences(root)
    except (OSError, TypeError, ValueError) as exc:
        career_preferences = {}
        notices.append(
            "Career-preference context could not be loaded; fit uses transparent "
            f"default location behavior: {_controlled_message(exc, root)}"
        )

    try:
        company_registry = load_company_career_source_registry(
            root / "config" / "company_career_sources.yaml"
        )
    except CompanySourceRegistryError as exc:
        company_registry = None
        notices.append(
            "Target-company context could not be loaded; jobs remain visible and "
            f"fit omits registry bonuses: {_controlled_message(exc, root)}"
        )

    qualification_path = root / "config" / "qualification_evidence.yaml"
    try:
        qualification_catalog = (
            load_qualification_evidence_catalog(qualification_path)
            if qualification_path.exists()
            else default_qualification_evidence_catalog()
        )
    except QualificationEvidenceError as exc:
        qualification_catalog = None
        notices.append(
            "Qualification evidence is unavailable because its public-safe "
            f"catalog could not be loaded: {_controlled_message(exc, root)}"
        )

    return _AnalysisContext(
        root=root,
        relevance_config=relevance_config,
        career_preferences=career_preferences,
        company_registry=company_registry,
        qualification_catalog=qualification_catalog,
        notices=tuple(notices),
    )


def build_discovery_candidate_preview(
    root: Path,
    candidate: DiscoveryCandidate,
    *,
    disposition: str,
    candidate_source_url: str = "",
    link_verified: bool = False,
    assessed_at: datetime | None = None,
) -> tuple[DiscoveryCandidatePreview, tuple[str, ...]]:
    """Analyze one already-normalized candidate without network or persistence."""
    if not isinstance(candidate, DiscoveryCandidate):
        raise DiscoveryPreviewError("The normalized candidate preview is invalid.")
    if validate_candidate(candidate).error_count:
        raise DiscoveryPreviewError("The normalized candidate preview is invalid.")
    if disposition not in {"potential_new", "already_known"}:
        raise DiscoveryPreviewError("The candidate preview disposition is invalid.")
    safe_url = _safe_https_url(candidate_source_url)
    if candidate_source_url and safe_url is None:
        raise DiscoveryPreviewError("The public job URL is invalid.")
    if safe_url is not None and candidate.canonical_source_url.strip() != safe_url[0]:
        raise DiscoveryPreviewError(
            "The public job URL does not match the normalized candidate."
        )
    if link_verified is True and safe_url is None:
        raise DiscoveryPreviewError("A verified public job URL is required.")

    analysis = _load_analysis_context(Path(root).resolve())
    notices = list(analysis.notices)
    source_url = safe_url[0] if safe_url is not None else ""
    relevance, confidence, qualification = _candidate_analysis(
        candidate,
        source_url if link_verified is True else "",
        analysis,
        assessed_at or datetime.now(timezone.utc),
        notices,
    )
    return (
        _candidate_preview_view(
            candidate,
            disposition=disposition,
            company_fallback=candidate.company,
            source_url=source_url,
            relevance=relevance,
            confidence=confidence,
            qualification=qualification,
        ),
        tuple(_unique_text(notices)),
    )


def sort_discovery_candidate_previews(
    candidates: Sequence[DiscoveryCandidatePreview],
    *,
    sort_by: str = "fit_desc",
) -> tuple[DiscoveryCandidatePreview, ...]:
    """Sort immutable preview rows without changing fit or compensation values."""
    if sort_by not in DISCOVERY_PREVIEW_SORTS:
        raise ValueError(f"Unsupported discovery preview sort: {sort_by}")
    return tuple(
        sorted(
            candidates,
            key=lambda candidate: _candidate_preview_sort_key(candidate, sort_by),
        )
    )


def _candidate_analysis(
    candidate: DiscoveryCandidate,
    source_url: str,
    analysis: _AnalysisContext,
    assessed_at: datetime,
    notices: list[str],
) -> tuple[
    DiscoveryRelevanceResult | None,
    ListingConfidenceResult | None,
    QualificationEvidenceAnalysis | None,
]:
    relevance: DiscoveryRelevanceResult | None = None
    if analysis.relevance_config is not None:
        try:
            relevance = triage_discovery_candidate(
                candidate,
                config=analysis.relevance_config,
                career_preferences=analysis.career_preferences,
                company_registry=analysis.company_registry,
            )
        except Exception as exc:  # noqa: BLE001 - keep one analysis failure isolated.
            notices.append(
                f"Fit is unavailable for internal preview {candidate.candidate_id}: "
                f"{_controlled_message(exc, analysis.root)}"
            )

    confidence: ListingConfidenceResult | None = None
    try:
        confidence = assess_listing_confidence(
            candidate,
            verified_job_url=source_url,
            assessed_at=assessed_at,
        )
    except Exception as exc:  # noqa: BLE001 - keep one analysis failure isolated.
        notices.append(
            "Listing confidence is unavailable for internal preview "
            f"{candidate.candidate_id}: {_controlled_message(exc, analysis.root)}"
        )

    qualification: QualificationEvidenceAnalysis | None = None
    if analysis.qualification_catalog is not None:
        try:
            qualification = analyze_candidate_qualifications(
                candidate,
                analysis.qualification_catalog,
            )
        except Exception as exc:  # noqa: BLE001 - keep one analysis failure isolated.
            notices.append(
                "Qualification evidence is unavailable for internal preview "
                f"{candidate.candidate_id}: {_controlled_message(exc, analysis.root)}"
            )
    return relevance, confidence, qualification


def _source_outcome_view(
    outcome: CompanyDiscoveryOutcome,
) -> DiscoverySourceOutcomeView:
    return DiscoverySourceOutcomeView(
        company=_display_text(outcome.company, "Unknown"),
        provider=_display_text(outcome.provider, "Unknown"),
        priority=_display_text(outcome.priority, "unknown"),
        status=_display_text(outcome.status, "unknown"),
        fetched_count=max(0, int(outcome.fetched_count)),
        normalized_count=max(0, int(outcome.normalized_count)),
        potential_new_count=outcome.would_add_count,
        already_known_count=max(0, int(outcome.already_known_count)),
        warning_count=outcome.warning_count,
        warnings=tuple(
            _display_text(value, "Controlled source warning.")
            for value in outcome.warnings
        ),
        error=_display_text(outcome.error, "") if outcome.error else "",
        coverage_complete=outcome.coverage.complete,
        coverage_reason=outcome.coverage.reason,
        cache_used=outcome.cache_used is True,
        cached_at=_display_text(outcome.cached_at, "") if outcome.cached_at else "",
    )


def _candidate_preview(
    candidate: DiscoveryCandidate,
    outcome: CompanyDiscoveryOutcome,
    source: DiscoverySourceOption | None,
    *,
    analysis: _AnalysisContext,
    assessed_at: datetime,
    notices: list[str],
) -> DiscoveryCandidatePreview:
    known_ids = set(outcome.already_known_candidate_ids)
    source_url, job_specific_source = _candidate_source_link(candidate, source)
    relevance, confidence, qualification = _candidate_analysis(
        candidate,
        source_url if job_specific_source else "",
        analysis,
        assessed_at,
        notices,
    )
    return _candidate_preview_view(
        candidate,
        disposition=(
            "already_known" if candidate.candidate_id in known_ids else "potential_new"
        ),
        company_fallback=outcome.company,
        source_url=source_url,
        relevance=relevance,
        confidence=confidence,
        qualification=qualification,
    )


def _candidate_preview_view(
    candidate: DiscoveryCandidate,
    *,
    disposition: str,
    company_fallback: str,
    source_url: str,
    relevance: DiscoveryRelevanceResult | None,
    confidence: ListingConfidenceResult | None,
    qualification: QualificationEvidenceAnalysis | None,
) -> DiscoveryCandidatePreview:
    compensation = analyze_candidate_compensation(candidate)
    return DiscoveryCandidatePreview(
        candidate_id=_display_text(candidate.candidate_id, "unknown"),
        disposition=disposition,
        title=_display_text(candidate.title, "Unknown"),
        company=_display_text(candidate.company or company_fallback, "Unknown"),
        location=_display_text(candidate.location, "Unknown"),
        work_model=_display_text(candidate.work_model, "Unknown"),
        compensation=_display_text(candidate.compensation_text, "Not stated"),
        source_url=source_url,
        public_preview=_candidate_public_preview(candidate),
        fit_score=relevance.relevance if relevance is not None else None,
        fit_band=relevance.band if relevance is not None else "unavailable",
        fit_reasons=tuple(relevance.reasons) if relevance is not None else (),
        listing_confidence=(
            confidence.level if confidence is not None else "unavailable"
        ),
        listing_evidence=confidence.evidence if confidence is not None else (),
        listing_warning_codes=(
            confidence.warning_codes if confidence is not None else ()
        ),
        listing_warnings=confidence.warnings if confidence is not None else (),
        listing_source_date=confidence.source_date if confidence is not None else "",
        listing_source_date_kind=(
            confidence.source_date_kind if confidence is not None else ""
        ),
        listing_age_days=confidence.age_days if confidence is not None else None,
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
            qualification.unresolved_required_count if qualification is not None else 0
        ),
        qualification_requirements=(
            qualification.requirements if qualification is not None else ()
        ),
        qualification_warnings=(
            qualification.warnings if qualification is not None else ()
        ),
    )


def _candidate_preview_sort_key(
    candidate: DiscoveryCandidatePreview,
    sort_by: str,
) -> tuple[Any, ...]:
    disposition = 0 if candidate.disposition == "potential_new" else 1
    fit = (
        candidate.fit_score is None,
        -(candidate.fit_score or 0.0),
        (
            REVIEW_BANDS.index(candidate.fit_band)
            if candidate.fit_band in REVIEW_BANDS
            else len(REVIEW_BANDS)
        ),
    )
    tie = (
        candidate.company.casefold(),
        candidate.title.casefold(),
        candidate.candidate_id.casefold(),
    )
    qualification = qualification_review_order_key(
        analysis_available=candidate.qualification_analysis_available,
        required_count=candidate.qualification_required_count,
        unresolved_required_count=candidate.qualification_unresolved_required_count,
    )
    annual_ceiling = candidate.annual_compensation_ceiling
    if sort_by == "fit_desc":
        return (disposition, *fit, *tie)
    if sort_by == "required_evidence_review":
        return (
            *qualification,
            annual_ceiling is None,
            -(annual_ceiling or 0.0),
            disposition,
            *fit,
            *tie,
        )
    if sort_by == "annual_ceiling_evidence_desc":
        return (
            annual_ceiling is None,
            -(annual_ceiling or 0.0),
            *qualification,
            disposition,
            *fit,
            *tie,
        )
    value = {
        "annual_ceiling_desc": candidate.annual_compensation_ceiling,
        "annual_midpoint_desc": candidate.annual_compensation_midpoint,
        "annual_floor_desc": candidate.annual_compensation_floor,
        "hourly_ceiling_desc": candidate.hourly_compensation_ceiling,
    }[sort_by]
    return (value is None, -(value or 0.0), disposition, *fit, *tie)


def _candidate_source_link(
    candidate: DiscoveryCandidate,
    source: DiscoverySourceOption | None,
) -> tuple[str, bool]:
    if source is None:
        return "", False
    canonical = _trusted_candidate_url(
        candidate.canonical_source_url, candidate, source
    )
    if canonical:
        return canonical, True
    for value in (source.provider_evidence_url, source.official_careers_url):
        fallback = _trusted_registry_url(value, source)
        if fallback:
            return fallback, False
    return "", False


def _candidate_public_preview(candidate: DiscoveryCandidate) -> str:
    value = (
        candidate.public_content
        if candidate.public_content_available and candidate.public_content.strip()
        else candidate.short_excerpt
    )
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return text[:MAX_PUBLIC_PREVIEW] or "No public-content preview is available."


def _trusted_candidate_url(
    value: str,
    candidate: DiscoveryCandidate,
    source: DiscoverySourceOption,
) -> str:
    safe = _safe_https_url(value)
    if safe is None:
        return ""
    text, parsed = safe
    host = (parsed.hostname or "").lower()
    provider = source.provider.casefold()
    path_parts = [part for part in parsed.path.split("/") if part]
    external_id = str(candidate.source_external_id or "").strip()
    source_identifier = source.source_identifier.strip()

    if host in PROVIDER_JOB_HOSTS.get(provider, set()):
        if provider in {"ashby", "lever"}:
            if path_parts != [source_identifier, external_id]:
                return ""
        elif provider == "greenhouse":
            query_values = [
                item
                for values in parse_qs(parsed.query, keep_blank_values=True).values()
                for item in values
            ]
            if source_identifier not in path_parts:
                return ""
            if external_id not in path_parts and external_id not in query_values:
                return ""
        return text

    trusted_hosts = _trusted_source_hosts(source)
    if host not in trusted_hosts:
        return ""
    evidence = _safe_https_url(source.provider_evidence_url)
    if evidence is not None and host == (evidence[1].hostname or "").lower():
        evidence_parts = [part for part in evidence[1].path.split("/") if part]
        if path_parts[: len(evidence_parts)] != evidence_parts:
            return ""
        if external_id and external_id not in path_parts:
            return ""
    return text


def _trusted_registry_url(value: str, source: DiscoverySourceOption) -> str:
    safe = _safe_https_url(value)
    if safe is None:
        return ""
    text, parsed = safe
    host = (parsed.hostname or "").lower()
    if host not in _trusted_source_hosts(source):
        return ""
    if host in PROVIDER_JOB_HOSTS.get(source.provider.casefold(), set()):
        path_parts = [part for part in parsed.path.split("/") if part]
        if not path_parts or path_parts[0] != source.source_identifier:
            return ""
    return text


def _trusted_source_hosts(source: DiscoverySourceOption) -> set[str]:
    hosts: set[str] = set()
    for value in (source.official_careers_url, source.provider_evidence_url):
        safe = _safe_https_url(value)
        if safe is not None:
            hosts.add((safe[1].hostname or "").lower())
    if source.careers_domain:
        hosts.add(source.careers_domain.casefold())
    hosts.update(PROVIDER_JOB_HOSTS.get(source.provider.casefold(), set()))
    return {host for host in hosts if host}


def _safe_https_url(value: str):
    text = str(value or "").strip()
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port not in {None, 443}
        or _unsafe_url_path(parsed.path)
    ):
        return None
    return text, parsed


def _controlled_message(exc: object, root: Path) -> str:
    return controlled_message(
        exc, fallback="Controlled discovery-preview error.", root=root
    )


def _display_text(value: object, fallback: str, *, limit: int = 500) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()[:limit]
    return text or fallback


def _unique_text(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result
