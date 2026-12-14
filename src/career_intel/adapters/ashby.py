"""Ashby public Job Postings API adapter."""

from __future__ import annotations

import hashlib
import html
import re
from typing import Any, Mapping
from urllib.parse import quote, urlencode, urlparse

from ..company_sources import CompanyCareerSource
from ..discovery import DiscoveryCandidate, validate_candidate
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
)


ASHBY_API_HOST = "api.ashbyhq.com"
ASHBY_JOB_HOST = "jobs.ashbyhq.com"
ASHBY_API_BASE = f"https://{ASHBY_API_HOST}/posting-api/job-board"
ASHBY_SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
SUPPORTED_ASHBY_API_VERSION = "1"
SHORT_EXCERPT_LIMIT = 500
PUBLIC_CONTENT_LIMIT = 200_000
FIELD_LIMIT = 2000


class AshbyPostingsAdapter:
    provider_name = "ashby"
    adapter_version = "1"

    def __init__(self, transport: JsonHttpTransport):
        self.transport = transport

    def discover(self, source: CompanyCareerSource, options: DiscoveryOptions) -> DiscoveryRunResult:
        site = validate_ashby_site(source.source_identifier)
        url = build_ashby_postings_url(site)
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
            raise DiscoveryProviderError("Ashby API returned a JSON value when an object was expected.")
        api_version = payload.get("apiVersion")
        if api_version is None:
            raise DiscoveryProviderError("Ashby API response requires apiVersion.")
        if not isinstance(api_version, str):
            raise DiscoveryProviderError("Ashby API response apiVersion must be a string.")
        if api_version != SUPPORTED_ASHBY_API_VERSION:
            raise DiscoveryProviderError(f"Unsupported Ashby API version: {api_version}")
        jobs = payload.get("jobs")
        if not isinstance(jobs, list):
            raise DiscoveryProviderError("Ashby API response requires a jobs list.")

        warnings: list[str] = []
        candidates: list[DiscoveryCandidate] = []
        seen_ids: set[str] = set()
        fetched_count = len(jobs)
        unlisted_count = 0
        ambiguous_listing_count = 0
        stopped_at_max_results = False
        coverage_blocked_by_record = False

        for raw in jobs:
            if len(candidates) >= options.max_results:
                stopped_at_max_results = True
                break
            if not isinstance(raw, Mapping):
                warnings.append("Skipped an Ashby posting because it was not a JSON object.")
                coverage_blocked_by_record = True
                continue
            posting_id = _bounded_text(raw.get("id", ""), FIELD_LIMIT)
            if not posting_id:
                warnings.append("Skipped an Ashby posting because it had no id.")
                coverage_blocked_by_record = True
                continue
            is_listed = raw.get("isListed")
            if is_listed is False:
                unlisted_count += 1
                continue
            if is_listed is not True:
                ambiguous_listing_count += 1
                coverage_blocked_by_record = True
                continue
            if posting_id in seen_ids:
                warnings.append(f"Skipped duplicate Ashby posting id: {posting_id}")
                continue
            seen_ids.add(posting_id)
            try:
                candidate, candidate_warnings = normalize_ashby_posting(raw, source, site=site, retrieved_at=_now_iso())
            except DiscoveryProviderError as exc:
                warnings.append(str(exc))
                coverage_blocked_by_record = True
                continue
            warnings.extend(candidate_warnings)
            candidates.append(candidate)

        if unlisted_count:
            warnings.append(f"Skipped {unlisted_count} Ashby posting(s) because isListed was false.")
        if ambiguous_listing_count:
            warnings.append(
                f"Skipped {ambiguous_listing_count} Ashby posting(s) because isListed was missing or not a boolean."
            )
        if stopped_at_max_results:
            warnings.append("Stopped at configured max-results; more Ashby postings may exist.")

        coverage_complete = not stopped_at_max_results and not coverage_blocked_by_record
        if coverage_complete:
            coverage_reason = "complete"
        elif stopped_at_max_results:
            coverage_reason = "max_results"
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


def validate_ashby_site(value: str) -> str:
    site = str(value or "").strip()
    if not site or not ASHBY_SITE_RE.fullmatch(site):
        raise DiscoveryProviderError("Invalid Ashby source identifier.")
    lowered = site.lower()
    if "/" in site or "\\" in site or "%2f" in lowered or "%5c" in lowered or ".." in site:
        raise DiscoveryProviderError("Invalid Ashby source identifier.")
    return site


def build_ashby_postings_url(site: str) -> str:
    site = validate_ashby_site(site)
    query = urlencode({"includeCompensation": "true"})
    return f"{ASHBY_API_BASE}/{quote(site, safe='')}?{query}"


def normalize_ashby_posting(
    raw: Mapping[str, Any],
    source: CompanyCareerSource,
    *,
    site: str,
    retrieved_at: str,
) -> tuple[DiscoveryCandidate, list[str]]:
    warnings: list[str] = []
    posting_id = _bounded_text(raw.get("id", ""), FIELD_LIMIT)
    title = _bounded_text(raw.get("title", ""), FIELD_LIMIT)
    if not posting_id:
        raise DiscoveryProviderError("Skipped an Ashby posting because it had no id.")
    if not title:
        raise DiscoveryProviderError(f"Skipped Ashby posting {posting_id} because it had no title.")

    location = _bounded_text(raw.get("location", ""), FIELD_LIMIT) or "Unknown"
    secondary_locations = ashby_secondary_locations(raw)
    all_locations = _dedupe([location if location != "Unknown" else ""] + secondary_locations)
    department = _bounded_text(raw.get("department", ""), FIELD_LIMIT)
    team = _bounded_text(raw.get("team", ""), FIELD_LIMIT)
    workplace_type = _bounded_text(raw.get("workplaceType", ""), FIELD_LIMIT)
    is_remote = raw.get("isRemote")
    is_listed = raw.get("isListed")
    employment_type = _bounded_text(raw.get("employmentType", ""), FIELD_LIMIT)
    compensation_text, compensation_extra = format_ashby_compensation(raw.get("compensation"))
    public_content, truncated = ashby_public_content(raw, compensation_text=compensation_text)
    if truncated:
        warnings.append(f"Public content truncated for Ashby posting {posting_id}.")
    published_at = _bounded_text(raw.get("publishedAt", ""), FIELD_LIMIT)
    canonical_url = validated_ashby_job_url(raw.get("jobUrl", ""), site=site, posting_id=posting_id)
    if raw.get("jobUrl") and not canonical_url:
        warnings.append(f"Ignored invalid Ashby jobUrl for posting {posting_id}.")
    apply_url = validated_ashby_job_url(raw.get("applyUrl", ""), site=site, posting_id=posting_id)
    if raw.get("applyUrl") and not apply_url:
        warnings.append(f"Ignored invalid Ashby applyUrl for posting {posting_id}.")

    candidate = DiscoveryCandidate(
        candidate_id=ashby_candidate_id(site, posting_id),
        source_external_id=posting_id,
        source_name=f"Ashby/{site}",
        source_type="structured_public_api",
        lead_source_name=f"{source.canonical_company_name} / Ashby",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / Ashby",
        canonical_source_url=canonical_url or source.provider_evidence_url,
        adapter_name="ashby_postings",
        adapter_version=AshbyPostingsAdapter.adapter_version,
        discovered_at=retrieved_at,
        source_updated_at=published_at,
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location,
        work_model=map_work_model(workplace_type, is_remote=is_remote),
        compensation_text=compensation_text,
        opportunity_type=opportunity_type_from_employment_type(employment_type),
        short_excerpt=_truncate(public_content, SHORT_EXCERPT_LIMIT)[0],
        public_content=public_content,
        public_content_available=bool(public_content),
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    candidate.extra_fields.update(
        {
            "ashby_source_identifier": site,
            "ashby_posting_id": posting_id,
            "ashby_department": department,
            "ashby_team": team,
            "ashby_location": location,
            "ashby_secondary_locations": secondary_locations,
            "ashby_all_locations": all_locations,
            "ashby_workplace_type": workplace_type,
            "ashby_is_remote": is_remote if isinstance(is_remote, bool) else "",
            "ashby_is_listed": is_listed if isinstance(is_listed, bool) else "",
            "ashby_employment_type": employment_type,
            "ashby_published_at": published_at,
            "ashby_job_url": canonical_url,
            "ashby_apply_url": apply_url,
        }
    )
    candidate.extra_fields.update(compensation_extra)
    if apply_url:
        candidate.extra_fields["application_url"] = apply_url

    validation = validate_candidate(candidate)
    for issue in validation.issues:
        if issue.severity == "error":
            raise DiscoveryProviderError(f"Ashby posting {posting_id} normalized to an invalid candidate: {issue.code}")
    return candidate, warnings


def ashby_candidate_id(site: str, posting_id: str) -> str:
    basis = f"ashby:{validate_ashby_site(site)}:{posting_id.strip()}"
    return f"cand-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:16]}"


def ashby_secondary_locations(raw: Mapping[str, Any]) -> list[str]:
    secondary = raw.get("secondaryLocations")
    if not isinstance(secondary, list):
        return []
    locations: list[str] = []
    for item in secondary:
        if isinstance(item, Mapping):
            text = _bounded_text(item.get("location", ""), FIELD_LIMIT)
            if text:
                locations.append(text)
    return locations


def map_work_model(workplace_type: str, *, is_remote: Any = None) -> str:
    text = str(workplace_type or "").strip().lower().replace("-", "")
    if text in {"remote"}:
        return "Remote"
    if text in {"hybrid"}:
        return "Hybrid"
    if text in {"onsite", "on site"}:
        return "Onsite"
    if is_remote is True:
        return "Remote"
    return "Unknown"


def opportunity_type_from_employment_type(value: str) -> str:
    text = str(value or "").strip().lower().replace("_", "").replace("-", "")
    if "1099" in text or "independentcontractor" in text or "independentconsultant" in text:
        return "1099 contract"
    if text in {"fulltime", "full"}:
        return "W-2 job"
    return "unknown"


def format_ashby_compensation(value: Any) -> tuple[str, dict[str, Any]]:
    if not isinstance(value, Mapping):
        return "", {}
    tier_summary = _bounded_text(value.get("compensationTierSummary", ""), FIELD_LIMIT)
    salary_summary = _bounded_text(value.get("scrapeableCompensationSalarySummary", ""), FIELD_LIMIT)
    pieces = _dedupe([tier_summary, salary_summary])
    component_strings: list[str] = []
    for component in _component_mappings(value.get("summaryComponents")):
        component_text = _format_compensation_component(component)
        if component_text:
            component_strings.append(component_text)
    pieces.extend(item for item in component_strings if item not in pieces)
    extra = {
        "ashby_compensation_tier_summary": tier_summary,
        "ashby_salary_summary": salary_summary,
        "ashby_compensation_components": component_strings,
    }
    return "; ".join(pieces), extra


def _component_mappings(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def _format_compensation_component(component: Mapping[str, Any]) -> str:
    currency = _bounded_text(component.get("currencyCode", ""), FIELD_LIMIT)
    interval = _bounded_text(component.get("interval", ""), FIELD_LIMIT)
    minimum = _bounded_text(component.get("minValue", ""), FIELD_LIMIT)
    maximum = _bounded_text(component.get("maxValue", ""), FIELD_LIMIT)
    compensation_type = _bounded_text(component.get("compensationType", ""), FIELD_LIMIT)
    if not (currency or minimum or maximum or compensation_type):
        return ""
    value = ""
    if minimum and maximum:
        value = f"{minimum}-{maximum}"
    elif minimum or maximum:
        value = minimum or maximum
    pieces = [piece for piece in [currency, value, interval, compensation_type] if piece]
    return " ".join(pieces)


def ashby_public_content(raw: Mapping[str, Any], *, compensation_text: str = "") -> tuple[str, bool]:
    truncated = False
    parts: list[str] = []
    description_value = raw.get("descriptionPlain", "")
    description = _collapse_text(str(description_value)) if description_value else ""
    if description:
        parts.append(description)
    else:
        html_description = _html_to_text(raw.get("descriptionHtml", ""))
        if html_description:
            parts.append(html_description)

    for label, field_names in [
        ("Responsibilities", ["responsibilitiesPlain", "responsibilitiesHtml", "responsibilities"]),
        ("Required Qualifications", ["requiredQualificationsPlain", "requiredQualificationsHtml", "requiredQualifications"]),
        ("Preferred Qualifications", ["preferredQualificationsPlain", "preferredQualificationsHtml", "preferredQualifications"]),
        ("Qualifications", ["qualificationsPlain", "qualificationsHtml", "qualifications"]),
        ("Benefits", ["benefitsPlain", "benefitsHtml", "benefits"]),
        ("Compensation", ["compensationPlain", "compensationHtml"]),
    ]:
        section_text = _first_section_text(raw, field_names)
        if section_text:
            parts.append(f"{label}\n{section_text}")

    sections = raw.get("sections")
    if isinstance(sections, list):
        for section in sections:
            if not isinstance(section, Mapping):
                continue
            heading = _bounded_text(
                section.get("title") or section.get("heading") or section.get("name") or section.get("text") or "",
                FIELD_LIMIT,
            )
            content = _first_section_text(
                section,
                ["contentPlain", "contentHtml", "content", "descriptionPlain", "descriptionHtml", "description"],
            )
            lines = [line for line in [heading, content] if line]
            if lines:
                parts.append("\n".join(lines))

    if compensation_text:
        parts.append(f"Compensation\n{compensation_text}")

    bounded_parts: list[str] = []
    for part in parts:
        bounded, was_truncated = _truncate(part, PUBLIC_CONTENT_LIMIT)
        truncated = truncated or was_truncated
        if bounded:
            bounded_parts.append(bounded)
    combined = "\n\n".join(bounded_parts).strip()
    combined, combined_truncated = _truncate(combined, PUBLIC_CONTENT_LIMIT)
    return combined, truncated or combined_truncated


def _first_section_text(raw: Mapping[str, Any], field_names: list[str]) -> str:
    for field_name in field_names:
        value = raw.get(field_name)
        if not value:
            continue
        if field_name.lower().endswith("html") or _looks_like_html(value):
            text = _html_to_text(value)
        else:
            text = _collapse_text(str(value))
        if text:
            return text
    return ""


def validated_ashby_job_url(value: Any, *, site: str, posting_id: str) -> str:
    url = _bounded_text(value, FIELD_LIMIT)
    if not url:
        return ""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme != "https":
        return ""
    if host != ASHBY_JOB_HOST:
        return ""
    if parsed.username or parsed.password or parsed.fragment:
        return ""
    if port not in {None, 443}:
        return ""
    path_parts = [part for part in parsed.path.split("/") if part]
    if len(path_parts) < 2:
        return ""
    if path_parts[0] != site:
        return ""
    if path_parts[1] != posting_id:
        return ""
    return url


def _html_to_text(value: Any) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return _collapse_text(text)


def _looks_like_html(value: Any) -> bool:
    return bool(re.search(r"<[A-Za-z][^>]*>", str(value)))


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = value.strip()
        if not normalized or normalized.lower() in seen:
            continue
        seen.add(normalized.lower())
        result.append(normalized)
    return result


