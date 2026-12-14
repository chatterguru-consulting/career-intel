"""Bounded public iCIMS adapter for the explicitly approved GDMS board only."""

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

ICIMS_GDMS_HOST = "careers-gdms.icims.com"
ICIMS_GDMS_IDENTIFIER = "gdms"
ICIMS_SEARCH_PATH = "/jobs/search"
ICIMS_JOB_PATH_RE = re.compile(
    r"^/jobs/([0-9]{1,20})/((?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2}){1,512})/job$"
)
FIELD_LIMIT = 2_000
PUBLIC_CONTENT_LIMIT = 200_000
SHORT_EXCERPT_LIMIT = 500


@dataclass(frozen=True)
class IcimsSourceContract:
    host: str = ICIMS_GDMS_HOST
    source_identifier: str = ICIMS_GDMS_IDENTIFIER

    @property
    def provider_evidence_url(self) -> str:
        return (
            f"https://{self.host}{ICIMS_SEARCH_PATH}?branding=live&ss=1&searchkeyword="
        )

    def search_url(self) -> str:
        return self.provider_evidence_url

    def job_url(self, path: str) -> str:
        path, _ = validate_icims_job_path(path)
        return f"https://{self.host}{path}"


@dataclass(frozen=True)
class IcimsIndexRecord:
    posting_id: str
    path: str
    title: str
    location: str = ""


@dataclass(frozen=True)
class IcimsSearchPage:
    records: tuple[IcimsIndexRecord, ...]
    malformed_job_links: int = 0


class IcimsHtmlTransport(Protocol):
    def get_html(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> str: ...


class UrlLibIcimsTransport:
    """GET-only HTML transport that rejects cookies, redirects, and any URL drift."""

    def __init__(self, contract: IcimsSourceContract, opener: Any | None = None):
        self.contract = contract
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(),
            RejectIcimsRedirectHandler(),
        )

    def get_html(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> str:
        validate_icims_request_url(url, self.contract)
        request = urllib.request.Request(
            url, headers=_validated_headers(headers), method="GET"
        )
        try:
            with self.opener.open(request, timeout=timeout_seconds) as response:
                if str(response.geturl()) != url:
                    raise DiscoveryProviderError(
                        "iCIMS redirected outside the fixed public request contract."
                    )
                if (
                    "html"
                    not in str(response.headers.get_content_type() or "").casefold()
                ):
                    raise DiscoveryProviderError(
                        "iCIMS returned an unsupported content type."
                    )
                raw = response.read(max_response_bytes + 1)
        except urllib.error.HTTPError as exc:
            raise DiscoveryProviderError(f"iCIMS HTTP error: {exc.code}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise DiscoveryProviderError(
                "Network timeout while contacting iCIMS."
            ) from exc
        except ssl.SSLError as exc:
            raise DiscoveryProviderError("TLS failure while contacting iCIMS.") from exc
        except urllib.error.URLError as exc:
            raise DiscoveryProviderError(
                "Network failure while contacting iCIMS."
            ) from exc
        if len(raw) > max_response_bytes:
            raise DiscoveryProviderError(
                "iCIMS response exceeded configured size limit."
            )
        if not raw:
            raise DiscoveryProviderError("iCIMS returned an empty response.")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DiscoveryProviderError("iCIMS response was not valid UTF-8.") from exc


class RejectIcimsRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DiscoveryProviderError(
            "iCIMS redirects are not permitted by the public page contract."
        )


class IcimsPostingsAdapter:
    provider_name = "icims"
    adapter_version = "1"

    def __init__(self, transport: IcimsHtmlTransport):
        self.transport = transport

    def discover(
        self, source: CompanyCareerSource, options: DiscoveryOptions
    ) -> DiscoveryRunResult:
        contract = icims_source_contract(source)
        headers = {"Accept": "text/html", "User-Agent": ADAPTER_USER_AGENT}
        warnings: list[str] = []
        indexed: list[IcimsIndexRecord] = []
        seen: set[str] = set()
        fetched_count = 0
        # Current GDMS evidence establishes no public pager/end-of-list contract.
        # Read exactly one approved listing page and never infer complete coverage.
        page = parse_icims_search_page(
            self.transport.get_html(
                contract.search_url(),
                timeout_seconds=options.timeout_seconds,
                max_response_bytes=options.max_response_bytes,
                headers=headers,
            )
        )
        fetched_count = len(page.records)
        unusable = bool(page.malformed_job_links)
        if unusable:
            warnings.append(
                "Skipped malformed iCIMS job-shaped listing link(s); coverage is incomplete."
            )
        for record in page.records:
            if record.posting_id in seen:
                warnings.append(
                    f"Skipped duplicate iCIMS posting identity: {record.posting_id}"
                )
                unusable = True
                continue
            seen.add(record.posting_id)
            indexed.append(record)
        selected = indexed[: options.max_results]
        max_results = len(indexed) > len(selected)
        retrieved_at = _now_iso()
        candidates: list[DiscoveryCandidate] = []
        detail_errors = False
        for record in selected:
            try:
                candidate, candidate_warnings = normalize_icims_posting(
                    self.transport.get_html(
                        contract.job_url(record.path),
                        timeout_seconds=options.timeout_seconds,
                        max_response_bytes=options.max_response_bytes,
                        headers=headers,
                    ),
                    record,
                    source,
                    contract,
                    retrieved_at,
                )
                candidates.append(candidate)
                warnings.extend(candidate_warnings)
            except DiscoveryProviderError as exc:
                warnings.append(
                    f"Could not use iCIMS posting {record.posting_id}: {exc}"
                )
                detail_errors = True
        if max_results:
            warnings.append(
                "Stopped at configured max-results; more iCIMS postings may exist."
            )
        warnings.append(
            "iCIMS pagination/end-of-list evidence is not verified; coverage is incomplete."
        )
        complete = False
        cause = (
            "max_results"
            if max_results
            else (
                "detail_errors"
                if detail_errors
                else "unusable_records" if unusable else "not_reported"
            )
        )
        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider="iCIMS",
            mode="dry-run" if options.dry_run else "write",
            fetched_count=fetched_count,
            normalized_count=len(candidates),
            warnings=warnings,
            candidates=candidates,
            coverage=DiscoveryCoverage.from_legacy(complete, cause),
        )


def icims_source_contract(source: CompanyCareerSource) -> IcimsSourceContract:
    if (
        str(source.discovery_provider).casefold() != "icims"
        or source.discovery_mode != "public_career_page"
        or source.source_policy_status != "approved_public_page"
    ):
        raise DiscoveryProviderError(
            "iCIMS source must use the approved public-page contract."
        )
    if str(source.source_identifier).strip() != ICIMS_GDMS_IDENTIFIER:
        raise DiscoveryProviderError("iCIMS source identifier is not approved.")
    for value, label in ((source.provider_evidence_url, "provider evidence"),):
        parsed = _https(value, label)
        if (
            parsed.hostname.casefold() != ICIMS_GDMS_HOST
            or parsed.path != ICIMS_SEARCH_PATH
            or parse_qsl(parsed.query, keep_blank_values=True)
            != [("branding", "live"), ("ss", "1"), ("searchkeyword", "")]
        ):
            raise DiscoveryProviderError(
                "iCIMS provider evidence must be the exact GDMS public search URL."
            )
    official = _https(source.official_careers_url, "official careers")
    if (
        official.hostname.casefold() != "gdmissionsystems.com"
        or official.path != "/careers"
        or official.query
        or official.fragment
    ):
        raise DiscoveryProviderError("iCIMS official careers URL does not match GDMS.")
    if str(source.careers_domain).casefold() != "gdmissionsystems.com":
        raise DiscoveryProviderError("iCIMS careers domain does not match GDMS.")
    return IcimsSourceContract()


def validate_icims_request_url(url: str, contract: IcimsSourceContract) -> None:
    parsed = _https(url, "request")
    if parsed.hostname.casefold() != contract.host:
        raise DiscoveryProviderError(
            "iCIMS request host does not match the approved source."
        )
    if parsed.path == ICIMS_SEARCH_PATH:
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        expected = [("branding", "live"), ("ss", "1"), ("searchkeyword", "")]
        if pairs[:3] != expected or len(pairs) != 3:
            raise DiscoveryProviderError(
                "iCIMS search query is outside the fixed public contract."
            )
        return
    path, _ = validate_icims_job_path(parsed.path)
    if parsed.query or parsed.fragment or url != f"https://{contract.host}{path}":
        raise DiscoveryProviderError(
            "iCIMS detail URL is outside the canonical public contract."
        )


def validate_icims_job_path(value: Any) -> tuple[str, str]:
    path = str(value or "").strip()
    parsed = urlparse(path)
    if not path or parsed.scheme or parsed.netloc:
        raise DiscoveryProviderError("iCIMS job path must be relative.")
    match = ICIMS_JOB_PATH_RE.fullmatch(path)
    if not match:
        raise DiscoveryProviderError(
            "iCIMS job path is outside /jobs/{numeric_id}/{slug}/job."
        )
    posting_id, slug = match.groups()
    decoded = unquote(slug)
    if not decoded or ".." in decoded or any(x in decoded for x in "/\\?#"):
        raise DiscoveryProviderError("iCIMS job slug contains unsafe path content.")
    return path, posting_id


def parse_icims_search_page(value: Any) -> IcimsSearchPage:
    if not isinstance(value, str):
        raise DiscoveryProviderError("iCIMS search response must be HTML.")
    parser = _LinkParser()
    parser.feed(value)
    parser.close()
    records: list[IcimsIndexRecord] = []
    malformed_job_links = 0
    for href, title in parser.links:
        try:
            path, posting_id = validate_icims_job_path(href)
        except DiscoveryProviderError:
            if _is_job_shaped_link(href):
                malformed_job_links += 1
            continue
        title = _text(title)
        if not title:
            raise DiscoveryProviderError(
                f"iCIMS posting {posting_id} is missing a public title."
            )
        records.append(IcimsIndexRecord(posting_id, path, title))
    if (
        not records
        and "no matching jobs" not in value.casefold()
        and "no jobs found" not in value.casefold()
    ):
        raise DiscoveryProviderError("iCIMS search page is missing public job links.")
    return IcimsSearchPage(tuple(records), malformed_job_links)


def normalize_icims_posting(
    value: Any,
    record: IcimsIndexRecord,
    source: CompanyCareerSource,
    contract: IcimsSourceContract,
    retrieved_at: str,
) -> tuple[DiscoveryCandidate, list[str]]:
    if not isinstance(value, str):
        raise DiscoveryProviderError("iCIMS detail response must be HTML.")
    parser = _DetailParser()
    parser.feed(value)
    parser.close()
    canonical = parser.canonical or contract.job_url(record.path)
    validate_icims_request_url(canonical, contract)
    _, canonical_id = validate_icims_job_path(urlparse(canonical).path)
    if canonical_id != record.posting_id:
        raise DiscoveryProviderError(
            "iCIMS canonical identity does not match the public index."
        )
    title = _text(parser.title) or record.title
    if title.casefold() != record.title.casefold():
        raise DiscoveryProviderError(
            "iCIMS detail title does not match the public index."
        )
    content, content_truncated = _public_content(parser.description)
    if not content:
        raise DiscoveryProviderError("iCIMS posting is missing a public description.")
    location = _text(parser.location) or "Unknown"
    salary = _salary_text(content)
    candidate = DiscoveryCandidate(
        candidate_id=icims_candidate_id(record.posting_id),
        source_external_id=record.posting_id,
        source_name="iCIMS/gdms",
        source_type="public_career_page",
        lead_source_name=f"{source.canonical_company_name} / iCIMS",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / iCIMS",
        canonical_source_url=canonical,
        adapter_name="icims_postings",
        adapter_version=IcimsPostingsAdapter.adapter_version,
        discovered_at=retrieved_at,
        source_updated_at="",
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location,
        work_model=_work_model(location, content),
        compensation_text=salary,
        opportunity_type="W-2",
        short_excerpt=_truncate(content, SHORT_EXCERPT_LIMIT),
        public_content=content,
        public_content_available=True,
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    candidate.extra_fields.update(
        {
            "icims_source_identifier": ICIMS_GDMS_IDENTIFIER,
            "icims_posting_id": record.posting_id,
            "icims_location": location,
            "icims_canonical_url": canonical,
        }
    )
    if any(x.severity == "error" for x in validate_candidate(candidate).issues):
        raise DiscoveryProviderError(
            f"iCIMS posting {record.posting_id} normalized to an invalid candidate."
        )
    warnings = (
        [f"Public content truncated for iCIMS posting {record.posting_id}."]
        if content_truncated
        else []
    )
    return candidate, warnings


def icims_candidate_id(posting_id: str) -> str:
    return (
        "cand-" + hashlib.sha256(f"icims:gdms:{posting_id}".encode()).hexdigest()[:16]
    )


def _https(value: Any, label: str):
    parsed = urlparse(str(value or "").strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.fragment
    ):
        raise DiscoveryProviderError(f"iCIMS {label} URL is invalid.")
    return parsed


def _validated_headers(headers: Mapping[str, str]) -> dict[str, str]:
    allowed = {"Accept", "User-Agent"}
    if set(headers) - allowed:
        raise DiscoveryProviderError(
            "iCIMS request headers are outside the public contract."
        )
    return dict(headers)


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()[:FIELD_LIMIT]


def _truncate(value: str, limit: int) -> str:
    return value[:limit]


def _public_content(value: Any) -> tuple[str, bool]:
    text = re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()
    return text[:PUBLIC_CONTENT_LIMIT], len(text) > PUBLIC_CONTENT_LIMIT


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _salary_text(content: str) -> str:
    match = re.search(
        r"Combined\s+Salary\s+Range\s+USD\s+\$[\d,]+(?:\.\d{2})?\s*(?:-|to)\s*USD\s+\$[\d,]+(?:\.\d{2})?\s*/\s*Yr\.?",
        content,
        re.IGNORECASE,
    )
    return _text(match.group(0)) if match else ""


def _is_job_shaped_link(href: Any) -> bool:
    text = str(href or "").strip()
    path = urlparse(text).path
    return path.startswith("/jobs/") and path != ICIMS_SEARCH_PATH


def _work_model(location: str, content: str) -> str:
    location_text = _text(location).casefold()
    evidence = _public_content(content)[0].casefold()
    if re.search(r"\b(?:remote|telework)\s+(?:is\s+)?not\s+available\b", evidence):
        return "Onsite"
    if re.search(r"\b(?:hybrid|li-hybrid)\b", f"{location_text} {evidence}"):
        return "Hybrid"
    if re.search(r"\bon[ -]?site\b", location_text):
        return "Onsite"
    if re.search(r"^remote(?:\s*$|\s*[-(/,;])", location_text):
        return "Remote"
    remote_evidence = re.search(
        r"\b(?:(?:fully|100\s*%)\s+remote|remote\s+"
        r"(?:work|role|position|eligible|option)|work\s+remotely|li-remote)\b",
        evidence,
    )
    onsite_evidence = re.search(r"\b(?:100\s*%\s*)?on[ -]?site\b", evidence)
    if bool(remote_evidence) != bool(onsite_evidence):
        return "Remote" if remote_evidence else "Onsite"
    return "Unknown"


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.href = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.parts = []

    def handle_data(self, data):
        if self.href:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.links.append((self.href, " ".join(self.parts)))
            self.href = None


class _DetailParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.canonical = ""
        self.title = ""
        self.description = ""
        self.location = ""
        self._field = ""
        self._parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        rel = attrs.get("rel", "")
        if tag == "link" and "canonical" in rel.casefold():
            self.canonical = attrs.get("href", "")
        prop = attrs.get("itemprop", "").casefold()
        cls = attrs.get("class", "").casefold()
        ident = attrs.get("id", "").casefold()
        self._field = (
            "title"
            if tag == "h1" or prop == "title"
            else (
                "description"
                if prop == "description"
                or "description" in cls
                or "description" in ident
                else (
                    "location"
                    if prop == "joblocation" or "location" in cls
                    else self._field
                )
            )
        )

    def handle_data(self, data):
        if self._field:
            self._parts.append((self._field, data))

    def handle_endtag(self, tag):
        if tag in {"h1", "div", "section", "p", "span"}:
            self._field = ""

    def close(self):
        super().close()
        for field, data in self._parts:
            if field == "title":
                self.title += " " + data
            elif field == "description":
                self.description += " " + data
            elif field == "location":
                self.location += " " + data
