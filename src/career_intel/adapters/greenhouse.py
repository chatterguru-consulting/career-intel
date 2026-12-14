"""Greenhouse public Job Board API adapter."""

from __future__ import annotations

import hashlib
import html
import math
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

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
    interleave as _interleave,
    matches_source_hint as _matches_source_hint,
    now_iso as _now_iso,
    search_text as _search_text,
    term_in_search_text as _term_in_search_text,
    truncate as _truncate,
    unsafe_url_path as _unsafe_url_path,
)

GREENHOUSE_API_HOST = "boards-api.greenhouse.io"
GREENHOUSE_PUBLIC_JOB_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io"}
GREENHOUSE_API_BASE = f"https://{GREENHOUSE_API_HOST}/v1/boards"
GREENHOUSE_BOARD_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
GREENHOUSE_POSTING_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
SHORT_EXCERPT_LIMIT = 500
PUBLIC_CONTENT_LIMIT = 200_000
FIELD_LIMIT = 2000
MAX_METADATA_ITEMS = 100
MAX_PAY_RANGES = 100
MAX_PAY_CENTS = 100_000_000_000
LOCATION_HINT_ALIASES = {
    "maryland": ("maryland", "md"),
    "virginia": ("virginia", "va"),
    "washington dc": (
        "washington dc",
        "washington d c",
        "washington district of columbia",
        "district of columbia",
        "dc",
        "d c",
    ),
}


class GreenhousePostingsAdapter:
    provider_name = "greenhouse"
    adapter_version = "2"

    def __init__(self, transport: JsonHttpTransport):
        self.transport = transport

    def discover(
        self,
        source: CompanyCareerSource,
        options: DiscoveryOptions,
    ) -> DiscoveryRunResult:
        board_token = validate_greenhouse_board_token(source.source_identifier)
        headers = {
            "Accept": "application/json",
            "User-Agent": ADAPTER_USER_AGENT,
        }
        index_payload = self.transport.get_json(
            build_greenhouse_jobs_url(board_token),
            timeout_seconds=options.timeout_seconds,
            max_response_bytes=options.max_response_bytes,
            headers=headers,
        )
        if not isinstance(index_payload, Mapping):
            raise DiscoveryProviderError(
                "Greenhouse API returned a JSON value when an object was expected."
            )
        jobs = index_payload.get("jobs")
        if not isinstance(jobs, list):
            raise DiscoveryProviderError(
                "Greenhouse API response requires a jobs list."
            )

        warnings: list[str] = []
        candidates: list[DiscoveryCandidate] = []
        seen_ids: set[str] = set()
        coverage_blocked_by_record = False
        indexed: list[tuple[int, Mapping[str, Any]]] = []
        for position, raw in enumerate(jobs):
            if not isinstance(raw, Mapping):
                warnings.append(
                    "Skipped a Greenhouse posting because it was not a JSON object."
                )
                coverage_blocked_by_record = True
                continue
            try:
                posting_id = validate_greenhouse_posting_id(raw.get("id"))
            except DiscoveryProviderError:
                warnings.append("Skipped a Greenhouse posting because it had no id.")
                coverage_blocked_by_record = True
                continue
            if not _posting_title(raw.get("title")):
                warnings.append(
                    f"Skipped Greenhouse posting {posting_id} because it had no title."
                )
                coverage_blocked_by_record = True
                continue
            if posting_id in seen_ids:
                warnings.append(
                    f"Skipped duplicate Greenhouse posting id: {posting_id}"
                )
                continue
            seen_ids.add(posting_id)
            indexed.append((position, raw))

        prioritized = _prioritize_greenhouse_index(indexed, source)
        selected = prioritized[: options.max_results]
        stopped_at_max_results = len(indexed) > len(selected)
        detail_errors = False
        retrieved_at = _now_iso()

        for _, index_record in selected:
            posting_id = validate_greenhouse_posting_id(index_record.get("id"))
            try:
                detail = self.transport.get_json(
                    build_greenhouse_job_url(board_token, posting_id),
                    timeout_seconds=options.timeout_seconds,
                    max_response_bytes=options.max_response_bytes,
                    headers=headers,
                )
            except DiscoveryProviderError as exc:
                warnings.append(
                    f"Could not retrieve Greenhouse posting {posting_id}: {exc}"
                )
                detail_errors = True
                continue
            if not isinstance(detail, Mapping):
                warnings.append(
                    f"Skipped Greenhouse posting {posting_id} because its detail "
                    "response was not a JSON object."
                )
                detail_errors = True
                continue
            detail_id = _posting_id(detail.get("id"))
            if detail_id != posting_id:
                warnings.append(
                    f"Skipped Greenhouse posting {posting_id} because its detail "
                    "response id did not match."
                )
                detail_errors = True
                continue
            try:
                candidate, candidate_warnings = normalize_greenhouse_posting(
                    detail,
                    source,
                    board_token=board_token,
                    retrieved_at=retrieved_at,
                )
            except DiscoveryProviderError as exc:
                warnings.append(str(exc))
                detail_errors = True
                continue
            warnings.extend(candidate_warnings)
            candidates.append(candidate)

        if stopped_at_max_results:
            warnings.append(
                "Stopped at configured max-results; more Greenhouse postings may exist."
            )

        coverage_complete = (
            not stopped_at_max_results
            and not coverage_blocked_by_record
            and not detail_errors
        )
        if coverage_complete:
            coverage_reason = "complete"
        elif stopped_at_max_results:
            coverage_reason = "max_results"
        elif detail_errors:
            coverage_reason = "detail_errors"
        else:
            coverage_reason = "unusable_records"

        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider="Greenhouse",
            mode="dry-run" if options.dry_run else "write",
            fetched_count=len(jobs),
            normalized_count=len(candidates),
            warnings=warnings,
            candidates=candidates,
            coverage=DiscoveryCoverage.from_legacy(coverage_complete, coverage_reason),
        )


def validate_greenhouse_board_token(value: str) -> str:
    board_token = str(value or "").strip()
    if not board_token or not GREENHOUSE_BOARD_TOKEN_RE.fullmatch(board_token):
        raise DiscoveryProviderError("Invalid Greenhouse source identifier.")
    lowered = board_token.lower()
    if (
        "/" in board_token
        or "\\" in board_token
        or "%2f" in lowered
        or "%5c" in lowered
        or ".." in board_token
    ):
        raise DiscoveryProviderError("Invalid Greenhouse source identifier.")
    return board_token


def validate_greenhouse_posting_id(value: Any) -> str:
    posting_id = _posting_id(value)
    if not posting_id or not GREENHOUSE_POSTING_ID_RE.fullmatch(posting_id):
        raise DiscoveryProviderError("Invalid Greenhouse posting id.")
    lowered = posting_id.lower()
    if (
        "/" in posting_id
        or "\\" in posting_id
        or "%2f" in lowered
        or "%5c" in lowered
        or ".." in posting_id
    ):
        raise DiscoveryProviderError("Invalid Greenhouse posting id.")
    return posting_id


def build_greenhouse_jobs_url(board_token: str) -> str:
    board_token = validate_greenhouse_board_token(board_token)
    return f"{GREENHOUSE_API_BASE}/{quote(board_token, safe='')}/jobs"


def build_greenhouse_job_url(board_token: str, posting_id: Any) -> str:
    board_token = validate_greenhouse_board_token(board_token)
    posting_id = validate_greenhouse_posting_id(posting_id)
    query = urlencode({"pay_transparency": "true"})
    return (
        f"{GREENHOUSE_API_BASE}/{quote(board_token, safe='')}/jobs/"
        f"{quote(posting_id, safe='')}?{query}"
    )


def _prioritize_greenhouse_index(
    indexed: list[tuple[int, Mapping[str, Any]]],
    source: CompanyCareerSource,
) -> list[tuple[int, Mapping[str, Any]]]:
    """Balance domain and location hints while retaining provider order."""
    both: list[tuple[int, Mapping[str, Any]]] = []
    domain_only: list[tuple[int, Mapping[str, Any]]] = []
    location_only: list[tuple[int, Mapping[str, Any]]] = []
    fallback: list[tuple[int, Mapping[str, Any]]] = []
    for item in indexed:
        domain_match, location_match = _greenhouse_index_signals(item[1], source)
        if domain_match and location_match:
            both.append(item)
        elif domain_match:
            domain_only.append(item)
        elif location_match:
            location_only.append(item)
        else:
            fallback.append(item)
    return [
        *both,
        *_interleave(domain_only, location_only),
        *fallback,
    ]


def _greenhouse_index_signals(
    raw: Mapping[str, Any],
    source: CompanyCareerSource,
) -> tuple[bool, bool]:
    """Prefer approved public source hints without excluding fallback records."""
    metadata, _ = _greenhouse_metadata(raw.get("metadata"))
    domain_evidence = _search_text(
        " ".join(
            [
                _posting_title(raw.get("title")),
                *(text for item in metadata for text in _metadata_value_strings(item)),
            ]
        )
    )
    location_metadata = [
        text
        for item in metadata
        if re.search(
            r"work\s*(?:place|model|location)|location|office|remote",
            str(item.get("name", "")).casefold(),
        )
        for text in _metadata_value_strings(item.get("value"))
    ]
    location_evidence = _search_text(
        " ".join(
            [
                greenhouse_location_name(raw.get("location")),
                *location_metadata,
            ]
        )
    )
    return (
        _matches_source_hint(domain_evidence, source.domain_filters),
        _matches_location_hint(location_evidence, source.location_filters),
    )


def _matches_location_hint(evidence: str, hints: list[str]) -> bool:
    for hint in hints:
        normalized = _search_text(hint)
        variants = LOCATION_HINT_ALIASES.get(normalized, (normalized,))
        if any(
            variant and _term_in_search_text(variant, evidence) for variant in variants
        ):
            return True
    return False


def normalize_greenhouse_posting(
    raw: Mapping[str, Any],
    source: CompanyCareerSource,
    *,
    board_token: str,
    retrieved_at: str,
) -> tuple[DiscoveryCandidate, list[str]]:
    warnings: list[str] = []
    board_token = validate_greenhouse_board_token(board_token)
    posting_id = validate_greenhouse_posting_id(raw.get("id"))
    title = _posting_title(raw.get("title"))
    if not title:
        raise DiscoveryProviderError(
            f"Skipped Greenhouse posting {posting_id} because it had no title."
        )

    location = greenhouse_location_name(raw.get("location")) or "Unknown"
    departments, departments_truncated = _greenhouse_named_items(raw.get("departments"))
    offices, offices_truncated = _greenhouse_named_items(raw.get("offices"))
    metadata, metadata_truncated = _greenhouse_metadata(raw.get("metadata"))
    if departments_truncated or offices_truncated or metadata_truncated:
        warnings.append(f"Metadata truncated for Greenhouse posting {posting_id}.")
    pay_ranges, pay_text, pay_warnings = greenhouse_pay_transparency(
        raw.get("pay_input_ranges"),
        posting_id=posting_id,
    )
    warnings.extend(pay_warnings)

    public_content, content_truncated = greenhouse_public_content(
        raw.get("content", "")
    )
    if content_truncated:
        warnings.append(
            f"Public content truncated for Greenhouse posting {posting_id}."
        )

    source_updated_at = _valid_source_timestamp(raw.get("updated_at", ""))
    if raw.get("updated_at") and not source_updated_at:
        warnings.append(
            f"Ignored invalid Greenhouse updated_at for posting {posting_id}."
        )

    canonical_url = validated_greenhouse_job_url(
        raw.get("absolute_url", ""),
        source=source,
        board_token=board_token,
        posting_id=posting_id,
    )
    if raw.get("absolute_url") and not canonical_url:
        warnings.append(
            f"Ignored invalid Greenhouse absolute_url for posting {posting_id}."
        )

    requisition_id = _bounded_text(raw.get("requisition_id", ""), FIELD_LIMIT)
    internal_job_id = _bounded_text(raw.get("internal_job_id", ""), FIELD_LIMIT)
    language = _bounded_text(raw.get("language", ""), FIELD_LIMIT)
    first_published = _valid_source_timestamp(raw.get("first_published", ""))
    if raw.get("first_published") and not first_published:
        warnings.append(
            f"Ignored invalid Greenhouse first_published for posting {posting_id}."
        )

    candidate = DiscoveryCandidate(
        candidate_id=greenhouse_candidate_id(board_token, posting_id),
        source_external_id=posting_id,
        source_name=f"Greenhouse/{board_token}",
        source_type="structured_public_api",
        lead_source_name=f"{source.canonical_company_name} / Greenhouse",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / Greenhouse",
        canonical_source_url=canonical_url,
        adapter_name="greenhouse_postings",
        adapter_version=GreenhousePostingsAdapter.adapter_version,
        discovered_at=retrieved_at,
        source_updated_at=source_updated_at,
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location,
        work_model=map_work_model(location, metadata=metadata),
        compensation_text=pay_text,
        clearance_text="",
        opportunity_type="unknown",
        short_excerpt=_truncate(public_content, SHORT_EXCERPT_LIMIT)[0],
        public_content=public_content,
        public_content_available=bool(public_content),
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    candidate.extra_fields.update(
        {
            "greenhouse_source_identifier": board_token,
            "greenhouse_job_id": posting_id,
            "greenhouse_location": location,
            "greenhouse_departments": departments,
            "greenhouse_offices": offices,
            "greenhouse_metadata": metadata,
            "greenhouse_requisition_id": requisition_id,
            "greenhouse_internal_job_id": internal_job_id,
            "greenhouse_language": language,
            "greenhouse_updated_at": source_updated_at,
            "greenhouse_first_published": first_published,
            "greenhouse_absolute_url": canonical_url,
            "greenhouse_pay_input_ranges": pay_ranges,
        }
    )

    validation = validate_candidate(candidate)
    for issue in validation.issues:
        if issue.severity == "error":
            raise DiscoveryProviderError(
                f"Greenhouse posting {posting_id} normalized to an invalid candidate: {issue.code}"
            )
    return candidate, warnings


def greenhouse_candidate_id(board_token: str, posting_id: str) -> str:
    normalized_posting_id = validate_greenhouse_posting_id(posting_id)
    basis = f"greenhouse:{validate_greenhouse_board_token(board_token)}:{normalized_posting_id}"
    return f"cand-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:16]}"


GreenhouseJobBoardAdapter = GreenhousePostingsAdapter


def greenhouse_pay_transparency(
    value: Any,
    *,
    posting_id: str,
) -> tuple[list[dict[str, Any]], str, list[str]]:
    """Bound public pay ranges without converting currency or pay period."""
    if value is None:
        return [], "", []
    if not isinstance(value, list):
        return (
            [],
            "",
            [
                (
                    "Ignored invalid Greenhouse pay transparency for posting "
                    f"{posting_id}."
                )
            ],
        )

    ranges: list[dict[str, Any]] = []
    invalid_count = 0
    truncated = len(value) > MAX_PAY_RANGES
    for item in value[:MAX_PAY_RANGES]:
        if not isinstance(item, Mapping):
            invalid_count += 1
            continue
        minimum = _pay_cents(item.get("min_cents"))
        maximum = _pay_cents(item.get("max_cents"))
        currency = _bounded_text(item.get("currency_type", ""), 16).upper()
        if (
            minimum is None
            or maximum is None
            or minimum > maximum
            or not re.fullmatch(r"[A-Z]{3}", currency)
        ):
            invalid_count += 1
            continue
        normalized: dict[str, Any] = {
            "min_cents": minimum,
            "max_cents": maximum,
            "currency_type": currency,
        }
        title = _bounded_text(item.get("title", ""), FIELD_LIMIT)
        blurb = _bounded_text(item.get("blurb", ""), FIELD_LIMIT)
        if title:
            normalized["title"] = title
        if blurb:
            normalized["blurb"] = blurb
        ranges.append(normalized)

    warnings: list[str] = []
    if truncated:
        warnings.append(
            f"Pay transparency truncated for Greenhouse posting {posting_id}."
        )
    if invalid_count:
        warnings.append(
            f"Ignored {invalid_count} invalid Greenhouse pay range(s) for posting "
            f"{posting_id}."
        )
    lines = [_greenhouse_pay_text(item) for item in ranges]
    return ranges, "\n".join(lines), warnings


def _pay_cents(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if (
        not math.isfinite(numeric)
        or not numeric.is_integer()
        or numeric < 0
        or numeric > MAX_PAY_CENTS
    ):
        return None
    return int(numeric)


def _greenhouse_pay_text(value: Mapping[str, Any]) -> str:
    title = str(value.get("title") or "Posted pay range").strip()
    currency = str(value["currency_type"])
    minimum = _format_cents(int(value["min_cents"]))
    maximum = _format_cents(int(value["max_cents"]))
    symbol = "$" if currency == "USD" else ""
    return f"{title}: {currency} {symbol}{minimum} - {symbol}{maximum}"


def _format_cents(value: int) -> str:
    amount = value / 100
    if value % 100 == 0:
        return f"{int(amount):,}"
    return f"{amount:,.2f}"


def greenhouse_location_name(value: Any) -> str:
    if isinstance(value, Mapping):
        return _bounded_text(value.get("name", ""), FIELD_LIMIT)
    if isinstance(value, str):
        return _bounded_text(value, FIELD_LIMIT)
    return ""


def greenhouse_public_content(value: Any) -> tuple[str, bool]:
    content = _html_to_text(value)
    return _truncate(content, PUBLIC_CONTENT_LIMIT)


def map_work_model(
    location: str, *, metadata: list[Mapping[str, Any]] | None = None
) -> str:
    evidence = [str(location or "")]
    for item in metadata or []:
        name = str(item.get("name", "")).strip().lower()
        if not re.search(
            r"work\s*(?:place|model|location)|location\s*type|remote", name
        ):
            continue
        evidence.extend(_metadata_value_strings(item.get("value")))

    models: set[str] = set()
    for value in evidence:
        text = " ".join(str(value).strip().lower().split())
        if not text:
            continue
        if re.search(r"\bhybrid\b", text):
            models.add("Hybrid")
        if re.search(r"\bon[ -]?site\b", text):
            models.add("Onsite")
        if re.search(r"^remote(?:\s*$|\s*[-(/,;])", text) or re.search(
            r"(?:^|[,;/])\s*remote\s*$", text
        ):
            models.add("Remote")
    if len(models) == 1:
        return next(iter(models))
    return "Unknown"


def validated_greenhouse_job_url(
    value: Any,
    *,
    source: CompanyCareerSource,
    board_token: str,
    posting_id: str,
) -> str:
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
    if parsed.username or parsed.password or parsed.fragment:
        return ""
    if port not in {None, 443}:
        return ""
    if _unsafe_url_path(parsed.path):
        return ""

    allowed_hosts = set(GREENHOUSE_PUBLIC_JOB_HOSTS)
    for trusted_url in [source.official_careers_url, source.provider_evidence_url]:
        trusted_host = (urlparse(str(trusted_url or "")).hostname or "").lower()
        if trusted_host:
            allowed_hosts.add(trusted_host)
    if source.careers_domain:
        allowed_hosts.add(source.careers_domain.lower())
    if host not in allowed_hosts:
        return ""

    path_parts = [part for part in parsed.path.split("/") if part]
    query_values = [
        item
        for values in parse_qs(parsed.query, keep_blank_values=True).values()
        for item in values
    ]
    if posting_id not in path_parts and posting_id not in query_values:
        return ""
    if host in GREENHOUSE_PUBLIC_JOB_HOSTS and board_token not in path_parts:
        return ""
    return url


def _greenhouse_named_items(value: Any) -> tuple[list[dict[str, str]], bool]:
    if not isinstance(value, list):
        return [], False
    result: list[dict[str, str]] = []
    truncated = len(value) > MAX_METADATA_ITEMS
    for item in value[:MAX_METADATA_ITEMS]:
        if not isinstance(item, Mapping):
            continue
        normalized = {
            field_name: _bounded_text(item.get(field_name, ""), FIELD_LIMIT)
            for field_name in ["id", "name", "parent_id", "parent_name", "location"]
        }
        normalized = {
            key: item_value for key, item_value in normalized.items() if item_value
        }
        if normalized:
            result.append(normalized)
    return result, truncated


def _greenhouse_metadata(value: Any) -> tuple[list[dict[str, Any]], bool]:
    if not isinstance(value, list):
        return [], False
    result: list[dict[str, Any]] = []
    truncated = len(value) > MAX_METADATA_ITEMS
    for item in value[:MAX_METADATA_ITEMS]:
        if not isinstance(item, Mapping):
            continue
        normalized: dict[str, Any] = {}
        for field_name in ["id", "name", "value_type"]:
            field_value = _bounded_text(item.get(field_name, ""), FIELD_LIMIT)
            if field_value:
                normalized[field_name] = field_value
        if "value" in item:
            normalized["value"] = _bounded_metadata_value(item.get("value"))
        if normalized:
            result.append(normalized)
    return result, truncated


def _bounded_metadata_value(value: Any, *, depth: int = 0) -> Any:
    if depth >= 2:
        return _bounded_text(value, FIELD_LIMIT)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item_value in list(value.items())[:MAX_METADATA_ITEMS]:
            result[_bounded_text(key, 100)] = _bounded_metadata_value(
                item_value, depth=depth + 1
            )
        return result
    if isinstance(value, list):
        return [
            _bounded_metadata_value(item, depth=depth + 1)
            for item in value[:MAX_METADATA_ITEMS]
        ]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    return _bounded_text(value, FIELD_LIMIT)


def _metadata_value_strings(value: Any) -> list[str]:
    if isinstance(value, Mapping):
        result: list[str] = []
        for item in value.values():
            result.extend(_metadata_value_strings(item))
        return result
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(_metadata_value_strings(item))
        return result
    return [str(value)] if value is not None else []


def _valid_source_timestamp(value: Any) -> str:
    text = _bounded_text(value, FIELD_LIMIT)
    if not text:
        return ""
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return text


def _html_to_text(value: Any) -> str:
    text = html.unescape("" if value is None else str(value))
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return _collapse_text(text)


def _posting_id(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return _bounded_text(value, FIELD_LIMIT)


def _posting_title(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return _bounded_text(value, FIELD_LIMIT)


