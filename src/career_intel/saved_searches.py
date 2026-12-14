"""Saved searches and 'New since your last visit' tracking (Slice E7.2).

Persists user-defined keyword/filter sets and visit checkpoints atomically
under ``data/discovery/`` with explicit confirmation gating. An item is "new"
only when its id was not seen at the last recorded visit; posting or update
dates are never used. Never converts hourly rates to annual salaries.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Union

from .career_preferences import _normalize_location_text, _term_in_text
from .compensation import STATUS_POSTED, analyze_candidate_compensation
from .discovery import DiscoveryCandidate
from .public_job_index import PublicJobPosting
from .score import _normalize_company_identity

SAVED_SEARCH_SCHEMA_VERSION = "1"
MAX_SAVED_SEARCHES = 50
MAX_FILTER_ITEMS = 30
MAX_FILE_BYTES = 512 * 1024
VISIT_STATE_SCHEMA_VERSION = "2"
# Worst case ~92 bytes per entry (64-char key + timestamp) keeps visit_state.json under
# MAX_FILE_BYTES (about 460 KB at the cap).
MAX_SEEN_ITEM_IDS = 5000
MAX_SEEN_KEY_LENGTH = 64
_PLAIN_SEEN_KEY_RE = re.compile(rf"^[A-Za-z0-9][A-Za-z0-9._:-]{{0,{MAX_SEEN_KEY_LENGTH - 1}}}$")
_NEGATED_REMOTE_TERMS = ("not remote", "non remote", "no remote", "nonremote")

_SEARCH_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_VALID_WORK_MODELS = frozenset({"remote", "hybrid", "onsite"})
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

SearchableItem = Union[DiscoveryCandidate, PublicJobPosting]


class SavedSearchError(ValueError):
    """Raised when saved search validation, persistence, or confirmation fails."""


def _clean_tuple(values: Sequence[str], label: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise SavedSearchError(f"{label} must be a sequence of strings, not a single string.")
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in values:
        text = " ".join(str(raw or "").split()).strip()
        if not text:
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)
    if len(cleaned) > MAX_FILTER_ITEMS:
        raise SavedSearchError(f"{label} cannot exceed {MAX_FILTER_ITEMS} items.")
    return tuple(cleaned)


def _normalize_work_model(raw: str) -> str:
    text = str(raw or "").strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    if text == "remote":
        return "remote"
    if text == "hybrid":
        return "hybrid"
    if text in {"onsite", "inperson", "inoffice"}:
        return "onsite"
    return text


def _parse_iso(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    val = dt or datetime.now(timezone.utc)
    if val.tzinfo is None:
        val = val.replace(tzinfo=timezone.utc)
    else:
        val = val.astimezone(timezone.utc)
    return val.replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class SavedSearch:
    """One validated, deterministic saved search definition."""

    search_id: str
    name: str
    keywords: tuple[str, ...] = ()
    companies: tuple[str, ...] = ()
    work_models: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    exclude_terms: tuple[str, ...] = ()
    posted_pay_only: bool = False
    min_pay_annual: int | None = None
    created_at: str = ""

    def __post_init__(self) -> None:
        sid = str(self.search_id or "").strip().lower()
        if not _SEARCH_ID_RE.match(sid) or sid.upper() in _WINDOWS_RESERVED_NAMES:
            raise SavedSearchError(
                f"Invalid search_id {self.search_id!r}: use lowercase letters, digits, '-' or '_'."
            )
        object.__setattr__(self, "search_id", sid)

        name_clean = " ".join(str(self.name or "").split()).strip()
        if not name_clean:
            raise SavedSearchError("SavedSearch.name must be a non-empty string.")
        object.__setattr__(self, "name", name_clean[:120])

        object.__setattr__(self, "keywords", _clean_tuple(self.keywords, "keywords"))
        object.__setattr__(self, "companies", _clean_tuple(self.companies, "companies"))
        object.__setattr__(self, "locations", _clean_tuple(self.locations, "locations"))
        object.__setattr__(self, "exclude_terms", _clean_tuple(self.exclude_terms, "exclude_terms"))

        raw_models = _clean_tuple(self.work_models, "work_models")
        norm_models: list[str] = []
        for model in raw_models:
            norm = _normalize_work_model(model)
            if norm not in _VALID_WORK_MODELS:
                raise SavedSearchError(
                    f"Unsupported work_model {model!r}. Allowed: {sorted(_VALID_WORK_MODELS)}."
                )
            if norm not in norm_models:
                norm_models.append(norm)
        object.__setattr__(self, "work_models", tuple(norm_models))

        if self.min_pay_annual is not None:
            if isinstance(self.min_pay_annual, bool) or not isinstance(self.min_pay_annual, int):
                raise SavedSearchError("min_pay_annual must be a non-negative integer or None.")
            if self.min_pay_annual < 0:
                raise SavedSearchError("min_pay_annual cannot be negative.")

        if self.created_at and _parse_iso(self.created_at) is None:
            raise SavedSearchError(f"created_at must be valid ISO-8601 UTC text, got {self.created_at!r}.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "search_id": self.search_id,
            "name": self.name,
            "keywords": list(self.keywords),
            "companies": list(self.companies),
            "work_models": list(self.work_models),
            "locations": list(self.locations),
            "exclude_terms": list(self.exclude_terms),
            "posted_pay_only": bool(self.posted_pay_only),
            "min_pay_annual": self.min_pay_annual,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> SavedSearch:
        if not isinstance(raw, Mapping):
            raise SavedSearchError("SavedSearch entry must be an object.")

        def _list_field(key: str) -> tuple[str, ...]:
            value = raw.get(key)
            if value is None:
                return ()
            if not isinstance(value, (list, tuple)):
                raise SavedSearchError(f"{key} must be a list of strings.")
            return tuple(value)

        posted_pay_only = raw.get("posted_pay_only", False)
        if not isinstance(posted_pay_only, bool):
            raise SavedSearchError("posted_pay_only must be true or false.")
        return cls(
            search_id=str(raw.get("search_id", "")),
            name=str(raw.get("name", "")),
            keywords=_list_field("keywords"),
            companies=_list_field("companies"),
            work_models=_list_field("work_models"),
            locations=_list_field("locations"),
            exclude_terms=_list_field("exclude_terms"),
            posted_pay_only=posted_pay_only,
            min_pay_annual=raw.get("min_pay_annual"),
            created_at=str(raw.get("created_at", "")),
        )


@dataclass(frozen=True)
class SavedSearchMatchSummary:
    """Match counts for one SavedSearch across total and newly seen items."""

    search_id: str
    name: str
    total_matches: int
    new_matches: int
    matched_ids: tuple[str, ...]
    new_matched_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "search_id": self.search_id,
            "name": self.name,
            "total_matches": self.total_matches,
            "new_matches": self.new_matches,
            "matched_ids": list(self.matched_ids),
            "new_matched_ids": list(self.new_matched_ids),
        }


@dataclass(frozen=True)
class VisitState:
    """Last recorded visit plus the item ids already seen and when each was last seen.

    Ids that are long or contain unusual characters are stored as a short
    ``sha256:`` key (see ``seen_key``) so every entry has a bounded size.
    """

    last_visit_at: str = ""
    seen_items: tuple[tuple[str, str], ...] = ()  # (seen_key, last_seen_at)
    tracks_items: bool = False
    warnings: tuple[str, ...] = ()

    @property
    def seen_item_ids(self) -> frozenset[str]:
        """Stored seen keys; compare item ids through ``seen_key``."""
        return frozenset(key for key, _ in self.seen_items)

    @property
    def has_checkpoint(self) -> bool:
        return bool(self.last_visit_at) and self.tracks_items


@dataclass(frozen=True)
class NewSinceVisitReport:
    """Deterministic 'New since your last visit' report across items and saved searches."""

    last_visit_at: str
    is_first_visit: bool
    total_count: int
    new_count: int
    new_item_ids: tuple[str, ...]
    by_saved_search: tuple[SavedSearchMatchSummary, ...]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_visit_at": self.last_visit_at,
            "is_first_visit": self.is_first_visit,
            "total_count": self.total_count,
            "new_count": self.new_count,
            "new_item_ids": list(self.new_item_ids),
            "by_saved_search": [entry.to_dict() for entry in self.by_saved_search],
            "warnings": list(self.warnings),
        }


def _item_id(item: SearchableItem) -> str:
    if isinstance(item, PublicJobPosting):
        return item.posting_id
    return item.candidate_id


def _item_haystack(item: SearchableItem) -> str:
    if isinstance(item, PublicJobPosting):
        parts = (
            item.title,
            item.company,
            item.location,
            item.short_excerpt,
            " ".join(item.industry_tags),
        )
    else:
        parts = (
            item.title,
            item.company,
            item.location,
            item.short_excerpt,
            item.public_content,
        )
    return " ".join(str(p or "").lower() for p in parts if p)


def _item_compensation(item: SearchableItem):
    if isinstance(item, PublicJobPosting):
        probe = DiscoveryCandidate(
            candidate_id=item.posting_id,
            source_name=f"{item.provider}:{item.pack_id}",
            source_type="structured_public_api",
            source_policy="approved_structured_public",
            source_external_id=item.posting_id,
            canonical_source_url=item.canonical_url,
            company=item.company,
            title=item.title,
            location=item.location,
            work_model=item.work_model,
            compensation_text=item.compensation_text,
            short_excerpt=item.short_excerpt,
            public_content=item.short_excerpt,
            public_content_available=bool(item.short_excerpt),
            opportunity_type="W-2 job",
        )
        return analyze_candidate_compensation(probe)
    return analyze_candidate_compensation(item)


def _classify_work_model_text(raw: object) -> str:
    text = _normalize_location_text(str(raw or ""))
    if not text:
        return ""
    if _term_in_text("hybrid", text):
        return "hybrid"
    if any(_term_in_text(term, text) for term in _NEGATED_REMOTE_TERMS):
        return "onsite"
    if _term_in_text("remote", text):
        return "remote"
    if any(_term_in_text(term, text) for term in ("onsite", "on site", "in office", "in person")):
        return "onsite"
    return ""


def _item_work_model(item: SearchableItem) -> str:
    """Resolve remote/hybrid/onsite from work_model, falling back to the location text."""
    direct = _normalize_work_model(item.work_model)
    if direct in _VALID_WORK_MODELS:
        return direct
    return _classify_work_model_text(item.work_model) or _classify_work_model_text(item.location)


def matches_saved_search(search: SavedSearch, item: SearchableItem) -> bool:
    """Return True if a DiscoveryCandidate or PublicJobPosting matches a SavedSearch.

    Keywords, exclude terms and locations match whole words only; companies must
    match exactly after normalisation (case, punctuation and legal suffixes).
    """
    haystack = _item_haystack(item)

    if search.exclude_terms:
        if any(_term_in_text(term, haystack) for term in search.exclude_terms):
            return False

    if search.companies:
        # Filters that normalise to "" (e.g. "The") never match, not even blank companies.
        wanted = {key for key in map(_normalize_company_identity, search.companies) if key}
        company_key = _normalize_company_identity(str(item.company or ""))
        if not company_key or company_key not in wanted:
            return False

    if search.work_models:
        if _item_work_model(item) not in search.work_models:
            return False

    if search.locations:
        loc_text = _normalize_location_text(str(item.location or ""))
        if not any(
            _term_in_text(_normalize_location_text(loc), loc_text) for loc in search.locations
        ):
            return False

    if search.keywords:
        if not all(_term_in_text(kw, haystack) for kw in search.keywords):
            return False

    if search.posted_pay_only or search.min_pay_annual is not None:
        comp = _item_compensation(item)
        if comp.status != STATUS_POSTED:
            return False
        if search.min_pay_annual is not None:
            if not comp.has_annual_range or (comp.annual_ceiling or 0.0) < search.min_pay_annual:
                return False

    return True


def run_saved_search(
    search: SavedSearch,
    items: Sequence[SearchableItem],
) -> tuple[SearchableItem, ...]:
    """Deterministically filter items matching one SavedSearch."""
    return tuple(item for item in items if matches_saved_search(search, item))


def compute_new_since_last_visit(
    items: Sequence[SearchableItem],
    *,
    visit_state: VisitState | None = None,
    saved_searches: Sequence[SavedSearch] = (),
) -> NewSinceVisitReport:
    """Report items whose ids were not seen at the last recorded visit.

    Posting or update dates are never used: an item is new only if its id is
    absent from the ids remembered at the last checkpoint.
    """
    state = visit_state or VisitState()
    is_first_visit = not state.has_checkpoint
    seen = state.seen_item_ids

    new_ids: list[str] = []
    new_id_set: set[str] = set()
    if not is_first_visit:
        for item in items:
            iid = _item_id(item)
            if iid and seen_key(iid) not in seen and iid not in new_id_set:
                new_id_set.add(iid)
                new_ids.append(iid)

    summaries: list[SavedSearchMatchSummary] = []
    for search in saved_searches:
        matched = run_saved_search(search, items)
        matched_ids = tuple(_item_id(item) for item in matched)
        new_matched_ids = tuple(iid for iid in matched_ids if iid in new_id_set)
        summaries.append(
            SavedSearchMatchSummary(
                search_id=search.search_id,
                name=search.name,
                total_matches=len(matched_ids),
                new_matches=len(new_matched_ids),
                matched_ids=matched_ids,
                new_matched_ids=new_matched_ids,
            )
        )

    return NewSinceVisitReport(
        last_visit_at=state.last_visit_at if state.has_checkpoint else "",
        is_first_visit=is_first_visit,
        total_count=len(items),
        new_count=len(new_ids),
        new_item_ids=tuple(new_ids),
        by_saved_search=tuple(summaries),
        warnings=state.warnings,
    )


def _check_safe_path(path: Path, root: Path) -> None:
    for ancestor in (root / "data", root / "data" / "discovery", path):
        if ancestor.exists() and ancestor.is_symlink():
            raise SavedSearchError(f"Refusing to access symlinked path: {ancestor}")
    stem_upper = path.stem.split(".")[0].upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES:
        raise SavedSearchError(f"Refusing to write Windows reserved filename: {path.name}")


def _atomic_write_json(path: Path, payload: dict[str, Any], *, compact: bool = False) -> None:
    if compact:
        rendered = json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n"
    else:
        rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".saved_search_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def seen_key(item_id: object) -> str:
    """Return the bounded key under which an item id is remembered in visit_state.json.

    Short plain ids are stored as-is; anything longer or with other characters is
    stored as a ``sha256:`` digest so each entry stays small and needs no escaping.
    """
    text = str(item_id or "").strip()
    if not text:
        return ""
    if _PLAIN_SEEN_KEY_RE.match(text):
        return text
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:40]


def _cap_seen_items(
    entries: Sequence[tuple[str, str]],
    *,
    current_keys: Sequence[str] = (),
) -> tuple[tuple[str, str], ...]:
    """Bound the remembered ids to MAX_SEEN_ITEM_IDS.

    Ids in the current visit are kept first (in visit order), then the remaining
    space goes to the most recently seen other ids, so long-open postings are never
    evicted ahead of ids that have already disappeared. Result is oldest-seen first.
    """
    current_set = set(current_keys)
    last_seen = dict(entries)
    kept = [(key, last_seen[key]) for key in current_keys if key in last_seen]
    kept = kept[:MAX_SEEN_ITEM_IDS]
    others = [(idx, entry) for idx, entry in enumerate(entries) if entry[0] not in current_set]
    others.sort(key=lambda pair: (pair[1][1], pair[0]), reverse=True)
    room = MAX_SEEN_ITEM_IDS - len(kept)
    kept.extend(entry for _, entry in others[: max(room, 0)])
    return tuple(sorted(kept, key=lambda entry: (entry[1], entry[0])))


class SavedSearchStore:
    """Atomic, confirmation-gated store for saved searches and visit watermarks."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.discovery_dir = self.root / "data" / "discovery"
        self.searches_path = self.discovery_dir / "saved_searches.json"
        self.visit_state_path = self.discovery_dir / "visit_state.json"

    def _read_searches(
        self,
    ) -> tuple[list[SavedSearch], list[Any], tuple[str, ...]]:
        """Return (valid searches, malformed raw entries kept verbatim, warnings)."""
        if not self.searches_path.exists():
            return [], [], ()
        _check_safe_path(self.searches_path, self.root)
        raw_bytes = self.searches_path.read_bytes()
        if len(raw_bytes) > MAX_FILE_BYTES:
            raise SavedSearchError("saved_searches.json exceeds maximum allowed size.")
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SavedSearchError(f"Malformed saved_searches.json: {exc}") from exc
        if not isinstance(payload, Mapping) or not isinstance(payload.get("searches"), list):
            raise SavedSearchError("saved_searches.json must contain a 'searches' list.")

        valid: list[SavedSearch] = []
        malformed: list[Any] = []
        warnings: list[str] = []
        seen_ids: set[str] = set()
        for index, entry in enumerate(payload["searches"]):
            try:
                search = SavedSearch.from_dict(entry)
            except (SavedSearchError, TypeError, ValueError) as exc:
                malformed.append(entry)
                warnings.append(f"Skipped malformed saved search entry #{index}: {exc}")
                continue
            if search.search_id in seen_ids:
                malformed.append(entry)
                warnings.append(
                    f"Skipped duplicate saved search entry #{index} ({search.search_id!r})."
                )
                continue
            seen_ids.add(search.search_id)
            valid.append(search)
        return valid, malformed, tuple(warnings)

    def _write_searches(self, searches: Sequence[SavedSearch], malformed: Sequence[Any]) -> None:
        # Malformed entries are preserved verbatim so a save never silently discards them.
        _atomic_write_json(
            self.searches_path,
            {
                "schema_version": SAVED_SEARCH_SCHEMA_VERSION,
                "searches": [item.to_dict() for item in searches] + list(malformed),
            },
        )

    def load_saved_searches_with_warnings(
        self,
    ) -> tuple[tuple[SavedSearch, ...], tuple[str, ...]]:
        valid, _malformed, warnings = self._read_searches()
        return tuple(valid), warnings

    def load_saved_searches(self) -> tuple[SavedSearch, ...]:
        return self.load_saved_searches_with_warnings()[0]

    def save_saved_search(
        self,
        search: SavedSearch,
        *,
        confirmed: bool = False,
    ) -> SavedSearch:
        if confirmed is not True:
            raise SavedSearchError(
                "Explicit confirmation (confirmed=True) is required to save a saved search."
            )
        _check_safe_path(self.searches_path, self.root)
        existing, malformed, _warnings = self._read_searches()
        updated_search = (
            search
            if search.created_at
            else SavedSearch(
                search_id=search.search_id,
                name=search.name,
                keywords=search.keywords,
                companies=search.companies,
                work_models=search.work_models,
                locations=search.locations,
                exclude_terms=search.exclude_terms,
                posted_pay_only=search.posted_pay_only,
                min_pay_annual=search.min_pay_annual,
                created_at=_utc_iso(),
            )
        )
        replaced = False
        for idx, item in enumerate(existing):
            if item.search_id == updated_search.search_id:
                existing[idx] = updated_search
                replaced = True
                break
        if not replaced:
            if len(existing) >= MAX_SAVED_SEARCHES:
                raise SavedSearchError(f"Cannot store more than {MAX_SAVED_SEARCHES} saved searches.")
            existing.append(updated_search)

        self._write_searches(existing, malformed)
        return updated_search

    def delete_saved_search(self, search_id: str, *, confirmed: bool = False) -> bool:
        if confirmed is not True:
            raise SavedSearchError(
                "Explicit confirmation (confirmed=True) is required to delete a saved search."
            )
        _check_safe_path(self.searches_path, self.root)
        sid = str(search_id or "").strip().lower()
        existing, malformed, _warnings = self._read_searches()
        remaining = [item for item in existing if item.search_id != sid]
        if len(remaining) == len(existing):
            return False
        self._write_searches(remaining, malformed)
        return True

    def load_visit_state(self) -> VisitState:
        """Load the visit checkpoint, skipping malformed parts with warnings."""
        if not self.visit_state_path.exists():
            return VisitState()
        _check_safe_path(self.visit_state_path, self.root)
        raw_bytes = self.visit_state_path.read_bytes()
        if len(raw_bytes) > MAX_FILE_BYTES:
            return VisitState(
                warnings=("visit_state.json exceeds the maximum size and was ignored.",)
            )
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return VisitState(warnings=(f"Ignored malformed visit_state.json: {exc}",))
        if not isinstance(payload, Mapping):
            return VisitState(warnings=("Ignored visit_state.json: root must be an object.",))

        warnings: list[str] = []
        last_visit_at = ""
        raw_ts = payload.get("last_visit_at", "")
        parsed_ts = _parse_iso(raw_ts) if isinstance(raw_ts, str) else None
        if parsed_ts is not None:
            last_visit_at = _utc_iso(parsed_ts)
        elif raw_ts not in ("", None):
            warnings.append("Ignored an invalid last_visit_at in visit_state.json.")

        raw_items = payload.get("seen_items")
        if not isinstance(raw_items, list):
            if raw_items is not None or last_visit_at:
                warnings.append(
                    "visit_state.json has no usable seen_items list; the next checkpoint "
                    "starts per-item tracking."
                )
            return VisitState(last_visit_at=last_visit_at, warnings=tuple(warnings))

        last_seen: dict[str, str] = {}
        skipped = 0
        for entry in raw_items:
            # Each entry is [seen_key, last_seen_at].
            valid_shape = isinstance(entry, list) and len(entry) == 2
            key = entry[0] if valid_shape else None
            raw_seen = entry[1] if valid_shape else None
            seen_dt = _parse_iso(raw_seen) if isinstance(raw_seen, str) else None
            if not isinstance(key, str) or not _PLAIN_SEEN_KEY_RE.match(key) or seen_dt is None:
                skipped += 1
                continue
            seen_iso = _utc_iso(seen_dt)
            last_seen[key] = max(last_seen.get(key, seen_iso), seen_iso)
        if skipped:
            warnings.append(f"Skipped {skipped} malformed seen_items entries in visit_state.json.")

        return VisitState(
            last_visit_at=last_visit_at,
            seen_items=_cap_seen_items(tuple(last_seen.items())),
            tracks_items=True,
            warnings=tuple(warnings),
        )

    def load_last_visit_at(self) -> str:
        return self.load_visit_state().last_visit_at

    def record_visit_checkpoint(
        self,
        *,
        items: Sequence[SearchableItem | str],
        visited_at: datetime | None = None,
        confirmed: bool = False,
    ) -> str:
        """Remember ``items`` (everything shown on this visit) as seen and advance the checkpoint.

        The checkpoint never moves backwards and keeps the union of seen ids. To
        bound the file, at most MAX_SEEN_ITEM_IDS ids are kept: every id in this
        visit first, then the most recently seen other ids.
        """
        if confirmed is not True:
            raise SavedSearchError(
                "Explicit confirmation (confirmed=True) is required to update the visit checkpoint."
            )
        _check_safe_path(self.visit_state_path, self.root)
        state = self.load_visit_state()
        visit_iso = _utc_iso(visited_at)
        last_visit_at = max(state.last_visit_at, visit_iso) if state.last_visit_at else visit_iso

        last_seen = dict(state.seen_items)
        current_keys: list[str] = []
        current_set: set[str] = set()
        for item in items:
            key = seen_key(item if isinstance(item, str) else _item_id(item))
            if not key or key in current_set:
                continue
            current_set.add(key)
            current_keys.append(key)
            last_seen[key] = max(last_seen.get(key, visit_iso), visit_iso)

        seen_items = _cap_seen_items(tuple(last_seen.items()), current_keys=current_keys)
        # Compact rendering keeps MAX_SEEN_ITEM_IDS entries under MAX_FILE_BYTES.
        _atomic_write_json(
            self.visit_state_path,
            {
                "schema_version": VISIT_STATE_SCHEMA_VERSION,
                "last_visit_at": last_visit_at,
                "seen_items": [[key, seen_at] for key, seen_at in seen_items],
            },
            compact=True,
        )
        return last_visit_at
