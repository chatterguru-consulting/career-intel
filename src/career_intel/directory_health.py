"""Bounded, SSRF-safe directory health checker and stale-source reporting (Slice E3.2)."""

from __future__ import annotations

import functools
import http.client
import ipaddress
import json
import os
import socket
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

from .company_directory import (
    DirectoryCompany,
    DirectoryPack,
    _is_blocked_aggregator_host,
    _is_private_or_local_host,
    _public_board_url,
    load_all_directory_packs,
)

HEALTH_REPORT_SCHEMA_VERSION = "1"
HEALTH_STATUSES = ("live", "moved", "dead", "policy_blocked", "error")
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_REDIRECT_HOPS = 5
USER_AGENT = "ChatterguruCareerIntel-DirectoryHealth/1.0 (+https://chatterguru.com)"


class DirectoryHealthError(RuntimeError):
    """Raised when a directory health check cannot be initialized or written safely."""


@dataclass(frozen=True)
class ProbeOutcome:
    """Raw HTTP probe result for a single URL."""

    requested_url: str
    final_url: str
    http_status: int | None
    redirect_codes: tuple[int, ...] = ()
    error_reason: str = ""
    policy_blocked: bool = False
    # Why no HTTP status came back: "dns" (name not found), "timeout", "tls" or "network".
    error_kind: str = ""


UrlProbe = Callable[[str, float], ProbeOutcome]


@dataclass(frozen=True)
class CompanyHealthEntry:
    """Health status for one curated directory employer (never silently dropped)."""

    pack_id: str
    canonical_company_name: str
    official_careers_url: str
    careers_status: str  # live | moved | dead | policy_blocked | error
    careers_http_status: int | None
    careers_final_url: str
    board_url: str
    board_status: str  # not_applicable | live | moved | dead | policy_blocked | error
    board_http_status: int | None
    overall_status: str  # live | moved | dead | policy_blocked | error
    needs_attention: bool
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "pack_id": self.pack_id,
            "canonical_company_name": self.canonical_company_name,
            "official_careers_url": self.official_careers_url,
            "careers_status": self.careers_status,
            "careers_http_status": self.careers_http_status,
            "careers_final_url": self.careers_final_url,
            "board_url": self.board_url,
            "board_status": self.board_status,
            "board_http_status": self.board_http_status,
            "overall_status": self.overall_status,
            "needs_attention": self.needs_attention,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class DirectoryHealthReport:
    """Complete health-check snapshot across all checked curated employers."""

    schema_version: str
    checked_at: str
    total_companies: int
    counts_by_status: dict[str, int]
    flagged_count: int
    entries: tuple[CompanyHealthEntry, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "checked_at": self.checked_at,
            "total_companies": self.total_companies,
            "counts_by_status": dict(self.counts_by_status),
            "flagged_count": self.flagged_count,
            "entries": [entry.to_dict() for entry in self.entries],
        }


def _check_url_target_safety(url: str, *, resolve_dns: bool = False) -> tuple[bool, str, bool]:
    """Validate HTTPS, anti-aggregator, and anti-SSRF rules for a URL hop.

    Returns ``(ok, reason, is_policy_blocked)``.
    """
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme != "https":
        # A redirect that downgrades to http:// (or any other scheme) breaks the HTTPS-only rule.
        return False, f"Non-HTTPS scheme rejected: {parsed.scheme!r}.", True
    if parsed.username or parsed.password:
        return False, "Credentials in URL are forbidden.", False
    try:
        port = parsed.port
    except ValueError:
        return False, "Invalid port in URL.", False
    if port not in (None, 443):
        return False, f"Non-standard port rejected: {port}.", True
    host = (parsed.hostname or "").strip().lower()
    if not host or "." not in host:
        return False, f"Invalid hostname: {host!r}.", False
    if _is_private_or_local_host(host):
        return False, f"Private/local host blocked: {host!r}.", True
    if _is_blocked_aggregator_host(host):
        return False, f"Redirect or target on aggregator domain blocked: {host!r}.", True
    if resolve_dns:
        _, reason, kind = _resolve_public_ip(host)
        if kind == "blocked":
            return False, reason, True
    return True, "", False


# getaddrinfo errors that mean "this name does not exist", as opposed to a resolver outage.
_NAME_NOT_FOUND_ERRNOS = frozenset(
    code
    for code in (
        getattr(socket, "EAI_NONAME", None),
        getattr(socket, "EAI_NODATA", None),
        11001,  # WSAHOST_NOT_FOUND
        11004,  # WSANO_DATA
    )
    if code is not None
)


def _resolve_public_ip(host: str) -> tuple[str, str, str]:
    """Resolve ``host`` once and vet every address.

    Returns ``(ips, reason, kind)``: ``kind`` is "" with every vetted address, comma-separated, in
    resolver order,
    "blocked" if any address is not globally routable, "dns" if the name does not exist,
    or "network" for a resolver failure that may clear on the next run.
    """
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if exc.errno in _NAME_NOT_FOUND_ERRNOS:
            return "", f"Host name not found: {host!r}.", "dns"
        return "", f"DNS lookup failed for {host!r} ({exc}); recheck on the next run.", "network"
    except OSError as exc:
        return "", f"DNS lookup failed for {host!r} ({exc}); recheck on the next run.", "network"
    vetted: list[str] = []
    for _, _, _, _, sockaddr in infos:
        raw = str(sockaddr[0]).split("%", 1)[0]
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return "", f"Host {host!r} resolved to an unparseable address.", "blocked"
        # is_global also excludes shared (CGNAT), unspecified and IPv4-mapped local ranges.
        if not addr.is_global or addr.is_multicast:
            return "", f"Host {host!r} resolved to non-public IP.", "blocked"
        if raw not in vetted:
            vetted.append(raw)
    if not vetted:
        return "", f"Host name not found: {host!r}.", "dns"
    return ",".join(vetted), "", ""


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection to an address vetted beforehand; SNI, certificate and Host stay the name.

    Connecting to the vetted address, rather than resolving again, closes the gap in which a
    rebinding DNS answer could point the real request at a private address.
    """

    def __init__(self, host, *, pinned_ip: str, **kwargs):
        super().__init__(host, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        # Try each vetted address in turn, as socket.create_connection would for a host name
        # (an IPv6 address that sorts first may be unreachable on an IPv4-only network).
        last_error: OSError | None = None
        for ip in self._pinned_ip.split(","):
            try:
                sock = socket.create_connection((ip, self.port), self.timeout, self.source_address)
            except OSError as exc:
                last_error = exc
                continue
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
            return
        raise last_error or OSError(f"No vetted address for {self.host!r}.")


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pinned_ip: str):
        super().__init__(context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def https_open(self, req):
        return self.do_open(
            functools.partial(_PinnedHTTPSConnection, pinned_ip=self._pinned_ip),
            req,
            context=self._context,
        )


def _build_opener(pinned_ip: str) -> urllib.request.OpenerDirector:
    # No environment proxies, no automatic redirects (every hop is checked here first), and the
    # connection goes to the address that was just vetted.
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirectHandler(), _PinnedHTTPSHandler(pinned_ip)
    )


def _network_error_kind(exc: BaseException) -> str:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, socket.gaierror):
        return "dns" if reason.errno in _NAME_NOT_FOUND_ERRNOS else "network"
    if isinstance(reason, (TimeoutError, socket.timeout)) or isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(reason, ssl.SSLError) or isinstance(exc, ssl.SSLError):
        return "tls"
    return "network"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def default_http_probe(
    url: str,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ProbeOutcome:
    """Perform a bounded HTTPS HEAD (with a GET retry when HEAD fails) verifying every redirect hop.

    Many careers sites and job boards answer HEAD with 403, 404 or 405 while GET works, so any
    HEAD error status is retried once with GET before it counts. Response bodies are never read.
    """
    current = str(url or "").strip()
    redirect_codes: list[int] = []

    for hop in range(MAX_REDIRECT_HOPS + 1):
        ok, reason, blocked = _check_url_target_safety(current)
        if not ok:
            return ProbeOutcome(
                requested_url=url,
                final_url=current,
                http_status=None,
                redirect_codes=tuple(redirect_codes),
                error_reason=reason,
                policy_blocked=blocked,
            )
        pinned_ip, reason, kind = _resolve_public_ip((urlparse(current).hostname or "").lower())
        if not pinned_ip:
            return ProbeOutcome(
                requested_url=url,
                final_url=current,
                http_status=None,
                redirect_codes=tuple(redirect_codes),
                error_reason=reason,
                policy_blocked=(kind == "blocked"),
                error_kind="" if kind == "blocked" else kind,
            )
        opener = _build_opener(pinned_ip)

        status: int | None = None
        location_header = ""
        for method in ("HEAD", "GET"):
            req = urllib.request.Request(
                current,
                method=method,
                headers={"User-Agent": USER_AGENT},
            )
            try:
                with opener.open(req, timeout=timeout_seconds) as resp:
                    status = int(getattr(resp, "status", resp.getcode()))
                    location_header = str(resp.headers.get("Location", "") or "")
                    break
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                location_header = str(exc.headers.get("Location", "") or "") if exc.headers else ""
                if status >= 400 and method == "HEAD":
                    continue
                break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                kind = _network_error_kind(exc)
                return ProbeOutcome(
                    requested_url=url,
                    final_url=current,
                    http_status=None,
                    redirect_codes=tuple(redirect_codes),
                    error_reason=f"Network error ({kind}): {getattr(exc, 'reason', exc)}",
                    error_kind=kind,
                )

        if status in {301, 302, 303, 307, 308} and location_header:
            if hop >= MAX_REDIRECT_HOPS:
                return ProbeOutcome(
                    requested_url=url,
                    final_url=current,
                    http_status=status,
                    redirect_codes=tuple(redirect_codes),
                    error_reason=f"Exceeded maximum redirects ({MAX_REDIRECT_HOPS}).",
                )
            redirect_codes.append(status)
            current = urljoin(current, location_header)
            continue

        return ProbeOutcome(
            requested_url=url,
            final_url=current,
            http_status=status,
            redirect_codes=tuple(redirect_codes),
        )

    return ProbeOutcome(
        requested_url=url,
        final_url=current,
        http_status=None,
        redirect_codes=tuple(redirect_codes),
        error_reason="Redirect loop terminated unexpectedly.",
    )


def _norm_host(url: str) -> str:
    host = (urlparse(url).hostname or "").strip().lower()
    return host[4:] if host.startswith("www.") else host


def _norm_path(url: str) -> str:
    return (urlparse(url).path or "/").rstrip("/") or "/"


def classify_probe_outcome(outcome: ProbeOutcome) -> tuple[str, str]:
    """Classify a ProbeOutcome into (status, plain-language detail)."""
    if outcome.policy_blocked:
        return "policy_blocked", outcome.error_reason or "Blocked by URL safety policy."

    final_ok, final_reason, final_blocked = _check_url_target_safety(
        outcome.final_url or outcome.requested_url, resolve_dns=False
    )
    if not final_ok:
        return ("policy_blocked" if final_blocked else "error"), final_reason

    code = outcome.http_status
    if code is None:
        # A name that no longer resolves is gone; a timeout or reset may clear on the next run.
        if outcome.error_kind == "dns":
            return "dead", outcome.error_reason or "Host name not found."
        return "error", outcome.error_reason or "No HTTP response received."

    if code in {401, 403, 429, 451}:
        return "policy_blocked", f"HTTP {code} (access restricted or rate-limited)."
    if code in {404, 410}:
        return "dead", f"HTTP {code}."
    if code >= 500:
        return "error", f"HTTP {code} (server error; recheck on the next run)."
    if 200 <= code < 300:
        host_changed = _norm_host(outcome.final_url) != _norm_host(outcome.requested_url)
        path_changed = _norm_path(outcome.final_url) != _norm_path(outcome.requested_url)
        permanent_redirect = any(rc in {301, 308} for rc in outcome.redirect_codes)
        if host_changed or (permanent_redirect and path_changed):
            return "moved", f"Redirected to {outcome.final_url}."
        return "live", f"HTTP {code} OK."
    if 300 <= code < 400:
        return "moved", outcome.error_reason or f"Unfollowed redirect (HTTP {code})."
    return "error", outcome.error_reason or f"Unexpected HTTP {code}."


def _combine_statuses(careers_status: str, board_status: str) -> str:
    if board_status == "not_applicable":
        return careers_status
    priority = {"dead": 4, "policy_blocked": 3, "error": 2, "moved": 1, "live": 0}
    return (
        board_status
        if priority.get(board_status, 0) > priority.get(careers_status, 0)
        else careers_status
    )


def _safe_probe(probe: UrlProbe, url: str, timeout_seconds: float) -> ProbeOutcome:
    """Run a probe; an unexpected failure becomes an ``error`` outcome so no entry is dropped."""
    try:
        return probe(url, timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - one bad URL must not abort the whole report
        return ProbeOutcome(
            requested_url=url,
            final_url=url,
            http_status=None,
            error_reason=f"Probe failed: {type(exc).__name__}: {exc}",
            error_kind="network",
        )


def check_company_health(
    company: DirectoryCompany,
    *,
    probe: UrlProbe = default_http_probe,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> CompanyHealthEntry:
    """Check one curated company's official careers URL and optional structured job board."""
    careers_outcome = _safe_probe(probe, company.official_careers_url, timeout_seconds)
    careers_status, careers_detail = classify_probe_outcome(careers_outcome)

    board_url = _public_board_url(company)
    if board_url:
        board_outcome = _safe_probe(probe, board_url, timeout_seconds)
        board_status, board_detail = classify_probe_outcome(board_outcome)
        board_http = board_outcome.http_status
    else:
        board_status = "not_applicable"
        board_detail = ""
        board_http = None

    overall = _combine_statuses(careers_status, board_status)
    details = [d for d in (careers_detail, f"Board: {board_detail}" if board_detail else "") if d]
    return CompanyHealthEntry(
        pack_id=company.pack_id,
        canonical_company_name=company.canonical_company_name,
        official_careers_url=company.official_careers_url,
        careers_status=careers_status,
        careers_http_status=careers_outcome.http_status,
        careers_final_url=careers_outcome.final_url or company.official_careers_url,
        board_url=board_url,
        board_status=board_status,
        board_http_status=board_http,
        overall_status=overall,
        needs_attention=(overall != "live"),
        detail=" | ".join(details),
    )


def run_directory_health_check(
    packs: Sequence[DirectoryPack] | None = None,
    *,
    directories_root: Path | None = None,
    probe: UrlProbe = default_http_probe,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    checked_at: str | None = None,
    pause_seconds: float = 0.0,
    sleep: Callable[[float], None] = time.sleep,
) -> DirectoryHealthReport:
    """Check every curated employer across all directory packs without dropping any entry.

    ``pause_seconds`` waits between companies, to keep a scheduled run polite to each site.
    """
    loaded_packs = (
        tuple(packs)
        if packs is not None
        else load_all_directory_packs(directories_root)
    )
    entries: list[CompanyHealthEntry] = []
    for pack in loaded_packs:
        for company in pack.companies:
            if entries and pause_seconds > 0:
                sleep(pause_seconds)
            entries.append(
                check_company_health(
                    company, probe=probe, timeout_seconds=timeout_seconds
                )
            )

    entries.sort(key=lambda e: (e.pack_id, e.canonical_company_name.casefold()))
    counts = {status: 0 for status in HEALTH_STATUSES}
    for entry in entries:
        counts[entry.overall_status] = counts.get(entry.overall_status, 0) + 1

    timestamp = checked_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return DirectoryHealthReport(
        schema_version=HEALTH_REPORT_SCHEMA_VERSION,
        checked_at=timestamp,
        total_companies=len(entries),
        counts_by_status=counts,
        flagged_count=sum(1 for e in entries if e.needs_attention),
        entries=tuple(entries),
    )


def _md_cell(text: object) -> str:
    """Escape a value for one Markdown table cell (pipes and line breaks would split the row)."""
    return " ".join(str(text).split()).replace("\\", "\\\\").replace("|", "\\|")


def render_health_report_markdown(report: DirectoryHealthReport) -> str:
    """Render a concise Markdown source-health report flagging stale or moved entries."""
    lines = [
        "# Curated Directory Source Health Report",
        "",
        f"- **Checked at:** {report.checked_at}",
        f"- **Total companies checked:** {report.total_companies}",
        f"- **Flagged for review:** {report.flagged_count}",
        "- **Status breakdown:** "
        + ", ".join(
            f"{status}={report.counts_by_status.get(status, 0)}"
            for status in HEALTH_STATUSES
        ),
        "",
        "| Pack | Company | Overall | Careers | Board | Detail |",
        "|---|---|---|---|---|---|",
    ]
    for e in report.entries:
        lines.append(
            f"| `{e.pack_id}` | {_md_cell(e.canonical_company_name)} | `{e.overall_status}` | "
            f"`{e.careers_status}` | `{e.board_status}` | {_md_cell(e.detail)} |"
        )
    lines.append("")
    return "\n".join(lines)


def _atomic_write_text(path: Path, text: str) -> Path:
    dest = Path(path)
    if dest.is_symlink() or (dest.parent.exists() and dest.parent.is_symlink()):
        raise DirectoryHealthError(f"Refusing to write to symlinked path: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".dir_health_", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return dest


def write_health_report(
    report: DirectoryHealthReport,
    *,
    json_path: Path | None = None,
    markdown_path: Path | None = None,
) -> tuple[Path | None, Path | None]:
    """Atomically write JSON and/or Markdown health reports."""
    written_json = (
        _atomic_write_text(
            json_path, json.dumps(report.to_dict(), indent=2, sort_keys=False) + "\n"
        )
        if json_path is not None
        else None
    )
    written_md = (
        _atomic_write_text(markdown_path, render_health_report_markdown(report))
        if markdown_path is not None
        else None
    )
    return written_json, written_md
