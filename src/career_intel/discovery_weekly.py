"""Provider-neutral discovery change detection and local weekly briefing."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .adapters.base import (
    DiscoveryAdapterError,
    DiscoveryCoverage,
    DiscoveryCoverageCause,
    DiscoveryOptions,
)
from .company_sources import CompanyCareerSource
from .discovery import DISCOVERY_STATUSES, DiscoveryCandidate, DiscoveryQueue, ensure_candidate_id, normalize_url
from .discovery_scanner import BatchDiscoveryResult, CompanyDiscoveryOutcome, DiscoveryScanner
from .text_helpers import (
    norm_space as _norm,
    utc_iso_seconds as _iso_timestamp,
)


WEEKLY_STATE_SCHEMA_VERSION = "1"
CHANGE_CLASSIFICATIONS = (
    "new",
    "updated",
    "unchanged",
    "possibly_closed",
    "possible_repost",
    "indeterminate",
)
MAX_STATE_BYTES = 10 * 1024 * 1024
MAX_SNAPSHOT_ENTRIES = 5000
MAX_STATE_SOURCES = 500
MAX_STATE_TEXT = 4000
SOURCE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,179}$")
VOLATILE_EXTRA_TOKENS = {
    "apply",
    "application",
    "conflict",
    "created",
    "discovered",
    "duplicate",
    "feedback",
    "first_published",
    "human",
    "id",
    "identifier",
    "lifecycle",
    "private",
    "published",
    "review",
    "retrieved",
    "source_identifier",
    "status",
    "updated",
}


class DiscoveryWeeklyError(RuntimeError):
    """Controlled weekly-discovery state or briefing error."""


@dataclass
class SnapshotEntry:
    candidate_id: str
    source_name: str
    source_external_id: str
    fingerprint: str
    canonical_url: str
    title: str
    company: str
    location: str
    first_seen_at: str
    last_seen_at: str
    last_classification: str
    present: bool = True
    extra_fields: dict[str, Any] = field(default_factory=dict)


@dataclass
class SourceSnapshot:
    schema_version: str
    source_key: str
    company: str
    provider: str
    source_identifier: str
    snapshot_at: str
    coverage_complete: bool
    entries: dict[str, SnapshotEntry] = field(default_factory=dict)
    extra_fields: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChangeObservation:
    company: str
    provider: str
    candidate_id: str
    classification: str
    title: str
    location: str
    canonical_url: str
    reason: str
    previous_candidate_id: str = ""


@dataclass
class WeeklySourceOutcome:
    company: str
    provider: str
    source_identifier: str
    status: str
    baseline_status: str
    coverage_complete: bool | None = None
    coverage_reason: DiscoveryCoverageCause | str | None = None
    fetched_count: int = 0
    normalized_count: int = 0
    written_count: int = 0
    already_known_count: int = 0
    failed_write_count: int = 0
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    observations: list[ChangeObservation] = field(default_factory=list)
    baseline_advanced: bool = False
    coverage: DiscoveryCoverage | None = None

    def __post_init__(self) -> None:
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

    @property
    def change_counts(self) -> dict[str, int]:
        return {
            classification: sum(1 for item in self.observations if item.classification == classification)
            for classification in CHANGE_CLASSIFICATIONS
        }

    @property
    def completed(self) -> bool:
        return self.status in {"success", "success_with_warnings", "incomplete"}

    @property
    def failed(self) -> bool:
        return self.status in {"policy_error", "provider_error", "state_error"}


@dataclass
class WeeklyRunRecord:
    schema_version: str
    generated_at: str
    mode: str
    selected_count: int
    completed_count: int
    failed_count: int
    incomplete_count: int
    change_counts: dict[str, int]
    queue_counts: dict[str, int]
    queue_backlog: dict[str, int]
    source_records: list[dict[str, Any]]
    extra_fields: dict[str, Any] = field(default_factory=dict)


@dataclass
class WeeklyDiscoveryResult:
    generated_at: str
    mode: str
    batch_result: BatchDiscoveryResult
    source_outcomes: list[WeeklySourceOutcome]
    queue_backlog: dict[str, int]
    run_record_path: Path | None = None
    output_path: Path | None = None

    @property
    def selected_count(self) -> int:
        return len(self.source_outcomes)

    @property
    def completed_count(self) -> int:
        return sum(1 for item in self.source_outcomes if item.completed)

    @property
    def failed_count(self) -> int:
        return sum(1 for item in self.source_outcomes if item.failed)

    @property
    def incomplete_count(self) -> int:
        return sum(1 for item in self.source_outcomes if item.completed and not item.coverage_complete)

    @property
    def complete_count(self) -> int:
        return sum(1 for item in self.source_outcomes if item.completed and item.coverage_complete)

    @property
    def change_counts(self) -> dict[str, int]:
        counts = {classification: 0 for classification in CHANGE_CLASSIFICATIONS}
        for source in self.source_outcomes:
            for classification, count in source.change_counts.items():
                counts[classification] += count
        return counts

    @property
    def warning_count(self) -> int:
        return sum(len(item.warnings) for item in self.source_outcomes)

    @property
    def exit_code(self) -> int:
        severity = self.batch_result.exit_code
        if self.incomplete_count or self.warning_count:
            severity = max(severity, 1)
        if any(item.status == "state_error" for item in self.source_outcomes):
            severity = max(severity, 2)
        return severity


class DiscoveryStateStore:
    """Read and atomically write ignored local comparison state."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.cache_dir = self.root / "data" / "discovery" / "cache"
        self.logs_dir = self.root / "data" / "discovery" / "logs"

    def snapshot_path(self, source: CompanyCareerSource) -> Path:
        return self.cache_dir / f"{source_state_key(source.discovery_provider, source.source_identifier)}.json"

    def load_snapshot(self, source: CompanyCareerSource) -> SourceSnapshot | None:
        path = self.snapshot_path(source)
        if not path.exists():
            return None
        snapshot = load_source_snapshot(path)
        expected_key = source_state_key(source.discovery_provider, source.source_identifier)
        if snapshot.source_key != expected_key:
            raise DiscoveryWeeklyError(f"Snapshot source key does not match its approved source: {path.name}")
        if _norm(snapshot.company) != _norm(source.canonical_company_name):
            raise DiscoveryWeeklyError(f"Snapshot company does not match its approved source: {path.name}")
        if _norm(snapshot.provider) != _norm(source.discovery_provider):
            raise DiscoveryWeeklyError(f"Snapshot provider does not match its approved source: {path.name}")
        if snapshot.source_identifier != source.source_identifier:
            raise DiscoveryWeeklyError(f"Snapshot source identifier does not match its approved source: {path.name}")
        return snapshot

    def save_snapshot(self, snapshot: SourceSnapshot) -> Path:
        path = self.cache_dir / f"{snapshot.source_key}.json"
        _validate_snapshot(snapshot, source_path=path)
        _atomic_write_json(path, source_snapshot_to_dict(snapshot))
        return path

    def save_run_record(self, record: WeeklyRunRecord) -> Path:
        _validate_run_record(record)
        stamp = _compact_timestamp(record.generated_at)
        path = self.logs_dir / f"weekly-{stamp}.json"
        collision = 2
        while path.exists() and collision <= 9999:
            path = self.logs_dir / f"weekly-{stamp}-{collision}.json"
            collision += 1
        if path.exists():
            raise DiscoveryWeeklyError("Could not allocate a unique weekly discovery run-record filename.")
        _atomic_write_json(path, weekly_run_record_to_dict(record))
        return path


def source_state_key(provider: str, source_identifier: str) -> str:
    raw = f"{_norm(provider)}:{source_identifier.strip()}"
    provider_slug = _safe_slug(provider, 32)
    identifier_slug = _safe_slug(source_identifier, 96)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    key = f"{provider_slug}--{identifier_slug}-{digest}"
    if not SOURCE_KEY_RE.fullmatch(key):
        raise DiscoveryWeeklyError("Could not create a safe discovery source key.")
    return key


def candidate_public_fingerprint(candidate: DiscoveryCandidate) -> str:
    """Hash normalized public posting fields, excluding runtime and human state."""
    public_fields = {
        "canonical_source_url": normalize_url(candidate.canonical_source_url),
        "clearance_text": candidate.clearance_text,
        "company": candidate.company,
        "compensation_text": candidate.compensation_text,
        "customer": candidate.customer,
        "location": candidate.location,
        "opportunity_type": candidate.opportunity_type,
        "prime": candidate.prime,
        "public_content": candidate.public_content,
        "public_content_available": candidate.public_content_available,
        "short_excerpt": candidate.short_excerpt,
        "title": candidate.title,
        "work_model": candidate.work_model,
        "provider_fields": {
            key: value
            for key, value in candidate.extra_fields.items()
            if not _volatile_extra_field(key)
        },
    }
    normalized = _normalize_fingerprint_value(public_fields)
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def run_discovery_weekly(
    root: Path,
    *,
    options: DiscoveryOptions | None = None,
    write: bool = False,
    scanner: DiscoveryScanner | None = None,
    now: datetime | None = None,
) -> WeeklyDiscoveryResult:
    root = Path(root)
    scanner = scanner or DiscoveryScanner(root)
    generated_at = _iso_timestamp(now)
    store = DiscoveryStateStore(root)
    sources = scanner.automation_ready_sources()

    baselines: dict[str, SourceSnapshot | None] = {}
    state_errors: dict[str, str] = {}
    for source in sources:
        try:
            baselines[source.canonical_company_name] = store.load_snapshot(source)
        except DiscoveryWeeklyError as exc:
            baselines[source.canonical_company_name] = None
            state_errors[source.canonical_company_name] = _safe_text(exc)

    batch = scanner.scan_all(options=options, write=write, excluded_companies=set(state_errors))
    batch_by_company = {outcome.company: outcome for outcome in batch.outcomes}
    weekly_sources: list[WeeklySourceOutcome] = []

    for source in sources:
        company = source.canonical_company_name
        if company in state_errors:
            weekly_sources.append(_snapshot_load_error_outcome(source, state_errors[company]))
            continue
        outcome = batch_by_company[company]
        baseline = baselines[company]
        weekly_source, next_snapshot = compare_source_outcome(source, outcome, baseline, generated_at)
        if write and next_snapshot is not None:
            try:
                store.save_snapshot(next_snapshot)
            except (OSError, DiscoveryWeeklyError) as exc:
                weekly_source.status = "state_error"
                weekly_source.warnings.append(f"Baseline was not advanced: {_safe_text(exc)}")
                weekly_source.baseline_status = "preserved" if baseline else "not_established"
            else:
                weekly_source.baseline_advanced = True
                weekly_source.baseline_status = "advanced" if baseline else "established"
        elif write:
            weekly_source.baseline_status = "preserved" if baseline else "not_established"
        weekly_sources.append(weekly_source)

    queue_backlog = _queue_backlog(DiscoveryQueue(root))
    result = WeeklyDiscoveryResult(
        generated_at=generated_at,
        mode="write" if write else "dry-run",
        batch_result=batch,
        source_outcomes=weekly_sources,
        queue_backlog=queue_backlog,
    )
    if write:
        record = build_weekly_run_record(result)
        result.run_record_path = store.save_run_record(record)
    return result


def _snapshot_load_error_outcome(source: CompanyCareerSource, error: str) -> WeeklySourceOutcome:
    return WeeklySourceOutcome(
        company=source.canonical_company_name,
        provider=str(source.discovery_provider or "unknown").title(),
        source_identifier=source.source_identifier,
        status="state_error",
        coverage=DiscoveryCoverage(
            complete=False, cause=DiscoveryCoverageCause.STATE_UNAVAILABLE
        ),
        baseline_status="load_failed_preserved",
        warnings=["Source scan skipped because its saved baseline could not be loaded."],
        error=error,
    )


def compare_source_outcome(
    source: CompanyCareerSource,
    outcome: CompanyDiscoveryOutcome,
    baseline: SourceSnapshot | None,
    observed_at: str,
) -> tuple[WeeklySourceOutcome, SourceSnapshot | None]:
    observations: list[ChangeObservation] = []
    prior_entries = baseline.entries if baseline else {}
    current: dict[str, DiscoveryCandidate] = {}
    for candidate in outcome.candidates:
        ensure_candidate_id(candidate)
        current[candidate.candidate_id] = candidate

    source_status = outcome.status
    complete = outcome.completed and outcome.coverage.complete
    if outcome.completed and not complete:
        source_status = "incomplete"

    if outcome.failed:
        for entry in sorted(prior_entries.values(), key=_snapshot_entry_sort_key):
            if entry.present:
                observations.append(_entry_observation(source, entry, "indeterminate", "Source scan did not complete."))
    else:
        missing_entries = [entry for candidate_id, entry in prior_entries.items() if candidate_id not in current]
        repost_pool = [entry for entry in missing_entries if not entry.present] if complete else []
        for candidate in sorted(current.values(), key=_candidate_sort_key):
            fingerprint = candidate_public_fingerprint(candidate)
            prior = prior_entries.get(candidate.candidate_id)
            if prior is not None and prior.present:
                classification = "unchanged" if prior.fingerprint == fingerprint else "updated"
                reason = "Stable identity and public fingerprint are unchanged."
                if classification == "updated":
                    reason = "Stable identity remains and the normalized public fingerprint changed."
                observations.append(_candidate_observation(source, candidate, classification, reason))
                continue
            if prior is not None:
                observations.append(
                    _candidate_observation(
                        source,
                        candidate,
                        "new",
                        "Stable identity returned after being absent from the last complete source identity set.",
                    )
                )
                continue
            repost = _possible_repost_match(candidate, repost_pool)
            if repost is not None:
                observations.append(
                    _candidate_observation(
                        source,
                        candidate,
                        "possible_repost",
                        "New stable identity strongly matches one previously missing posting.",
                        previous_candidate_id=repost.candidate_id,
                    )
                )
            else:
                observations.append(
                    _candidate_observation(source, candidate, "new", "Stable identity is absent from the saved baseline.")
                )

        for entry in sorted(missing_entries, key=_snapshot_entry_sort_key):
            if not entry.present:
                continue
            if complete:
                observations.append(
                    _entry_observation(
                        source,
                        entry,
                        "possibly_closed",
                        "Identity is absent from a later successful complete scan.",
                    )
                )
            else:
                observations.append(
                    _entry_observation(
                        source,
                        entry,
                        "indeterminate",
                        "Identity was not observed, but current source coverage is incomplete.",
                    )
                )

    warnings = list(outcome.warnings)
    if outcome.completed and not complete:
        warnings.append(
            f"Coverage is incomplete ({outcome.coverage.reason}); no closure inference or baseline advance."
        )
    if baseline is None:
        warnings.append("Comparison baseline is not established; current identities are initial observations.")

    weekly = WeeklySourceOutcome(
        company=source.canonical_company_name,
        provider=outcome.provider,
        source_identifier=source.source_identifier,
        status=source_status,
        coverage=outcome.coverage,
        baseline_status="available_not_advanced" if baseline else "not_established",
        fetched_count=outcome.fetched_count,
        normalized_count=outcome.normalized_count,
        written_count=outcome.written_count,
        already_known_count=outcome.already_known_count,
        failed_write_count=outcome.failed_write_count,
        warnings=warnings,
        error=outcome.error,
        observations=observations,
    )
    next_snapshot = None
    if complete:
        next_snapshot = _next_complete_snapshot(source, baseline, current, observations, observed_at)
    return weekly, next_snapshot


def _next_complete_snapshot(
    source: CompanyCareerSource,
    baseline: SourceSnapshot | None,
    current: dict[str, DiscoveryCandidate],
    observations: list[ChangeObservation],
    observed_at: str,
) -> SourceSnapshot:
    classifications = {item.candidate_id: item.classification for item in observations}
    prior_entries = baseline.entries if baseline else {}
    entries: dict[str, SnapshotEntry] = {}
    for candidate_id, candidate in current.items():
        prior = prior_entries.get(candidate_id)
        entries[candidate_id] = SnapshotEntry(
            candidate_id=candidate_id,
            source_name=_bounded(candidate.source_name),
            source_external_id=_bounded(candidate.source_external_id),
            fingerprint=candidate_public_fingerprint(candidate),
            canonical_url=_bounded(normalize_url(candidate.canonical_source_url)),
            title=_bounded(candidate.title),
            company=_bounded(candidate.company or source.canonical_company_name),
            location=_bounded(candidate.location),
            first_seen_at=prior.first_seen_at if prior else observed_at,
            last_seen_at=observed_at,
            last_classification=classifications[candidate_id],
            present=True,
            extra_fields=dict(prior.extra_fields) if prior else {},
        )
    for candidate_id, prior in prior_entries.items():
        if candidate_id in current:
            continue
        classification = classifications.get(candidate_id, prior.last_classification)
        entries[candidate_id] = SnapshotEntry(
            candidate_id=prior.candidate_id,
            source_name=prior.source_name,
            source_external_id=prior.source_external_id,
            fingerprint=prior.fingerprint,
            canonical_url=prior.canonical_url,
            title=prior.title,
            company=prior.company,
            location=prior.location,
            first_seen_at=prior.first_seen_at,
            last_seen_at=prior.last_seen_at,
            last_classification=classification,
            present=False,
            extra_fields=dict(prior.extra_fields),
        )
    snapshot = SourceSnapshot(
        schema_version=WEEKLY_STATE_SCHEMA_VERSION,
        source_key=source_state_key(source.discovery_provider, source.source_identifier),
        company=source.canonical_company_name,
        provider=source.discovery_provider,
        source_identifier=source.source_identifier,
        snapshot_at=observed_at,
        coverage_complete=True,
        entries=entries,
        extra_fields=dict(baseline.extra_fields) if baseline else {},
    )
    _validate_snapshot(snapshot)
    return snapshot


def build_weekly_run_record(result: WeeklyDiscoveryResult) -> WeeklyRunRecord:
    return WeeklyRunRecord(
        schema_version=WEEKLY_STATE_SCHEMA_VERSION,
        generated_at=result.generated_at,
        mode=result.mode,
        selected_count=result.selected_count,
        completed_count=result.completed_count,
        failed_count=result.failed_count,
        incomplete_count=result.incomplete_count,
        change_counts=result.change_counts,
        queue_counts={
            "added": result.batch_result.written_count,
            "already_known": result.batch_result.already_known_count,
            "failed_writes": result.batch_result.failed_write_count,
        },
        queue_backlog=dict(result.queue_backlog),
        source_records=[
            {
                "company": item.company,
                "provider": item.provider,
                "source_identifier": item.source_identifier,
                "status": item.status,
                "coverage_complete": item.coverage.complete,
                "coverage_reason": item.coverage.reason,
                "baseline_status": item.baseline_status,
                "baseline_advanced": item.baseline_advanced,
                "change_counts": item.change_counts,
                "queue_added": item.written_count,
                "queue_known": item.already_known_count,
                "queue_failed": item.failed_write_count,
                "warning_count": len(item.warnings),
                "error_category": item.status if item.failed else "",
                "observations": [
                    {
                        "classification": observation.classification,
                        "company": observation.company,
                        "candidate_id": observation.candidate_id,
                        "title": observation.title,
                        "location": observation.location,
                        "canonical_url": observation.canonical_url,
                        "reason": observation.reason,
                        "previous_candidate_id": observation.previous_candidate_id,
                    }
                    for observation in item.observations
                ],
            }
            for item in result.source_outcomes
        ],
    )


def render_discovery_weekly_markdown(result: WeeklyDiscoveryResult, *, show_all: bool = False) -> str:
    counts = result.change_counts
    lines = [
        "# Discovery Weekly Briefing",
        "",
        f"Generated: {result.generated_at}",
        f"Mode: {result.mode}",
        "Baseline policy: only explicit complete write runs advance each source baseline.",
        "",
        "## Summary",
        "",
        f"- Selected sources: {result.selected_count}",
        f"- Completed scans: {result.completed_count}",
        f"- Complete coverage: {result.complete_count}",
        f"- Incomplete coverage: {result.incomplete_count}",
        f"- Failed sources: {result.failed_count}",
        f"- Queue added: {result.batch_result.written_count}",
        f"- Queue already known: {result.batch_result.already_known_count}",
        f"- Queue failed writes: {result.batch_result.failed_write_count}",
        "",
        "## Change Counts",
        "",
    ]
    lines.extend(f"- {name}: {counts[name]}" for name in CHANGE_CLASSIFICATIONS)
    lines.extend(
        [
            "",
            "## Source Health",
            "",
            "Company | Provider | Status | Coverage | Baseline | Fetched | Normalized | Warnings | Error",
            "---|---|---|---|---|---:|---:|---:|---",
        ]
    )
    for item in result.source_outcomes:
        coverage = (
            "complete"
            if item.coverage.complete
            else f"incomplete ({item.coverage.reason})"
        )
        lines.append(
            " | ".join(
                [
                    _md_cell(item.company),
                    _md_cell(item.provider),
                    item.status,
                    _md_cell(coverage),
                    item.baseline_status,
                    str(item.fetched_count),
                    str(item.normalized_count),
                    str(len(item.warnings)),
                    _md_cell(item.error),
                ]
            )
        )
    lines.extend(["", "## Review Queue Backlog", ""])
    lines.extend(f"- {status}: {result.queue_backlog.get(status, 0)}" for status in sorted(DISCOVERY_STATUSES))
    lines.extend(["", "## Change Observations", ""])
    observations = weekly_display_observations(result, show_all=show_all)
    lines.extend(
        [
            "Change | Company | Candidate ID | Title | Location | Reason | Canonical URL",
            "---|---|---|---|---|---|---",
        ]
    )
    if observations:
        for item in observations:
            lines.append(
                " | ".join(
                    [
                        item.classification,
                        _md_cell(item.company),
                        item.candidate_id,
                        _md_cell(item.title or "Unknown"),
                        _md_cell(item.location or "Unknown"),
                        _md_cell(item.reason),
                        _md_cell(item.canonical_url or "Unknown"),
                    ]
                )
            )
    else:
        lines.append("- | - | - | No displayed changes | - | - | -")
    warnings = [(item.company, warning) for item in result.source_outcomes for warning in item.warnings]
    lines.extend(["", "## Warnings", ""])
    if warnings:
        lines.extend(f"- {company}: {_md_cell(warning)}" for company, warning in warnings)
    else:
        lines.append("- None")
    lines.extend(
        [
            "",
            "This companion briefing does not change queue lifecycle states or the scored weekly opportunity report.",
            "",
        ]
    )
    return "\n".join(lines)


def write_discovery_weekly_briefing(
    result: WeeklyDiscoveryResult,
    output_path: Path,
    root: Path,
    *,
    show_all: bool = False,
) -> Path:
    path = _safe_report_path(output_path, root)
    payload = render_discovery_weekly_markdown(result, show_all=show_all)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(payload, encoding="utf-8")
    temp_path.replace(path)
    result.output_path = path
    return path


def source_snapshot_to_dict(snapshot: SourceSnapshot) -> dict[str, Any]:
    data = dict(snapshot.extra_fields)
    data.update(
        {
            "schema_version": snapshot.schema_version,
            "source_key": snapshot.source_key,
            "company": snapshot.company,
            "provider": snapshot.provider,
            "source_identifier": snapshot.source_identifier,
            "snapshot_at": snapshot.snapshot_at,
            "coverage_complete": snapshot.coverage_complete,
            "entries": [snapshot_entry_to_dict(snapshot.entries[key]) for key in sorted(snapshot.entries)],
        }
    )
    return data


def snapshot_entry_to_dict(entry: SnapshotEntry) -> dict[str, Any]:
    data = dict(entry.extra_fields)
    data.update(
        {
            "candidate_id": entry.candidate_id,
            "source_name": entry.source_name,
            "source_external_id": entry.source_external_id,
            "fingerprint": entry.fingerprint,
            "canonical_url": entry.canonical_url,
            "title": entry.title,
            "company": entry.company,
            "location": entry.location,
            "first_seen_at": entry.first_seen_at,
            "last_seen_at": entry.last_seen_at,
            "last_classification": entry.last_classification,
            "present": entry.present,
        }
    )
    return data


def load_source_snapshot(path: Path) -> SourceSnapshot:
    data = _load_bounded_json(path)
    if not isinstance(data, Mapping):
        raise DiscoveryWeeklyError(f"Discovery snapshot must be a JSON object: {Path(path).name}")
    known = {
        "schema_version",
        "source_key",
        "company",
        "provider",
        "source_identifier",
        "snapshot_at",
        "coverage_complete",
        "entries",
    }
    entries_data = data.get("entries")
    if not isinstance(entries_data, list):
        raise DiscoveryWeeklyError(f"Discovery snapshot entries must be a list: {Path(path).name}")
    if len(entries_data) > MAX_SNAPSHOT_ENTRIES:
        raise DiscoveryWeeklyError(f"Discovery snapshot exceeds the entry limit: {Path(path).name}")
    entries: dict[str, SnapshotEntry] = {}
    for raw in entries_data:
        entry = _snapshot_entry_from_dict(raw, Path(path).name)
        if entry.candidate_id in entries:
            raise DiscoveryWeeklyError(f"Discovery snapshot has duplicate candidate IDs: {Path(path).name}")
        entries[entry.candidate_id] = entry
    snapshot = SourceSnapshot(
        schema_version=_required_string(data, "schema_version", Path(path).name),
        source_key=_required_string(data, "source_key", Path(path).name),
        company=_required_string(data, "company", Path(path).name),
        provider=_required_string(data, "provider", Path(path).name),
        source_identifier=_required_string(data, "source_identifier", Path(path).name),
        snapshot_at=_required_string(data, "snapshot_at", Path(path).name),
        coverage_complete=data.get("coverage_complete") is True,
        entries=entries,
        extra_fields={str(key): value for key, value in data.items() if key not in known},
    )
    _validate_snapshot(snapshot, source_path=Path(path))
    return snapshot


def weekly_run_record_to_dict(record: WeeklyRunRecord) -> dict[str, Any]:
    data = dict(record.extra_fields)
    data.update(
        {
            "schema_version": record.schema_version,
            "generated_at": record.generated_at,
            "mode": record.mode,
            "selected_count": record.selected_count,
            "completed_count": record.completed_count,
            "failed_count": record.failed_count,
            "incomplete_count": record.incomplete_count,
            "change_counts": record.change_counts,
            "queue_counts": record.queue_counts,
            "queue_backlog": record.queue_backlog,
            "source_records": record.source_records,
        }
    )
    return data


def load_weekly_run_record(path: Path) -> WeeklyRunRecord:
    data = _load_bounded_json(path)
    if not isinstance(data, Mapping):
        raise DiscoveryWeeklyError(f"Discovery run record must be a JSON object: {Path(path).name}")
    known = {
        "schema_version",
        "generated_at",
        "mode",
        "selected_count",
        "completed_count",
        "failed_count",
        "incomplete_count",
        "change_counts",
        "queue_counts",
        "queue_backlog",
        "source_records",
    }
    record = WeeklyRunRecord(
        schema_version=_required_string(data, "schema_version", Path(path).name),
        generated_at=_required_string(data, "generated_at", Path(path).name),
        mode=_required_string(data, "mode", Path(path).name),
        selected_count=_required_int(data, "selected_count", Path(path).name),
        completed_count=_required_int(data, "completed_count", Path(path).name),
        failed_count=_required_int(data, "failed_count", Path(path).name),
        incomplete_count=_required_int(data, "incomplete_count", Path(path).name),
        change_counts=_string_int_mapping(data.get("change_counts"), "change_counts", Path(path).name),
        queue_counts=_string_int_mapping(data.get("queue_counts"), "queue_counts", Path(path).name),
        queue_backlog=_string_int_mapping(data.get("queue_backlog"), "queue_backlog", Path(path).name),
        source_records=list(data.get("source_records", [])) if isinstance(data.get("source_records"), list) else [],
        extra_fields={str(key): value for key, value in data.items() if key not in known},
    )
    _validate_run_record(record)
    return record


def _snapshot_entry_from_dict(raw: Any, label: str) -> SnapshotEntry:
    if not isinstance(raw, Mapping):
        raise DiscoveryWeeklyError(f"Discovery snapshot entry must be an object: {label}")
    known = {
        "candidate_id",
        "source_name",
        "source_external_id",
        "fingerprint",
        "canonical_url",
        "title",
        "company",
        "location",
        "first_seen_at",
        "last_seen_at",
        "last_classification",
        "present",
    }
    if not isinstance(raw.get("present"), bool):
        raise DiscoveryWeeklyError(f"Discovery snapshot entry present must be boolean: {label}")
    return SnapshotEntry(
        candidate_id=_required_string(raw, "candidate_id", label),
        source_name=_optional_string(raw, "source_name", label),
        source_external_id=_optional_string(raw, "source_external_id", label),
        fingerprint=_required_string(raw, "fingerprint", label),
        canonical_url=_optional_string(raw, "canonical_url", label),
        title=_required_string(raw, "title", label),
        company=_required_string(raw, "company", label),
        location=_optional_string(raw, "location", label),
        first_seen_at=_required_string(raw, "first_seen_at", label),
        last_seen_at=_required_string(raw, "last_seen_at", label),
        last_classification=_required_string(raw, "last_classification", label),
        present=raw["present"],
        extra_fields={str(key): value for key, value in raw.items() if key not in known},
    )


def _validate_snapshot(snapshot: SourceSnapshot, source_path: Path | None = None) -> None:
    label = source_path.name if source_path else snapshot.source_key
    if snapshot.schema_version != WEEKLY_STATE_SCHEMA_VERSION:
        raise DiscoveryWeeklyError(f"Unsupported discovery snapshot schema version in {label}: {snapshot.schema_version}")
    if not SOURCE_KEY_RE.fullmatch(snapshot.source_key):
        raise DiscoveryWeeklyError(f"Unsafe discovery snapshot source key: {label}")
    if source_path and source_path.stem != snapshot.source_key:
        raise DiscoveryWeeklyError(f"Discovery snapshot filename does not match its source key: {label}")
    if not snapshot.coverage_complete:
        raise DiscoveryWeeklyError(f"Saved discovery snapshots must represent complete coverage: {label}")
    for value in [snapshot.company, snapshot.provider, snapshot.source_identifier]:
        if not value or len(value) > MAX_STATE_TEXT:
            raise DiscoveryWeeklyError(f"Discovery snapshot source identity is invalid: {label}")
    if not _valid_timestamp(snapshot.snapshot_at):
        raise DiscoveryWeeklyError(f"Invalid discovery snapshot timestamp: {label}")
    if len(snapshot.entries) > MAX_SNAPSHOT_ENTRIES:
        raise DiscoveryWeeklyError(f"Discovery snapshot exceeds the entry limit: {label}")
    for candidate_id, entry in snapshot.entries.items():
        if candidate_id != entry.candidate_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,96}", candidate_id):
            raise DiscoveryWeeklyError(f"Invalid discovery snapshot candidate identity: {label}")
        if not re.fullmatch(r"[0-9a-f]{64}", entry.fingerprint):
            raise DiscoveryWeeklyError(f"Invalid discovery snapshot fingerprint: {label}")
        if entry.last_classification not in CHANGE_CLASSIFICATIONS:
            raise DiscoveryWeeklyError(f"Invalid discovery snapshot classification: {label}")
        if not _valid_timestamp(entry.first_seen_at) or not _valid_timestamp(entry.last_seen_at):
            raise DiscoveryWeeklyError(f"Invalid discovery snapshot seen timestamp: {label}")
        for value in [entry.source_name, entry.source_external_id, entry.canonical_url, entry.title, entry.company, entry.location]:
            if len(value) > MAX_STATE_TEXT:
                raise DiscoveryWeeklyError(f"Discovery snapshot field exceeds the size limit: {label}")


def _validate_run_record(record: WeeklyRunRecord) -> None:
    if record.schema_version != WEEKLY_STATE_SCHEMA_VERSION:
        raise DiscoveryWeeklyError(f"Unsupported discovery run-record schema version: {record.schema_version}")
    if record.mode != "write":
        raise DiscoveryWeeklyError("Persisted discovery run records must describe write mode.")
    if not _valid_timestamp(record.generated_at):
        raise DiscoveryWeeklyError("Discovery run record has an invalid timestamp.")
    if len(record.source_records) > MAX_STATE_SOURCES:
        raise DiscoveryWeeklyError("Discovery run record exceeds the source limit.")
    if any(not isinstance(item, Mapping) for item in record.source_records):
        raise DiscoveryWeeklyError("Discovery run-record source entries must be objects.")
    if record.selected_count != len(record.source_records):
        raise DiscoveryWeeklyError("Discovery run-record selected count does not match its source records.")
    if record.completed_count + record.failed_count != record.selected_count:
        raise DiscoveryWeeklyError("Discovery run-record source totals do not reconcile.")
    if record.incomplete_count > record.completed_count:
        raise DiscoveryWeeklyError("Discovery run-record incomplete count exceeds completed sources.")
    if set(record.change_counts) != set(CHANGE_CLASSIFICATIONS):
        raise DiscoveryWeeklyError("Discovery run-record change-count keys are invalid.")
    if set(record.queue_counts) != {"added", "already_known", "failed_writes"}:
        raise DiscoveryWeeklyError("Discovery run-record queue-count keys are invalid.")
    if set(record.queue_backlog) != set(DISCOVERY_STATUSES):
        raise DiscoveryWeeklyError("Discovery run-record queue-backlog keys are invalid.")


def _possible_repost_match(candidate: DiscoveryCandidate, prior_missing: list[SnapshotEntry]) -> SnapshotEntry | None:
    canonical_url = normalize_url(candidate.canonical_source_url)
    url_matches = [entry for entry in prior_missing if canonical_url and entry.canonical_url == canonical_url]
    if len(url_matches) == 1:
        return url_matches[0]
    key = (_norm(candidate.title), _norm(candidate.company), _norm(candidate.location))
    if not all(key):
        return None
    matches = [
        entry
        for entry in prior_missing
        if (_norm(entry.title), _norm(entry.company), _norm(entry.location)) == key
    ]
    return matches[0] if len(matches) == 1 else None


def _candidate_observation(
    source: CompanyCareerSource,
    candidate: DiscoveryCandidate,
    classification: str,
    reason: str,
    *,
    previous_candidate_id: str = "",
) -> ChangeObservation:
    return ChangeObservation(
        company=source.canonical_company_name,
        provider=source.discovery_provider,
        candidate_id=candidate.candidate_id,
        classification=classification,
        title=candidate.title,
        location=candidate.location,
        canonical_url=normalize_url(candidate.canonical_source_url),
        reason=reason,
        previous_candidate_id=previous_candidate_id,
    )


def _entry_observation(
    source: CompanyCareerSource,
    entry: SnapshotEntry,
    classification: str,
    reason: str,
) -> ChangeObservation:
    return ChangeObservation(
        company=source.canonical_company_name,
        provider=source.discovery_provider,
        candidate_id=entry.candidate_id,
        classification=classification,
        title=entry.title,
        location=entry.location,
        canonical_url=entry.canonical_url,
        reason=reason,
    )


def _queue_backlog(queue: DiscoveryQueue) -> dict[str, int]:
    counts = {status: 0 for status in DISCOVERY_STATUSES}
    for candidate in queue.list_candidates():
        counts[candidate.discovery_status] = counts.get(candidate.discovery_status, 0) + 1
    return counts


def weekly_display_observations(result: WeeklyDiscoveryResult, *, show_all: bool) -> list[ChangeObservation]:
    visible = set(CHANGE_CLASSIFICATIONS) if show_all else {"new", "updated", "possibly_closed", "possible_repost"}
    observations = [item for source in result.source_outcomes for item in source.observations if item.classification in visible]
    order = {name: index for index, name in enumerate(CHANGE_CLASSIFICATIONS)}
    return sorted(
        observations,
        key=lambda item: (order[item.classification], _norm(item.company), _norm(item.title), item.candidate_id),
    )


def _safe_report_path(output_path: Path, root: Path) -> Path:
    root = Path(root).resolve()
    reports = (root / "reports").resolve()
    requested = Path(output_path)
    path = (root / requested).resolve() if not requested.is_absolute() else requested.resolve()
    if path.suffix.lower() != ".md" or path.parent != reports:
        raise DiscoveryWeeklyError("Weekly briefing output must be a Markdown file directly under reports/.")
    return path


def _atomic_write_json(path: Path, data: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    if len(payload.encode("utf-8")) > MAX_STATE_BYTES:
        raise DiscoveryWeeklyError(f"Discovery state exceeds the {MAX_STATE_BYTES}-byte limit: {path.name}")
    temp_path = path.with_suffix(path.suffix + ".tmp")
    try:
        temp_path.write_text(payload, encoding="utf-8")
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _load_bounded_json(path: Path) -> Any:
    path = Path(path)
    try:
        if path.stat().st_size > MAX_STATE_BYTES:
            raise DiscoveryWeeklyError(f"Discovery state exceeds the size limit: {path.name}")
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DiscoveryWeeklyError(f"Malformed discovery state JSON: {path.name}") from exc
    except OSError as exc:
        raise DiscoveryWeeklyError(f"Could not read discovery state: {path.name}") from exc


def _normalize_fingerprint_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _normalize_fingerprint_value(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple, set)):
        normalized = [_normalize_fingerprint_value(item) for item in value]
        return sorted(normalized, key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return " ".join(str(value).split())


def _volatile_extra_field(key: str) -> bool:
    words = set(re.split(r"[^a-z0-9]+", str(key).casefold()))
    return bool(words & VOLATILE_EXTRA_TOKENS)


def _snapshot_entry_sort_key(entry: SnapshotEntry) -> tuple[str, str, str]:
    return (_norm(entry.company), _norm(entry.title), entry.candidate_id)


def _candidate_sort_key(candidate: DiscoveryCandidate) -> tuple[str, str, str]:
    return (_norm(candidate.company), _norm(candidate.title), candidate.candidate_id)


def _safe_slug(value: str, limit: int) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().casefold()).strip("-._")
    if not slug:
        raise DiscoveryWeeklyError("Discovery source provider and identifier must be non-empty.")
    return slug[:limit].rstrip("-._")


def _bounded(value: str) -> str:
    return str(value or "")[:MAX_STATE_TEXT]


def _valid_timestamp(value: str) -> bool:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    return parsed.tzinfo is not None


def _compact_timestamp(value: str) -> str:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    return parsed.strftime("%Y%m%dT%H%M%SZ")


def _required_string(data: Mapping[str, Any], key: str, label: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value or len(value) > MAX_STATE_TEXT:
        raise DiscoveryWeeklyError(f"Discovery state field {key} is invalid: {label}")
    return value


def _optional_string(data: Mapping[str, Any], key: str, label: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > MAX_STATE_TEXT:
        raise DiscoveryWeeklyError(f"Discovery state field {key} is invalid: {label}")
    return value


def _required_int(data: Mapping[str, Any], key: str, label: str) -> int:
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise DiscoveryWeeklyError(f"Discovery state field {key} is invalid: {label}")
    return value


def _string_int_mapping(value: Any, key: str, label: str) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise DiscoveryWeeklyError(f"Discovery state field {key} is invalid: {label}")
    result: dict[str, int] = {}
    for item_key, item_value in value.items():
        if not isinstance(item_key, str) or not isinstance(item_value, int) or isinstance(item_value, bool) or item_value < 0:
            raise DiscoveryWeeklyError(f"Discovery state field {key} is invalid: {label}")
        result[item_key] = item_value
    return result


def _safe_text(value: Any) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:500] if text else "Controlled weekly discovery error."


def _md_cell(value: Any) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:500].replace("|", "/")
