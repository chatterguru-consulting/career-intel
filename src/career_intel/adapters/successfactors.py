"""Bounded public SuccessFactors Career Site Builder adapter.

Only the employer-owned sites approved in the committed source registry are
supported.  The adapter reads server-rendered search and job pages with GET,
never follows application links, and keeps every request inside one exact host
and path contract.
"""

from __future__ import annotations

import hashlib
import html
import re
import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import parse_qsl, unquote, urlparse

from ..company_sources import CompanyCareerSource
from ..discovery import DiscoveryCandidate, validate_candidate
from .base import (
    ADAPTER_USER_AGENT,
    DiscoveryCoverage,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
)
from ..text_helpers import (
    interleave as _interleave,
    matches_source_hint as _matches_source_hint,
    norm_space as _norm,
    now_iso as _now_iso,
    search_text as _search_text,
    term_in_search_text as _term_in_search_text,
    truncate as _truncate,
)

SUCCESSFACTORS_APPROVED_HOSTS = {
    "careers.leonardodrs.com": "leonardodrs",
    "careers.sessd.com": "sessd",
    "careers.thalesdsi.com": "thalesdsi",
}
SUCCESSFACTORS_SEARCH_PATH = "/search/"
SUCCESSFACTORS_MAX_STARTROW = 10_000
SUCCESSFACTORS_MAX_TOTAL = 1_000_000
SUCCESSFACTORS_INDEX_LOOKAHEAD_MULTIPLIER = 4
SUCCESSFACTORS_MIN_INDEX_LOOKAHEAD = 40
SUCCESSFACTORS_JOB_PATH_RE = re.compile(
    r"^/job/((?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2}){1,1024})/"
    r"([0-9]{1,20})/$"
)
SUCCESSFACTORS_PAGINATION_RE = re.compile(
    r"\bResults\s+([0-9][0-9,]*)\s*[\-\u2013\u2014]\s*"
    r"([0-9][0-9,]*)\s+of\s+([0-9][0-9,]*)\b",
    re.IGNORECASE,
)
SHORT_EXCERPT_LIMIT = 500
PUBLIC_CONTENT_LIMIT = 200_000
FIELD_LIMIT = 2000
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
_BLOCK_TAGS = {
    "address",
    "article",
    "blockquote",
    "div",
    "dl",
    "dt",
    "dd",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tr",
    "ul",
}
_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


@dataclass(frozen=True)
class SuccessFactorsSourceContract:
    """One exact employer-owned SuccessFactors public source."""

    host: str
    source_identifier: str

    @property
    def provider_evidence_url(self) -> str:
        return f"https://{self.host}{SUCCESSFACTORS_SEARCH_PATH}"

    def search_url(self, startrow: int = 0) -> str:
        startrow = _validated_startrow(startrow)
        url = (
            f"{self.provider_evidence_url}?q=&sortColumn=referencedate"
            "&sortDirection=desc"
        )
        if startrow:
            url += f"&startrow={startrow}"
        return url

    def canonical_job_url(self, path: str) -> str:
        validated_path, _ = validate_successfactors_job_path(path)
        return f"https://{self.host}{validated_path}"


@dataclass(frozen=True)
class SuccessFactorsIndexRecord:
    title: str
    path: str
    posting_id: str
    location: str = ""
    posted_text: str = ""
    department: str = ""
    facility: str = ""


@dataclass(frozen=True)
class SuccessFactorsSearchPage:
    records: tuple[SuccessFactorsIndexRecord, ...]
    start: int
    end: int
    total: int


class SuccessFactorsHtmlTransport(Protocol):
    def get_html(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> str: ...


class UrlLibSuccessFactorsTransport:
    """GET-only, no-cookie HTML transport for one exact source contract."""

    def __init__(
        self,
        contract: SuccessFactorsSourceContract,
        opener: Any | None = None,
    ):
        self.contract = contract
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(),
            RejectSuccessFactorsRedirectHandler(),
        )

    def get_html(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> str:
        validate_successfactors_request_url(url, self.contract)
        request = urllib.request.Request(
            url,
            headers=_validated_request_headers(headers),
            method="GET",
        )
        try:
            with self.opener.open(request, timeout=timeout_seconds) as response:
                final_url = str(response.geturl())
                if final_url != url:
                    raise DiscoveryProviderError(
                        "SuccessFactors redirected outside the fixed public request contract."
                    )
                validate_successfactors_request_url(final_url, self.contract)
                content_type = response.headers.get_content_type()
                if "html" not in str(content_type or "").casefold():
                    raise DiscoveryProviderError(
                        "SuccessFactors returned an unsupported content type."
                    )
                raw = response.read(max_response_bytes + 1)
        except urllib.error.HTTPError as exc:
            _raise_successfactors_http_error(exc)
        except TimeoutError as exc:
            raise DiscoveryProviderError(
                "Network timeout while contacting SuccessFactors."
            ) from exc
        except socket.timeout as exc:
            raise DiscoveryProviderError(
                "Network timeout while contacting SuccessFactors."
            ) from exc
        except ssl.SSLError as exc:
            raise DiscoveryProviderError(
                "TLS failure while contacting SuccessFactors."
            ) from exc
        except urllib.error.URLError as exc:
            raise DiscoveryProviderError(
                "Network failure while contacting SuccessFactors."
            ) from exc

        if len(raw) > max_response_bytes:
            raise DiscoveryProviderError(
                "SuccessFactors response exceeded the configured size limit."
            )
        if not raw:
            raise DiscoveryProviderError("SuccessFactors returned an empty response.")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DiscoveryProviderError(
                "SuccessFactors response was not valid UTF-8."
            ) from exc


class RejectSuccessFactorsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject every redirect before urllib can issue a second request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DiscoveryProviderError(
            "SuccessFactors redirects are not permitted by the public page contract."
        )


class SuccessFactorsPostingsAdapter:
    provider_name = "successfactors"
    adapter_version = "1"

    def __init__(self, transport: SuccessFactorsHtmlTransport):
        self.transport = transport

    def discover(
        self,
        source: CompanyCareerSource,
        options: DiscoveryOptions,
    ) -> DiscoveryRunResult:
        contract = successfactors_source_contract(source)
        headers = {
            "Accept": "text/html",
            "User-Agent": ADAPTER_USER_AGENT,
        }
        warnings: list[str] = []
        indexed: list[SuccessFactorsIndexRecord] = []
        seen_posting_ids: set[str] = set()
        fetched_count = 0
        coverage_blocked_by_record = False
        index_complete = False
        unstable_total = False
        expected_total: int | None = None
        startrow = 0
        lookahead = max(
            SUCCESSFACTORS_MIN_INDEX_LOOKAHEAD,
            options.max_results * SUCCESSFACTORS_INDEX_LOOKAHEAD_MULTIPLIER,
        )

        for _page_index in range(options.max_pages):
            page_html = self.transport.get_html(
                contract.search_url(startrow),
                timeout_seconds=options.timeout_seconds,
                max_response_bytes=options.max_response_bytes,
                headers=headers,
            )
            page = parse_successfactors_search_page(
                page_html,
                expected_startrow=startrow,
            )
            fetched_count += len(page.records)
            if expected_total is None:
                expected_total = page.total
            elif page.total != expected_total:
                unstable_total = True
                expected_total = max(expected_total, page.total)

            for record in page.records:
                if record.posting_id in seen_posting_ids:
                    warnings.append(
                        "Skipped duplicate SuccessFactors posting identity: "
                        f"{record.posting_id}"
                    )
                    coverage_blocked_by_record = True
                    continue
                seen_posting_ids.add(record.posting_id)
                indexed.append(record)
                if len(indexed) >= lookahead:
                    break

            if page.total == 0 or page.end >= page.total:
                index_complete = True
                break
            if len(indexed) >= lookahead:
                break
            if page.end <= startrow:
                raise DiscoveryProviderError(
                    "SuccessFactors pagination did not advance."
                )
            startrow = _validated_startrow(page.end)

        total = expected_total or 0
        stopped_at_lookahead = not index_complete and total > len(indexed)
        if stopped_at_lookahead:
            warnings.append(
                "Stopped after the bounded SuccessFactors index lookahead; "
                "more postings may exist."
            )
        if unstable_total:
            warnings.append(
                "SuccessFactors' reported total changed during pagination; "
                "coverage is incomplete."
            )

        prioritized = _prioritize_successfactors_index(indexed, source)
        selected = prioritized[: options.max_results]
        stopped_at_max_results = len(indexed) > len(selected)
        retrieved_at = _now_iso()
        candidates: list[DiscoveryCandidate] = []
        detail_errors = False

        for record in selected:
            try:
                detail_html = self.transport.get_html(
                    contract.canonical_job_url(record.path),
                    timeout_seconds=options.timeout_seconds,
                    max_response_bytes=options.max_response_bytes,
                    headers=headers,
                )
                candidate, candidate_warnings = normalize_successfactors_posting(
                    detail_html,
                    record,
                    source,
                    contract=contract,
                    retrieved_at=retrieved_at,
                )
            except DiscoveryProviderError as exc:
                warnings.append(
                    "Could not use SuccessFactors posting "
                    f"{record.posting_id}: {exc}"
                )
                detail_errors = True
                continue
            warnings.extend(candidate_warnings)
            candidates.append(candidate)

        if stopped_at_max_results:
            warnings.append(
                "Stopped at configured max-results; more SuccessFactors "
                "postings may exist."
            )

        coverage_complete = (
            index_complete
            and not stopped_at_max_results
            and not coverage_blocked_by_record
            and not detail_errors
            and not unstable_total
        )
        if coverage_complete:
            coverage_reason = "complete"
        elif stopped_at_lookahead:
            coverage_reason = "index_lookahead"
        elif stopped_at_max_results:
            coverage_reason = "max_results"
        elif detail_errors:
            coverage_reason = "detail_errors"
        elif unstable_total:
            coverage_reason = "unstable_total"
        else:
            coverage_reason = "unusable_records"

        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider="SuccessFactors",
            mode="dry-run" if options.dry_run else "write",
            fetched_count=fetched_count,
            normalized_count=len(candidates),
            warnings=warnings,
            candidates=candidates,
            coverage=DiscoveryCoverage.from_legacy(coverage_complete, coverage_reason),
        )


def successfactors_source_contract(
    source: CompanyCareerSource,
) -> SuccessFactorsSourceContract:
    """Derive one exact approved SuccessFactors public-page contract."""
    if str(source.discovery_provider or "").strip().casefold() != "successfactors":
        raise DiscoveryProviderError(
            "SuccessFactors source provider is not successfactors."
        )
    if source.discovery_mode != "public_career_page":
        raise DiscoveryProviderError(
            "SuccessFactors source must use public_career_page mode."
        )
    if source.source_policy_status != "approved_public_page":
        raise DiscoveryProviderError(
            "SuccessFactors source must use approved_public_page policy."
        )

    evidence = str(source.provider_evidence_url or "").strip()
    parsed = _validated_https_url(evidence, label="provider evidence")
    host = (parsed.hostname or "").casefold()
    expected_identifier = SUCCESSFACTORS_APPROVED_HOSTS.get(host)
    if expected_identifier is None:
        raise DiscoveryProviderError(
            f"SuccessFactors host is not approved: {host or 'unknown'}"
        )
    identifier = str(source.source_identifier or "").strip()
    if identifier != expected_identifier:
        raise DiscoveryProviderError(
            "SuccessFactors source identifier does not match the approved host."
        )
    if parsed.path != SUCCESSFACTORS_SEARCH_PATH or parsed.query or parsed.fragment:
        raise DiscoveryProviderError(
            "SuccessFactors provider evidence must be the exact public search path."
        )
    if str(source.careers_domain or "").strip().casefold() != host:
        raise DiscoveryProviderError(
            "SuccessFactors careers domain does not match the approved host."
        )

    official = _validated_https_url(
        str(source.official_careers_url or "").strip(),
        label="official careers",
    )
    if (official.hostname or "").casefold() != host:
        raise DiscoveryProviderError(
            "SuccessFactors official careers URL does not match the approved host."
        )
    if official.query or official.fragment:
        raise DiscoveryProviderError(
            "SuccessFactors official careers URL must not contain query or fragment."
        )
    return SuccessFactorsSourceContract(host=host, source_identifier=identifier)


def validate_successfactors_request_url(
    url: str,
    contract: SuccessFactorsSourceContract,
) -> None:
    parsed = _validated_https_url(url, label="request")
    if (parsed.hostname or "").casefold() != contract.host:
        raise DiscoveryProviderError(
            "SuccessFactors request host does not match the approved source."
        )
    if parsed.path == SUCCESSFACTORS_SEARCH_PATH:
        validate_successfactors_search_url(url, contract)
        return
    validate_successfactors_detail_url(url, contract)


def validate_successfactors_search_url(
    url: str,
    contract: SuccessFactorsSourceContract,
) -> int:
    parsed = _validated_https_url(url, label="search")
    if (parsed.hostname or "").casefold() != contract.host:
        raise DiscoveryProviderError(
            "SuccessFactors search host does not match the approved source."
        )
    if parsed.path != SUCCESSFACTORS_SEARCH_PATH:
        raise DiscoveryProviderError(
            "SuccessFactors search URL is outside the fixed public path."
        )
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    expected_prefix = [
        ("q", ""),
        ("sortColumn", "referencedate"),
        ("sortDirection", "desc"),
    ]
    if pairs[:3] != expected_prefix or len(pairs) not in {3, 4}:
        raise DiscoveryProviderError(
            "SuccessFactors search query is outside the fixed public contract."
        )
    startrow = 0
    if len(pairs) == 4:
        if pairs[3][0] != "startrow" or not pairs[3][1].isdigit():
            raise DiscoveryProviderError("SuccessFactors search startrow is invalid.")
        startrow = _validated_startrow(int(pairs[3][1]))
        if not startrow:
            raise DiscoveryProviderError(
                "SuccessFactors zero startrow must be omitted."
            )
    return startrow


def validate_successfactors_detail_url(
    url: str,
    contract: SuccessFactorsSourceContract,
) -> tuple[str, str]:
    parsed = _validated_https_url(url, label="detail")
    if (parsed.hostname or "").casefold() != contract.host:
        raise DiscoveryProviderError(
            "SuccessFactors detail host does not match the approved source."
        )
    if parsed.query or parsed.fragment:
        raise DiscoveryProviderError(
            "SuccessFactors detail URL must not contain query or fragment."
        )
    path, posting_id = validate_successfactors_job_path(parsed.path)
    if url != f"https://{contract.host}{path}":
        raise DiscoveryProviderError(
            "SuccessFactors detail URL is outside the canonical public contract."
        )
    return path, posting_id


def validate_successfactors_job_path(value: Any) -> tuple[str, str]:
    path = str(value or "").strip()
    if not path or urlparse(path).scheme or urlparse(path).netloc:
        raise DiscoveryProviderError(
            "SuccessFactors job path must be a relative public path."
        )
    match = SUCCESSFACTORS_JOB_PATH_RE.fullmatch(path)
    if not match:
        raise DiscoveryProviderError(
            "SuccessFactors job path is outside /job/{slug}/{numeric_id}/."
        )
    raw_slug, posting_id = match.groups()
    decoded_slug = unquote(raw_slug)
    if (
        not decoded_slug
        or ".." in decoded_slug
        or any(character in decoded_slug for character in "/\\?#")
        or any(
            ord(character) < 32 or ord(character) == 127 for character in decoded_slug
        )
    ):
        raise DiscoveryProviderError(
            "SuccessFactors job slug contains unsafe path content."
        )
    return path, posting_id


def parse_successfactors_search_page(
    value: Any,
    *,
    expected_startrow: int,
) -> SuccessFactorsSearchPage:
    if not isinstance(value, str):
        raise DiscoveryProviderError("SuccessFactors search response must be HTML.")
    parser = _SuccessFactorsSearchParser()
    try:
        parser.feed(value)
        parser.close()
    except (AssertionError, ValueError) as exc:
        raise DiscoveryProviderError(
            "SuccessFactors returned malformed search HTML."
        ) from exc
    if not parser.search_table_seen:
        raise DiscoveryProviderError(
            "SuccessFactors search page is missing the public results table."
        )
    pagination = " ".join(parser.pagination_parts)
    match = SUCCESSFACTORS_PAGINATION_RE.search(_collapse_spaces(pagination))
    if not match:
        raise DiscoveryProviderError(
            "SuccessFactors search page is missing a valid pagination summary."
        )
    start, end, total = (_comma_int(group) for group in match.groups())
    if total > SUCCESSFACTORS_MAX_TOTAL:
        raise DiscoveryProviderError(
            "SuccessFactors reported total exceeds the adapter boundary."
        )
    if total == 0:
        if (start, end) != (0, 0) or parser.rows:
            raise DiscoveryProviderError(
                "SuccessFactors zero-result pagination is inconsistent."
            )
    else:
        expected_start = _validated_startrow(expected_startrow) + 1
        if start != expected_start or end < start or end > total:
            raise DiscoveryProviderError(
                "SuccessFactors pagination does not match the requested page."
            )
        if len(parser.rows) != end - start + 1:
            raise DiscoveryProviderError(
                "SuccessFactors result rows do not match the pagination summary."
            )

    records: list[SuccessFactorsIndexRecord] = []
    for raw in parser.rows:
        path, posting_id = validate_successfactors_job_path(raw.get("href"))
        title = _bounded_text(raw.get("title"), FIELD_LIMIT)
        if not title:
            raise DiscoveryProviderError(
                f"SuccessFactors posting {posting_id} is missing a public title."
            )
        records.append(
            SuccessFactorsIndexRecord(
                title=title,
                path=path,
                posting_id=posting_id,
                location=_bounded_text(raw.get("location"), FIELD_LIMIT),
                posted_text=_bounded_text(raw.get("date"), FIELD_LIMIT),
                department=_bounded_text(raw.get("department"), FIELD_LIMIT),
                facility=_bounded_text(raw.get("facility"), FIELD_LIMIT),
            )
        )
    return SuccessFactorsSearchPage(
        records=tuple(records),
        start=start,
        end=end,
        total=total,
    )


def normalize_successfactors_posting(
    value: Any,
    index_record: SuccessFactorsIndexRecord,
    source: CompanyCareerSource,
    *,
    contract: SuccessFactorsSourceContract,
    retrieved_at: str,
) -> tuple[DiscoveryCandidate, list[str]]:
    if not isinstance(value, str):
        raise DiscoveryProviderError("SuccessFactors detail response must be HTML.")
    parser = _SuccessFactorsDetailParser()
    try:
        parser.feed(value)
        parser.close()
    except (AssertionError, ValueError) as exc:
        raise DiscoveryProviderError(
            "SuccessFactors returned malformed detail HTML."
        ) from exc
    if not parser.job_posting_scope_seen:
        raise DiscoveryProviderError(
            "SuccessFactors detail page is missing public JobPosting metadata."
        )
    expected_url = contract.canonical_job_url(index_record.path)
    if parser.canonical_url != expected_url:
        raise DiscoveryProviderError(
            "SuccessFactors detail canonical URL does not match the search index."
        )
    _, canonical_id = validate_successfactors_detail_url(
        parser.canonical_url,
        contract,
    )
    if canonical_id != index_record.posting_id:
        raise DiscoveryProviderError(
            "SuccessFactors detail posting identity does not match the search index."
        )

    title = _bounded_text(parser.title, FIELD_LIMIT)
    if not title or _norm(title) != _norm(index_record.title):
        raise DiscoveryProviderError(
            "SuccessFactors detail title does not match the search index."
        )
    description, truncated = _truncate(
        _collapse_public_text("".join(parser.description_parts)),
        PUBLIC_CONTENT_LIMIT,
    )
    if not description:
        raise DiscoveryProviderError(
            "SuccessFactors detail page has no public job description."
        )
    warnings: list[str] = []
    if truncated:
        warnings.append(
            "Public content truncated for SuccessFactors posting "
            f"{index_record.posting_id}."
        )

    labeled = parser.labeled_properties
    location = _bounded_text(
        _schema_location(parser.schema_fields)
        or labeled.get("location")
        or index_record.location,
        FIELD_LIMIT,
    )
    raw_date = (
        parser.schema_fields.get("dateposted")
        or labeled.get("date")
        or index_record.posted_text
    )
    posted_date = _public_date(raw_date)
    if raw_date and not posted_date:
        warnings.append(
            "Ignored invalid SuccessFactors public date for posting "
            f"{index_record.posting_id}."
        )
    work_arrangement = _bounded_text(
        labeled.get("work arrangement"),
        FIELD_LIMIT,
    )
    requisition_id = _bounded_text(
        labeled.get("req id") or labeled.get("job id"),
        FIELD_LIMIT,
    )

    candidate = DiscoveryCandidate(
        candidate_id=successfactors_candidate_id(contract, index_record.posting_id),
        source_external_id=index_record.posting_id,
        source_name=f"SuccessFactors/{contract.host}",
        source_type="public_career_page",
        lead_source_name=f"{source.canonical_company_name} / SuccessFactors",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / SuccessFactors",
        canonical_source_url=expected_url,
        adapter_name="successfactors_postings",
        adapter_version=SuccessFactorsPostingsAdapter.adapter_version,
        discovered_at=retrieved_at,
        source_updated_at=posted_date,
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location or "Unknown",
        work_model=successfactors_work_model(
            work_arrangement,
            location,
            description,
        ),
        opportunity_type="W-2 job",
        short_excerpt=_truncate(description, SHORT_EXCERPT_LIMIT)[0],
        public_content=description,
        public_content_available=True,
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    candidate.extra_fields.update(
        {
            "successfactors_host": contract.host,
            "successfactors_source_identifier": contract.source_identifier,
            "successfactors_job_path": index_record.path,
            "successfactors_posting_id": index_record.posting_id,
            "successfactors_requisition_id": requisition_id,
            "successfactors_date_posted": posted_date,
            "successfactors_work_arrangement": work_arrangement,
            "successfactors_hiring_organization": _bounded_text(
                parser.schema_fields.get("hiringorganization"),
                FIELD_LIMIT,
            ),
        }
    )
    validation = validate_candidate(candidate)
    for issue in validation.issues:
        if issue.severity == "error":
            raise DiscoveryProviderError(
                "SuccessFactors posting "
                f"{index_record.posting_id} normalized to an invalid candidate: "
                f"{issue.code}"
            )
    return candidate, warnings


def successfactors_candidate_id(
    contract: SuccessFactorsSourceContract,
    posting_id: str,
) -> str:
    if not str(posting_id or "").isdigit():
        raise DiscoveryProviderError(
            "SuccessFactors candidate identity requires a numeric posting ID."
        )
    basis = f"successfactors:{contract.host}:{posting_id}"
    return f"cand-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:16]}"


def successfactors_work_model(
    explicit: str,
    location: str,
    description: str,
) -> str:
    explicit_text = _norm(explicit)
    if re.search(r"\bremote\b", explicit_text):
        return "Remote"
    if re.search(r"\bhybrid\b", explicit_text):
        return "Hybrid"
    if re.search(r"\bon[ -]?site\b", explicit_text):
        return "Onsite"
    location_text = _norm(location)
    if re.search(r"^remote(?:\s*$|\s*[-(/,;])", location_text):
        return "Remote"
    evidence = _norm(description)
    if re.search(r"\bhybrid(?:\s+(?:work|schedule|environment|role))?\b", evidence):
        return "Hybrid"
    remote = re.search(
        r"\b(?:(?:fully|100\s*%)\s+remote|remote\s+"
        r"(?:work|role|position|eligible|option)|li remote)\b",
        evidence,
    )
    onsite = re.search(r"\b(?:100\s*%\s*)?on[ -]?site\b", evidence)
    if bool(remote) != bool(onsite):
        return "Remote" if remote else "Onsite"
    return "Unknown"


def _prioritize_successfactors_index(
    indexed: list[SuccessFactorsIndexRecord],
    source: CompanyCareerSource,
) -> list[SuccessFactorsIndexRecord]:
    both: list[SuccessFactorsIndexRecord] = []
    domain_only: list[SuccessFactorsIndexRecord] = []
    location_only: list[SuccessFactorsIndexRecord] = []
    fallback: list[SuccessFactorsIndexRecord] = []
    for record in indexed:
        domain_evidence = _search_text(
            f"{record.title} {record.department} {record.facility}"
        )
        location_evidence = _search_text(record.location)
        domain_match = _matches_source_hint(domain_evidence, source.domain_filters)
        location_match = _matches_location_hint(
            location_evidence,
            source.location_filters,
        )
        if domain_match and location_match:
            both.append(record)
        elif domain_match:
            domain_only.append(record)
        elif location_match:
            location_only.append(record)
        else:
            fallback.append(record)
    return [*both, *_interleave(domain_only, location_only), *fallback]


class _SuccessFactorsSearchParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.search_table_seen = False
        self._in_search_table = False
        self._in_row = False
        self._row: dict[str, str] = {}
        self._capture_name = ""
        self._capture_level = 0
        self._capture_parts: list[str] = []
        self._pagination_level = 0
        self.pagination_parts: list[str] = []
        self.rows: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        name = tag.casefold()
        attributes = _attrs(attrs)
        classes = set(attributes.get("class", "").casefold().split())
        if self._capture_level:
            self._capture_level += 1
        if self._pagination_level:
            self._pagination_level += 1

        if name == "table" and attributes.get("id", "").casefold() == "searchresults":
            self.search_table_seen = True
            self._in_search_table = True
        elif self._in_search_table and name == "tr" and "data-row" in classes:
            self._in_row = True
            self._row = {}

        if self._in_row and name == "a" and "jobtitle-link" in classes:
            if "href" not in self._row and not self._capture_level:
                self._row["href"] = attributes.get("href", "")
                self._start_capture("title")
        elif self._in_row and name == "span" and not self._capture_level:
            for class_name, field_name in (
                ("joblocation", "location"),
                ("jobdate", "date"),
                ("jobdepartment", "department"),
                ("jobfacility", "facility"),
            ):
                if class_name in classes and field_name not in self._row:
                    self._start_capture(field_name)
                    break

        if (
            name == "span"
            and "paginationlabel" in classes
            and not self._pagination_level
        ):
            self._pagination_level = 1

    def handle_startendtag(self, tag: str, attrs) -> None:
        return

    def handle_endtag(self, tag: str) -> None:
        name = tag.casefold()
        if self._capture_level:
            self._capture_level -= 1
            if not self._capture_level:
                value = _collapse_spaces(" ".join(self._capture_parts))
                if value and self._capture_name not in self._row:
                    self._row[self._capture_name] = value
                self._capture_name = ""
                self._capture_parts = []
        if self._pagination_level:
            self._pagination_level -= 1
        if self._in_row and name == "tr":
            self.rows.append(dict(self._row))
            self._row = {}
            self._in_row = False
            self._capture_level = 0
            self._capture_name = ""
            self._capture_parts = []
        elif self._in_search_table and name == "table":
            self._in_search_table = False

    def handle_data(self, data: str) -> None:
        if self._capture_level:
            self._capture_parts.append(data)
        if self._pagination_level:
            self.pagination_parts.append(data)

    def _start_capture(self, name: str) -> None:
        self._capture_name = name
        self._capture_level = 1
        self._capture_parts = []


class _SuccessFactorsDetailParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.job_posting_scope_seen = False
        self.canonical_url = ""
        self.title = ""
        self.description_parts: list[str] = []
        self.schema_fields: dict[str, str] = {}
        self.labeled_properties: dict[str, str] = {}
        self._title_level = 0
        self._title_parts: list[str] = []
        self._description_level = 0
        self._description_suppressed = 0
        self._label_level = 0
        self._label_parts: list[str] = []
        self._pending_label = ""
        self._property_level = 0
        self._property_parts: list[str] = []
        self._property_id = ""

    def handle_starttag(self, tag: str, attrs) -> None:
        name = tag.casefold()
        attributes = _attrs(attrs)
        classes = set(attributes.get("class", "").casefold().split())
        is_void = name in _VOID_TAGS

        if self._title_level and not is_void:
            self._title_level += 1
        if self._label_level and not is_void:
            self._label_level += 1
        if self._property_level and not is_void:
            self._property_level += 1
        if self._description_level:
            if name in {"script", "style"}:
                self._description_suppressed += 1
            elif not self._description_suppressed:
                if name == "br":
                    self.description_parts.append("\n")
                elif name == "li":
                    self.description_parts.append("\n- ")
                elif name in _BLOCK_TAGS:
                    self.description_parts.append("\n")
            if not is_void:
                self._description_level += 1

        itemtype = attributes.get("itemtype", "").casefold()
        if "schema.org/jobposting" in itemtype:
            self.job_posting_scope_seen = True
        if (
            name == "link"
            and "canonical" in attributes.get("rel", "").casefold().split()
            and not self.canonical_url
        ):
            self.canonical_url = attributes.get("href", "").strip()
        if name == "meta":
            itemprop = attributes.get("itemprop", "").casefold()
            if itemprop and itemprop not in self.schema_fields:
                self.schema_fields[itemprop] = attributes.get("content", "").strip()

        itemprop = attributes.get("itemprop", "").casefold()
        if itemprop == "title" and not self._title_level and not self.title:
            self._title_level = 1
            self._title_parts = []
        if itemprop == "description" and not self._description_level:
            self._description_level = 1
            self._description_suppressed = 0
        if (
            name == "span"
            and "joblayouttoken-label" in classes
            and not self._label_level
        ):
            self._label_level = 1
            self._label_parts = []
        property_id = attributes.get("data-careersite-propertyid", "").strip()
        if property_id and itemprop != "description" and not self._property_level:
            self._property_level = 1
            self._property_parts = []
            self._property_id = property_id

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        if tag.casefold() not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        name = tag.casefold()
        if self._title_level:
            self._title_level -= 1
            if not self._title_level:
                self.title = _collapse_spaces(" ".join(self._title_parts))
        if self._label_level:
            self._label_level -= 1
            if not self._label_level:
                self._pending_label = _label_key(" ".join(self._label_parts))
        if self._property_level:
            self._property_level -= 1
            if not self._property_level:
                value = _collapse_spaces(" ".join(self._property_parts))
                if self._pending_label and value:
                    self.labeled_properties.setdefault(self._pending_label, value)
                self._pending_label = ""
                self._property_id = ""
                self._property_parts = []
        if self._description_level:
            if name in {"script", "style"} and self._description_suppressed:
                self._description_suppressed -= 1
            elif not self._description_suppressed and name in _BLOCK_TAGS:
                self.description_parts.append("\n")
            self._description_level -= 1

    def handle_data(self, data: str) -> None:
        if self._title_level:
            self._title_parts.append(data)
        if self._label_level:
            self._label_parts.append(data)
        if self._property_level:
            self._property_parts.append(data)
        if self._description_level and not self._description_suppressed:
            self.description_parts.append(data)


def _validated_https_url(value: str, *, label: str):
    try:
        parsed = urlparse(str(value or "").strip())
        port = parsed.port
    except ValueError as exc:
        raise DiscoveryProviderError(
            f"SuccessFactors {label} URL contains an invalid port."
        ) from exc
    if parsed.scheme != "https" or not parsed.hostname:
        raise DiscoveryProviderError(f"SuccessFactors {label} URL must use HTTPS.")
    if parsed.username or parsed.password:
        raise DiscoveryProviderError(
            f"SuccessFactors {label} URL must not contain credentials."
        )
    if port not in {None, 443}:
        raise DiscoveryProviderError(
            f"SuccessFactors {label} URL must not use an arbitrary port."
        )
    if parsed.fragment:
        raise DiscoveryProviderError(
            f"SuccessFactors {label} URL must not contain a fragment."
        )
    return parsed


def _validated_startrow(value: Any) -> int:
    if isinstance(value, bool):
        raise DiscoveryProviderError("SuccessFactors startrow must be an integer.")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise DiscoveryProviderError(
            "SuccessFactors startrow must be an integer."
        ) from exc
    if number != value and not (isinstance(value, str) and value.isdigit()):
        raise DiscoveryProviderError("SuccessFactors startrow must be an integer.")
    if not 0 <= number <= SUCCESSFACTORS_MAX_STARTROW:
        raise DiscoveryProviderError(
            "SuccessFactors startrow exceeds the pagination boundary."
        )
    return number


def _validated_request_headers(headers: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(headers, Mapping):
        raise DiscoveryProviderError(
            "SuccessFactors request headers must be a mapping."
        )
    allowed = {"accept", "user-agent"}
    normalized: dict[str, str] = {}
    for key, value in headers.items():
        name = str(key or "").strip()
        if name.casefold() not in allowed:
            raise DiscoveryProviderError(
                "SuccessFactors request headers are outside the fixed public contract."
            )
        normalized[name] = str(value)
    if not any(key.casefold() == "accept" for key in normalized):
        normalized["Accept"] = "text/html"
    return normalized


def _raise_successfactors_http_error(exc: urllib.error.HTTPError) -> None:
    retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
    if exc.code == 429:
        suffix = f"; Retry-After: {retry_after}" if retry_after else ""
        raise DiscoveryProviderError(
            f"SuccessFactors rate limit (HTTP 429){suffix}"
        ) from exc
    if 400 <= exc.code < 500:
        raise DiscoveryProviderError(
            f"SuccessFactors client error: HTTP {exc.code}"
        ) from exc
    if exc.code >= 500:
        raise DiscoveryProviderError(
            f"SuccessFactors server error: HTTP {exc.code}"
        ) from exc
    raise DiscoveryProviderError(f"SuccessFactors HTTP error: HTTP {exc.code}") from exc


def _schema_location(values: Mapping[str, str]) -> str:
    parts = [
        values.get("addresslocality", ""),
        values.get("addressregion", ""),
        values.get("addresscountry", ""),
        values.get("postalcode", ""),
    ]
    return ", ".join(part.strip() for part in parts if str(part).strip())


def _public_date(value: Any) -> str:
    text = _collapse_spaces(str(value or ""))
    if not text:
        return ""
    formats = (
        "%a %b %d %H:%M:%S UTC %Y",
        "%b %d, %Y",
        "%Y-%m-%d",
    )
    for format_string in formats:
        try:
            parsed = datetime.strptime(text, format_string).replace(tzinfo=timezone.utc)
            return parsed.date().isoformat()
        except ValueError:
            continue
    return ""


def _matches_location_hint(evidence: str, hints: list[str]) -> bool:
    for hint in hints:
        normalized = _search_text(hint)
        for variant in LOCATION_HINT_ALIASES.get(normalized, (normalized,)):
            if variant and _term_in_search_text(variant, evidence):
                return True
    return False


def _attrs(attrs) -> dict[str, str]:
    return {str(key or "").casefold(): str(value or "") for key, value in attrs if key}


def _label_key(value: str) -> str:
    return _collapse_spaces(value).rstrip(":").strip().casefold()


def _bounded_text(value: Any, limit: int) -> str:
    return _collapse_spaces(html.unescape(str(value or "")))[:limit]


def _collapse_spaces(value: str) -> str:
    return " ".join(str(value or "").replace("\xa0", " ").split())


def _collapse_public_text(value: str) -> str:
    text = html.unescape(str(value or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _comma_int(value: str) -> int:
    return int(str(value).replace(",", ""))


