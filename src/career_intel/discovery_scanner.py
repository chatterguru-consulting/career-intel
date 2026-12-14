"""Approved public-source discovery scanner.

The scanner is the boundary between live structured adapters and the local
human-review queue. It never promotes candidates into raw opportunity captures.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from .adapters import (
    create_discovery_adapter,
    is_supported_discovery_contract,
    is_supported_discovery_provider,
)
from .adapters.base import (
    DiscoveryAdapterError,
    DiscoveryCoverage,
    DiscoveryCoverageCause,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
    JsonHttpTransport,
)
from .company_sources import (
    CompanyCareerSource,
    CompanySourceRegistryError,
    CompanySourceValidationResult,
    load_company_career_source_registry,
    validate_company_source_registry,
)
from .discovery import (
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    ensure_candidate_id,
    normalize_url,
)
from .discovery_last_good import (
    DiscoveryLastGoodError,
    DiscoveryLastGoodStore,
)
from .text_helpers import (
    norm_space as _norm,
)

MAX_DISCOVERY_WORKERS = 8


class DiscoveryScanError(RuntimeError):
    """Controlled discovery-scan error surfaced by the CLI."""


class DiscoveryScanPolicyError(DiscoveryScanError):
    """Raised when a source is not approved for automated discovery."""


@dataclass
class _DiscoveryAttempt:
    source: CompanyCareerSource
    result: DiscoveryRunResult | None = None
    status: str = ""
    error: str = ""
    cache_used: bool = False
    cached_at: str = ""
    cache_warning: str = ""


class DiscoveryScanner:
    """Run approved source-specific adapters into the ignored review queue."""

    def __init__(self, root: Path, transport: JsonHttpTransport | None = None):
        self.root = Path(root)
        self.transport = transport

    def scan(
        self,
        company: str,
        *,
        options: DiscoveryOptions | None = None,
        write: bool = False,
    ) -> DiscoveryRunResult:
        source = self._approved_source(company)
        options = replace(options or DiscoveryOptions(), dry_run=not write)
        queue = DiscoveryQueue(self.root)
        queue_index = DiscoveryQueueIndex.from_queue(queue)
        adapter_result = self._discover_source(source, options=options)
        return self._finalize_source_result(
            source,
            adapter_result,
            write=write,
            queue=queue,
            queue_index=queue_index,
        )

    def scan_all(
        self,
        *,
        options: DiscoveryOptions | None = None,
        write: bool = False,
        excluded_companies: set[str] | None = None,
        included_companies: set[str] | None = None,
        progress_callback: (
            Callable[[CompanyDiscoveryOutcome, int, int], None] | None
        ) = None,
        max_workers: int = 1,
        update_last_good: bool = False,
        use_last_good_fallback: bool = False,
        last_good_store: DiscoveryLastGoodStore | None = None,
    ) -> BatchDiscoveryResult:
        options = replace(options or DiscoveryOptions(), dry_run=not write)
        worker_count = _validated_worker_count(max_workers)
        if write and (worker_count != 1 or update_last_good or use_last_good_fallback):
            raise DiscoveryAdapterError(
                "Concurrent or cached discovery is available only for dry-run previews."
            )
        sources, selection_error = self._selected_batch_sources(
            excluded_companies=excluded_companies,
            included_companies=included_companies,
        )
        if selection_error:
            return BatchDiscoveryResult(
                mode="write" if write else "dry-run",
                outcomes=[],
                selection_error=selection_error,
            )

        queue = DiscoveryQueue(self.root)
        queue_index = DiscoveryQueueIndex.from_queue(queue)
        store = (
            last_good_store
            if last_good_store is not None
            else (
                DiscoveryLastGoodStore(self.root)
                if update_last_good or use_last_good_fallback
                else None
            )
        )
        attempts = self._discover_batch(
            sources,
            options=options,
            max_workers=worker_count,
            update_last_good=update_last_good,
            use_last_good_fallback=use_last_good_fallback,
            last_good_store=store,
            progress_callback=progress_callback,
        )
        outcomes = [
            self._finalize_attempt(
                attempts[source.canonical_company_name],
                options=options,
                write=write,
                queue=queue,
                queue_index=queue_index,
            )
            for source in sources
        ]

        return BatchDiscoveryResult(
            mode="write" if write else "dry-run", outcomes=outcomes
        )

    def load_last_good(
        self,
        *,
        options: DiscoveryOptions | None = None,
        included_companies: set[str] | None = None,
        last_good_store: DiscoveryLastGoodStore | None = None,
    ) -> BatchDiscoveryResult:
        """Load validated ignored preview results without contacting providers."""
        options = replace(options or DiscoveryOptions(), dry_run=True)
        sources, selection_error = self._selected_batch_sources(
            included_companies=included_companies,
        )
        if selection_error:
            return BatchDiscoveryResult(
                mode="dry-run",
                outcomes=[],
                selection_error=selection_error,
            )
        store = last_good_store or DiscoveryLastGoodStore(self.root)
        queue = DiscoveryQueue(self.root)
        queue_index = DiscoveryQueueIndex.from_queue(queue)
        outcomes: list[CompanyDiscoveryOutcome] = []
        for source in sources:
            try:
                cached = store.load(source, max_results=options.max_results)
            except DiscoveryLastGoodError:
                outcomes.append(
                    CompanyDiscoveryOutcome.from_error(
                        source,
                        mode="dry-run",
                        status="cache_error",
                        error="Ignored invalid local last-good preview state.",
                    )
                )
                continue
            if cached is None:
                continue
            attempt = _DiscoveryAttempt(
                source=source,
                result=cached.result,
                status="cached",
                cache_used=True,
                cached_at=cached.cached_at,
            )
            outcomes.append(
                self._finalize_attempt(
                    attempt,
                    options=options,
                    write=False,
                    queue=queue,
                    queue_index=queue_index,
                )
            )
        return BatchDiscoveryResult(mode="dry-run", outcomes=outcomes)

    def automation_ready_sources(self) -> list[CompanyCareerSource]:
        """Return the validated, deterministically ordered batch source set."""
        registry_path = self.root / "config" / "company_career_sources.yaml"
        try:
            registry = load_company_career_source_registry(registry_path)
        except CompanySourceRegistryError as exc:
            raise DiscoveryScanPolicyError(str(exc)) from exc

        validation = validate_company_source_registry(
            registry,
            today=datetime.now().astimezone().date(),
        )
        global_errors = [
            issue
            for issue in validation.issues
            if issue.severity == "error" and not issue.company
        ]
        if global_errors:
            details = "; ".join(
                f"{issue.code}: {issue.message}" for issue in global_errors
            )
            raise DiscoveryScanPolicyError(
                f"Company source registry has blocking errors: {details}"
            )

        automation_ready_sources = registry.automation_ready_entries(validation)
        ready_names = {
            entry.canonical_company_name for entry in automation_ready_sources
        }
        return ordered_discovery_sources(
            [
                source
                for source in automation_ready_sources
                if not _source_approval_reasons(
                    source, validation=validation, ready_names=ready_names
                )
            ]
        )

    def _selected_batch_sources(
        self,
        *,
        excluded_companies: set[str] | None = None,
        included_companies: set[str] | None = None,
    ) -> tuple[list[CompanyCareerSource], str]:
        sources = self.automation_ready_sources()
        if not sources:
            return [], "No automation-ready company sources are available."
        if included_companies is not None:
            included = {
                name.casefold() for name in included_companies if str(name).strip()
            }
            available = {source.canonical_company_name.casefold() for source in sources}
            unknown = sorted(included - available)
            if not included:
                return [], "Select at least one automation-ready company source."
            if unknown:
                return (
                    [],
                    "Selected companies are not automation-ready: "
                    + ", ".join(unknown),
                )
            sources = [
                source
                for source in sources
                if source.canonical_company_name.casefold() in included
            ]
        excluded = {name.casefold() for name in (excluded_companies or set())}
        sources = [
            source
            for source in sources
            if source.canonical_company_name.casefold() not in excluded
        ]
        if included_companies is not None and not sources:
            return (
                [],
                "No selected automation-ready company sources remain after exclusions.",
            )
        return sources, ""

    def _discover_batch(
        self,
        sources: list[CompanyCareerSource],
        *,
        options: DiscoveryOptions,
        max_workers: int,
        update_last_good: bool,
        use_last_good_fallback: bool,
        last_good_store: DiscoveryLastGoodStore | None,
        progress_callback: Callable[[CompanyDiscoveryOutcome, int, int], None] | None,
    ) -> dict[str, _DiscoveryAttempt]:
        attempts: dict[str, _DiscoveryAttempt] = {}
        total_sources = len(sources)

        def prepare(attempt: _DiscoveryAttempt) -> _DiscoveryAttempt:
            return self._apply_last_good_policy(
                attempt,
                options=options,
                update_last_good=update_last_good,
                use_last_good_fallback=use_last_good_fallback,
                last_good_store=last_good_store,
            )

        if max_workers == 1 or len(sources) <= 1:
            for completed, source in enumerate(sources, start=1):
                attempt = prepare(self._attempt_source(source, options=options))
                attempts[source.canonical_company_name] = attempt
                if progress_callback is not None:
                    progress_callback(
                        _progress_outcome(attempt, options=options),
                        completed,
                        total_sources,
                    )
            return attempts

        with ThreadPoolExecutor(
            max_workers=min(max_workers, total_sources),
            thread_name_prefix="career-discovery",
        ) as executor:
            futures = {
                executor.submit(self._attempt_source, source, options=options): source
                for source in sources
            }
            for completed, future in enumerate(as_completed(futures), start=1):
                source = futures[future]
                attempt = prepare(future.result())
                attempts[source.canonical_company_name] = attempt
                if progress_callback is not None:
                    progress_callback(
                        _progress_outcome(attempt, options=options),
                        completed,
                        total_sources,
                    )
        return attempts

    def _attempt_source(
        self,
        source: CompanyCareerSource,
        *,
        options: DiscoveryOptions,
    ) -> _DiscoveryAttempt:
        try:
            result = self._discover_source(source, options=options)
        except DiscoveryAdapterError as exc:
            return _DiscoveryAttempt(
                source=source,
                status="policy_error",
                error=_safe_error(exc),
            )
        except DiscoveryProviderError as exc:
            return _DiscoveryAttempt(
                source=source,
                status="provider_error",
                error=_safe_error(exc),
            )
        return _DiscoveryAttempt(source=source, result=result)

    def _apply_last_good_policy(
        self,
        attempt: _DiscoveryAttempt,
        *,
        options: DiscoveryOptions,
        update_last_good: bool,
        use_last_good_fallback: bool,
        last_good_store: DiscoveryLastGoodStore | None,
    ) -> _DiscoveryAttempt:
        if attempt.result is not None:
            if update_last_good and last_good_store is not None:
                try:
                    last_good_store.save(
                        attempt.source,
                        attempt.result,
                        max_results=options.max_results,
                    )
                except (DiscoveryLastGoodError, OSError, ValueError):
                    attempt.cache_warning = (
                        "The live result is usable, but its local last-good "
                        "preview could not be updated."
                    )
            return attempt
        if (
            attempt.status != "provider_error"
            or not use_last_good_fallback
            or last_good_store is None
        ):
            return attempt
        try:
            cached = last_good_store.load(
                attempt.source,
                max_results=options.max_results,
            )
        except DiscoveryLastGoodError:
            attempt.cache_warning = "Ignored invalid local last-good preview state."
            return attempt
        if cached is None:
            return attempt
        attempt.result = cached.result
        attempt.status = "provider_error_cached"
        attempt.cache_used = True
        attempt.cached_at = cached.cached_at
        return attempt

    def _discover_source(
        self,
        source: CompanyCareerSource,
        *,
        options: DiscoveryOptions,
    ) -> DiscoveryRunResult:
        adapter = create_discovery_adapter(source, transport=self.transport)
        return adapter.discover(source, options)

    def _finalize_attempt(
        self,
        attempt: _DiscoveryAttempt,
        *,
        options: DiscoveryOptions,
        write: bool,
        queue: DiscoveryQueue,
        queue_index: DiscoveryQueueIndex,
    ) -> CompanyDiscoveryOutcome:
        source = attempt.source
        if attempt.result is None:
            outcome = CompanyDiscoveryOutcome.from_error(
                source,
                mode="write" if write else "dry-run",
                status=attempt.status,
                error=attempt.error,
            )
            if attempt.cache_warning:
                outcome.warnings.append(attempt.cache_warning)
            return outcome

        result = self._finalize_source_result(
            source,
            attempt.result,
            write=write,
            queue=queue,
            queue_index=queue_index,
        )
        outcome = CompanyDiscoveryOutcome.from_run_result(source, result)
        if attempt.cache_warning:
            outcome.warnings.append(attempt.cache_warning)
            outcome.status = "success_with_warnings"
        if attempt.cache_used:
            outcome.status = attempt.status or "cached"
            outcome.error = attempt.error
            outcome.cache_used = True
            outcome.cached_at = attempt.cached_at
            outcome.set_coverage(
                DiscoveryCoverage(
                    complete=False,
                    cause=(
                        DiscoveryCoverageCause.CACHED_AFTER_PROVIDER_ERROR
                        if attempt.status == "provider_error_cached"
                        else DiscoveryCoverageCause.CACHED_RESULT
                    ),
                )
            )
            outcome.warnings.append(
                "Showing a local last-good preview; it is not evidence that "
                "these postings remain open."
            )
        return outcome

    def _finalize_source_result(
        self,
        source: CompanyCareerSource,
        adapter_result: DiscoveryRunResult,
        *,
        write: bool,
        queue: DiscoveryQueue,
        queue_index: DiscoveryQueueIndex,
    ) -> DiscoveryRunResult:
        warnings = list(adapter_result.warnings)
        already_known_ids: list[str] = []
        written_ids: list[str] = []
        failed_write_ids: list[str] = []

        for candidate in adapter_result.candidates:
            ensure_candidate_id(candidate)
            known_reason = queue_index.known_reason(candidate)
            if known_reason:
                already_known_ids.append(candidate.candidate_id)
                continue
            if write:
                try:
                    queue.add_candidate(candidate)
                except DiscoveryQueueError as exc:
                    failed_write_ids.append(candidate.candidate_id)
                    warnings.append(f"Could not queue {candidate.candidate_id}: {exc}")
                    continue
                written_ids.append(candidate.candidate_id)
                queue_index.observe(candidate)
            else:
                queue_index.observe(candidate)

        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider=adapter_result.provider,
            mode="write" if write else "dry-run",
            fetched_count=adapter_result.fetched_count,
            normalized_count=adapter_result.normalized_count,
            written_count=len(written_ids),
            already_known_count=len(already_known_ids),
            warnings=warnings,
            candidates=adapter_result.candidates,
            written_candidate_ids=written_ids,
            already_known_candidate_ids=already_known_ids,
            failed_write_candidate_ids=failed_write_ids,
            coverage=adapter_result.coverage,
        )

    def _approved_source(self, company: str) -> CompanyCareerSource:
        try:
            registry = load_company_career_source_registry(
                self.root / "config" / "company_career_sources.yaml"
            )
            source = registry.find(company)
        except CompanySourceRegistryError as exc:
            raise DiscoveryScanPolicyError(str(exc)) from exc

        validation = validate_company_source_registry(
            registry,
            today=datetime.now().astimezone().date(),
        )
        ready_names = {
            entry.canonical_company_name
            for entry in registry.automation_ready_entries(validation)
        }
        reasons = _source_approval_reasons(
            source, validation=validation, ready_names=ready_names
        )
        if reasons:
            raise DiscoveryScanPolicyError(
                f"{source.canonical_company_name} is not approved for live discovery: "
                + "; ".join(reasons)
            )
        return source


def scan_company(
    root: Path,
    company: str,
    *,
    options: DiscoveryOptions | None = None,
    write: bool = False,
    transport: JsonHttpTransport | None = None,
) -> DiscoveryRunResult:
    """Convenience wrapper for tests and programmatic callers."""
    return DiscoveryScanner(root, transport=transport).scan(
        company, options=options, write=write
    )


def _source_readiness_reasons(source: CompanyCareerSource) -> list[str]:
    reasons: list[str] = []
    if not source.enabled:
        reasons.append("source is disabled")
    if not source.official_careers_url:
        reasons.append("official careers URL is missing")
    if not is_supported_discovery_provider(source.discovery_provider):
        reasons.append(
            f"no live adapter is implemented for discovery_provider={source.discovery_provider}"
        )
    if is_supported_discovery_provider(
        source.discovery_provider
    ) and not is_supported_discovery_contract(
        source.discovery_provider,
        source.discovery_mode,
        source.source_policy_status,
    ):
        reasons.append(
            "discovery_mode/source_policy_status pair is not implemented for "
            f"provider={source.discovery_provider}"
        )
    if not source.source_identifier:
        reasons.append("source_identifier is required")
    if not source.provider_evidence_url:
        reasons.append("provider_evidence_url is required")
    if not source.source_policy_reviewed_at:
        reasons.append("source_policy_reviewed_at is required")
    return reasons


def _source_approval_reasons(
    source: CompanyCareerSource,
    *,
    validation: CompanySourceValidationResult,
    ready_names: set[str],
) -> list[str]:
    blockers = [
        issue
        for issue in validation.issues
        if issue.severity == "error"
        and issue.company in {"", source.canonical_company_name}
    ]
    stale_review_warnings = [
        issue
        for issue in validation.issues
        if issue.severity == "warning"
        and issue.company == source.canonical_company_name
        and issue.code == "stale_source_policy_review"
    ]
    reasons = _source_readiness_reasons(source)
    if source.canonical_company_name not in ready_names:
        reasons.append(
            "source is not automation-ready in config/company_career_sources.yaml"
        )
    if blockers:
        reasons.extend(f"{issue.code}: {issue.message}" for issue in blockers)
    if stale_review_warnings:
        reasons.extend(
            f"{issue.code}: {issue.message}" for issue in stale_review_warnings
        )
    return reasons


PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "watch": 3}


def ordered_discovery_sources(
    sources: list[CompanyCareerSource],
) -> list[CompanyCareerSource]:
    """Order by scan priority only; this is not employer quality or fit ranking."""
    return sorted(
        sources,
        key=lambda source: (
            PRIORITY_ORDER.get(str(source.priority or "").strip().lower(), 4),
            source.canonical_company_name.casefold(),
        ),
    )


@dataclass
class CompanyDiscoveryOutcome:
    company: str
    provider: str
    priority: str
    status: str
    mode: str
    source_identifier: str = ""
    fetched_count: int = 0
    normalized_count: int = 0
    written_count: int = 0
    already_known_count: int = 0
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    candidates: list[DiscoveryCandidate] = field(default_factory=list)
    written_candidate_ids: list[str] = field(default_factory=list)
    already_known_candidate_ids: list[str] = field(default_factory=list)
    failed_write_candidate_ids: list[str] = field(default_factory=list)
    coverage_complete: bool | None = None
    coverage_reason: DiscoveryCoverageCause | str | None = None
    coverage: DiscoveryCoverage | None = None
    cache_used: bool = False
    cached_at: str = ""

    def __post_init__(self) -> None:
        self.warnings = list(self.warnings)
        self.candidates = list(self.candidates)
        self.written_candidate_ids = list(self.written_candidate_ids)
        self.already_known_candidate_ids = list(self.already_known_candidate_ids)
        self.failed_write_candidate_ids = list(self.failed_write_candidate_ids)
        if self.coverage is None:
            self.coverage = DiscoveryCoverage.from_legacy(
                False if self.coverage_complete is None else self.coverage_complete,
                DiscoveryCoverageCause.NOT_REPORTED
                if self.coverage_reason is None
                else self.coverage_reason,
            )
        elif not isinstance(self.coverage, DiscoveryCoverage):
            raise DiscoveryAdapterError("Discovery coverage must use DiscoveryCoverage.")
        elif self.coverage_complete is not None or self.coverage_reason is not None:
            legacy = DiscoveryCoverage.from_legacy(
                False if self.coverage_complete is None else self.coverage_complete,
                DiscoveryCoverageCause.NOT_REPORTED
                if self.coverage_reason is None
                else self.coverage_reason,
            )
            if legacy != self.coverage:
                raise DiscoveryAdapterError("Discovery coverage fields disagree.")
        self.coverage_complete = self.coverage.complete
        self.coverage_reason = self.coverage.cause

    def set_coverage(self, coverage: DiscoveryCoverage) -> None:
        self.coverage = coverage
        self.coverage_complete = coverage.complete
        self.coverage_reason = coverage.cause

    @classmethod
    def from_run_result(
        cls, source: CompanyCareerSource, result: DiscoveryRunResult
    ) -> CompanyDiscoveryOutcome:
        status = "success_with_warnings" if result.warning_count else "success"
        return cls(
            company=result.company,
            provider=result.provider,
            priority=source.priority,
            status=status,
            mode=result.mode,
            source_identifier=source.source_identifier,
            fetched_count=result.fetched_count,
            normalized_count=result.normalized_count,
            written_count=result.written_count,
            already_known_count=result.already_known_count,
            warnings=result.warnings,
            candidates=result.candidates,
            written_candidate_ids=result.written_candidate_ids,
            already_known_candidate_ids=result.already_known_candidate_ids,
            failed_write_candidate_ids=result.failed_write_candidate_ids,
            coverage=result.coverage,
        )

    @classmethod
    def from_error(
        cls,
        source: CompanyCareerSource,
        *,
        mode: str,
        status: str,
        error: str,
    ) -> CompanyDiscoveryOutcome:
        return cls(
            company=source.canonical_company_name,
            provider=str(source.discovery_provider or "unknown").title(),
            priority=source.priority,
            status=status,
            mode=mode,
            source_identifier=source.source_identifier,
            error=_safe_error(error),
            coverage=DiscoveryCoverage(
                complete=False,
                cause=DiscoveryCoverageCause(status),
            ),
        )

    @property
    def warning_count(self) -> int:
        return len(self.warnings)

    @property
    def failed_write_count(self) -> int:
        return len(self.failed_write_candidate_ids)

    @property
    def would_add_count(self) -> int:
        return max(
            0,
            self.normalized_count - self.already_known_count - self.failed_write_count,
        )

    @property
    def added_or_would_add_count(self) -> int:
        return self.written_count if self.mode == "write" else self.would_add_count

    @property
    def completed(self) -> bool:
        return self.status in {"success", "success_with_warnings"}

    @property
    def failed(self) -> bool:
        return self.status in {
            "policy_error",
            "provider_error",
            "provider_error_cached",
            "cache_error",
        }

    @property
    def exit_severity(self) -> int:
        if self.status in {"provider_error", "provider_error_cached"}:
            return 3
        if self.status in {"policy_error", "cache_error"}:
            return 2
        if self.status == "success_with_warnings":
            return 1
        return 0


@dataclass
class BatchDiscoveryResult:
    mode: str
    outcomes: list[CompanyDiscoveryOutcome]
    selection_error: str = ""

    @property
    def selected_count(self) -> int:
        return len(self.outcomes)

    @property
    def attempted_count(self) -> int:
        return len(self.outcomes)

    @property
    def completed_count(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.completed)

    @property
    def failed_count(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.failed)

    @property
    def fetched_count(self) -> int:
        return sum(outcome.fetched_count for outcome in self.outcomes)

    @property
    def normalized_count(self) -> int:
        return sum(outcome.normalized_count for outcome in self.outcomes)

    @property
    def written_count(self) -> int:
        return sum(outcome.written_count for outcome in self.outcomes)

    @property
    def would_add_count(self) -> int:
        return sum(outcome.would_add_count for outcome in self.outcomes)

    @property
    def added_or_would_add_count(self) -> int:
        return self.written_count if self.mode == "write" else self.would_add_count

    @property
    def already_known_count(self) -> int:
        return sum(outcome.already_known_count for outcome in self.outcomes)

    @property
    def failed_write_count(self) -> int:
        return sum(outcome.failed_write_count for outcome in self.outcomes)

    @property
    def warning_count(self) -> int:
        return sum(outcome.warning_count for outcome in self.outcomes)

    @property
    def exit_code(self) -> int:
        severity = max((outcome.exit_severity for outcome in self.outcomes), default=0)
        if self.selection_error:
            severity = max(severity, 2)
        return severity


@dataclass
class DiscoveryQueueIndex:
    queue_candidate_ids: set[str]
    raw_capture_candidate_ids: set[str]
    source_external_keys: set[tuple[str, str]]
    queue_canonical_urls: set[str]
    raw_capture_urls: set[str]

    @classmethod
    def from_queue(cls, queue: DiscoveryQueue) -> DiscoveryQueueIndex:
        candidates = queue.list_candidates()
        raw_keys = queue.raw_capture_duplicate_keys()
        return cls(
            queue_candidate_ids={candidate.candidate_id for candidate in candidates},
            raw_capture_candidate_ids=set(raw_keys.candidate_ids),
            source_external_keys={
                key
                for candidate in candidates
                if (key := _source_external_key(candidate))
            },
            queue_canonical_urls={
                url
                for candidate in candidates
                if (url := _candidate_canonical_url(candidate))
            },
            raw_capture_urls=set(raw_keys.source_urls),
        )

    def observe(self, candidate: DiscoveryCandidate) -> None:
        self.queue_candidate_ids.add(candidate.candidate_id)
        key = _source_external_key(candidate)
        if key:
            self.source_external_keys.add(key)
        canonical_url = _candidate_canonical_url(candidate)
        if canonical_url:
            self.queue_canonical_urls.add(canonical_url)

    def known_reason(self, candidate: DiscoveryCandidate) -> str:
        if candidate.candidate_id in self.queue_candidate_ids:
            return "candidate already exists in discovery queue"
        if candidate.candidate_id in self.raw_capture_candidate_ids:
            return "same discovery candidate ID already exists in raw capture"
        if candidate.source_name and candidate.source_external_id:
            key = _source_external_key(candidate)
            if key in self.source_external_keys:
                return "same source name and external ID"
        canonical_url = _candidate_canonical_url(candidate)
        if canonical_url and canonical_url in self.queue_canonical_urls:
            return "same normalized canonical source URL"
        if canonical_url and canonical_url in self.raw_capture_urls:
            return "same canonical source URL already exists in raw capture"
        return ""


def _candidate_canonical_url(candidate: DiscoveryCandidate) -> str:
    return normalize_url(candidate.canonical_source_url)


def _source_external_key(candidate: DiscoveryCandidate) -> tuple[str, str] | None:
    if not (candidate.source_name and candidate.source_external_id):
        return None
    return (_norm(candidate.source_name), _norm(candidate.source_external_id))


def _validated_worker_count(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DiscoveryAdapterError("max_workers must be a whole number.")
    if not 1 <= value <= MAX_DISCOVERY_WORKERS:
        raise DiscoveryAdapterError(
            f"max_workers must be between 1 and {MAX_DISCOVERY_WORKERS}."
        )
    return value


def _progress_outcome(
    attempt: _DiscoveryAttempt,
    *,
    options: DiscoveryOptions,
) -> CompanyDiscoveryOutcome:
    if attempt.result is None:
        outcome = CompanyDiscoveryOutcome.from_error(
            attempt.source,
            mode="dry-run" if options.dry_run else "write",
            status=attempt.status,
            error=attempt.error,
        )
    else:
        outcome = CompanyDiscoveryOutcome.from_run_result(
            attempt.source,
            attempt.result,
        )
    if attempt.cache_warning:
        outcome.warnings.append(attempt.cache_warning)
        if outcome.status == "success":
            outcome.status = "success_with_warnings"
    if attempt.cache_used:
        outcome.status = attempt.status or "cached"
        outcome.error = attempt.error
        outcome.cache_used = True
        outcome.cached_at = attempt.cached_at
        outcome.set_coverage(
            DiscoveryCoverage(
                complete=False,
                cause=(
                    DiscoveryCoverageCause.CACHED_AFTER_PROVIDER_ERROR
                    if attempt.status == "provider_error_cached"
                    else DiscoveryCoverageCause.CACHED_RESULT
                ),
            )
        )
    return outcome


def _safe_error(value) -> str:
    text = str(value or "").strip().replace("\r", " ").replace("\n", " ")
    return text[:500] if text else "Controlled discovery error."
