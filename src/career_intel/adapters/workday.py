"""Bounded public Workday job-search adapter.

Workday's public careers contract differs from the existing GET-only providers:
the lightweight search index is a narrowly scoped JSON POST, while individual
public job details are JSON GETs.  This module keeps that exception isolated to
one registry-verified tenant, site, host, and path family.
"""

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
from datetime import date
from typing import Any, Protocol
from urllib.parse import quote, urlparse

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

WORKDAY_ROOT_DOMAIN = "myworkdayjobs.com"
WORKDAY_TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
WORKDAY_SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
WORKDAY_HOST_RE = re.compile(
    r"^[a-z0-9][a-z0-9-]{0,62}\.wd[0-9]+\." + re.escape(WORKDAY_ROOT_DOMAIN) + r"$"
)
WORKDAY_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,511}$")
WORKDAY_POSTING_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,511}$")
WORKDAY_PAGE_SIZE = 20
WORKDAY_INDEX_LOOKAHEAD_MULTIPLIER = 4
WORKDAY_MIN_INDEX_LOOKAHEAD = 40
WORKDAY_MAX_TOTAL = 1_000_000
WORKDAY_MAX_SEARCH_BODY_BYTES = 1024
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


@dataclass(frozen=True)
class WorkdaySourceContract:
    """Exact public Workday source components verified in the registry."""

    host: str
    tenant: str
    site: str

    @property
    def board_url(self) -> str:
        return f"https://{self.host}/{quote(self.site, safe='')}"

    @property
    def search_url(self) -> str:
        return (
            f"https://{self.host}/wday/cxs/{quote(self.tenant, safe='')}/"
            f"{quote(self.site, safe='')}/jobs"
        )

    def detail_api_url(self, external_path: str) -> str:
        path = validate_workday_external_path(external_path)
        return (
            f"https://{self.host}/wday/cxs/{quote(self.tenant, safe='')}/"
            f"{quote(self.site, safe='')}{path}"
        )

    def canonical_job_url(self, external_path: str) -> str:
        path = validate_workday_external_path(external_path)
        return f"https://{self.host}/{quote(self.site, safe='')}{path}"


class WorkdayJsonTransport(Protocol):
    """Transport boundary needed by the Workday public source only."""

    def post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object: ...

    def get_json(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object: ...


class UrlLibWorkdayTransport:
    """No-cookie Workday JSON transport for one exact public source contract."""

    def __init__(
        self,
        contract: WorkdaySourceContract,
        opener: Any | None = None,
    ):
        self.contract = contract
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(),
            RejectWorkdayRedirectHandler(),
        )

    def post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object:
        validate_workday_search_url(url, self.contract)
        normalized_payload = validate_workday_search_payload(payload)
        safe_headers = _validated_request_headers(headers, include_content_type=True)
        encoded = json.dumps(
            normalized_payload,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(encoded) > WORKDAY_MAX_SEARCH_BODY_BYTES:
            raise DiscoveryProviderError(
                "Workday search request exceeded its fixed body-size boundary."
            )
        request = urllib.request.Request(
            url,
            data=encoded,
            headers=safe_headers,
            method="POST",
        )
        return self._open_json(
            request,
            timeout_seconds=timeout_seconds,
            max_response_bytes=max_response_bytes,
            expected_url=url,
            request_kind="search",
        )

    def get_json(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object:
        validate_workday_detail_api_url(url, self.contract)
        request = urllib.request.Request(
            url,
            headers=_validated_request_headers(headers, include_content_type=False),
            method="GET",
        )
        return self._open_json(
            request,
            timeout_seconds=timeout_seconds,
            max_response_bytes=max_response_bytes,
            expected_url=url,
            request_kind="detail",
        )

    def _open_json(
        self,
        request: urllib.request.Request,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        expected_url: str,
        request_kind: str,
    ) -> object:
        try:
            with self.opener.open(request, timeout=timeout_seconds) as response:
                final_url = str(response.geturl())
                if final_url != expected_url:
                    raise DiscoveryProviderError(
                        "Workday redirected outside the fixed public request contract."
                    )
                if request_kind == "search":
                    validate_workday_search_url(final_url, self.contract)
                else:
                    validate_workday_detail_api_url(final_url, self.contract)
                content_type = response.headers.get_content_type()
                if "json" not in str(content_type or "").casefold():
                    raise DiscoveryProviderError(
                        "Workday returned an unsupported content type."
                    )
                raw = response.read(max_response_bytes + 1)
        except urllib.error.HTTPError as exc:
            _raise_workday_http_error(exc)
        except TimeoutError as exc:
            raise DiscoveryProviderError(
                "Network timeout while contacting Workday."
            ) from exc
        except socket.timeout as exc:
            raise DiscoveryProviderError(
                "Network timeout while contacting Workday."
            ) from exc
        except ssl.SSLError as exc:
            raise DiscoveryProviderError(
                "TLS failure while contacting Workday."
            ) from exc
        except urllib.error.URLError as exc:
            raise DiscoveryProviderError(
                "Network failure while contacting Workday."
            ) from exc

        if len(raw) > max_response_bytes:
            raise DiscoveryProviderError(
                "Workday response exceeded the configured size limit."
            )
        if not raw:
            raise DiscoveryProviderError("Workday returned an empty response.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DiscoveryProviderError(
                "Workday response was not valid UTF-8."
            ) from exc
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise DiscoveryProviderError("Workday returned malformed JSON.") from exc


class RejectWorkdayRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject every redirect before urllib can issue a second request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DiscoveryProviderError(
            "Workday redirects are not permitted by the public search contract."
        )


class WorkdayPostingsAdapter:
    provider_name = "workday"
    adapter_version = "1"

    def __init__(self, transport: WorkdayJsonTransport):
        self.transport = transport

    def discover(
        self,
        source: CompanyCareerSource,
        options: DiscoveryOptions,
    ) -> DiscoveryRunResult:
        contract = workday_source_contract(source)
        headers = {
            "Accept": "application/json",
            "User-Agent": ADAPTER_USER_AGENT,
        }
        warnings: list[str] = []
        indexed: list[Mapping[str, Any]] = []
        seen_paths: set[str] = set()
        fetched_count = 0
        coverage_blocked_by_record = False
        index_complete = False
        unstable_total = False
        expected_total: int | None = None
        lookahead = min(
            options.max_pages * WORKDAY_PAGE_SIZE,
            max(
                WORKDAY_MIN_INDEX_LOOKAHEAD,
                options.max_results * WORKDAY_INDEX_LOOKAHEAD_MULTIPLIER,
            ),
        )

        for page_index in range(options.max_pages):
            if len(indexed) >= lookahead:
                break
            offset = page_index * WORKDAY_PAGE_SIZE
            limit = min(WORKDAY_PAGE_SIZE, lookahead - len(indexed))
            payload = {
                "appliedFacets": {},
                "limit": limit,
                "offset": offset,
                "searchText": "",
            }
            raw_payload = self.transport.post_json(
                contract.search_url,
                payload,
                timeout_seconds=options.timeout_seconds,
                max_response_bytes=options.max_response_bytes,
                headers=headers,
            )
            reported_total, postings = _workday_search_page(
                raw_payload,
                expected_limit=limit,
                expected_offset=offset,
            )
            if expected_total is None and reported_total is not None:
                expected_total = reported_total
            elif (
                reported_total is not None
                and expected_total is not None
                and reported_total != expected_total
            ):
                unstable_total = True
                expected_total = max(expected_total, reported_total)
            fetched_count += len(postings)
            if not postings:
                index_complete = expected_total is not None and offset >= expected_total
                if not index_complete:
                    warnings.append(
                        "Workday returned an empty page before the reported total."
                    )
                    coverage_blocked_by_record = True
                break

            for raw in postings:
                try:
                    path = validate_workday_external_path(raw.get("externalPath"))
                    posting_id = workday_posting_id_from_path(path)
                    title = _bounded_text(raw.get("title"), FIELD_LIMIT)
                except DiscoveryProviderError as exc:
                    warnings.append(str(exc))
                    coverage_blocked_by_record = True
                    continue
                if not title:
                    warnings.append(
                        f"Skipped Workday posting {posting_id} because it had no title."
                    )
                    coverage_blocked_by_record = True
                    continue
                if path in seen_paths:
                    warnings.append(
                        f"Skipped duplicate Workday posting identity: {posting_id}"
                    )
                    coverage_blocked_by_record = True
                    continue
                seen_paths.add(path)
                indexed.append(raw)

            if expected_total is not None and offset + len(postings) >= expected_total:
                index_complete = True
                break
            if len(postings) < limit:
                warnings.append(
                    "Workday returned a short page before the reported total."
                )
                coverage_blocked_by_record = True
                break

        total = expected_total or 0
        stopped_at_lookahead = not index_complete and total > len(indexed)
        if stopped_at_lookahead:
            warnings.append(
                "Stopped after the bounded Workday index lookahead; more postings "
                "may exist."
            )
        if unstable_total:
            warnings.append(
                "Workday's reported total changed during pagination; coverage is incomplete."
            )

        prioritized = _prioritize_workday_index(indexed, source)
        selected = prioritized[: options.max_results]
        stopped_at_max_results = len(indexed) > len(selected) or total > len(selected)
        retrieved_at = _now_iso()
        candidates: list[DiscoveryCandidate] = []
        detail_errors = False

        for index_record in selected:
            external_path = validate_workday_external_path(
                index_record.get("externalPath")
            )
            posting_id = workday_posting_id_from_path(external_path)
            try:
                detail_payload = self.transport.get_json(
                    contract.detail_api_url(external_path),
                    timeout_seconds=options.timeout_seconds,
                    max_response_bytes=options.max_response_bytes,
                    headers=headers,
                )
                candidate, candidate_warnings = normalize_workday_posting(
                    detail_payload,
                    index_record,
                    source,
                    contract=contract,
                    external_path=external_path,
                    retrieved_at=retrieved_at,
                )
            except DiscoveryProviderError as exc:
                warnings.append(f"Could not use Workday posting {posting_id}: {exc}")
                detail_errors = True
                continue
            warnings.extend(candidate_warnings)
            candidates.append(candidate)

        if stopped_at_max_results:
            warnings.append(
                "Stopped at configured max-results; more Workday postings may exist."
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
            provider="Workday",
            mode="dry-run" if options.dry_run else "write",
            fetched_count=fetched_count,
            normalized_count=len(candidates),
            warnings=warnings,
            candidates=candidates,
            coverage=DiscoveryCoverage.from_legacy(coverage_complete, coverage_reason),
        )


def workday_source_contract(source: CompanyCareerSource) -> WorkdaySourceContract:
    """Derive an exact Workday contract from approved registry fields."""
    if str(source.discovery_provider or "").strip().casefold() != "workday":
        raise DiscoveryProviderError("Workday source provider is not workday.")
    tenant = validate_workday_tenant(source.source_identifier)
    evidence = str(source.provider_evidence_url or "").strip()
    try:
        parsed = urlparse(evidence)
        port = parsed.port
    except ValueError as exc:
        raise DiscoveryProviderError(
            "Workday provider evidence URL contains an invalid port."
        ) from exc
    host = (parsed.hostname or "").casefold()
    if parsed.scheme != "https":
        raise DiscoveryProviderError("Workday provider evidence URL must use HTTPS.")
    if (
        not host
        or not WORKDAY_HOST_RE.fullmatch(host)
        or not host.endswith(f".{WORKDAY_ROOT_DOMAIN}")
    ):
        raise DiscoveryProviderError(
            "Workday provider evidence host is not a verified tenant host."
        )
    if parsed.username or parsed.password:
        raise DiscoveryProviderError(
            "Workday provider evidence URL must not contain credentials."
        )
    if parsed.query or parsed.fragment:
        raise DiscoveryProviderError(
            "Workday provider evidence URL must not contain a query or fragment."
        )
    if port not in {None, 443}:
        raise DiscoveryProviderError(
            "Workday provider evidence URL must not use an arbitrary port."
        )
    path_parts = [part for part in parsed.path.split("/") if part]
    if len(path_parts) != 1:
        raise DiscoveryProviderError(
            "Workday provider evidence URL must identify exactly one public site."
        )
    site = validate_workday_site(path_parts[0])
    if parsed.path not in {f"/{site}", f"/{site}/"}:
        raise DiscoveryProviderError(
            "Workday provider evidence URL contains an ambiguous site path."
        )
    if host.split(".", 1)[0] != tenant.casefold():
        raise DiscoveryProviderError(
            "Workday tenant does not match the verified tenant host."
        )
    return WorkdaySourceContract(host=host, tenant=tenant, site=site)


def validate_workday_tenant(value: Any) -> str:
    tenant = str(value or "").strip()
    if not tenant or not WORKDAY_TENANT_RE.fullmatch(tenant):
        raise DiscoveryProviderError("Invalid Workday tenant identifier.")
    _reject_path_confusion(tenant, label="tenant identifier")
    return tenant


def validate_workday_site(value: Any) -> str:
    site = str(value or "").strip()
    if not site or not WORKDAY_SITE_RE.fullmatch(site):
        raise DiscoveryProviderError("Invalid Workday site identifier.")
    _reject_path_confusion(site, label="site identifier")
    return site


def validate_workday_external_path(value: Any) -> str:
    path = str(value or "").strip()
    parsed = urlparse(path)
    if (
        not path.startswith("/job/")
        or parsed.scheme
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or parsed.params
        or "\\" in path
        or "%2f" in path.casefold()
        or "%5c" in path.casefold()
    ):
        raise DiscoveryProviderError("Invalid Workday external job path.")
    parts = [part for part in parsed.path.split("/") if part]
    if (
        len(parts) < 3
        or parts[0] != "job"
        or parsed.path != f"/{'/'.join(parts)}"
        or any(
            part in {".", ".."} or not WORKDAY_PATH_SEGMENT_RE.fullmatch(part)
            for part in parts[1:]
        )
    ):
        raise DiscoveryProviderError("Invalid Workday external job path.")
    posting_id = parts[-1]
    if not WORKDAY_POSTING_ID_RE.fullmatch(posting_id):
        raise DiscoveryProviderError("Invalid Workday posting identity.")
    return parsed.path


def workday_posting_id_from_path(external_path: str) -> str:
    path = validate_workday_external_path(external_path)
    return path.rstrip("/").rsplit("/", 1)[-1]


def validate_workday_search_url(
    url: str,
    contract: WorkdaySourceContract,
) -> None:
    _validate_exact_workday_url(url, expected=contract.search_url, label="search")


def validate_workday_detail_api_url(
    url: str,
    contract: WorkdaySourceContract,
) -> None:
    text = str(url or "").strip()
    prefix = (
        f"https://{contract.host}/wday/cxs/{quote(contract.tenant, safe='')}/"
        f"{quote(contract.site, safe='')}/job/"
    )
    if not text.startswith(prefix):
        raise DiscoveryProviderError(
            "Workday detail URL is outside the fixed public request contract."
        )
    parsed = _validated_https_url(text, expected_host=contract.host, label="detail")
    api_prefix = f"/wday/cxs/{contract.tenant}/{contract.site}"
    external_path = parsed.path[len(api_prefix) :]
    validate_workday_external_path(external_path)
    if text != f"https://{contract.host}{parsed.path}":
        raise DiscoveryProviderError(
            "Workday detail URL is outside the fixed public request contract."
        )


def validate_workday_search_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise DiscoveryProviderError("Workday search payload must be a JSON object.")
    if set(payload) != {"appliedFacets", "limit", "offset", "searchText"}:
        raise DiscoveryProviderError(
            "Workday search payload is outside the fixed public contract."
        )
    if payload.get("appliedFacets") != {}:
        raise DiscoveryProviderError(
            "Workday search facets are not permitted by this adapter."
        )
    if payload.get("searchText") != "":
        raise DiscoveryProviderError(
            "Workday search text must remain the fixed empty public query."
        )
    limit = _whole_number(payload.get("limit"), label="search limit")
    offset = _whole_number(payload.get("offset"), label="search offset")
    if not 1 <= limit <= WORKDAY_PAGE_SIZE:
        raise DiscoveryProviderError(
            f"Workday search limit must be between 1 and {WORKDAY_PAGE_SIZE}."
        )
    if offset % WORKDAY_PAGE_SIZE:
        raise DiscoveryProviderError(
            "Workday search offset must align to the fixed page size."
        )
    if offset > WORKDAY_PAGE_SIZE * 20:
        raise DiscoveryProviderError(
            "Workday search offset exceeds the pagination boundary."
        )
    return {
        "appliedFacets": {},
        "limit": limit,
        "offset": offset,
        "searchText": "",
    }


def normalize_workday_posting(
    raw: Any,
    index_record: Mapping[str, Any],
    source: CompanyCareerSource,
    *,
    contract: WorkdaySourceContract,
    external_path: str,
    retrieved_at: str,
) -> tuple[DiscoveryCandidate, list[str]]:
    if not isinstance(raw, Mapping):
        raise DiscoveryProviderError("Workday detail response must be a JSON object.")
    if raw.get("userAuthenticated") is not False:
        raise DiscoveryProviderError(
            "Workday detail response is not the verified unauthenticated contract."
        )
    info = raw.get("jobPostingInfo")
    if not isinstance(info, Mapping):
        raise DiscoveryProviderError("Workday detail response requires jobPostingInfo.")
    posting_id = workday_posting_id_from_path(external_path)
    detail_posting_id = _bounded_text(info.get("jobPostingId"), FIELD_LIMIT)
    if detail_posting_id != posting_id:
        raise DiscoveryProviderError(
            "Workday detail posting identity does not match the search index."
        )
    if info.get("posted") is not True:
        raise DiscoveryProviderError(
            "Workday detail does not identify a currently posted public job."
        )
    site_id = _bounded_text(info.get("jobPostingSiteId"), FIELD_LIMIT)
    if site_id != contract.site:
        raise DiscoveryProviderError(
            "Workday detail site does not match the verified public site."
        )
    title = _bounded_text(info.get("title"), FIELD_LIMIT)
    index_title = _bounded_text(index_record.get("title"), FIELD_LIMIT)
    if not title or not index_title or _norm(title) != _norm(index_title):
        raise DiscoveryProviderError(
            "Workday detail title does not match the search index."
        )

    canonical_url = validated_workday_job_url(
        info.get("externalUrl"),
        contract=contract,
        external_path=external_path,
    )
    if not canonical_url:
        raise DiscoveryProviderError(
            "Workday detail external URL is outside the verified public job path."
        )

    warnings: list[str] = []
    description, truncated = workday_public_content(info.get("jobDescription"))
    if truncated:
        warnings.append(f"Public content truncated for Workday posting {posting_id}.")
    location = _bounded_text(info.get("location"), FIELD_LIMIT)
    index_location = _bounded_text(index_record.get("locationsText"), FIELD_LIMIT)
    if not location:
        location = index_location or "Unknown"
    start_date = _valid_source_date(info.get("startDate"))
    if info.get("startDate") and not start_date:
        warnings.append(f"Ignored invalid Workday startDate for posting {posting_id}.")
    requisition_id = _bounded_text(info.get("jobReqId"), FIELD_LIMIT)
    posted_on = _bounded_text(info.get("postedOn"), FIELD_LIMIT)
    time_type = _bounded_text(info.get("timeType"), FIELD_LIMIT)
    organization = ""
    hiring_organization = raw.get("hiringOrganization")
    if isinstance(hiring_organization, Mapping):
        organization = _bounded_text(hiring_organization.get("name"), FIELD_LIMIT)

    candidate = DiscoveryCandidate(
        candidate_id=workday_candidate_id(contract, posting_id),
        source_external_id=posting_id,
        source_name=f"Workday/{contract.tenant}/{contract.site}",
        source_type="structured_public_api",
        lead_source_name=f"{source.canonical_company_name} / Workday",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / Workday",
        canonical_source_url=canonical_url,
        adapter_name="workday_postings",
        adapter_version=WorkdayPostingsAdapter.adapter_version,
        discovered_at=retrieved_at,
        source_updated_at=start_date,
        retrieved_at=retrieved_at,
        source_policy=source.source_policy_status,
        title=title,
        company=source.canonical_company_name,
        location=location or "Unknown",
        work_model=workday_work_model(location, description),
        opportunity_type=workday_opportunity_type(time_type),
        short_excerpt=_truncate(description, SHORT_EXCERPT_LIMIT)[0],
        public_content=description,
        public_content_available=bool(description),
        conflict_review_status="needs review",
        created_at=retrieved_at,
        updated_at=retrieved_at,
    )
    candidate.extra_fields.update(
        {
            "workday_tenant": contract.tenant,
            "workday_site": contract.site,
            "workday_host": contract.host,
            "workday_external_path": external_path,
            "workday_posting_id": posting_id,
            "workday_requisition_id": requisition_id,
            "workday_posted_on": posted_on,
            "workday_start_date": start_date,
            "workday_time_type": time_type,
            "workday_hiring_organization": organization,
        }
    )

    validation = validate_candidate(candidate)
    for issue in validation.issues:
        if issue.severity == "error":
            raise DiscoveryProviderError(
                f"Workday posting {posting_id} normalized to an invalid candidate: "
                f"{issue.code}"
            )
    return candidate, warnings


def validated_workday_job_url(
    value: Any,
    *,
    contract: WorkdaySourceContract,
    external_path: str,
) -> str:
    text = str(value or "").strip()
    expected = contract.canonical_job_url(external_path)
    try:
        _validated_https_url(text, expected_host=contract.host, label="job")
    except DiscoveryProviderError:
        return ""
    return text if text == expected else ""


def workday_candidate_id(
    contract: WorkdaySourceContract,
    posting_id: str,
) -> str:
    basis = (
        f"workday:{contract.host}:{contract.tenant}:{contract.site}:" f"{posting_id}"
    )
    return f"cand-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:16]}"


def workday_public_content(value: Any) -> tuple[str, bool]:
    text = _html_to_text(value)
    return _truncate(text, PUBLIC_CONTENT_LIMIT)


def workday_work_model(location: str, description: str) -> str:
    location_text = _norm(location)
    description_text = _norm(description)
    if re.search(r"^remote(?:\s*$|\s*[-(/,;])", location_text) or re.search(
        r"(?:^|[,;/])\s*remote\s*$", location_text
    ):
        return "Remote"
    if re.search(r"\bhybrid\b", location_text):
        return "Hybrid"
    if re.search(r"\bon[ -]?site\b", location_text):
        return "Onsite"
    if re.search(
        r"\bhybrid(?:\s+(?:work|schedule|position|role))?\b", description_text
    ):
        return "Hybrid"
    remote_evidence = re.search(
        r"\b(?:(?:fully|100\s*%)\s+remote|remote\s+"
        r"(?:work|role|position|eligible|option)|work\s+remotely)\b",
        description_text,
    )
    onsite_evidence = re.search(
        r"\b(?:100\s*%\s*)?on[ -]?site\b",
        description_text,
    )
    if bool(remote_evidence) != bool(onsite_evidence):
        return "Remote" if remote_evidence else "Onsite"
    return "Unknown"


def workday_opportunity_type(time_type: str) -> str:
    text = _norm(time_type)
    if text in {"full time", "part time"}:
        return "W-2 job"
    return "unknown"


def _workday_search_page(
    raw: Any,
    *,
    expected_limit: int,
    expected_offset: int,
) -> tuple[int | None, list[Mapping[str, Any]]]:
    if not isinstance(raw, Mapping):
        raise DiscoveryProviderError("Workday search response must be a JSON object.")
    total = _whole_number(raw.get("total"), label="reported total")
    if total > WORKDAY_MAX_TOTAL:
        raise DiscoveryProviderError(
            "Workday reported total exceeds the adapter boundary."
        )
    postings_raw = raw.get("jobPostings")
    if not isinstance(postings_raw, list):
        raise DiscoveryProviderError(
            "Workday search response requires a jobPostings list."
        )
    if len(postings_raw) > expected_limit:
        raise DiscoveryProviderError(
            "Workday returned more postings than the requested page limit."
        )
    if expected_offset == 0 and total == 0 and postings_raw:
        raise DiscoveryProviderError(
            "Workday returned first-page postings with a zero reported total."
        )
    postings: list[Mapping[str, Any]] = []
    for item in postings_raw:
        if not isinstance(item, Mapping):
            raise DiscoveryProviderError(
                "Workday jobPostings entries must be JSON objects."
            )
        postings.append(item)
    # Both verified public tenants report the total on page zero, then use
    # ``total: 0`` as a sentinel on later nonempty pages. Preserve the first
    # verified total rather than treating that narrow provider behavior as a
    # changed or empty board.
    reported_total = None if expected_offset > 0 and total == 0 and postings else total
    return reported_total, postings


def _prioritize_workday_index(
    indexed: list[Mapping[str, Any]],
    source: CompanyCareerSource,
) -> list[Mapping[str, Any]]:
    both: list[Mapping[str, Any]] = []
    domain_only: list[Mapping[str, Any]] = []
    location_only: list[Mapping[str, Any]] = []
    fallback: list[Mapping[str, Any]] = []
    for raw in indexed:
        domain_match = _matches_source_hint(
            _search_text(raw.get("title")),
            source.domain_filters,
        )
        location_match = _matches_location_hint(
            _search_text(raw.get("locationsText")),
            source.location_filters,
        )
        if domain_match and location_match:
            both.append(raw)
        elif domain_match:
            domain_only.append(raw)
        elif location_match:
            location_only.append(raw)
        else:
            fallback.append(raw)
    return [*both, *_interleave(domain_only, location_only), *fallback]


def _matches_location_hint(evidence: str, hints: list[str]) -> bool:
    for hint in hints:
        normalized = _search_text(hint)
        for variant in LOCATION_HINT_ALIASES.get(normalized, (normalized,)):
            if variant and _term_in_search_text(variant, evidence):
                return True
    return False


def _validated_request_headers(
    headers: Mapping[str, str],
    *,
    include_content_type: bool,
) -> dict[str, str]:
    if not isinstance(headers, Mapping):
        raise DiscoveryProviderError("Workday request headers must be a mapping.")
    allowed = {"accept", "user-agent"}
    normalized: dict[str, str] = {}
    for key, value in headers.items():
        name = str(key or "").strip()
        lowered = name.casefold()
        if lowered not in allowed:
            raise DiscoveryProviderError(
                "Workday request headers are outside the fixed public contract."
            )
        normalized[name] = str(value)
    if not any(key.casefold() == "accept" for key in normalized):
        normalized["Accept"] = "application/json"
    if include_content_type:
        normalized["Content-Type"] = "application/json"
    return normalized


def _validate_exact_workday_url(url: str, *, expected: str, label: str) -> None:
    text = str(url or "").strip()
    contract_host = urlparse(expected).hostname or ""
    _validated_https_url(text, expected_host=contract_host, label=label)
    if text != expected:
        raise DiscoveryProviderError(
            f"Workday {label} URL is outside the fixed public request contract."
        )


def _validated_https_url(
    value: str,
    *,
    expected_host: str,
    label: str,
):
    try:
        parsed = urlparse(str(value or "").strip())
        port = parsed.port
    except ValueError as exc:
        raise DiscoveryProviderError(
            f"Workday {label} URL contains an invalid port."
        ) from exc
    host = (parsed.hostname or "").casefold()
    if parsed.scheme != "https":
        raise DiscoveryProviderError(f"Workday {label} URL must use HTTPS.")
    if host != expected_host.casefold():
        raise DiscoveryProviderError(
            f"Workday {label} URL host does not match the verified tenant."
        )
    if parsed.username or parsed.password:
        raise DiscoveryProviderError(
            f"Workday {label} URL must not contain credentials."
        )
    if parsed.query or parsed.fragment:
        raise DiscoveryProviderError(
            f"Workday {label} URL must not contain a query or fragment."
        )
    if port not in {None, 443}:
        raise DiscoveryProviderError(
            f"Workday {label} URL must not use an arbitrary port."
        )
    if (
        "\\" in parsed.path
        or "%2f" in parsed.path.casefold()
        or "%5c" in parsed.path.casefold()
        or any(part in {".", ".."} for part in parsed.path.split("/"))
    ):
        raise DiscoveryProviderError(f"Workday {label} URL contains an unsafe path.")
    return parsed


def _raise_workday_http_error(exc: urllib.error.HTTPError) -> None:
    if 300 <= exc.code < 400:
        raise DiscoveryProviderError(
            "Workday redirects are not permitted by the public search contract."
        ) from exc
    if exc.code == 429:
        raise DiscoveryProviderError("Workday rate limit (HTTP 429).") from exc
    if 400 <= exc.code < 500:
        raise DiscoveryProviderError(f"Workday client error: HTTP {exc.code}") from exc
    if exc.code >= 500:
        raise DiscoveryProviderError(f"Workday server error: HTTP {exc.code}") from exc
    raise DiscoveryProviderError(f"Workday HTTP error: HTTP {exc.code}") from exc


def _reject_path_confusion(value: str, *, label: str) -> None:
    lowered = value.casefold()
    if (
        "/" in value
        or "\\" in value
        or "%2f" in lowered
        or "%5c" in lowered
        or ".." in value
    ):
        raise DiscoveryProviderError(f"Invalid Workday {label}.")


def _whole_number(value: Any, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DiscoveryProviderError(
            f"Workday {label} must be a non-negative whole number."
        )
    return value


def _valid_source_date(value: Any) -> str:
    text = _bounded_text(value, FIELD_LIMIT)
    if not text:
        return ""
    try:
        date.fromisoformat(text)
    except ValueError:
        return ""
    return text


def _html_to_text(value: Any) -> str:
    text = str(value or "")
    text = re.sub(
        r"</?(?:p|div|li|ul|ol|br|h[1-6]|section|article|table|tr|td|th)[^>]*>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return _collapse_text(html.unescape(text))


def _bounded_text(value: Any, limit: int) -> str:
    text = _collapse_text(str(value)) if value is not None else ""
    return text[:limit]


def _collapse_text(value: str) -> str:
    lines = []
    for raw_line in str(value or "").replace("\r", "\n").split("\n"):
        line = " ".join(raw_line.split())
        if line:
            lines.append(line)
    return "\n".join(lines)


