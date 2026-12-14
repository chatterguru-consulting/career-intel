"""SmartRecruiters public Posting API adapter (Slice E3.6)."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping
from urllib.parse import quote, urlencode, urlparse

from ..company_sources import CompanyCareerSource
from ..discovery import DiscoveryCandidate, _valid_iso_timestamp, validate_candidate
from ..text_helpers import (
    bounded_text as _bounded_text,
    now_iso as _now_iso,
    truncate as _truncate,
    unsafe_url_path as _unsafe_url_path,
)
from .base import (
    ADAPTER_USER_AGENT,
    MAX_PAGE_SIZE,
    DiscoveryCoverage,
    DiscoveryCoverageCause,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
    JsonHttpTransport,
)

SMARTRECRUITERS_API_HOST = "api.smartrecruiters.com"
SMARTRECRUITERS_JOB_HOST = "jobs.smartrecruiters.com"
SMARTRECRUITERS_API_BASE = f"https://{SMARTRECRUITERS_API_HOST}/v1/companies"
SMARTRECRUITERS_SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHORT_EXCERPT_LIMIT = 500
PUBLIC_CONTENT_LIMIT = 200_000
FIELD_LIMIT = 2000


class SmartRecruitersPostingsAdapter:
    """Public read-only adapter for SmartRecruiters company job boards."""

    provider_name = "smartrecruiters"
    adapter_version = "1"

    def __init__(self, transport: JsonHttpTransport) -> None:
        self.transport = transport

    def discover(
        self,
        source: CompanyCareerSource,
        options: DiscoveryOptions,
    ) -> DiscoveryRunResult:
        company_id = validate_smartrecruiters_company(source.source_identifier)
        page_size = max(1, min(int(options.page_size), MAX_PAGE_SIZE))
        max_pages = max(1, int(options.max_pages))
        max_results = max(1, int(options.max_results))

        warnings: list[str] = []
        candidates: list[DiscoveryCandidate] = []
        seen_ids: set[str] = set()
        fetched_count = 0
        expected_total: int | None = None
        unstable_total = False
        stopped_at_max_results = False
        stopped_at_max_pages = False
        coverage_blocked_by_record = False
        # A repeated posting id means the listing shifted or the provider ignored ``offset``,
        # so the scan cannot prove it saw every posting.
        repeated_postings = False

        offset = 0
        for page_index in range(max_pages):
            url = build_smartrecruiters_postings_url(company_id, limit=page_size, offset=offset)
            payload = self.transport.get_json(
                url,
                timeout_seconds=options.timeout_seconds,
                max_response_bytes=options.max_response_bytes,
                headers={
                    "Accept": "application/json",
                    "User-Agent": ADAPTER_USER_AGENT,
                },
            )
            if not isinstance(payload, Mapping):
                raise DiscoveryProviderError(
                    "SmartRecruiters API returned a JSON value when an object was expected."
                )

            raw_total = payload.get("totalFound")
            if raw_total is not None:
                if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
                    raise DiscoveryProviderError(
                        "SmartRecruiters API returned an invalid totalFound value."
                    )
                if expected_total is None:
                    expected_total = raw_total
                elif raw_total != expected_total:
                    unstable_total = True
                    warnings.append(
                        f"SmartRecruiters totalFound changed mid-scan ({expected_total} -> {raw_total})."
                    )

            content = payload.get("content")
            if not isinstance(content, list):
                raise DiscoveryProviderError(
                    "SmartRecruiters API response requires a content list."
                )

            fetched_count += len(content)
            new_ids_on_page = 0
            repeated_on_page = 0
            for raw in content:
                if len(candidates) >= max_results:
                    stopped_at_max_results = True
                    break
                if not isinstance(raw, Mapping):
                    warnings.append(
                        "Skipped a SmartRecruiters posting because it was not a JSON object."
                    )
                    coverage_blocked_by_record = True
                    continue
                posting_id = _bounded_text(raw.get("id", ""), FIELD_LIMIT)
                if not posting_id:
                    warnings.append("Skipped a SmartRecruiters posting because it had no id.")
                    coverage_blocked_by_record = True
                    continue
                if posting_id in seen_ids:
                    warnings.append(f"Skipped duplicate SmartRecruiters posting id: {posting_id}")
                    repeated_postings = True
                    repeated_on_page += 1
                    continue
                seen_ids.add(posting_id)
                new_ids_on_page += 1
                try:
                    candidate, candidate_warnings = normalize_smartrecruiters_posting(
                        raw,
                        source,
                        company_id=company_id,
                        retrieved_at=_now_iso(),
                    )
                except DiscoveryProviderError as exc:
                    warnings.append(str(exc))
                    coverage_blocked_by_record = True
                    continue
                warnings.extend(candidate_warnings)
                candidates.append(candidate)

            if stopped_at_max_results:
                warnings.append(
                    "Stopped at configured max-results; more SmartRecruiters postings may exist."
                )
                break

            if repeated_on_page and new_ids_on_page == 0:
                warnings.append(
                    f"SmartRecruiters returned only already-seen postings at offset {offset}; "
                    "the provider may be ignoring the offset parameter."
                )
                break

            offset += len(content)
            if not content:
                if expected_total is not None and offset < expected_total:
                    unstable_total = True
                    warnings.append(
                        f"SmartRecruiters returned an empty page at offset {offset} before totalFound ({expected_total})."
                    )
                break

            if expected_total is not None and offset >= expected_total:
                break
            if expected_total is None and len(content) < page_size:
                break
            if page_index + 1 >= max_pages:
                stopped_at_max_pages = True
                warnings.append(
                    "Stopped at configured max-pages; more SmartRecruiters postings may exist."
                )
                break

        if stopped_at_max_results:
            coverage = DiscoveryCoverage(complete=False, cause=DiscoveryCoverageCause.MAX_RESULTS)
        elif stopped_at_max_pages:
            coverage = DiscoveryCoverage(complete=False, cause=DiscoveryCoverageCause.MAX_PAGES)
        elif unstable_total or repeated_postings:
            coverage = DiscoveryCoverage(complete=False, cause=DiscoveryCoverageCause.UNSTABLE_TOTAL)
        elif coverage_blocked_by_record:
            coverage = DiscoveryCoverage(
                complete=False, cause=DiscoveryCoverageCause.UNUSABLE_RECORDS
            )
        else:
            coverage = DiscoveryCoverage(complete=True, cause=DiscoveryCoverageCause.COMPLETE)

        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider="SmartRecruiters",
            mode="dry-run" if options.dry_run else "write",
            fetched_count=fetched_count,
            normalized_count=len(candidates),
            warnings=warnings,
            candidates=candidates,
            coverage=coverage,
        )


def validate_smartrecruiters_company(value: str) -> str:
    company_id = str(value or "").strip()
    if not company_id or not SMARTRECRUITERS_SITE_RE.fullmatch(company_id):
        raise DiscoveryProviderError("Invalid SmartRecruiters source identifier.")
    lowered = company_id.lower()
    if "/" in company_id or "\\" in company_id or "%2f" in lowered or "%5c" in lowered or ".." in company_id:
        raise DiscoveryProviderError("Invalid SmartRecruiters source identifier.")
    return company_id


def build_smartrecruiters_postings_url(
    company_id: str,
    *,
    limit: int = MAX_PAGE_SIZE,
    offset: int = 0,
) -> str:
    safe_company = validate_smartrecruiters_company(company_id)
    query = urlencode({"limit": max(1, min(limit, MAX_PAGE_SIZE)), "offset": max(0, offset)})
    return f"{SMARTRECRUITERS_API_BASE}/{quote(safe_company, safe='')}/postings?{query}"


def smartrecruiters_candidate_id(company_id: str, posting_id: str) -> str:
    basis = f"smartrecruiters:{validate_smartrecruiters_company(company_id)}:{posting_id.strip()}"
    return f"cand-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:16]}"


def _format_location(raw_loc: Any) -> tuple[str, bool]:
    if not isinstance(raw_loc, Mapping):
        return "Unknown", False
    is_remote = bool(raw_loc.get("remote") is True)
    parts = [
        _bounded_text(raw_loc.get("city", ""), 200),
        _bounded_text(raw_loc.get("region", ""), 200),
        _bounded_text(raw_loc.get("country", ""), 100).upper(),
    ]
    cleaned = [p for p in parts if p]
    if cleaned:
        loc_str = ", ".join(cleaned)
        if is_remote and "remote" not in loc_str.casefold():
            loc_str = f"{loc_str} (Remote)"
        return loc_str, is_remote
    return ("Remote" if is_remote else "Unknown"), is_remote


def _fallback_job_url(company_id: str, posting_id: str) -> str:
    return f"https://{SMARTRECRUITERS_JOB_HOST}/{quote(company_id, safe='')}/{quote(posting_id, safe='')}"


def _validated_job_url(raw_url: Any, *, company_id: str, posting_id: str) -> str:
    """Return the provider URL only when it identifies this exact SmartRecruiters posting.

    The path must start with ``company_id`` (any case) and then the posting id, either alone or
    followed by SmartRecruiters' ``-title-slug`` suffix. Returns "" for anything else.
    """
    text = _bounded_text(raw_url or "", FIELD_LIMIT)
    if not text or not posting_id:
        return ""
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme != "https":
        return ""
    if (parsed.hostname or "").lower() != SMARTRECRUITERS_JOB_HOST:
        return ""
    if parsed.username or parsed.password or "@" in parsed.netloc or parsed.fragment:
        return ""
    if port not in {None, 443} or _unsafe_url_path(parsed.path):
        return ""
    path_parts = [part for part in parsed.path.split("/") if part]
    if len(path_parts) < 2 or path_parts[0].casefold() != company_id.casefold():
        return ""
    posting_part = path_parts[1]
    if posting_part != posting_id and not posting_part.startswith(f"{posting_id}-"):
        return ""
    return text


def _opportunity_type(raw_employment: Any) -> str:
    label = ""
    if isinstance(raw_employment, Mapping):
        label = _bounded_text(raw_employment.get("label", ""), 200).casefold()
    elif isinstance(raw_employment, str):
        label = raw_employment.casefold()
    if any(tok in label for tok in ("contract", "consult", "freelance", "temporary")):
        return "consulting"
    return "W-2 job"


def normalize_smartrecruiters_posting(
    raw: Mapping[str, Any],
    source: CompanyCareerSource,
    *,
    company_id: str,
    retrieved_at: str,
) -> tuple[DiscoveryCandidate, list[str]]:
    warnings: list[str] = []
    posting_id = _bounded_text(raw.get("id", ""), FIELD_LIMIT)
    title = _bounded_text(raw.get("name", ""), FIELD_LIMIT)
    if not posting_id:
        raise DiscoveryProviderError("Skipped a SmartRecruiters posting because it had no id.")
    if not title:
        raise DiscoveryProviderError(
            f"Skipped SmartRecruiters posting {posting_id} because it had no name/title."
        )

    location, is_remote = _format_location(raw.get("location"))
    department = ""
    raw_dept = raw.get("department")
    if isinstance(raw_dept, Mapping):
        department = _bounded_text(raw_dept.get("label", ""), 200)
    released_date = _bounded_text(raw.get("releasedDate", ""), 100)
    if released_date and not _valid_iso_timestamp(released_date):
        warnings.append(
            f"Ignored invalid SmartRecruiters releasedDate for posting {posting_id}."
        )
        released_date = ""
    canonical_url = _validated_job_url(
        raw.get("postingUrl"), company_id=company_id, posting_id=posting_id
    )
    if not canonical_url:
        if raw.get("postingUrl"):
            warnings.append(
                f"Ignored invalid SmartRecruiters postingUrl for posting {posting_id}."
            )
        canonical_url = _fallback_job_url(company_id, posting_id)

    excerpt_parts = [title]
    if department:
        excerpt_parts.append(f"Department: {department}")
    if location != "Unknown":
        excerpt_parts.append(f"Location: {location}")
    public_content, truncated = _truncate(" | ".join(excerpt_parts), PUBLIC_CONTENT_LIMIT)
    if truncated:
        warnings.append(f"Public content truncated for SmartRecruiters posting {posting_id}.")

    work_model = "remote" if is_remote else ("hybrid" if "hybrid" in title.casefold() else "")

    candidate = DiscoveryCandidate(
        candidate_id=smartrecruiters_candidate_id(company_id, posting_id),
        source_external_id=posting_id,
        source_name=f"SmartRecruiters/{company_id}",
        source_type="structured_public_api",
        lead_source_name=f"{source.canonical_company_name} / SmartRecruiters",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / SmartRecruiters",
        canonical_source_url=canonical_url,
        adapter_name="smartrecruiters_postings",
        adapter_version=SmartRecruitersPostingsAdapter.adapter_version,
        discovered_at=retrieved_at,
        source_updated_at=released_date,
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location,
        work_model=work_model,
        compensation_text="",
        opportunity_type=_opportunity_type(raw.get("typeOfEmployment")),
        short_excerpt=_truncate(public_content, SHORT_EXCERPT_LIMIT)[0],
        public_content=public_content,
        public_content_available=bool(public_content),
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    candidate.extra_fields.update(
        {
            "smartrecruiters_company_id": company_id,
            "smartrecruiters_posting_id": posting_id,
            "smartrecruiters_department": department,
            "smartrecruiters_released_date": released_date,
        }
    )

    validation = validate_candidate(candidate)
    for issue in validation.issues:
        if issue.severity == "error":
            raise DiscoveryProviderError(
                f"SmartRecruiters posting {posting_id} normalized to an invalid candidate: {issue.code}"
            )
    return candidate, warnings
