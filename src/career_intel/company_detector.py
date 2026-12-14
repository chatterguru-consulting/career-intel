"""Bounded 'Add any company' careers-URL and job-board detector (Slice E3.5).

Given an official employer careers URL, requires explicit user confirmation
before making any HTTP request, enforces strict SSRF, private-IP, and
aggregator-domain guardrails on the initial URL and every redirect hop (HTTPS on
port 443 only, connecting to the vetted address with no proxies), bounds
redirect count, HTML size and body download time, detects supported public job
boards, and produces a ``pending_review`` draft registry entry (never
auto-approved).
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse

from .company_directory import BLOCKED_AGGREGATOR_DOMAINS, STRUCTURED_ATS_PROVIDERS
from .directory_health import _build_opener as _build_pinned_opener

MAX_REDIRECT_HOPS = 5
MAX_HTML_BYTES = 256 * 1024
DEFAULT_TIMEOUT_SECONDS = 10
# Wall-clock budget for reading one response body, so a slow drip cannot hang the check.
MAX_BODY_READ_SECONDS = 20.0
_BODY_CHUNK_BYTES = 16 * 1024
USER_AGENT = "CareerIntelCompanyDetector/1.0 (+official-public-careers-check)"

_HTML_URL_RE = re.compile(
    r"""(?:href|src|action)\s*=\s*["']((?:https?:)?//[^"'<>\s]{4,400})["']""",
    re.IGNORECASE,
)
_GREENHOUSE_PATH_RE = re.compile(
    r"^(?:boards|job-boards|boards-api)\.greenhouse\.io$", re.IGNORECASE
)
_LEVER_HOST_RE = re.compile(r"^jobs\.(?:eu\.)?lever\.co$", re.IGNORECASE)
_ASHBY_HOST_RE = re.compile(r"^jobs\.ashbyhq\.com$", re.IGNORECASE)
_WORKDAY_HOST_RE = re.compile(r"^([a-z0-9-]+)\.wd(\d+)\.myworkdayjobs\.com$", re.IGNORECASE)
_ICIMS_HOST_RE = re.compile(r"^[a-z0-9.-]+\.icims\.com$", re.IGNORECASE)
_SUCCESSFACTORS_HOST_RE = re.compile(
    r"^[a-z0-9.-]+\.successfactors\.(?:com|eu)$", re.IGNORECASE
)
_SMARTRECRUITERS_HOST_RE = re.compile(r"^jobs\.smartrecruiters\.com$", re.IGNORECASE)

# Root domains of the job-board (ATS) providers the detector recognises. A host under
# one of these belongs to the provider and is shared by many employers, so it never
# identifies a single employer's careers domain.
KNOWN_ATS_ROOT_DOMAINS = frozenset(
    {
        "greenhouse.io",
        "lever.co",
        "ashbyhq.com",
        "myworkdayjobs.com",
        "icims.com",
        "successfactors.com",
        "successfactors.eu",
        "smartrecruiters.com",
    }
)

_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RESERVED_LOCAL_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home.arpa")
_NON_TOKEN_SEGMENTS = frozenset({"embed", "v1", "boards", "jobs", "careers", "en-us", "en"})


class CompanyDetectorError(RuntimeError):
    """Base error for careers-URL detection."""


class CompanyDetectorApprovalError(CompanyDetectorError):
    """Raised when network inspection is attempted without explicit confirmation."""


class CompanyDetectorPolicyError(CompanyDetectorError):
    """Raised when a URL violates scheme, SSRF, private-IP, or aggregator guardrails."""


@dataclass(frozen=True)
class HttpProbeResponse:
    """One single-hop HTTP response (without automatic redirect following)."""

    url: str
    status_code: int
    headers: Mapping[str, str]
    body_bytes: bytes = b""


@dataclass(frozen=True)
class DetectedCompanySource:
    """Pending-review draft registry entry produced by the company detector."""

    requested_url: str
    final_url: str
    canonical_company_name: str
    careers_domain: str
    discovery_provider: str
    source_identifier: str
    board_url: str
    has_supported_adapter: bool
    approval_status: str  # Always "pending_review" — never auto-approved
    redirect_chain: tuple[str, ...]
    evidence: tuple[str, ...]
    warnings: tuple[str, ...]

    def to_draft_registry_entry(self) -> dict[str, Any]:
        return {
            "company": self.canonical_company_name,
            "official_careers_url": self.final_url,
            "careers_domain": self.careers_domain,
            "discovery_provider": self.discovery_provider,
            "source_identifier": self.source_identifier,
            "board_url": self.board_url,
            "policy_status": "needs_review",
            "approval_status": self.approval_status,
            "has_supported_adapter": self.has_supported_adapter,
            "evidence": list(self.evidence),
            "warnings": list(self.warnings),
        }


def _normalize_host(host: str) -> str:
    """Return ``host`` as lowercase ASCII (IDNA), or "" when it is not a valid host name.

    IDNA encoding applies NFKC mapping, so look-alike forms such as full-width letters become
    the plain ASCII name before any aggregator, board or local-host check sees them.
    """
    raw = str(host or "").strip().rstrip(".")
    if not raw:
        return ""
    try:
        return str(ipaddress.ip_address(raw.split("%", 1)[0]))
    except ValueError:
        pass
    try:
        return raw.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return ""


def is_known_ats_host(host: str) -> bool:
    """True when ``host`` is a job-board provider's host rather than an employer's own domain."""
    norm = _normalize_host(host)
    return bool(norm) and any(
        norm == root or norm.endswith(f".{root}") for root in KNOWN_ATS_ROOT_DOMAINS
    )


def _is_blocked_aggregator(host: str) -> bool:
    norm = _normalize_host(host)
    for blocked in BLOCKED_AGGREGATOR_DOMAINS:
        if norm == blocked or norm.endswith(f".{blocked}"):
            return True
    return False


def _is_forbidden_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    # is_global also excludes shared (CGNAT), documentation, benchmarking and other
    # special-purpose ranges that the individual is_private/is_reserved flags miss.
    return not ip.is_global or ip.is_multicast


def _default_dns_resolver(hostname: str) -> Sequence[str]:
    infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    ordered: list[str] = []
    for info in infos:
        if info and info[4]:
            addr = str(info[4][0]).split("%", 1)[0]
            if addr not in ordered:
                ordered.append(addr)
    return ordered


def validate_careers_url(
    url: str,
    *,
    resolver: Callable[[str], Sequence[str]] | None = None,
    check_dns: bool = True,
) -> str:
    """Validate that a careers URL is a safe public employer HTTPS URL.

    Rejects non-HTTPS schemes, ports other than 443, credentials in URLs,
    localhost/internal hosts, non-global IP literals or DNS targets, and blocked
    job-aggregator domains. Returns the URL with its host lowercased and IDNA-encoded.
    """
    return _validate_and_resolve(url, resolver=resolver, check_dns=check_dns)[0]


def _validate_and_resolve(
    url: str,
    *,
    resolver: Callable[[str], Sequence[str]] | None = None,
    check_dns: bool = True,
) -> tuple[str, tuple[str, ...]]:
    """Validate ``url`` and return ``(normalized_url, vetted_addresses)``.

    The vetted addresses are what the default fetcher connects to, so a second DNS answer
    (rebinding) can never redirect the real request to a private address.
    """
    cleaned = str(url or "").strip()
    if not cleaned or any(ch in cleaned for ch in "\r\n\t\x00"):
        raise CompanyDetectorPolicyError("Careers URL must be a non-empty single-line URL.")
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise CompanyDetectorPolicyError(f"Careers URL is malformed: {exc}.") from exc
    if parsed.scheme.lower() != "https":
        raise CompanyDetectorPolicyError(
            f"Unsupported URL scheme {parsed.scheme!r}: only https:// is allowed."
        )
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise CompanyDetectorPolicyError("Careers URL must not contain embedded credentials.")
    if port not in (None, 443):
        raise CompanyDetectorPolicyError(f"Refusing non-standard port {port}: only 443 is allowed.")
    host = _normalize_host(parsed.hostname or "")
    if not host:
        raise CompanyDetectorPolicyError("Careers URL must include a valid hostname.")
    if host in {"localhost", "localhost.localdomain"} or any(
        host.endswith(suffix) for suffix in _RESERVED_LOCAL_SUFFIXES
    ):
        raise CompanyDetectorPolicyError(f"Refusing local/internal hostname: {host!r}.")
    if _is_blocked_aggregator(host):
        raise CompanyDetectorPolicyError(
            f"Refusing job aggregator domain {host!r}: provide the employer's official careers site."
        )

    # Reject raw IP literals that are private, loopback, link-local, etc.
    try:
        ipaddress.ip_address(host)
        is_literal_ip = True
    except ValueError:
        is_literal_ip = False

    addresses: list[str] = []
    if is_literal_ip:
        if _is_forbidden_ip(host):
            raise CompanyDetectorPolicyError(
                f"Refusing non-public IP address target: {host!r}."
            )
        addresses = [host]
    else:
        if "." not in host:
            raise CompanyDetectorPolicyError(
                f"Refusing unqualified single-label hostname: {host!r}."
            )
        if check_dns:
            resolve_fn = resolver or _default_dns_resolver
            try:
                resolved = list(resolve_fn(host))
            except (OSError, UnicodeError) as exc:
                raise CompanyDetectorError(f"Could not resolve hostname {host!r}: {exc}") from exc
            if not resolved:
                raise CompanyDetectorError(f"Hostname {host!r} resolved to no IP addresses.")
            for addr in resolved:
                bare = str(addr).split("%", 1)[0]
                if _is_forbidden_ip(bare):
                    raise CompanyDetectorPolicyError(
                        f"Refusing hostname {host!r} resolving to non-public IP {addr!r}."
                    )
                if bare not in addresses:
                    addresses.append(bare)

    netloc = f"[{host}]" if ":" in host else host
    normalized = urlunparse(
        ("https", netloc, parsed.path, parsed.params, parsed.query, parsed.fragment)
    )
    return normalized, tuple(addresses)


def _match_board_url(raw_url: str) -> tuple[str, str, str] | None:
    """Attempt to classify one URL into (provider, source_identifier, canonical_board_url)."""
    try:
        parsed = urlparse(str(raw_url or "").strip())
        raw_host = parsed.hostname or ""
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"https", "http"}:
        return None
    host = _normalize_host(raw_host)
    if not host or _is_blocked_aggregator(host):
        return None
    segments = [seg for seg in parsed.path.split("/") if seg]
    query = parse_qs(parsed.query)

    if _GREENHOUSE_PATH_RE.match(host):
        if "for" in query and query["for"]:
            token = query["for"][0].strip()
            if _SAFE_TOKEN_RE.match(token):
                return ("greenhouse", token, f"https://boards.greenhouse.io/{token}")
        if len(segments) >= 3 and segments[0].lower() == "v1" and segments[1].lower() == "boards":
            token = segments[2]
            if _SAFE_TOKEN_RE.match(token):
                return ("greenhouse", token, f"https://boards.greenhouse.io/{token}")
        if segments and segments[0].lower() not in _NON_TOKEN_SEGMENTS:
            token = segments[0]
            if _SAFE_TOKEN_RE.match(token):
                return ("greenhouse", token, f"https://boards.greenhouse.io/{token}")

    if _LEVER_HOST_RE.match(host) and segments:
        token = segments[0]
        if token.lower() not in _NON_TOKEN_SEGMENTS and _SAFE_TOKEN_RE.match(token):
            return ("lever", token, f"https://jobs.lever.co/{token}")

    if _ASHBY_HOST_RE.match(host) and segments:
        token = segments[0]
        if token.lower() not in _NON_TOKEN_SEGMENTS and _SAFE_TOKEN_RE.match(token):
            return ("ashby", token, f"https://jobs.ashbyhq.com/{token}")

    wd_match = _WORKDAY_HOST_RE.match(host)
    if wd_match:
        tenant = wd_match.group(1).lower()
        site = ""
        for seg in segments:
            if not re.match(r"^[a-z]{2}-[A-Z]{2}$", seg) and _SAFE_TOKEN_RE.match(seg):
                site = seg
                break
        ident = f"{tenant}:{site}" if site else tenant
        board = f"https://{host}/{site}" if site else f"https://{host}"
        return ("workday", ident, board)

    if _ICIMS_HOST_RE.match(host):
        return ("icims", host, f"https://{host}")

    if _SUCCESSFACTORS_HOST_RE.match(host):
        return ("successfactors", host, f"https://{host}")

    if _SMARTRECRUITERS_HOST_RE.match(host) and segments:
        token = segments[0]
        if token.lower() not in _NON_TOKEN_SEGMENTS and _SAFE_TOKEN_RE.match(token):
            return ("smartrecruiters", token, f"https://jobs.smartrecruiters.com/{token}")

    return None


def _infer_company_name(company_name: str, final_url: str, source_identifier: str) -> str:
    cleaned = " ".join(str(company_name or "").split()).strip()
    if cleaned:
        return cleaned
    if source_identifier and ":" not in source_identifier and "." not in source_identifier:
        return source_identifier.replace("-", " ").replace("_", " ").title()
    host = (urlparse(final_url).hostname or "").lower()
    for prefix in ("www.", "careers.", "jobs."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    stem = host.split(".")[0] if host else "Employer"
    return stem.replace("-", " ").replace("_", " ").title()


def _read_body_bounded(
    resp: Any,
    max_body_bytes: int,
    max_seconds: float = MAX_BODY_READ_SECONDS,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """Read at most ``max_body_bytes`` within a total wall-clock budget.

    ``read1`` returns after one socket read, so each call is bounded by the socket timeout and
    the deadline is checked between calls: a body dripped one byte at a time cannot keep the
    check running past ``max_seconds`` plus one socket timeout.
    """
    deadline = clock() + max_seconds
    reader = getattr(resp, "read1", None) or resp.read
    chunks: list[bytes] = []
    total = 0
    while total <= max_body_bytes:
        if clock() > deadline:
            raise CompanyDetectorError(
                f"Careers page body took longer than {max_seconds:g} seconds to download."
            )
        chunk = reader(min(_BODY_CHUNK_BYTES, max_body_bytes + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)[:max_body_bytes]


def _pinned_single_hop_fetch(
    url: str,
    pinned_addresses: Sequence[str],
    timeout_seconds: int,
    max_body_bytes: int,
) -> HttpProbeResponse:
    """Fetch one hop over HTTPS to an already vetted address, with no proxies or redirects."""
    if not pinned_addresses:
        raise CompanyDetectorPolicyError("Refusing to fetch a URL without vetted addresses.")
    opener = _build_pinned_opener(",".join(pinned_addresses))
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout_seconds) as resp:
            status = getattr(resp, "status", 200)
            headers = {k.lower(): v for k, v in resp.headers.items()}
            body = _read_body_bounded(resp, max_body_bytes)
            return HttpProbeResponse(url=url, status_code=int(status), headers=headers, body_bytes=body)
    except urllib.error.HTTPError as err:
        headers = {k.lower(): v for k, v in (err.headers.items() if err.headers else ())}
        err.close()
        return HttpProbeResponse(url=url, status_code=int(err.code), headers=headers, body_bytes=b"")


# Transport failures that become CompanyDetectorError instead of escaping raw.
_TRANSPORT_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError, ValueError)


def detect_company_careers_source(
    url: str,
    *,
    company_name: str = "",
    confirmed: bool = False,
    max_redirects: int = MAX_REDIRECT_HOPS,
    max_body_bytes: int = MAX_HTML_BYTES,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    fetcher: Callable[[str, int, int], HttpProbeResponse] | None = None,
    resolver: Callable[[str], Sequence[str]] | None = None,
) -> DetectedCompanySource:
    """Inspect an official careers URL after confirmation and draft a pending_review entry.

    Raises ``CompanyDetectorApprovalError`` and performs zero network I/O when
    ``confirmed`` is False. Validates SSRF, private-IP, and aggregator guardrails
    on the starting URL and on every redirect hop; every hop must be HTTPS on port 443,
    and the default fetcher connects only to the addresses vetted for that hop.
    """
    if confirmed is not True:
        raise CompanyDetectorApprovalError(
            "Explicit user confirmation (confirmed=True) is required before fetching a careers URL."
        )
    if max_redirects < 0 or max_redirects > 10:
        raise CompanyDetectorPolicyError("max_redirects must be between 0 and 10.")
    if max_body_bytes < 1024 or max_body_bytes > 1024 * 1024:
        raise CompanyDetectorPolicyError("max_body_bytes must be between 1 KiB and 1 MiB.")

    current_url, pinned = _validate_and_resolve(url, resolver=resolver, check_dns=True)

    redirect_chain: list[str] = [current_url]
    response: HttpProbeResponse | None = None
    warnings: list[str] = []

    for hop in range(max_redirects + 1):
        try:
            if fetcher is not None:
                response = fetcher(current_url, timeout_seconds, max_body_bytes)
            else:
                response = _pinned_single_hop_fetch(
                    current_url, pinned, timeout_seconds, max_body_bytes
                )
        except CompanyDetectorError:
            raise
        except _TRANSPORT_ERRORS as exc:
            raise CompanyDetectorError(
                f"Could not fetch careers URL {current_url!r}: {type(exc).__name__}: {exc}"
            ) from exc
        if response.status_code in {301, 302, 303, 307, 308}:
            headers_lower = {k.lower(): v for k, v in response.headers.items()}
            location = str(headers_lower.get("location", "")).strip()
            if not location:
                warnings.append(f"HTTP {response.status_code} response omitted Location header.")
                break
            if hop >= max_redirects:
                raise CompanyDetectorPolicyError(
                    f"Exceeded maximum redirect limit ({max_redirects} hops)."
                )
            # Every hop is re-validated (https, port 443, public address) and re-pinned.
            next_url, pinned = _validate_and_resolve(
                urljoin(current_url, location), resolver=resolver, check_dns=True
            )
            redirect_chain.append(next_url)
            current_url = next_url
            continue
        break

    assert response is not None
    final_url = current_url
    html_text = response.body_bytes[:max_body_bytes].decode("utf-8", errors="replace")

    if response.status_code >= 400:
        warnings.append(
            f"Careers URL returned HTTP {response.status_code}; verify manually before approval."
        )

    evidence: list[str] = []
    detected: tuple[str, str, str] | None = None

    # 1. Check final URL and redirect chain directly.
    for candidate_url in reversed(redirect_chain):
        match = _match_board_url(candidate_url)
        if match is not None:
            detected = match
            evidence.append(f"Matched {match[0]} board directly from careers URL ({candidate_url}).")
            break

    # 2. If still unmatched, scan extracted links/iframes in bounded HTML.
    if detected is None and html_text:
        for raw_found in _HTML_URL_RE.findall(html_text):
            # Resolve protocol-relative "//host/..." links against the page URL.
            found_url = urljoin(final_url, raw_found)
            match = _match_board_url(found_url)
            if match is not None:
                detected = match
                evidence.append(f"Detected embedded {match[0]} link in careers HTML ({found_url}).")
                break

    if detected is not None:
        provider, source_identifier, board_url = detected
    else:
        provider = "custom_careers_page"
        source_identifier = ""
        board_url = final_url
        evidence.append(
            "No supported structured ATS board detected; drafted as custom_careers_page for review."
        )

    has_adapter = provider in STRUCTURED_ATS_PROVIDERS and bool(source_identifier)

    careers_domain = (urlparse(final_url).hostname or "").strip().lower()
    inferred_name = _infer_company_name(company_name, final_url, source_identifier)

    return DetectedCompanySource(
        requested_url=redirect_chain[0],
        final_url=final_url,
        canonical_company_name=inferred_name,
        careers_domain=careers_domain,
        discovery_provider=provider,
        source_identifier=source_identifier,
        board_url=board_url,
        has_supported_adapter=has_adapter,
        approval_status="pending_review",
        redirect_chain=tuple(redirect_chain),
        evidence=tuple(evidence),
        warnings=tuple(warnings),
    )
