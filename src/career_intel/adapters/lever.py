"""Lever Postings API adapter."""

from __future__ import annotations

import html
import re
from typing import Any, Mapping
from urllib.parse import quote, urlencode, urlparse

from ..company_sources import CompanyCareerSource
from ..discovery import DiscoveryCandidate, ensure_candidate_id, validate_candidate
from .base import (
    ADAPTER_USER_AGENT,
    DiscoveryCoverage,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
    JsonHttpTransport,
)
from ..text_helpers import (
    bounded_text as _bounded_text,
    collapse_text as _collapse_text,
    now_iso as _now_iso,
    truncate as _truncate,
    unsafe_url_path as _unsafe_url_path,
)


LEVER_API_HOST = "api.lever.co"
LEVER_JOB_HOST = "jobs.lever.co"
LEVER_API_BASE = f"https://{LEVER_API_HOST}/v0/postings"
LEVER_SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
SHORT_EXCERPT_LIMIT = 500
PUBLIC_CONTENT_LIMIT = 200_000
FIELD_LIMIT = 2000


class LeverPostingsAdapter:
    provider_name = "lever"
    adapter_version = "1"

    def __init__(self, transport: JsonHttpTransport):
        self.transport = transport

    def discover(self, source: CompanyCareerSource, options: DiscoveryOptions) -> DiscoveryRunResult:
        site = validate_lever_site(source.source_identifier)
        warnings: list[str] = []
        candidates: list[DiscoveryCandidate] = []
        seen_ids: set[str] = set()
        fetched_count = 0
        skip = 0
        stopped_at_max_results = False
        reached_complete_final_page = False
        coverage_blocked_by_record = False

        for _page_index in range(options.max_pages):
            if len(candidates) >= options.max_results:
                stopped_at_max_results = True
                break
            limit = min(options.page_size, options.max_results - len(candidates))
            url = build_lever_postings_url(site, skip=skip, limit=limit)
            payload = self.transport.get_json(
                url,
                timeout_seconds=options.timeout_seconds,
                max_response_bytes=options.max_response_bytes,
                headers={
                    "Accept": "application/json",
                    "User-Agent": ADAPTER_USER_AGENT,
                },
            )
            if not isinstance(payload, list):
                raise DiscoveryProviderError("Lever API returned a JSON object when a list was expected.")
            if not payload:
                reached_complete_final_page = True
                break
            fetched_count += len(payload)
            skip += len(payload)
            for raw in payload:
                if len(candidates) >= options.max_results:
                    stopped_at_max_results = True
                    break
                if not isinstance(raw, Mapping):
                    warnings.append("Skipped a Lever posting because it was not a JSON object.")
                    coverage_blocked_by_record = True
                    continue
                posting_id = _bounded_text(raw.get("id", ""), FIELD_LIMIT)
                if not posting_id:
                    warnings.append("Skipped a Lever posting because it had no id.")
                    coverage_blocked_by_record = True
                    continue
                if posting_id in seen_ids:
                    warnings.append(f"Skipped duplicate Lever posting id: {posting_id}")
                    continue
                seen_ids.add(posting_id)
                try:
                    candidate, candidate_warnings = normalize_lever_posting(raw, source, retrieved_at=_now_iso())
                except DiscoveryProviderError as exc:
                    warnings.append(str(exc))
                    coverage_blocked_by_record = True
                    continue
                warnings.extend(candidate_warnings)
                candidates.append(candidate)
            if len(payload) < limit:
                reached_complete_final_page = True
                break
        else:
            if not reached_complete_final_page and len(candidates) < options.max_results:
                warnings.append("Stopped at configured max-pages; more Lever postings may exist.")

        if len(candidates) >= options.max_results:
            stopped_at_max_results = True
        if stopped_at_max_results:
            warnings.append("Stopped at configured max-results; more Lever postings may exist.")

        coverage_complete = reached_complete_final_page and not coverage_blocked_by_record
        if coverage_complete:
            coverage_reason = "complete"
        elif stopped_at_max_results:
            coverage_reason = "max_results"
        elif not reached_complete_final_page:
            coverage_reason = "max_pages"
        else:
            coverage_reason = "unusable_records"

        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider=self.provider_name.title(),
            mode="dry-run" if options.dry_run else "write",
            fetched_count=fetched_count,
            normalized_count=len(candidates),
            warnings=warnings,
            candidates=candidates,
            coverage=DiscoveryCoverage.from_legacy(coverage_complete, coverage_reason),
        )


def validate_lever_site(value: str) -> str:
    site = str(value or "").strip()
    if not site or not LEVER_SITE_RE.fullmatch(site):
        raise DiscoveryProviderError("Invalid Lever source identifier.")
    if "/" in site or "\\" in site or "%2f" in site.lower() or "%5c" in site.lower() or ".." in site:
        raise DiscoveryProviderError("Invalid Lever source identifier.")
    return site


def build_lever_postings_url(site: str, *, skip: int = 0, limit: int = 100) -> str:
    site = validate_lever_site(site)
    query = urlencode({"mode": "json", "skip": int(skip), "limit": int(limit)})
    return f"{LEVER_API_BASE}/{quote(site, safe='')}?{query}"


def build_lever_board_url(site: str) -> str:
    site = validate_lever_site(site)
    return f"https://{LEVER_JOB_HOST}/{quote(site, safe='')}"


def validated_lever_job_url(
    value: Any,
    *,
    site: str,
    posting_id: str,
    application: bool = False,
) -> str:
    """Return a provider URL only when it identifies this exact Lever posting."""
    url = _bounded_url(value)
    if not url:
        return ""
    site = validate_lever_site(site)
    posting_id = _bounded_text(posting_id, FIELD_LIMIT)
    if not posting_id:
        return ""
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme != "https":
        return ""
    if (parsed.hostname or "").lower() != LEVER_JOB_HOST:
        return ""
    if parsed.username or parsed.password or parsed.fragment:
        return ""
    if port not in {None, 443} or _unsafe_url_path(parsed.path):
        return ""
    path_parts = [part for part in parsed.path.split("/") if part]
    expected = [site, posting_id]
    if application:
        expected.append("apply")
    if path_parts != expected:
        return ""
    return url


def normalize_lever_posting(
    raw: Mapping[str, Any],
    source: CompanyCareerSource,
    *,
    retrieved_at: str,
) -> tuple[DiscoveryCandidate, list[str]]:
    warnings: list[str] = []
    site = validate_lever_site(source.source_identifier)
    posting_id = _bounded_text(raw.get("id", ""), FIELD_LIMIT)
    title = _bounded_text(raw.get("text", ""), FIELD_LIMIT)
    if not posting_id:
        raise DiscoveryProviderError("Skipped a Lever posting because it had no id.")
    if not title:
        raise DiscoveryProviderError(f"Skipped Lever posting {posting_id} because it had no title.")

    categories = raw.get("categories") if isinstance(raw.get("categories"), Mapping) else {}
    all_locations = _string_list(categories.get("allLocations"))
    primary_location = _bounded_text(categories.get("location", ""), FIELD_LIMIT)
    location = primary_location or ", ".join(all_locations) or "Unknown"
    commitment = _bounded_text(categories.get("commitment", ""), FIELD_LIMIT)
    team = _bounded_text(categories.get("team", ""), FIELD_LIMIT)
    department = _bounded_text(categories.get("department", ""), FIELD_LIMIT)
    country = _bounded_text(raw.get("country", ""), FIELD_LIMIT)
    workplace_type = _bounded_text(raw.get("workplaceType", ""), FIELD_LIMIT)
    work_model = map_work_model(workplace_type)
    compensation_text = format_salary(raw)
    public_content, truncated = posting_public_content(raw)
    if truncated:
        warnings.append(f"Public content truncated for Lever posting {posting_id}.")
    hosted_url = validated_lever_job_url(
        raw.get("hostedUrl", ""),
        site=site,
        posting_id=posting_id,
    )
    if raw.get("hostedUrl") and not hosted_url:
        warnings.append(f"Ignored invalid Lever hostedUrl for posting {posting_id}.")
    apply_url = validated_lever_job_url(
        raw.get("applyUrl", ""),
        site=site,
        posting_id=posting_id,
        application=True,
    )
    if raw.get("applyUrl") and not apply_url:
        warnings.append(f"Ignored invalid Lever applyUrl for posting {posting_id}.")
    board_url = build_lever_board_url(site)

    candidate = DiscoveryCandidate(
        source_external_id=posting_id,
        source_name="Lever",
        source_type="structured_public_api",
        lead_source_name=f"{source.canonical_company_name} / Lever",
        lead_source_url=board_url,
        canonical_source_name=f"{source.canonical_company_name} / Lever",
        canonical_source_url=hosted_url or board_url,
        adapter_name="lever_postings",
        adapter_version=LeverPostingsAdapter.adapter_version,
        discovered_at=retrieved_at,
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location,
        work_model=work_model,
        compensation_text=compensation_text,
        opportunity_type=opportunity_type_from_commitment(commitment),
        short_excerpt=_truncate(public_content, SHORT_EXCERPT_LIMIT)[0],
        public_content=public_content,
        public_content_available=bool(public_content),
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    candidate.extra_fields.update(
        {
            "lever_commitment": commitment,
            "lever_team": team,
            "lever_department": department,
            "lever_country": country,
            "lever_all_locations": all_locations,
            "lever_workplace_type": workplace_type,
            "lever_apply_url": apply_url,
            "lever_hosted_url": hosted_url,
        }
    )
    salary = raw.get("salaryRange")
    if isinstance(salary, Mapping):
        candidate.extra_fields.update(
            {
                "lever_salary_currency": _bounded_text(salary.get("currency", ""), FIELD_LIMIT),
                "lever_salary_interval": _bounded_text(salary.get("interval", ""), FIELD_LIMIT),
                "lever_salary_min": _bounded_text(salary.get("min", ""), FIELD_LIMIT),
                "lever_salary_max": _bounded_text(salary.get("max", ""), FIELD_LIMIT),
            }
        )
    if apply_url:
        candidate.extra_fields["application_url"] = apply_url

    ensure_candidate_id(candidate)
    validation = validate_candidate(candidate)
    for issue in validation.issues:
        if issue.severity == "error":
            raise DiscoveryProviderError(f"Lever posting {posting_id} normalized to an invalid candidate: {issue.code}")
    return candidate, warnings


def map_work_model(value: str) -> str:
    text = str(value or "").strip().lower()
    if text == "remote":
        return "Remote"
    if text == "hybrid":
        return "Hybrid"
    if text == "on-site":
        return "Onsite"
    return "Unknown"


def opportunity_type_from_commitment(value: str) -> str:
    text = str(value or "").strip().lower()
    if "1099" in text or "independent contractor" in text or "independent consultant" in text:
        return "1099 contract"
    if "full" in text and "time" in text:
        return "W-2 job"
    return "unknown"


def format_salary(raw: Mapping[str, Any]) -> str:
    salary = raw.get("salaryRange")
    description = _bounded_text(raw.get("salaryDescriptionPlain", ""), FIELD_LIMIT)
    if not isinstance(salary, Mapping):
        return description
    currency = _bounded_text(salary.get("currency", ""), FIELD_LIMIT)
    interval = _bounded_text(salary.get("interval", ""), FIELD_LIMIT)
    minimum = _bounded_text(salary.get("min", ""), FIELD_LIMIT)
    maximum = _bounded_text(salary.get("max", ""), FIELD_LIMIT)
    pieces = []
    if currency and (minimum or maximum):
        if minimum and maximum:
            pieces.append(f"{currency} {minimum}-{maximum}")
        else:
            pieces.append(f"{currency} {minimum or maximum}")
        if interval:
            pieces[-1] = f"{pieces[-1]} {interval}"
    if description:
        pieces.append(description)
    return "; ".join(pieces)


def posting_public_content(raw: Mapping[str, Any]) -> tuple[str, bool]:
    plain_parts = [
        raw.get("descriptionPlain"),
        raw.get("openingPlain"),
        raw.get("descriptionBodyPlain"),
        raw.get("additionalPlain"),
    ]
    truncated = False
    parts: list[str] = []
    for part in plain_parts:
        text = _collapse_text(str(part)) if part is not None else ""
        if not text:
            continue
        text, was_truncated = _truncate(text, PUBLIC_CONTENT_LIMIT)
        truncated = truncated or was_truncated
        parts.append(text)
    if not parts:
        html_parts = [raw.get("description"), raw.get("opening"), raw.get("descriptionBody"), raw.get("additional")]
        for part in html_parts:
            if not part:
                continue
            text, was_truncated = _truncate(_html_to_text(part), PUBLIC_CONTENT_LIMIT)
            truncated = truncated or was_truncated
            if text:
                parts.append(text)
    list_parts, lists_truncated = _lever_list_parts(raw)
    truncated = truncated or lists_truncated
    parts.extend(list_parts)
    combined = "\n\n".join(part for part in parts if part).strip()
    combined, combined_truncated = _truncate(combined, PUBLIC_CONTENT_LIMIT)
    return combined, truncated or combined_truncated


def _lever_list_parts(raw: Mapping[str, Any]) -> tuple[list[str], bool]:
    lists = raw.get("lists")
    if not isinstance(lists, list):
        return [], False
    parts: list[str] = []
    truncated = False
    for item in lists:
        if not isinstance(item, Mapping):
            continue
        heading = _bounded_text(item.get("text", ""), FIELD_LIMIT)
        content = _html_to_text(item.get("content", ""))
        lines = [line for line in [heading, content] if line]
        if not lines:
            continue
        part, was_truncated = _truncate("\n".join(lines), PUBLIC_CONTENT_LIMIT)
        truncated = truncated or was_truncated
        parts.append(part)
    return parts, truncated


def _html_to_text(value: Any) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return _collapse_text(text)


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [_bounded_text(item, FIELD_LIMIT) for item in value if _bounded_text(item, FIELD_LIMIT)]
    if value:
        return [_bounded_text(value, FIELD_LIMIT)]
    return []


def _bounded_url(value: Any) -> str:
    return _bounded_text(value, FIELD_LIMIT)


