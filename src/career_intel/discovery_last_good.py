"""Validated ignored last-good results for read-only discovery previews."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adapters.base import DiscoveryAdapterError, DiscoveryRunResult
from .company_sources import CompanyCareerSource
from .discovery import (
    DiscoveryCandidate,
    DiscoveryQueueError,
    candidate_from_dict,
    candidate_to_dict,
    validate_candidate,
)
from .text_helpers import (
    norm_space as _norm,
)

LAST_GOOD_SCHEMA_VERSION = "1"
MAX_LAST_GOOD_BYTES = 32 * 1024 * 1024
MAX_LAST_GOOD_CANDIDATES = 100
MAX_LAST_GOOD_WARNINGS = 1000
MAX_LAST_GOOD_WARNING_TEXT = 2000
SOURCE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,179}$")


class DiscoveryLastGoodError(RuntimeError):
    """Controlled invalid or unavailable local preview-cache state."""


@dataclass(frozen=True)
class CachedDiscoveryRun:
    cached_at: str
    result: DiscoveryRunResult


class DiscoveryLastGoodStore:
    """Read and atomically replace ignored per-source preview results."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.cache_dir = self.root / "data" / "discovery" / "last_good"

    def cache_path(self, source: CompanyCareerSource) -> Path:
        return self.cache_dir / f"{last_good_source_key(source)}.json"

    def load(
        self,
        source: CompanyCareerSource,
        *,
        max_results: int,
    ) -> CachedDiscoveryRun | None:
        limit = _validated_result_limit(max_results)
        if not _ensure_cache_directory(self.root, create=False):
            return None
        path = self.cache_path(source)
        try:
            file_stat = path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise DiscoveryLastGoodError(
                "Last-good preview state could not be inspected."
            ) from exc
        if not stat.S_ISREG(file_stat.st_mode) or stat.S_ISLNK(file_stat.st_mode):
            raise DiscoveryLastGoodError(
                "Last-good preview state is not a regular file."
            )
        if file_stat.st_size <= 0 or file_stat.st_size > MAX_LAST_GOOD_BYTES:
            raise DiscoveryLastGoodError(
                "Last-good preview state exceeds its file-size boundary."
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise DiscoveryLastGoodError(
                "Last-good preview state is not valid UTF-8 JSON."
            ) from exc
        return _cached_run_from_payload(payload, source=source, max_results=limit)

    def save(
        self,
        source: CompanyCareerSource,
        result: DiscoveryRunResult,
        *,
        max_results: int,
        cached_at: datetime | None = None,
    ) -> Path:
        limit = _validated_result_limit(max_results)
        stamp = _iso_timestamp(cached_at)
        _validate_cacheable_result(source, result, max_results=limit)
        payload = {
            "schema_version": LAST_GOOD_SCHEMA_VERSION,
            "source_key": last_good_source_key(source),
            "company": source.canonical_company_name,
            "provider": source.discovery_provider,
            "source_identifier": source.source_identifier,
            "cached_at": stamp,
            "max_results": limit,
            "result": _result_to_payload(result),
        }
        try:
            encoded = (
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                    allow_nan=False,
                )
                + "\n"
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise DiscoveryLastGoodError(
                "Last-good preview result is not JSON serializable."
            ) from exc
        if len(encoded) > MAX_LAST_GOOD_BYTES:
            raise DiscoveryLastGoodError(
                "Last-good preview result exceeds its file-size boundary."
            )
        _ensure_cache_directory(self.root, create=True)
        path = self.cache_path(source)
        _atomic_write(path, encoded)
        return path


def last_good_source_key(source: CompanyCareerSource) -> str:
    company = _norm(source.canonical_company_name)
    provider = _norm(source.discovery_provider)
    identifier = str(source.source_identifier or "").strip()
    raw = f"{company}:{provider}:{identifier}"
    company_slug = _safe_slug(company, 48)
    provider_slug = _safe_slug(provider, 32)
    identifier_slug = _safe_slug(identifier, 72)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    key = f"{company_slug}--{provider_slug}--{identifier_slug}-{digest}"
    if not SOURCE_KEY_RE.fullmatch(key):
        raise DiscoveryLastGoodError(
            "Could not create a safe last-good preview source key."
        )
    return key


def _result_to_payload(result: DiscoveryRunResult) -> dict[str, Any]:
    return {
        "provider": str(result.provider),
        "fetched_count": int(result.fetched_count),
        "normalized_count": int(result.normalized_count),
        "warnings": [
            str(value)[:MAX_LAST_GOOD_WARNING_TEXT]
            for value in result.warnings[:MAX_LAST_GOOD_WARNINGS]
        ],
        "coverage_complete": result.coverage.complete,
        "coverage_reason": result.coverage.reason,
        "candidates": [candidate_to_dict(candidate) for candidate in result.candidates],
    }


def _cached_run_from_payload(
    payload: Any,
    *,
    source: CompanyCareerSource,
    max_results: int,
) -> CachedDiscoveryRun:
    if not isinstance(payload, Mapping):
        raise DiscoveryLastGoodError("Last-good preview state must be a JSON object.")
    expected_identity = {
        "schema_version": LAST_GOOD_SCHEMA_VERSION,
        "source_key": last_good_source_key(source),
        "company": source.canonical_company_name,
        "provider": source.discovery_provider,
        "source_identifier": source.source_identifier,
    }
    for field_name, expected in expected_identity.items():
        if payload.get(field_name) != expected:
            raise DiscoveryLastGoodError(
                f"Last-good preview {field_name} does not match its approved source."
            )
    cached_at = _validated_timestamp(payload.get("cached_at"))
    stored_limit = _whole_number(payload.get("max_results"), field_name="max_results")
    if not 1 <= stored_limit <= MAX_LAST_GOOD_CANDIDATES:
        raise DiscoveryLastGoodError(
            "Last-good preview max_results is outside its boundary."
        )
    raw_result = payload.get("result")
    if not isinstance(raw_result, Mapping):
        raise DiscoveryLastGoodError(
            "Last-good preview state requires a result object."
        )
    candidates_raw = raw_result.get("candidates")
    if not isinstance(candidates_raw, list):
        raise DiscoveryLastGoodError(
            "Last-good preview result requires a candidates list."
        )
    if (
        len(candidates_raw) > stored_limit
        or len(candidates_raw) > MAX_LAST_GOOD_CANDIDATES
    ):
        raise DiscoveryLastGoodError(
            "Last-good preview candidate count exceeds its boundary."
        )

    candidates: list[DiscoveryCandidate] = []
    seen_ids: set[str] = set()
    for raw in candidates_raw:
        if not isinstance(raw, Mapping):
            raise DiscoveryLastGoodError(
                "Last-good preview candidate must be a JSON object."
            )
        try:
            candidate = candidate_from_dict(raw)
        except (DiscoveryQueueError, TypeError, ValueError) as exc:
            raise DiscoveryLastGoodError(
                "Last-good preview contains an invalid candidate."
            ) from exc
        validation = validate_candidate(candidate)
        if validation.error_count:
            raise DiscoveryLastGoodError(
                "Last-good preview contains an invalid candidate."
            )
        if candidate.candidate_id in seen_ids:
            raise DiscoveryLastGoodError(
                "Last-good preview contains a duplicate candidate identity."
            )
        seen_ids.add(candidate.candidate_id)
        candidates.append(candidate)

    warnings_raw = raw_result.get("warnings", [])
    if not isinstance(warnings_raw, list) or len(warnings_raw) > MAX_LAST_GOOD_WARNINGS:
        raise DiscoveryLastGoodError(
            "Last-good preview warnings exceed their boundary."
        )
    warnings: list[str] = []
    for warning in warnings_raw:
        if not isinstance(warning, str) or len(warning) > MAX_LAST_GOOD_WARNING_TEXT:
            raise DiscoveryLastGoodError(
                "Last-good preview contains an invalid warning."
            )
        warnings.append(warning)

    normalized_count = _whole_number(
        raw_result.get("normalized_count"),
        field_name="normalized_count",
    )
    if normalized_count != len(candidates):
        raise DiscoveryLastGoodError(
            "Last-good preview normalized count does not match its candidates."
        )
    fetched_count = _whole_number(
        raw_result.get("fetched_count"),
        field_name="fetched_count",
    )
    if fetched_count < normalized_count:
        raise DiscoveryLastGoodError("Last-good preview fetched count is inconsistent.")
    provider = raw_result.get("provider")
    if not isinstance(provider, str) or not provider.strip():
        raise DiscoveryLastGoodError("Last-good preview result requires a provider.")
    if _norm(provider) != _norm(source.discovery_provider):
        raise DiscoveryLastGoodError(
            "Last-good preview result provider does not match its approved source."
        )
    coverage_complete = raw_result.get("coverage_complete")
    if not isinstance(coverage_complete, bool):
        raise DiscoveryLastGoodError(
            "Last-good preview coverage flag must be a boolean."
        )
    coverage_reason = raw_result.get("coverage_reason")
    if not isinstance(coverage_reason, str) or not coverage_reason.strip():
        raise DiscoveryLastGoodError(
            "Last-good preview result requires a coverage reason."
        )

    selected = candidates[:max_results]
    truncated = len(candidates) > len(selected)
    if truncated:
        warnings.append(
            "Cached candidates were limited to the current maximum-jobs setting."
        )
    try:
        result = DiscoveryRunResult(
            company=source.canonical_company_name,
            provider=provider.strip(),
            mode="dry-run",
            fetched_count=fetched_count,
            normalized_count=len(selected),
            warnings=warnings,
            candidates=selected,
            coverage_complete=coverage_complete and not truncated,
            coverage_reason="max_results" if truncated else coverage_reason.strip(),
        )
    except DiscoveryAdapterError as exc:
        raise DiscoveryLastGoodError("Last-good preview coverage is invalid.") from exc
    return CachedDiscoveryRun(cached_at=cached_at, result=result)


def _validate_cacheable_result(
    source: CompanyCareerSource,
    result: DiscoveryRunResult,
    *,
    max_results: int,
) -> None:
    if not isinstance(result, DiscoveryRunResult):
        raise DiscoveryLastGoodError("Only normalized discovery results may be cached.")
    if _norm(result.company) != _norm(source.canonical_company_name):
        raise DiscoveryLastGoodError(
            "Last-good preview result company does not match its approved source."
        )
    if result.normalized_count != len(result.candidates):
        raise DiscoveryLastGoodError(
            "Last-good preview normalized count does not match its candidates."
        )
    if result.fetched_count < result.normalized_count:
        raise DiscoveryLastGoodError("Last-good preview fetched count is inconsistent.")
    if len(result.candidates) > max_results:
        raise DiscoveryLastGoodError(
            "Last-good preview candidate count exceeds the configured result limit."
        )
    if len(result.candidates) > MAX_LAST_GOOD_CANDIDATES:
        raise DiscoveryLastGoodError(
            "Last-good preview candidate count exceeds its cache boundary."
        )
    if len(result.warnings) > MAX_LAST_GOOD_WARNINGS:
        raise DiscoveryLastGoodError(
            "Last-good preview warnings exceed their boundary."
        )
    if any(
        (
            result.written_count,
            result.already_known_count,
            result.written_candidate_ids,
            result.already_known_candidate_ids,
            result.failed_write_candidate_ids,
        )
    ):
        raise DiscoveryLastGoodError(
            "Last-good preview may contain only pre-queue discovery results."
        )
    if _norm(result.provider) != _norm(source.discovery_provider):
        raise DiscoveryLastGoodError(
            "Last-good preview result provider does not match its approved source."
        )
    seen_ids: set[str] = set()
    for candidate in result.candidates:
        validation = validate_candidate(candidate)
        if validation.error_count:
            raise DiscoveryLastGoodError(
                "Last-good preview contains an invalid candidate."
            )
        if candidate.candidate_id in seen_ids:
            raise DiscoveryLastGoodError(
                "Last-good preview contains a duplicate candidate identity."
            )
        seen_ids.add(candidate.candidate_id)
    for warning in result.warnings:
        if len(str(warning)) > MAX_LAST_GOOD_WARNING_TEXT:
            raise DiscoveryLastGoodError(
                "Last-good preview contains an oversized warning."
            )


def _ensure_cache_directory(root: Path, *, create: bool) -> bool:
    current = root
    try:
        root_stat = current.lstat()
    except OSError as exc:
        raise DiscoveryLastGoodError(
            "Last-good preview root could not be inspected."
        ) from exc
    if not stat.S_ISDIR(root_stat.st_mode) or stat.S_ISLNK(root_stat.st_mode):
        raise DiscoveryLastGoodError(
            "Last-good preview root must be a regular directory."
        )
    for component in ("data", "discovery", "last_good"):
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
                raise DiscoveryLastGoodError(
                    "Last-good preview directory could not be created."
                ) from exc
        except OSError as exc:
            raise DiscoveryLastGoodError(
                "Last-good preview directory could not be inspected."
            ) from exc
        if not stat.S_ISDIR(component_stat.st_mode) or stat.S_ISLNK(
            component_stat.st_mode
        ):
            raise DiscoveryLastGoodError(
                "Last-good preview directory path must not contain symbolic links."
            )
    return True


def _atomic_write(path: Path, encoded: bytes) -> None:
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
        raise DiscoveryLastGoodError(
            "Last-good preview state could not be replaced atomically."
        ) from exc
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _validated_result_limit(value: Any) -> int:
    parsed = _whole_number(value, field_name="max_results")
    if not 1 <= parsed <= MAX_LAST_GOOD_CANDIDATES:
        raise DiscoveryLastGoodError(
            f"Last-good preview max_results must be between 1 and {MAX_LAST_GOOD_CANDIDATES}."
        )
    return parsed


def _whole_number(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DiscoveryLastGoodError(
            f"Last-good preview {field_name} must be a whole number."
        )
    if value < 0:
        raise DiscoveryLastGoodError(
            f"Last-good preview {field_name} must not be negative."
        )
    return value


def _validated_timestamp(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DiscoveryLastGoodError(
            "Last-good preview state requires a cache timestamp."
        )
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DiscoveryLastGoodError(
            "Last-good preview cache timestamp is invalid."
        ) from exc
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise DiscoveryLastGoodError(
            "Last-good preview cache timestamp requires a timezone."
        )
    return value


def _iso_timestamp(value: datetime | None) -> str:
    stamp = value or datetime.now(timezone.utc)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise DiscoveryLastGoodError(
            "Last-good preview cache timestamp requires a timezone."
        )
    return (
        stamp.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _safe_slug(value: str, limit: int) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", _norm(value)).strip("._-")
    return slug[:limit].rstrip("._-") or "source"


