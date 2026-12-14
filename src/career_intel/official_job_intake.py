"""No-network intake for one user-supplied official public job posting."""

from __future__ import annotations

import hashlib
import html
import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .discovery import (
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    candidate_from_dict,
    candidate_to_dict,
    ensure_candidate_id,
    validate_candidate,
)
from .discovery_preview import (
    DiscoveryPreviewError,
    DiscoveryPreviewResult,
    DiscoverySourceOutcomeView,
    build_discovery_candidate_preview,
)
from .discovery_scanner import DiscoveryQueueIndex
from .text_helpers import (
    controlled_message,
)

MAX_OFFICIAL_JOB_URL_CHARS = 2048
MAX_COMPANY_CHARS = 200
MAX_TITLE_CHARS = 300
MAX_LOCATION_CHARS = 500
MAX_COMPENSATION_CHARS = 1000
MAX_PUBLIC_CONTENT_CHARS = 200_000
SHORT_EXCERPT_CHARS = 500
MANUAL_SOURCE_NAME = "Manual official job URL"
MANUAL_ADAPTER_NAME = "manual_official_job_intake"
MANUAL_ADAPTER_VERSION = "1"

_BLOCKED_AGGREGATOR_DOMAINS = {
    "clearancejobs.com",
    "glassdoor.com",
    "indeed.com",
    "linkedin.com",
    "ziprecruiter.com",
}
_BLOCKED_AGGREGATOR_HOSTS = {
    "google.com",
    "jobs.google.com",
    "www.google.com",
}
_GENERIC_CAREER_PATHS = {
    "career",
    "careers",
    "job",
    "jobs",
    "job-search",
    "open-positions",
    "openings",
    "opportunities",
    "search",
}
_JOB_ID_QUERY_KEYS = {
    "gh_jid",
    "id",
    "job",
    "job_id",
    "jobid",
    "jobnumber",
    "posting",
    "req",
    "requisition",
    "requisitionid",
}
_TRACKING_QUERY_KEYS = {"fbclid", "gclid"}
_RESIDUAL_TAG_RE = re.compile(r"(?is)<\s*/?\s*[a-z][^<>]{0,2000}>")
_BLOCK_TAGS = {
    "address",
    "article",
    "blockquote",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "li",
    "ol",
    "p",
    "section",
    "table",
    "tr",
    "ul",
}


class OfficialJobIntakeError(RuntimeError):
    """Controlled official-job intake error suitable for the local UI."""


@dataclass(frozen=True)
class OfficialJobIntake:
    official_job_url: str
    company: str
    title: str
    public_content: str
    location: str = ""
    compensation_text: str = ""


def preview_official_job(
    root: Path,
    intake: OfficialJobIntake,
    *,
    confirmed_public: bool = False,
    assessed_at: datetime | None = None,
    queue: DiscoveryQueue | None = None,
) -> DiscoveryPreviewResult:
    """Normalize and analyze one official posting without fetching or saving it."""
    resolved_root = Path(root).resolve()
    if not resolved_root.is_dir():
        raise OfficialJobIntakeError("The selected repository root does not exist.")
    if confirmed_public is not True:
        raise OfficialJobIntakeError(
            "Confirm that the URL is an official public job posting and the pasted text is public."
        )
    if not isinstance(intake, OfficialJobIntake):
        raise OfficialJobIntakeError("The official job intake is invalid.")

    now = _utc_datetime(assessed_at or datetime.now(timezone.utc))
    candidate = normalize_official_job(intake, captured_at=now)
    active_queue = queue or DiscoveryQueue(resolved_root)
    try:
        queue_index = DiscoveryQueueIndex.from_queue(active_queue)
    except (DiscoveryQueueError, OSError, ValueError) as exc:
        raise OfficialJobIntakeError(
            "The Review Inbox could not be checked before previewing: "
            + _controlled_message(exc, resolved_root)
        ) from exc

    known_reason = queue_index.known_reason(candidate)
    disposition = "already_known" if known_reason else "potential_new"
    try:
        view, notices = build_discovery_candidate_preview(
            resolved_root,
            candidate,
            disposition=disposition,
            candidate_source_url=candidate.canonical_source_url,
            assessed_at=now,
        )
    except DiscoveryPreviewError as exc:
        raise OfficialJobIntakeError(
            "The official job preview could not be analyzed: "
            + _controlled_message(exc, resolved_root)
        ) from exc

    if known_reason:
        notices = (*notices, "Already known: " + known_reason + ".")
    generated_at = _iso_timestamp(now)
    payload = candidate_from_dict(candidate_to_dict(candidate))
    return DiscoveryPreviewResult(
        result_id=f"manual-{now.strftime('%Y%m%dT%H%M%S%fZ')}-{candidate.candidate_id[-8:]}",
        generated_at=generated_at,
        mode="dry-run",
        selected_count=1,
        completed_count=1,
        failed_count=0,
        fetched_count=0,
        normalized_count=1,
        potential_new_count=0 if known_reason else 1,
        already_known_count=1 if known_reason else 0,
        warning_count=0,
        max_results=1,
        timeout_seconds=0,
        sources=(
            DiscoverySourceOutcomeView(
                company=candidate.company,
                provider=MANUAL_SOURCE_NAME,
                priority="manual",
                status="success",
                fetched_count=0,
                normalized_count=1,
                potential_new_count=0 if known_reason else 1,
                already_known_count=1 if known_reason else 0,
                warning_count=0,
                warnings=(),
                error="",
                coverage_complete=True,
                coverage_reason="single_user_supplied_posting",
            ),
        ),
        candidates=(view,),
        analysis_notices=notices,
        preview_kind="manual_official_url",
        candidate_payloads=(payload,),
    )


def normalize_official_job(
    intake: OfficialJobIntake,
    *,
    captured_at: datetime,
) -> DiscoveryCandidate:
    """Validate and normalize public user input into the existing candidate model."""
    if not isinstance(intake, OfficialJobIntake):
        raise OfficialJobIntakeError("The official job intake is invalid.")
    canonical_url = canonical_official_job_url(intake.official_job_url)
    company = _single_line_text(
        intake.company,
        field_label="Company",
        limit=MAX_COMPANY_CHARS,
        required=True,
    )
    title = _single_line_text(
        intake.title,
        field_label="Job title",
        limit=MAX_TITLE_CHARS,
        required=True,
    )
    location = _single_line_text(
        intake.location,
        field_label="Location",
        limit=MAX_LOCATION_CHARS,
        required=False,
    )
    compensation = _single_line_text(
        intake.compensation_text,
        field_label="Compensation",
        limit=MAX_COMPENSATION_CHARS,
        required=False,
    )
    public_content = _public_job_text(intake.public_content)
    captured = _iso_timestamp(_utc_datetime(captured_at))
    url_digest = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
    candidate = DiscoveryCandidate(
        source_name=MANUAL_SOURCE_NAME,
        source_type="manual_input",
        lead_source_name=MANUAL_SOURCE_NAME,
        lead_source_url=canonical_url,
        canonical_source_name=f"{company} official job posting",
        canonical_source_url=canonical_url,
        adapter_name=MANUAL_ADAPTER_NAME,
        adapter_version=MANUAL_ADAPTER_VERSION,
        discovered_at=captured,
        retrieved_at=captured,
        source_policy="manual_public",
        title=title,
        company=company,
        location=location or "Unknown",
        work_model="Unknown",
        compensation_text=compensation,
        opportunity_type="unknown",
        short_excerpt=public_content[:SHORT_EXCERPT_CHARS].rstrip(),
        public_content=public_content,
        public_content_available=True,
        conflict_review_status="needs review",
        discovery_status="new",
        created_at=captured,
        updated_at=captured,
        extra_fields={
            "manual_intake_network_access": False,
            "manual_official_host": (urlsplit(canonical_url).hostname or "").lower(),
            "manual_url_fingerprint": f"sha256:{url_digest}",
        },
    )
    ensure_candidate_id(candidate)
    validation = validate_candidate(candidate)
    if validation.error_count:
        raise OfficialJobIntakeError(
            "The official job input could not be normalized into a valid review candidate."
        )
    return candidate


def canonical_official_job_url(value: str) -> str:
    """Validate and normalize an official HTTPS job-specific URL."""
    if not isinstance(value, str):
        raise OfficialJobIntakeError("Official job URL is required.")
    text = value.strip()
    if not text:
        raise OfficialJobIntakeError("Official job URL is required.")
    if len(text) > MAX_OFFICIAL_JOB_URL_CHARS:
        raise OfficialJobIntakeError(
            f"Official job URL must be at most {MAX_OFFICIAL_JOB_URL_CHARS} characters."
        )
    if "\\" in text or _has_unsafe_control(text):
        raise OfficialJobIntakeError("Official job URL contains unsafe characters.")

    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError as exc:
        raise OfficialJobIntakeError("Official job URL is malformed.") from exc
    if parsed.scheme.casefold() != "https":
        raise OfficialJobIntakeError("Official job URL must use HTTPS.")
    if not parsed.hostname:
        raise OfficialJobIntakeError("Official job URL must include a public hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise OfficialJobIntakeError("Official job URL must not contain credentials.")
    if port not in {None, 443}:
        raise OfficialJobIntakeError("Official job URL must not use a custom port.")
    if parsed.fragment:
        raise OfficialJobIntakeError("Official job URL must not contain a fragment.")
    if any(
        re.search(r"%(?![0-9a-fA-F]{2})", component)
        for component in (parsed.path, parsed.query)
    ):
        raise OfficialJobIntakeError("Official job URL contains unsafe characters.")
    decoded_query = _decode_url_component(parsed.query)
    if "\\" in decoded_query or _has_unsafe_control(decoded_query):
        raise OfficialJobIntakeError("Official job URL contains unsafe characters.")

    host = _public_hostname(parsed.hostname)
    if _blocked_aggregator_host(host):
        raise OfficialJobIntakeError(
            "Use the employer or official ATS posting URL, not an aggregator link."
        )
    _validate_job_path(parsed.path, parsed.query)

    query_pairs = [
        (key, item)
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_")
        and key.casefold() not in _TRACKING_QUERY_KEYS
    ]
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit(
        (
            "https",
            host,
            path,
            urlencode(query_pairs),
            "",
        )
    )


def _public_hostname(value: str) -> str:
    raw = str(value or "")
    if raw.endswith("."):
        raise OfficialJobIntakeError("Official job URL must use a canonical public hostname.")
    try:
        host = raw.encode("idna").decode("ascii").casefold()
    except UnicodeError as exc:
        raise OfficialJobIntakeError("Official job URL has an invalid hostname.") from exc
    if len(host) > 253 or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in host.split(".")
    ):
        raise OfficialJobIntakeError("Official job URL has an invalid hostname.")
    if "." not in host or host == "localhost" or host.endswith((".local", ".internal")):
        raise OfficialJobIntakeError("Official job URL must include a public hostname.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise OfficialJobIntakeError("Official job URL must not use an IP address.")


def _blocked_aggregator_host(host: str) -> bool:
    if host in _BLOCKED_AGGREGATOR_HOSTS:
        return True
    return any(
        host == domain or host.endswith("." + domain)
        for domain in _BLOCKED_AGGREGATOR_DOMAINS
    )


def _validate_job_path(path: str, query: str) -> None:
    lowered = str(path or "").casefold()
    decoded = _decode_url_component(lowered)
    query_keys = {
        key.casefold()
        for key, item in parse_qsl(query, keep_blank_values=True)
        if str(item).strip()
    }
    has_job_id_query = bool(query_keys.intersection(_JOB_ID_QUERY_KEYS))
    if (
        "\\" in decoded
        or decoded.count("/") != lowered.count("/")
        or _has_unsafe_control(decoded)
        or any(part in {".", ".."} for part in decoded.split("/"))
        or "%2f" in lowered
        or "%5c" in lowered
    ):
        raise OfficialJobIntakeError("Official job URL must identify one public job posting.")
    if not path or path == "/":
        if has_job_id_query:
            return
        raise OfficialJobIntakeError("Official job URL must identify one public job posting.")
    parts = [part for part in decoded.split("/") if part]
    if (
        len(parts) == 1
        and parts[0].strip("-_") in _GENERIC_CAREER_PATHS
        and not has_job_id_query
    ):
        raise OfficialJobIntakeError(
            "Official job URL must identify one public job posting, not a general careers page."
        )


def _decode_url_component(value: str) -> str:
    result = value
    for _ in range(3):
        decoded = re.sub(
            r"%([0-9a-fA-F]{2})",
            lambda match: chr(int(match.group(1), 16)),
            result,
        )
        if decoded == result:
            break
        result = decoded
    return result


def _single_line_text(
    value: str,
    *,
    field_label: str,
    limit: int,
    required: bool,
) -> str:
    if not isinstance(value, str):
        raise OfficialJobIntakeError(f"{field_label} must be text.")
    if len(value) > limit:
        raise OfficialJobIntakeError(
            f"{field_label} must be at most {limit} characters."
        )
    if _has_unsafe_control(value, allow_newlines=True):
        raise OfficialJobIntakeError(f"{field_label} contains unsafe characters.")
    text = " ".join(_markup_to_text(value, field_label=field_label).split())
    if required and not text:
        raise OfficialJobIntakeError(f"{field_label} is required.")
    return text


def _public_job_text(value: str) -> str:
    if not isinstance(value, str):
        raise OfficialJobIntakeError("Pasted public job text is required.")
    if len(value) > MAX_PUBLIC_CONTENT_CHARS:
        raise OfficialJobIntakeError(
            f"Pasted public job text must be at most {MAX_PUBLIC_CONTENT_CHARS:,} characters."
        )
    if _has_unsafe_control(value, allow_newlines=True, allow_tabs=True):
        raise OfficialJobIntakeError("Pasted public job text contains unsafe characters.")

    text = _collapse_public_text(
        _markup_to_text(value, field_label="Pasted public job text")
    )
    if not text:
        raise OfficialJobIntakeError("Pasted public job text is required.")
    return text


def _markup_to_text(value: str, *, field_label: str) -> str:
    current = value
    for _ in range(8):
        parser = _PublicTextParser()
        try:
            parser.feed(html.unescape(current))
            parser.close()
        except (AssertionError, ValueError) as exc:
            raise OfficialJobIntakeError(
                f"{field_label} could not be normalized safely."
            ) from exc
        normalized = "".join(parser.parts)
        if normalized == current:
            break
        current = normalized
    return _RESIDUAL_TAG_RE.sub(" ", current)


class _PublicTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._suppressed_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        name = tag.casefold()
        if name in {"script", "style"}:
            self._suppressed_depth += 1
            return
        if self._suppressed_depth:
            return
        if name == "br":
            self.parts.append("\n")
        elif name == "li":
            self.parts.append("\n- ")
        elif name in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        name = tag.casefold()
        if self._suppressed_depth or name in {"script", "style"}:
            return
        if name == "br":
            self.parts.append("\n")
        elif name == "li":
            self.parts.append("\n- ")
        elif name in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        name = tag.casefold()
        if name in {"script", "style"}:
            if self._suppressed_depth:
                self._suppressed_depth -= 1
            return
        if not self._suppressed_depth and name in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._suppressed_depth:
            self.parts.append(data)


def _collapse_public_text(value: str) -> str:
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _has_unsafe_control(
    value: str,
    *,
    allow_newlines: bool = False,
    allow_tabs: bool = False,
) -> bool:
    allowed = set()
    if allow_newlines:
        allowed.update({"\r", "\n"})
    if allow_tabs:
        allowed.add("\t")
    return any(
        (ord(character) < 32 or ord(character) == 127)
        and character not in allowed
        for character in value
    )


def _controlled_message(exc: object, root: Path) -> str:
    return controlled_message(
        exc, fallback="Controlled official-job intake error.", root=root
    )


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso_timestamp(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")
