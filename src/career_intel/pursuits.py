"""Validated local pursuit tracking for accepted discovery opportunities.

This module performs no network access. It stores a deliberately small set of
application-pipeline fields in ignored local JSON files and rechecks the
accepted discovery candidate before creating a pursuit.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from contextlib import contextmanager
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .discovery import (
    CANDIDATE_ID_RE,
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    normalize_url,
    validate_candidate,
)
from .text_helpers import (
    controlled_message,
    norm_space as _norm,
)

PURSUIT_SCHEMA_VERSION = "1"
PURSUIT_STAGES = (
    "preparing",
    "applied",
    "screening",
    "interviewing",
    "offer",
    "closed",
)
ACTIVE_PURSUIT_STAGES = tuple(stage for stage in PURSUIT_STAGES if stage != "closed")
PURSUIT_OUTCOMES = (
    "accepted",
    "rejected",
    "withdrawn",
    "declined",
    "role_closed",
    "other",
)
PURSUIT_STAGE_FILTERS = ("active", "all", *PURSUIT_STAGES)
PURSUIT_FIELDS = (
    "schema_version",
    "candidate_id",
    "title",
    "company",
    "canonical_source_url",
    "stage",
    "outcome",
    "next_action",
    "next_action_due",
    "stage_changed_at",
    "created_at",
    "updated_at",
)

MAX_PURSUIT_RECORD_BYTES = 64 * 1024
MAX_PURSUIT_TITLE_LENGTH = 500
MAX_PURSUIT_COMPANY_LENGTH = 500
MAX_PURSUIT_URL_LENGTH = 4096
MAX_PURSUIT_ACTION_LENGTH = 4000
MAX_PURSUIT_TIMESTAMP_LENGTH = 64
PURSUIT_LOCK_TIMEOUT_SECONDS = 5.0
PURSUIT_LOCK_POLL_SECONDS = 0.01

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


class PursuitError(RuntimeError):
    """Controlled local pursuit failure suitable for a user-facing message."""


@dataclass(frozen=True)
class PursuitRecord:
    schema_version: str
    candidate_id: str
    title: str
    company: str
    canonical_source_url: str
    stage: str
    outcome: str
    next_action: str
    next_action_due: str
    stage_changed_at: str
    created_at: str
    updated_at: str

    @property
    def display_label(self) -> str:
        return f"{self.title} | {self.company}"


@dataclass(frozen=True)
class PursuitWarning:
    record_name: str
    message: str


@dataclass(frozen=True)
class PursuitLoadResult:
    records: tuple[PursuitRecord, ...]
    warnings: tuple[PursuitWarning, ...]


@dataclass(frozen=True)
class StartablePursuit:
    candidate_id: str
    title: str
    company: str
    canonical_source_url: str

    @property
    def display_label(self) -> str:
        return f"{self.title} | {self.company}"


@dataclass(frozen=True)
class PursuitWorkspace:
    records: tuple[PursuitRecord, ...]
    startable: tuple[StartablePursuit, ...]
    warnings: tuple[PursuitWarning, ...]


class PursuitStore:
    """Read and atomically replace ignored local pursuit records."""

    def __init__(self, root: Path):
        self.root = Path(root).expanduser().absolute()
        self.records_dir = self.root / "data" / "pursuits" / "records"

    def record_path(self, candidate_id: str) -> Path:
        _require_safe_candidate_id(candidate_id)
        return self.records_dir / f"{candidate_id}.json"

    def load(self) -> PursuitLoadResult:
        """Load valid records while isolating individual malformed files."""
        if not _ensure_records_directory(self.root, create=False):
            return PursuitLoadResult(records=(), warnings=())

        records: list[PursuitRecord] = []
        warnings: list[PursuitWarning] = []
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        try:
            entries = sorted(
                self.records_dir.iterdir(),
                key=lambda item: (item.name.casefold(), item.name),
            )
        except OSError as exc:
            raise PursuitError("Pursuit records could not be listed.") from exc

        for path in entries:
            try:
                record = _load_record_file(path)
                if record.candidate_id in seen_ids:
                    raise PursuitError(
                        "A duplicate pursuit candidate identity was found."
                    )
                normalized_url = _normalized_canonical_url(record.canonical_source_url)
                if normalized_url in seen_urls:
                    raise PursuitError(
                        "A duplicate pursuit canonical source URL was found."
                    )
            except (PursuitError, OSError, UnicodeError, ValueError) as exc:
                warnings.append(
                    PursuitWarning(
                        record_name=path.name[:200] or "unknown record",
                        message=_controlled_message(exc),
                    )
                )
                continue
            seen_ids.add(record.candidate_id)
            seen_urls.add(normalized_url)
            records.append(record)

        records.sort(key=_identity_sort_key)
        return PursuitLoadResult(records=tuple(records), warnings=tuple(warnings))

    def start(
        self,
        candidate_id: str,
        *,
        confirmed: bool,
        now: datetime | None = None,
    ) -> PursuitRecord:
        """Create one pursuit after rechecking accepted discovery state."""
        _require_confirmation(confirmed, "new pursuit")
        _require_safe_candidate_id(candidate_id)
        _ensure_records_directory(self.root, create=False)
        candidate = _accepted_candidate(self.root, candidate_id)
        canonical_url = _candidate_canonical_url(candidate)
        with self._mutation_lock():
            existing = self._records_for_mutation()
            normalized_url = _normalized_canonical_url(canonical_url)
            if any(record.candidate_id == candidate_id for record in existing):
                raise PursuitError("A pursuit already exists for this opportunity.")
            if any(
                _normalized_canonical_url(record.canonical_source_url) == normalized_url
                for record in existing
            ):
                raise PursuitError(
                    "A pursuit already exists for this canonical source URL."
                )

            stamp = _next_timestamp(now)
            record = PursuitRecord(
                schema_version=PURSUIT_SCHEMA_VERSION,
                candidate_id=candidate.candidate_id,
                title=_candidate_title(candidate),
                company=_candidate_company(candidate),
                canonical_source_url=canonical_url,
                stage="preparing",
                outcome="",
                next_action="",
                next_action_due="",
                stage_changed_at=stamp,
                created_at=stamp,
                updated_at=stamp,
            )
            _validate_record(record)
            path = self.record_path(candidate_id)
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise PursuitError(
                    "The pursuit target could not be inspected."
                ) from exc
            else:
                raise PursuitError("A pursuit already exists for this opportunity.")
            _atomic_write_record(path, record)
            return record

    def update(
        self,
        candidate_id: str,
        *,
        stage: str,
        outcome: str = "",
        next_action: str = "",
        next_action_due: str = "",
        confirmed: bool,
        expected_updated_at: str,
        now: datetime | None = None,
    ) -> PursuitRecord:
        """Update one active pursuit with optimistic concurrency protection."""
        _require_confirmation(confirmed, "pursuit update")
        _require_safe_candidate_id(candidate_id)
        expected = str(expected_updated_at or "").strip()
        if not expected:
            raise PursuitError(
                "Refresh the pursuit before saving; its expected revision is missing."
            )

        with self._mutation_lock():
            records = self._records_for_mutation()
            record = next(
                (item for item in records if item.candidate_id == candidate_id),
                None,
            )
            if record is None:
                raise PursuitError(f"Pursuit not found: {candidate_id}")
            if record.stage == "closed":
                raise PursuitError("Closed pursuits are read-only in this workflow.")
            if record.updated_at != expected:
                raise PursuitError(
                    "This pursuit changed after the page loaded. Refresh before saving."
                )

            normalized_stage = str(stage or "").strip()
            normalized_outcome = str(outcome or "").strip()
            normalized_action = _single_line(
                next_action,
                field_name="next_action",
                maximum=MAX_PURSUIT_ACTION_LENGTH,
                required=False,
            )
            normalized_due = str(next_action_due or "").strip()
            _validate_stage_outcome(normalized_stage, normalized_outcome)
            _validate_due_date(normalized_due)

            stamp = _next_timestamp(now, after=record.updated_at)
            updated = replace(
                record,
                stage=normalized_stage,
                outcome=normalized_outcome,
                next_action=normalized_action,
                next_action_due=normalized_due,
                stage_changed_at=(
                    stamp
                    if normalized_stage != record.stage
                    else record.stage_changed_at
                ),
                updated_at=stamp,
            )
            _validate_record(updated)
            path = self.record_path(candidate_id)
            _require_regular_record_file(path)
            _atomic_write_record(path, updated)
            return updated

    @contextmanager
    def _mutation_lock(self):
        """Serialize collection mutations across threads and processes."""
        _ensure_records_directory(self.root, create=True)
        with _bounded_file_lock(self.records_dir.parent / ".pursuit.lock"):
            yield

    def _records_for_mutation(self) -> tuple[PursuitRecord, ...]:
        loaded = self.load()
        if loaded.warnings:
            names = ", ".join(warning.record_name for warning in loaded.warnings[:3])
            suffix = "" if len(loaded.warnings) <= 3 else ", ..."
            raise PursuitError(
                "Resolve invalid pursuit records before saving another change: "
                f"{names}{suffix}"
            )
        return loaded.records


def load_pursuit_workspace(root: Path) -> PursuitWorkspace:
    """Load pursuits plus accepted candidates that remain available to start."""
    root = Path(root)
    store_result = PursuitStore(root).load()
    warnings = list(store_result.warnings)
    existing_ids = {record.candidate_id for record in store_result.records}
    existing_urls = {
        _normalized_canonical_url(record.canonical_source_url)
        for record in store_result.records
    }

    try:
        accepted = DiscoveryQueue(root).list_candidates(status="accepted")
    except (DiscoveryQueueError, OSError, UnicodeError, ValueError) as exc:
        warnings.append(
            PursuitWarning(
                record_name="Accepted opportunities",
                message=_controlled_message(exc),
            )
        )
        accepted = []

    startable: list[StartablePursuit] = []
    choice_urls = set(existing_urls)
    for candidate in sorted(
        accepted,
        key=lambda item: (
            _norm(_candidate_company(item)),
            _norm(_candidate_title(item)),
            item.candidate_id.casefold(),
        ),
    ):
        if candidate.candidate_id in existing_ids:
            continue
        try:
            canonical_url = _candidate_canonical_url(candidate)
        except PursuitError as exc:
            warnings.append(
                PursuitWarning(
                    record_name=candidate.candidate_id[:200],
                    message=_controlled_message(exc),
                )
            )
            continue
        normalized_url = _normalized_canonical_url(canonical_url)
        if normalized_url in choice_urls:
            warnings.append(
                PursuitWarning(
                    record_name=candidate.candidate_id[:200],
                    message=(
                        "This accepted opportunity shares a canonical source URL "
                        "with another pursuit or accepted opportunity."
                    ),
                )
            )
            continue
        choice_urls.add(normalized_url)
        startable.append(
            StartablePursuit(
                candidate_id=candidate.candidate_id,
                title=_candidate_title(candidate),
                company=_candidate_company(candidate),
                canonical_source_url=canonical_url,
            )
        )

    return PursuitWorkspace(
        records=store_result.records,
        startable=tuple(startable),
        warnings=tuple(warnings),
    )


def filter_and_sort_pursuits(
    records: Sequence[PursuitRecord],
    *,
    stage_filter: str = "active",
    today: date | None = None,
) -> tuple[PursuitRecord, ...]:
    """Filter and order pursuits with overdue work first."""
    selected_filter = str(stage_filter or "").strip()
    if selected_filter not in PURSUIT_STAGE_FILTERS:
        raise PursuitError(f"Unsupported pursuit stage filter: {selected_filter}")
    if selected_filter == "active":
        selected = [record for record in records if record.stage != "closed"]
    elif selected_filter == "all":
        selected = list(records)
    else:
        selected = [record for record in records if record.stage == selected_filter]
    current_date = today or _local_today()
    selected.sort(key=lambda record: _pursuit_sort_key(record, current_date))
    return tuple(selected)


def pursuit_is_overdue(record: PursuitRecord, *, today: date | None = None) -> bool:
    if record.stage == "closed" or not record.next_action_due:
        return False
    return date.fromisoformat(record.next_action_due) < (today or _local_today())


FOLLOW_UP_WINDOW_DAYS = 7


@dataclass(frozen=True)
class PursuitFollowUps:
    """Reminder view of active pursuits for a given day."""

    today: date
    overdue: tuple[PursuitRecord, ...]
    due_soon: tuple[PursuitRecord, ...]
    without_due_date: tuple[PursuitRecord, ...]
    stage_counts: Mapping[str, int]

    @property
    def needs_attention(self) -> int:
        return len(self.overdue) + len(self.due_soon)


def summarize_follow_ups(
    records: Sequence[PursuitRecord],
    *,
    today: date | None = None,
    window_days: int = FOLLOW_UP_WINDOW_DAYS,
) -> PursuitFollowUps:
    """Group active pursuits into overdue, due within the window, and undated.

    Closed pursuits are never reminders. Records keep the tracker's order:
    earliest due date first, then company and title.
    """
    if isinstance(window_days, bool) or not isinstance(window_days, int) or window_days < 0:
        raise PursuitError("The follow-up window must be a non-negative whole number of days.")
    current = today or _local_today()
    horizon = current + timedelta(days=window_days)
    ordered = filter_and_sort_pursuits(records, stage_filter="active", today=current)
    overdue: list[PursuitRecord] = []
    due_soon: list[PursuitRecord] = []
    undated: list[PursuitRecord] = []
    for record in ordered:
        if not record.next_action_due:
            undated.append(record)
            continue
        due = date.fromisoformat(record.next_action_due)
        if due < current:
            overdue.append(record)
        elif due <= horizon:
            due_soon.append(record)
    counts = {stage: 0 for stage in PURSUIT_STAGES}
    for record in records:
        counts[record.stage] = counts.get(record.stage, 0) + 1
    return PursuitFollowUps(
        today=current,
        overdue=tuple(overdue),
        due_soon=tuple(due_soon),
        without_due_date=tuple(undated),
        stage_counts=counts,
    )


def pursuit_to_dict(record: PursuitRecord) -> dict[str, str]:
    return {field_name: getattr(record, field_name) for field_name in PURSUIT_FIELDS}


def pursuit_from_dict(data: Mapping[str, Any]) -> PursuitRecord:
    if not isinstance(data, Mapping):
        raise PursuitError("Pursuit JSON must be an object.")
    missing = [field_name for field_name in PURSUIT_FIELDS if field_name not in data]
    unsupported = sorted(str(key) for key in data if key not in PURSUIT_FIELDS)
    if missing:
        raise PursuitError(f"Pursuit record is missing field: {missing[0]}")
    if unsupported:
        raise PursuitError(f"Pursuit record has unsupported field: {unsupported[0]}")
    values: dict[str, str] = {}
    for field_name in PURSUIT_FIELDS:
        value = data[field_name]
        if not isinstance(value, str):
            raise PursuitError(f"Pursuit field {field_name} must be text.")
        values[field_name] = value
    record = PursuitRecord(**values)
    _validate_record(record)
    return record


def _load_record_file(path: Path) -> PursuitRecord:
    if path.suffix != ".json" or not path.stem:
        raise PursuitError("Pursuit directory contains an unsupported entry.")
    _require_safe_candidate_id(path.stem)
    file_stat = _require_regular_record_file(path)
    if file_stat.st_size <= 0 or file_stat.st_size > MAX_PURSUIT_RECORD_BYTES:
        raise PursuitError("Pursuit record exceeds its file-size boundary.")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PursuitError("Pursuit record is not valid UTF-8 JSON.") from exc
    record = pursuit_from_dict(payload)
    if record.candidate_id != path.stem:
        raise PursuitError("Pursuit candidate identity does not match its filename.")
    return record


def _validate_record(record: PursuitRecord) -> None:
    if record.schema_version != PURSUIT_SCHEMA_VERSION:
        raise PursuitError(f"Pursuit schema version must be {PURSUIT_SCHEMA_VERSION}.")
    _require_safe_candidate_id(record.candidate_id)
    _single_line(
        record.title,
        field_name="title",
        maximum=MAX_PURSUIT_TITLE_LENGTH,
        required=True,
    )
    _single_line(
        record.company,
        field_name="company",
        maximum=MAX_PURSUIT_COMPANY_LENGTH,
        required=True,
    )
    if record.canonical_source_url != _normalized_canonical_url(
        record.canonical_source_url
    ):
        raise PursuitError("Pursuit canonical source URL must be normalized.")
    _validate_stage_outcome(record.stage, record.outcome)
    _single_line(
        record.next_action,
        field_name="next_action",
        maximum=MAX_PURSUIT_ACTION_LENGTH,
        required=False,
    )
    _validate_due_date(record.next_action_due)
    created = _parse_timestamp(record.created_at, field_name="created_at")
    changed = _parse_timestamp(
        record.stage_changed_at,
        field_name="stage_changed_at",
    )
    updated = _parse_timestamp(record.updated_at, field_name="updated_at")
    if not created <= changed <= updated:
        raise PursuitError(
            "Pursuit timestamps must satisfy created_at <= stage_changed_at <= updated_at."
        )


def _accepted_candidate(root: Path, candidate_id: str) -> DiscoveryCandidate:
    try:
        candidate = DiscoveryQueue(root).get_candidate(candidate_id)
    except (DiscoveryQueueError, OSError, UnicodeError, ValueError) as exc:
        raise PursuitError(_controlled_message(exc)) from exc
    validation = validate_candidate(candidate)
    if validation.error_count:
        raise PursuitError("The accepted opportunity record is invalid.")
    if candidate.discovery_status != "accepted":
        raise PursuitError(
            "Only an accepted and promoted opportunity may start a pursuit."
        )
    return candidate


def _candidate_title(candidate: DiscoveryCandidate) -> str:
    return _single_line(
        candidate.title,
        field_name="title",
        maximum=MAX_PURSUIT_TITLE_LENGTH,
        required=True,
    )


def _candidate_company(candidate: DiscoveryCandidate) -> str:
    value = candidate.company or candidate.customer or candidate.prime
    return _single_line(
        value,
        field_name="company",
        maximum=MAX_PURSUIT_COMPANY_LENGTH,
        required=True,
    )


def _candidate_canonical_url(candidate: DiscoveryCandidate) -> str:
    value = candidate.canonical_source_url or candidate.lead_source_url
    if not value:
        raise PursuitError(
            "The accepted opportunity needs a canonical public source URL before tracking."
        )
    return _normalized_canonical_url(value)


def _normalized_canonical_url(value: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > MAX_PURSUIT_URL_LENGTH:
        raise PursuitError("Pursuit canonical source URL is missing or too long.")
    if any(character.isspace() for character in text):
        raise PursuitError("Pursuit canonical source URL must not contain whitespace.")
    try:
        parsed = urlparse(text)
    except ValueError as exc:
        raise PursuitError("Pursuit canonical source URL is invalid.") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise PursuitError(
            "Pursuit canonical source URL must be a public HTTP(S) URL without credentials."
        )
    normalized = normalize_url(text)
    if not normalized or len(normalized) > MAX_PURSUIT_URL_LENGTH:
        raise PursuitError("Pursuit canonical source URL could not be normalized.")
    return normalized


def _validate_stage_outcome(stage: str, outcome: str) -> None:
    if stage not in PURSUIT_STAGES:
        raise PursuitError(
            f"Pursuit stage must be one of: {', '.join(PURSUIT_STAGES)}."
        )
    if stage == "closed":
        if outcome not in PURSUIT_OUTCOMES:
            raise PursuitError("Closing a pursuit requires a supported outcome.")
    elif outcome:
        raise PursuitError(
            "Pursuit outcome must remain blank until the stage is closed."
        )


def _validate_due_date(value: str) -> None:
    if not value:
        return
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise PursuitError("Next-action due date must use YYYY-MM-DD format.") from exc
    if parsed.isoformat() != value:
        raise PursuitError("Next-action due date must use YYYY-MM-DD format.")


def _parse_timestamp(value: str, *, field_name: str) -> datetime:
    if not value or len(value) > MAX_PURSUIT_TIMESTAMP_LENGTH:
        raise PursuitError(f"Pursuit {field_name} timestamp is invalid.")
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PursuitError(f"Pursuit {field_name} timestamp is invalid.") from exc
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise PursuitError(f"Pursuit {field_name} timestamp requires a timezone.")
    return stamp.astimezone(timezone.utc)


def _next_timestamp(value: datetime | None, *, after: str = "") -> str:
    stamp = value or datetime.now(timezone.utc)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise PursuitError("Pursuit timestamps require a timezone.")
    stamp = stamp.astimezone(timezone.utc)
    if after:
        previous = _parse_timestamp(after, field_name="updated_at")
        if stamp <= previous:
            stamp = previous + timedelta(microseconds=1)
    return stamp.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _single_line(
    value: Any,
    *,
    field_name: str,
    maximum: int,
    required: bool,
) -> str:
    text = " ".join(str(value or "").split())
    if required and not text:
        raise PursuitError(f"Pursuit {field_name} is required.")
    if len(text) > maximum:
        raise PursuitError(
            f"Pursuit {field_name} must be {maximum} characters or fewer."
        )
    return text


def _require_safe_candidate_id(candidate_id: str) -> None:
    value = str(candidate_id or "")
    if (
        not value
        or value != value.strip()
        or not CANDIDATE_ID_RE.fullmatch(value)
        or ".." in value
        or value.startswith(".")
        or value.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
    ):
        raise PursuitError(
            "Pursuit candidate ID must be a safe existing candidate identifier."
        )


def _require_confirmation(confirmed: bool, action_name: str) -> None:
    if confirmed is not True:
        raise PursuitError(f"Confirm the {action_name} before saving.")


def _ensure_records_directory(root: Path, *, create: bool) -> bool:
    current = Path(root).expanduser().absolute()
    try:
        root_stat = current.lstat()
    except OSError as exc:
        raise PursuitError("Pursuit workspace root could not be inspected.") from exc
    if not stat.S_ISDIR(root_stat.st_mode) or stat.S_ISLNK(root_stat.st_mode):
        raise PursuitError("Pursuit workspace root must be a regular directory.")

    for component in ("data", "pursuits", "records"):
        current = current / component
        try:
            component_stat = current.lstat()
        except FileNotFoundError:
            if not create:
                return False
            try:
                current.mkdir(mode=0o700)
                component_stat = current.lstat()
            except FileExistsError:
                component_stat = current.lstat()
            except OSError as exc:
                raise PursuitError(
                    "Pursuit records directory could not be created."
                ) from exc
        except OSError as exc:
            raise PursuitError(
                "Pursuit records directory could not be inspected."
            ) from exc
        if not stat.S_ISDIR(component_stat.st_mode) or stat.S_ISLNK(
            component_stat.st_mode
        ):
            raise PursuitError("Pursuit records path must not contain symbolic links.")
    return True


def _require_regular_record_file(path: Path) -> os.stat_result:
    try:
        file_stat = path.lstat()
    except OSError as exc:
        raise PursuitError("Pursuit record could not be inspected.") from exc
    if not stat.S_ISREG(file_stat.st_mode) or stat.S_ISLNK(file_stat.st_mode):
        raise PursuitError("Pursuit record is not a regular file.")
    return file_stat


def _atomic_write_record(path: Path, record: PursuitRecord) -> None:
    try:
        encoded = (
            json.dumps(
                pursuit_to_dict(record),
                ensure_ascii=False,
                indent=2,
                sort_keys=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise PursuitError("Pursuit record is not JSON serializable.") from exc
    if len(encoded) > MAX_PURSUIT_RECORD_BYTES:
        raise PursuitError("Pursuit record exceeds its file-size boundary.")
    _ensure_records_directory(path.parents[3], create=True)

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            os.chmod(temp_path, 0o600)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except OSError as exc:
        raise PursuitError("Pursuit record could not be replaced atomically.") from exc
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


@contextmanager
def _bounded_file_lock(path: Path):
    """Acquire a bounded advisory lock using the host platform's file API."""
    try:
        handle = path.open("a+b")
    except OSError as exc:
        raise PursuitError("Pursuit collection lock could not be opened.") from exc

    deadline = time.monotonic() + PURSUIT_LOCK_TIMEOUT_SECONDS
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise PursuitError(
                            "Pursuit collection lock could not be acquired in time."
                        ) from exc
                    time.sleep(PURSUIT_LOCK_POLL_SECONDS)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise PursuitError(
                            "Pursuit collection lock could not be acquired in time."
                        ) from exc
                    time.sleep(PURSUIT_LOCK_POLL_SECONDS)
        yield
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _pursuit_sort_key(record: PursuitRecord, today: date) -> tuple[Any, ...]:
    due = date.fromisoformat(record.next_action_due) if record.next_action_due else None
    if record.stage == "closed":
        category = 3
    elif due is not None and due < today:
        category = 0
    elif due is not None:
        category = 1
    else:
        category = 2
    return (
        category,
        due or date.max,
        *_identity_sort_key(record),
    )


def _identity_sort_key(record: PursuitRecord) -> tuple[str, str, str]:
    return (
        _norm(record.company),
        _norm(record.title),
        record.candidate_id.casefold(),
    )


def _controlled_message(exc: Exception) -> str:
    return controlled_message(exc, fallback="Controlled local pursuit error.")


def _local_today() -> date:
    return datetime.now(timezone.utc).astimezone().date()


__all__ = [
    "ACTIVE_PURSUIT_STAGES",
    "MAX_PURSUIT_RECORD_BYTES",
    "PURSUIT_FIELDS",
    "PURSUIT_OUTCOMES",
    "PURSUIT_SCHEMA_VERSION",
    "PURSUIT_STAGES",
    "PURSUIT_STAGE_FILTERS",
    "FOLLOW_UP_WINDOW_DAYS",
    "PursuitError",
    "PursuitFollowUps",
    "PursuitLoadResult",
    "PursuitRecord",
    "PursuitStore",
    "PursuitWarning",
    "PursuitWorkspace",
    "StartablePursuit",
    "filter_and_sort_pursuits",
    "load_pursuit_workspace",
    "pursuit_from_dict",
    "pursuit_is_overdue",
    "pursuit_to_dict",
    "summarize_follow_ups",
]
