"""Shared read-only Public Job Index builder with E0.3 release gating (Slice E3.3)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .adapters import create_discovery_adapter
from .adapters.base import DEFAULT_TIMEOUT_SECONDS, DiscoveryAdapterError, DiscoveryProviderError
from .company_directory import (
    DirectoryCompany,
    DirectoryPack,
    _is_blocked_aggregator_host,
    _is_private_or_local_host,
    _public_board_url,
    load_all_directory_packs,
)
from .company_sources import CompanyCareerSource
from .discovery import DiscoveryCandidate

PUBLIC_JOB_INDEX_SCHEMA_VERSION = "1"
DEFAULT_ALLOWED_PROVIDERS: tuple[str, ...] = ("greenhouse", "lever", "ashby")
DEFAULT_MAX_POSTINGS_PER_COMPANY = 50
DEFAULT_MAX_COMPANIES_PER_PROVIDER = 25
DEFAULT_MAX_POSTINGS_PER_PROVIDER = 500
MAX_EXCERPT_CHARS = 400
DEFAULT_PAUSE_BETWEEN_PROVIDER_REQUESTS_SECONDS = 1.0
_POSTING_ID_PREFIX = "pub-"

_FORBIDDEN_INDEX_KEYS = frozenset(
    {
        "human_notes",
        "private_notes",
        "notes",
        "api_key",
        "w2_baseline",
        "w2_min",
        "w2_target",
        "email",
        "phone",
    }
)


class PublicJobIndexError(RuntimeError):
    """Raised when public job index generation, validation, or E0.3 gating fails."""


@dataclass(frozen=True)
class PublicJobPosting:
    """One public, user-data-free posting entry for Career Intel Lite and demos."""

    posting_id: str
    company: str
    pack_id: str
    provider: str
    title: str
    location: str
    work_model: str
    compensation_text: str
    canonical_url: str
    posted_at: str
    short_excerpt: str
    industry_tags: tuple[str, ...] = ()
    size_band: str = ""
    remote_posture: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "posting_id": self.posting_id,
            "company": self.company,
            "pack_id": self.pack_id,
            "provider": self.provider,
            "title": self.title,
            "location": self.location,
            "work_model": self.work_model,
            "compensation_text": self.compensation_text,
            "canonical_url": self.canonical_url,
            "posted_at": self.posted_at,
            "short_excerpt": self.short_excerpt,
            "industry_tags": list(self.industry_tags),
            "size_band": self.size_band,
            "remote_posture": self.remote_posture,
        }


@dataclass(frozen=True)
class PublicIndexSourceStatus:
    """Explicit per-employer scan status recorded in the public job index."""

    company: str
    pack_id: str
    provider: str
    status: str  # success | partial | skipped_cap | failed
    posting_count: int
    warning: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "company": self.company,
            "pack_id": self.pack_id,
            "provider": self.provider,
            "status": self.status,
            "posting_count": self.posting_count,
            "warning": self.warning,
        }


@dataclass(frozen=True)
class PublicJobIndex:
    """Complete deterministic read-only public job index."""

    schema_version: str
    generated_at: str
    allowed_providers: tuple[str, ...]
    source_count: int
    posting_count: int
    sources: tuple[PublicIndexSourceStatus, ...]
    postings: tuple[PublicJobPosting, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "generated_at": self.generated_at,
            "allowed_providers": list(self.allowed_providers),
            "source_count": self.source_count,
            "posting_count": self.posting_count,
            "sources": [s.to_dict() for s in self.sources],
            "postings": [p.to_dict() for p in self.postings],
        }

    def to_json(self) -> str:
        # ensure_ascii=False: the E0.3 gate compares raw text, so a non-ASCII private name must
        # appear as written, not as \u escapes the gate would never match.
        return json.dumps(self.to_dict(), indent=2, sort_keys=False, ensure_ascii=False) + "\n"


CompanyPostingsFetcher = Callable[
    [DirectoryCompany, int, float], Sequence[DiscoveryCandidate]
]


def _deterministic_posting_id(
    provider: str,
    company: str,
    external_id: str,
    canonical_url: str,
) -> str:
    key = f"{provider.strip().lower()}|{company.strip().lower()}|{external_id.strip() or canonical_url.strip()}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"pub-{digest}"


def _clean_public_https_url(url: str) -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme != "https" or not host or "." not in host:
        return ""
    if _is_blocked_aggregator_host(host) or _is_private_or_local_host(host):
        return ""
    return cleaned


def _trim_excerpt(candidate: DiscoveryCandidate) -> str:
    raw = str(candidate.short_excerpt or candidate.public_content or "").strip()
    compact = " ".join(raw.split())
    if len(compact) <= MAX_EXCERPT_CHARS:
        return compact
    return compact[: MAX_EXCERPT_CHARS - 1].rstrip() + "…"


def default_adapter_fetcher(
    company: DirectoryCompany,
    max_results: int,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Sequence[DiscoveryCandidate]:
    """Fetch public postings for one curated directory company using existing adapters."""
    source = CompanyCareerSource(
        canonical_company_name=company.canonical_company_name,
        aliases=list(company.aliases),
        official_careers_url=company.official_careers_url,
        careers_domain=company.careers_domain,
        discovery_provider=company.discovery_provider,
        application_ats_provider=company.discovery_provider,
        provider_evidence_url=_public_board_url(company),
        discovery_mode="structured_api",
        source_identifier=company.source_identifier,
        source_policy_status="approved_structured_public",
        enabled=True,
    )
    adapter = create_discovery_adapter(source)
    batch = adapter.fetch_candidates(
        source,
        max_results=max_results,
        timeout_seconds=timeout_seconds,
    )
    return tuple(batch.candidates)


def build_public_job_index(
    packs: Sequence[DirectoryPack] | None = None,
    *,
    directories_root: Path | None = None,
    allowed_providers: Sequence[str] = DEFAULT_ALLOWED_PROVIDERS,
    max_postings_per_company: int = DEFAULT_MAX_POSTINGS_PER_COMPANY,
    max_companies_per_provider: int = DEFAULT_MAX_COMPANIES_PER_PROVIDER,
    max_postings_per_provider: int = DEFAULT_MAX_POSTINGS_PER_PROVIDER,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    fetcher: CompanyPostingsFetcher = default_adapter_fetcher,
    generated_at: str | None = None,
    pause_seconds: float = 0.0,
    sleep: Callable[[float], None] = time.sleep,
) -> PublicJobIndex:
    """Build a deterministic, rate-capped, user-data-free PublicJobIndex.

    ``pause_seconds`` waits between two requests to the same provider (rate limit per provider).
    One company's failure is recorded as ``failed`` and never stops the rest of the scan.

    Output is deterministic for a fixed set of fetched postings. Which postings a capped board
    contributes still depends on the order the provider's API returns them in, because the
    adapters stop at ``max_results``.
    """
    if pause_seconds < 0:
        raise PublicJobIndexError("pause_seconds must not be negative.")
    # Stamped when the run starts, so the at-most-daily rule measures start to start.
    timestamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if max_postings_per_company < 1:
        raise PublicJobIndexError("max_postings_per_company must be at least 1.")
    if max_companies_per_provider < 1:
        raise PublicJobIndexError("max_companies_per_provider must be at least 1.")
    if max_postings_per_provider < 1:
        raise PublicJobIndexError("max_postings_per_provider must be at least 1.")

    provider_set = tuple(
        sorted({str(p).strip().lower() for p in allowed_providers if str(p).strip()})
    )
    if not provider_set:
        raise PublicJobIndexError("At least one allowed provider is required.")

    loaded_packs = (
        tuple(packs)
        if packs is not None
        else load_all_directory_packs(directories_root)
    )
    eligible: list[DirectoryCompany] = [
        company
        for pack in loaded_packs
        for company in pack.companies
        if company.has_structured_ats and company.discovery_provider in provider_set
    ]
    eligible.sort(key=lambda c: (c.discovery_provider, c.canonical_company_name.casefold()))

    companies_seen_by_provider: dict[str, int] = {p: 0 for p in provider_set}
    postings_by_provider: dict[str, int] = {p: 0 for p in provider_set}
    source_statuses: list[PublicIndexSourceStatus] = []
    postings: list[PublicJobPosting] = []
    seen_posting_ids: set[str] = set()
    last_provider_request: set[str] = set()

    for company in eligible:
        provider = company.discovery_provider
        if companies_seen_by_provider[provider] >= max_companies_per_provider:
            source_statuses.append(
                PublicIndexSourceStatus(
                    company=company.canonical_company_name,
                    pack_id=company.pack_id,
                    provider=provider,
                    status="skipped_cap",
                    posting_count=0,
                    warning=f"Provider company cap ({max_companies_per_provider}) reached.",
                )
            )
            continue

        remaining_provider = max_postings_per_provider - postings_by_provider[provider]
        if remaining_provider <= 0:
            source_statuses.append(
                PublicIndexSourceStatus(
                    company=company.canonical_company_name,
                    pack_id=company.pack_id,
                    provider=provider,
                    status="skipped_cap",
                    posting_count=0,
                    warning=f"Provider posting cap ({max_postings_per_provider}) reached.",
                )
            )
            continue

        companies_seen_by_provider[provider] += 1
        company_limit = min(max_postings_per_company, remaining_provider)
        if provider in last_provider_request and pause_seconds > 0:
            sleep(pause_seconds)
        last_provider_request.add(provider)

        try:
            # Ask for one more than the limit, so a board with more postings is marked partial.
            raw_candidates = list(fetcher(company, company_limit + 1, timeout_seconds))
        except Exception as exc:  # noqa: BLE001 - one board's failure must not stop the refresh
            known = isinstance(exc, (DiscoveryAdapterError, DiscoveryProviderError, OSError))
            message = str(exc) if known else f"{type(exc).__name__}: {exc}"
            source_statuses.append(
                PublicIndexSourceStatus(
                    company=company.canonical_company_name,
                    pack_id=company.pack_id,
                    provider=provider,
                    status="failed",
                    posting_count=0,
                    warning=message[:240],
                )
            )
            continue

        capped = len(raw_candidates) > company_limit
        kept_count = 0
        # Sort before truncating, so the postings kept do not depend on the order the board returned.
        raw_candidates.sort(
            key=lambda c: (
                str(c.source_external_id or ""),
                str(c.canonical_source_url or c.lead_source_url or ""),
                str(c.title or ""),
            )
        )
        for candidate in raw_candidates[:company_limit]:
            title = str(candidate.title or "").strip()
            url = _clean_public_https_url(
                candidate.canonical_source_url or candidate.lead_source_url
            )
            if not title or not url:
                continue
            posting_id = _deterministic_posting_id(
                provider,
                company.canonical_company_name,
                str(candidate.source_external_id or ""),
                url,
            )
            if posting_id in seen_posting_ids:
                continue
            seen_posting_ids.add(posting_id)
            postings.append(
                PublicJobPosting(
                    posting_id=posting_id,
                    company=company.canonical_company_name,
                    pack_id=company.pack_id,
                    provider=provider,
                    title=title,
                    location=str(candidate.location or "").strip() or "Not stated",
                    work_model=str(candidate.work_model or "").strip() or "Unknown",
                    compensation_text=str(candidate.compensation_text or "").strip(),
                    canonical_url=url,
                    posted_at=str(
                        candidate.source_updated_at
                        or ""
                    ).strip(),
                    short_excerpt=_trim_excerpt(candidate),
                    industry_tags=company.industry_tags,
                    size_band=company.size_band,
                    remote_posture=company.remote_posture,
                )
            )
            kept_count += 1

        postings_by_provider[provider] += kept_count
        source_statuses.append(
            PublicIndexSourceStatus(
                company=company.canonical_company_name,
                pack_id=company.pack_id,
                provider=provider,
                status="partial" if capped else "success",
                posting_count=kept_count,
                warning=(
                    f"Capped at {company_limit} postings"
                    + (" (provider cap)." if company_limit < max_postings_per_company else ".")
                    if capped
                    else ""
                ),
            )
        )

    postings.sort(
        key=lambda p: (
            p.company.casefold(),
            p.title.casefold(),
            p.posting_id,
        )
    )
    source_statuses.sort(key=lambda s: (s.company.casefold(), s.provider))

    return PublicJobIndex(
        schema_version=PUBLIC_JOB_INDEX_SCHEMA_VERSION,
        generated_at=timestamp,
        allowed_providers=provider_set,
        source_count=len(source_statuses),
        posting_count=len(postings),
        sources=tuple(source_statuses),
        postings=tuple(postings),
    )


def _forbidden_key_path(value: object, path: str = "") -> str:
    """Return the path of the first forbidden private/user key at any depth, or ''."""
    if isinstance(value, Mapping):
        for key, child in value.items():
            here = f"{path}.{key}" if path else str(key)
            if str(key).strip().lower() in _FORBIDDEN_INDEX_KEYS:
                return here
            found = _forbidden_key_path(child, here)
            if found:
                return found
    elif isinstance(value, list):
        for idx, child in enumerate(value):
            found = _forbidden_key_path(child, f"{path}[{idx}]")
            if found:
                return found
    return ""


def validate_public_job_index_data(data: Mapping[str, object]) -> None:
    """Strictly validate a deserialized public_job_index.json payload."""
    if not isinstance(data, Mapping):
        raise PublicJobIndexError("Public job index must be a JSON object.")
    if str(data.get("schema_version", "")) != PUBLIC_JOB_INDEX_SCHEMA_VERSION:
        raise PublicJobIndexError("Unsupported public job index schema_version.")
    forbidden = _forbidden_key_path(data)
    if forbidden:
        raise PublicJobIndexError(
            f"Public job index contains forbidden private/user field: {forbidden}."
        )

    raw_postings = data.get("postings")
    if not isinstance(raw_postings, list):
        raise PublicJobIndexError("Public job index 'postings' must be a list.")
    if data.get("posting_count") != len(raw_postings):
        raise PublicJobIndexError("Public job index 'posting_count' does not match postings length.")
    raw_sources = data.get("sources")
    if not isinstance(raw_sources, list):
        raise PublicJobIndexError("Public job index 'sources' must be a list.")
    if data.get("source_count") != len(raw_sources):
        raise PublicJobIndexError("Public job index 'source_count' does not match sources length.")

    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_postings):
        if not isinstance(item, Mapping):
            raise PublicJobIndexError(f"Posting #{idx} must be a JSON object.")
        posting_id = str(item.get("posting_id", ""))
        if not posting_id.startswith(_POSTING_ID_PREFIX) or posting_id in seen_ids:
            raise PublicJobIndexError(f"Posting #{idx} has a missing or duplicate posting_id.")
        seen_ids.add(posting_id)
        if not str(item.get("title", "")).strip():
            raise PublicJobIndexError(f"Posting #{idx} is missing title.")
        if not _clean_public_https_url(str(item.get("canonical_url", ""))):
            raise PublicJobIndexError(
                f"Posting #{idx} has invalid or blocked canonical_url."
            )
        if len(str(item.get("short_excerpt", ""))) > MAX_EXCERPT_CHARS:
            raise PublicJobIndexError(f"Posting #{idx} excerpt exceeds {MAX_EXCERPT_CHARS} characters.")


def index_age_hours(path: Path, *, now: datetime | None = None) -> float | None:
    """Hours since an existing index at ``path`` was generated, or None if unknown or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        stamp = datetime.strptime(str(data["generated_at"]), "%Y-%m-%dT%H:%M:%SZ")
    except (OSError, ValueError, KeyError, TypeError):
        return None
    current = now or datetime.now(timezone.utc)
    return (current - stamp.replace(tzinfo=timezone.utc)).total_seconds() / 3600.0


def publish_public_job_index(
    index: PublicJobIndex,
    output_path: Path,
    *,
    repo_root: Path | None = None,
    private_list: Path | None = None,
    allow_empty_private_list: bool = False,
) -> Path:
    """Validate and E0.3-gate a PublicJobIndex before atomically publishing JSON.

    Fails closed: if ``tools/check_public_safe.py`` fails or is not configured,
    the staged file is deleted and ``output_path`` is never created or modified.
    """
    payload_dict = index.to_dict()
    validate_public_job_index_data(payload_dict)

    dest = Path(output_path)
    if dest.is_symlink() or (dest.parent.exists() and dest.parent.is_symlink()):
        raise PublicJobIndexError(f"Refusing to publish to symlinked path: {dest}")

    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[2]
    gate_script = root / "tools" / "check_public_safe.py"
    if not gate_script.is_file():
        raise PublicJobIndexError(
            f"Private-data release gate script missing: {gate_script}"
        )

    dest.parent.mkdir(parents=True, exist_ok=True)
    rendered = index.to_json()
    fd, tmp_name = tempfile.mkstemp(
        prefix=".public_index_", suffix=".json.tmp", dir=str(dest.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())

        cmd = [sys.executable, str(gate_script)]
        if private_list is not None:
            cmd.extend(["--private-list", str(private_list)])
        elif allow_empty_private_list:
            cmd.append("--allow-empty-private-list")
        cmd.append(str(tmp_path))

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise PublicJobIndexError(
                f"Refused to publish public job index: E0.3 gate failed (exit {proc.returncode}): {detail}"
            )

        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return dest
