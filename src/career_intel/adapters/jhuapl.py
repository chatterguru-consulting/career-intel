"""Bounded, GET-only adapter for the approved Johns Hopkins APL API."""

from __future__ import annotations

import hashlib
import html
import json
import re
import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlparse

from ..company_sources import CompanyCareerSource
from ..discovery import DiscoveryCandidate, validate_candidate
from .base import (
    ADAPTER_USER_AGENT,
    DiscoveryCoverage,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
)

HOST = "careers.jhuapl.edu"
IDENTIFIER = "jhuapl"
INDEX_PATH = "/api/jobs"
DETAIL_RE = re.compile(r"^/api/jobs/([0-9]{1,20})/en-us$")


@dataclass(frozen=True)
class JhuaplSourceContract:
    host: str = HOST

    def index_url(self, page: int) -> str:
        if not isinstance(page, int) or page < 1:
            raise DiscoveryProviderError("JHU APL page must be positive.")
        return f"https://{self.host}{INDEX_PATH}?page={page}&limit=10"

    def detail_url(self, req_id: str) -> str:
        return f"https://{self.host}/api/jobs/{_id(req_id)}/en-us"

    def public_url(self, req_id: str) -> str:
        return f"https://{self.host}/jobs/{_id(req_id)}"


class JhuaplJsonTransport(Protocol):
    def get_json(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object: ...


class UrlLibJhuaplTransport:
    def __init__(self, contract: JhuaplSourceContract, opener: Any | None = None):
        self.contract = contract
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(),
            _RejectRedirect(),
        )

    def get_json(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object:
        validate_jhuapl_request_url(url, self.contract)
        if set(headers) - {"Accept", "User-Agent"}:
            raise DiscoveryProviderError(
                "JHU APL request headers are outside the contract."
            )
        try:
            with self.opener.open(
                urllib.request.Request(url, headers=dict(headers), method="GET"),
                timeout=timeout_seconds,
            ) as response:
                if (
                    str(response.geturl()) != url
                    or "json"
                    not in str(response.headers.get_content_type() or "").casefold()
                ):
                    raise DiscoveryProviderError(
                        "JHU APL returned an unexpected response."
                    )
                raw = response.read(max_response_bytes + 1)
        except urllib.error.HTTPError as exc:
            raise DiscoveryProviderError(f"JHU APL HTTP error: {exc.code}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise DiscoveryProviderError(
                "Network timeout while contacting JHU APL."
            ) from exc
        except ssl.SSLError as exc:
            raise DiscoveryProviderError(
                "TLS failure while contacting JHU APL."
            ) from exc
        except urllib.error.URLError as exc:
            raise DiscoveryProviderError(
                "Network failure while contacting JHU APL."
            ) from exc
        if not raw or len(raw) > max_response_bytes:
            raise DiscoveryProviderError("JHU APL response was empty or oversized.")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise DiscoveryProviderError("JHU APL returned malformed JSON.") from exc


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DiscoveryProviderError("JHU APL redirects are not permitted.")


class JhuaplPostingsAdapter:
    provider_name = "jhuapl"
    adapter_version = "1"

    def __init__(self, transport: JhuaplJsonTransport):
        self.transport = transport

    def discover(
        self, source: CompanyCareerSource, options: DiscoveryOptions
    ) -> DiscoveryRunResult:
        contract = jhuapl_source_contract(source)
        headers = {"Accept": "application/json", "User-Agent": ADAPTER_USER_AGENT}
        warnings: list[str] = []
        index: list[Mapping[str, Any]] = []
        seen: set[str] = set()
        fetched = 0
        cause: str | None = None
        expected_total: int | None = None
        for page in range(1, options.max_pages + 1):
            jobs, observed_total = parse_jhuapl_index(
                self.transport.get_json(
                    contract.index_url(page),
                    timeout_seconds=options.timeout_seconds,
                    max_response_bytes=options.max_response_bytes,
                    headers=headers,
                )
            )
            fetched += len(jobs)
            if expected_total is None:
                expected_total = observed_total
            elif observed_total != expected_total:
                cause = "unstable_total"
                warnings.append("JHU APL listing total changed during discovery.")
            if not jobs:
                if len(seen) != expected_total:
                    cause = "unstable_total"
                    warnings.append(
                        "JHU APL empty-page closure did not reconcile with listing total."
                    )
                break
            for raw in jobs:
                try:
                    if not isinstance(raw, Mapping):
                        raise DiscoveryProviderError(
                            "JHU APL listing record must be an object."
                        )
                    identity = raw.get("data")
                    if not isinstance(identity, Mapping):
                        raise DiscoveryProviderError(
                            "JHU APL listing record requires data."
                        )
                    req_id = _id(identity.get("req_id"))
                    slug = _slug(identity.get("slug"))
                except DiscoveryProviderError:
                    cause = cause or "unusable_records"
                    warnings.append("Skipped malformed JHU APL listing record.")
                    continue
                if req_id in seen:
                    cause = cause or "unusable_records"
                    warnings.append(f"Skipped duplicate JHU APL request id: {req_id}")
                    continue
                seen.add(req_id)
                index.append({**raw, "req_id": req_id, "slug": slug})
            if len(index) > options.max_results:
                cause = "max_results"
                break
        else:
            cause = cause or "max_pages"
            warnings.append("Stopped at configured JHU APL page cap.")
        candidates: list[DiscoveryCandidate] = []
        detail_errors = False
        retrieved_at = _now()
        for record in index[: options.max_results]:
            try:
                candidates.append(
                    normalize_jhuapl_posting(
                        record,
                        self.transport.get_json(
                            contract.detail_url(record["req_id"]),
                            timeout_seconds=options.timeout_seconds,
                            max_response_bytes=options.max_response_bytes,
                            headers=headers,
                        ),
                        source,
                        contract,
                        retrieved_at,
                    )
                )
            except DiscoveryProviderError as exc:
                detail_errors = True
                warnings.append(
                    f"Could not use JHU APL posting {record['req_id']}: {exc}"
                )
        cause = cause or ("detail_errors" if detail_errors else "complete")
        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider="JHU APL",
            mode="dry-run" if options.dry_run else "write",
            fetched_count=fetched,
            normalized_count=len(candidates),
            warnings=warnings,
            candidates=candidates,
            coverage=DiscoveryCoverage.from_legacy(cause == "complete", cause),
        )


def jhuapl_source_contract(source: CompanyCareerSource) -> JhuaplSourceContract:
    if (
        source.discovery_provider,
        source.discovery_mode,
        source.source_policy_status,
        source.source_identifier,
    ) != ("jhuapl", "structured_api", "approved_structured_public", IDENTIFIER):
        raise DiscoveryProviderError(
            "JHU APL source must use the approved public contract."
        )
    p = urlparse(str(source.provider_evidence_url))
    o = urlparse(str(source.official_careers_url))
    if (
        p.scheme != "https"
        or p.hostname != HOST
        or p.path != INDEX_PATH
        or parse_qsl(p.query, keep_blank_values=True)
        != [("page", "1"), ("limit", "10")]
    ):
        raise DiscoveryProviderError(
            "JHU APL provider evidence must be the exact API URL."
        )
    if (
        o.scheme != "https"
        or o.hostname != HOST
        or o.path != "/"
        or o.query
        or o.fragment
        or source.careers_domain != HOST
    ):
        raise DiscoveryProviderError("JHU APL official careers URL is not approved.")
    return JhuaplSourceContract()


def validate_jhuapl_request_url(url: str, contract: JhuaplSourceContract) -> None:
    p = urlparse(str(url))
    if (
        p.scheme != "https"
        or p.hostname != contract.host
        or p.username
        or p.password
        or p.fragment
        or p.port not in (None, 443)
    ):
        raise DiscoveryProviderError(
            "JHU APL request URL is outside the approved host."
        )
    if p.path == INDEX_PATH:
        q = parse_qsl(p.query, keep_blank_values=True)
        if (
            len(q) != 2
            or q[1] != ("limit", "10")
            or q[0][0] != "page"
            or not q[0][1].isdigit()
            or int(q[0][1]) < 1
        ):
            raise DiscoveryProviderError(
                "JHU APL index requires a positive page and literal limit=10."
            )
    elif not DETAIL_RE.fullmatch(p.path) or p.query:
        raise DiscoveryProviderError(
            "JHU APL detail URL is outside the public contract."
        )


def parse_jhuapl_index(value: object) -> tuple[list[Mapping[str, Any]], int]:
    if not isinstance(value, Mapping) or not isinstance(value.get("jobs"), list):
        raise DiscoveryProviderError("JHU APL index response requires jobs[].")
    count, total = value.get("count"), value.get("totalCount")
    if (
        not isinstance(count, int)
        or not isinstance(total, int)
        or count < 0
        or total < 0
        or count != total
    ):
        raise DiscoveryProviderError(
            "JHU APL index response requires equal non-negative count and totalCount."
        )
    return value["jobs"], total


def normalize_jhuapl_posting(
    record: Mapping[str, Any],
    detail: object,
    source: CompanyCareerSource,
    contract: JhuaplSourceContract,
    retrieved_at: str,
) -> DiscoveryCandidate:
    if not isinstance(detail, Mapping):
        raise DiscoveryProviderError("JHU APL detail response must be an object.")
    identity = record.get("data") if isinstance(record.get("data"), Mapping) else record
    req_id = _id(record.get("req_id") or identity.get("req_id"))
    slug = _slug(record.get("slug") or identity.get("slug"))
    if (
        slug != req_id
        or _id(detail.get("req_id")) != req_id
        or _slug(detail.get("slug")) != req_id
    ):
        raise DiscoveryProviderError("JHU APL detail identity does not match listing.")
    title = _text(detail.get("title") or identity.get("title"))
    content = _html_text(detail.get("description"))
    if not title or not content:
        raise DiscoveryProviderError("JHU APL posting is missing title or description.")
    location = _location(detail) or _location(record.get("data")) or "Unknown"
    c = DiscoveryCandidate(
        candidate_id="cand-"
        + hashlib.sha256(f"jhuapl:{req_id}".encode()).hexdigest()[:16],
        source_external_id=req_id,
        source_name="JHU APL",
        source_type="public_career_page",
        lead_source_name=f"{source.canonical_company_name} / public API",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / public API",
        canonical_source_url=contract.public_url(req_id),
        adapter_name="jhuapl_postings",
        adapter_version="1",
        discovered_at=retrieved_at,
        source_updated_at="",
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location,
        work_model=_work(location, content),
        compensation_text=_salary(content),
        opportunity_type="W-2",
        short_excerpt=content[:500],
        public_content=content,
        public_content_available=True,
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    c.extra_fields.update(
        {
            "jhuapl_req_id": req_id,
            "jhuapl_slug": slug,
            "jhuapl_public_url": contract.public_url(req_id),
        }
    )
    if any(i.severity == "error" for i in validate_candidate(c).issues):
        raise DiscoveryProviderError(f"JHU APL posting {req_id} normalized invalidly.")
    return c


def _id(value: Any) -> str:
    value = str(value or "").strip()
    if not value.isdigit() or len(value) > 20:
        raise DiscoveryProviderError("JHU APL request id must be numeric.")
    return value


def _slug(value: Any) -> str:
    value = str(value or "").strip()
    if not value or len(value) > 512 or any(x in value for x in "/\\?#"):
        raise DiscoveryProviderError("JHU APL slug is invalid.")
    return value


def _text(value: Any, limit=2000) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()[:limit]


def _html_text(value: Any) -> str:
    value = re.sub(r"<[^>]*>", " ", str(value or ""))
    return _text(value, 200_000)


def _location(value: Any) -> str:
    if not isinstance(value, Mapping):
        return _text(value)
    for key in ("full_location", "short_location"):
        text = _text(value.get(key))
        if text:
            return text
    city, state = _text(value.get("city")), _text(value.get("state"))
    return ", ".join(item for item in (city, state) if item)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _salary(value: str) -> str:
    minimum = re.search(
        r"Minimum\s+Rate[^$]*\$[\d,]+(?:\.\d{2})?\s+Annually", value, re.IGNORECASE
    )
    maximum = re.search(
        r"Maximum\s+Rate[^$]*\$[\d,]+(?:\.\d{2})?\s+Annually", value, re.IGNORECASE
    )
    return " ; ".join(match.group(0) for match in (minimum, maximum) if match)


def _work(location: str, content: str) -> str:
    value = f"{location} {content}".casefold()
    if re.search(r"\btelework\s+(?:is\s+)?not\s+available\b", value):
        return "Onsite"
    if re.search(r"\b(?:occasional|part[- ]time)\s+telework\b", value):
        return "Hybrid"
    if re.search(r"\b(?:fully|100\s*%)\s+remote\b", value):
        return "Remote"
    if re.search(r"\bon[ -]?site\b", value):
        return "Onsite"
    return "Unknown"
