"""Local discovery-candidate review queue.

This module intentionally performs no network access. It stores lightweight
public-safe discovery candidates in ignored local JSON files, then promotes
human-accepted candidates into the existing Markdown capture pipeline.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .models import BUSINESS_TYPES, CAREER_TYPES
from .pilot import validate_opportunity_capture
from .score import parse_opportunity_file, parse_opportunity_text
from .text_helpers import (
    alnum_words as _norm,
    now_iso as _now_iso,
)


DISCOVERY_SCHEMA_VERSION = "1"

DISCOVERY_STATUSES = {
    "new",
    "needs_review",
    "accepted",
    "rejected",
    "deferred",
    "duplicate",
    "stale",
}

INTAKE_STATUSES = {"new", "needs_review"}

STATUS_DIRECTORIES = {
    "new": "inbox",
    "needs_review": "inbox",
    "accepted": "accepted",
    "rejected": "rejected",
    "deferred": "deferred",
    "duplicate": "duplicates",
    "stale": "stale",
}

DIRECTORY_STATUS_VALUES = {
    "inbox": {"new", "needs_review"},
    "accepted": {"accepted"},
    "rejected": {"rejected"},
    "deferred": {"deferred"},
    "duplicates": {"duplicate"},
    "stale": {"stale"},
}

SOURCE_TYPES = {
    "structured_public_api",
    "public_career_page",
    "manual_input",
    "aggregator_lead",
    "public_notice",
    "unknown",
}

SOURCE_POLICIES = {
    "approved_structured_public",
    "approved_public_page",
    "tier_1_structured_public",
    "tier_2_public_company_page",
    "tier_3_manual_restricted",
    "manual_public",
    "unknown",
}

CONFLICT_REVIEW_STATUSES = {
    "needs review",
    "possible conflict",
    "clear",
    "not applicable",
    "no conflict",
}

PROMOTION_SAFE_CONFLICTS = {"clear", "not applicable", "no conflict"}

CAREER_CAPTURE_TYPES = {"W-2 job", "1099 contract", "networking/recruiter target"}
BUSINESS_CAPTURE_TYPES = BUSINESS_TYPES | {"prime subcontracting lead"}

ALLOWED_TRANSITIONS = {
    "new": {"needs_review", "accepted", "rejected", "deferred", "duplicate"},
    "needs_review": {"accepted", "rejected", "deferred", "duplicate"},
    "deferred": {"needs_review", "accepted", "rejected", "duplicate"},
    "rejected": {"needs_review"},
    "duplicate": {"needs_review"},
    "accepted": set(),
    "stale": {"needs_review", "rejected"},
}

CANDIDATE_FIELDS = [
    "schema_version",
    "candidate_id",
    "source_external_id",
    "source_name",
    "source_type",
    "lead_source_name",
    "lead_source_url",
    "canonical_source_name",
    "canonical_source_url",
    "adapter_name",
    "adapter_version",
    "discovered_at",
    "source_updated_at",
    "retrieved_at",
    "source_policy",
    "title",
    "company",
    "customer",
    "prime",
    "location",
    "work_model",
    "compensation_text",
    "clearance_text",
    "opportunity_type",
    "short_excerpt",
    "public_content",
    "public_content_available",
    "conflict_review_status",
    "human_notes",
    "employer_quality_review",
    "employer_review_source",
    "discovery_status",
    "status_reason",
    "duplicate_of",
    "created_at",
    "updated_at",
]

CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,96}$")
HIGH_CONFIDENCE_DUPLICATE_REASONS = {
    "same source name and external ID",
    "same normalized canonical source URL",
    "same canonical source URL already exists in raw capture",
}


class DiscoveryQueueError(RuntimeError):
    """Expected discovery-queue failure surfaced without a stack trace in the CLI."""


@dataclass
class DiscoveryCandidate:
    schema_version: str = DISCOVERY_SCHEMA_VERSION
    candidate_id: str = ""
    source_external_id: str = ""
    source_name: str = ""
    source_type: str = ""
    lead_source_name: str = ""
    lead_source_url: str = ""
    canonical_source_name: str = ""
    canonical_source_url: str = ""
    adapter_name: str = ""
    adapter_version: str = ""
    discovered_at: str = ""
    source_updated_at: str = ""
    retrieved_at: str = ""
    source_policy: str = ""
    title: str = ""
    company: str = ""
    customer: str = ""
    prime: str = ""
    location: str = ""
    work_model: str = ""
    compensation_text: str = ""
    clearance_text: str = ""
    opportunity_type: str = ""
    short_excerpt: str = ""
    public_content: str = ""
    public_content_available: bool = False
    conflict_review_status: str = "needs review"
    human_notes: str = ""
    employer_quality_review: str = ""
    employer_review_source: str = ""
    discovery_status: str = "new"
    status_reason: str = ""
    duplicate_of: str = ""
    created_at: str = ""
    updated_at: str = ""
    extra_fields: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DiscoveryValidationIssue:
    severity: str
    code: str
    field: str
    message: str


@dataclass
class DiscoveryValidationResult:
    candidate_id: str = ""
    source_path: Path | None = None
    issues: List[DiscoveryValidationIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")

    @property
    def status(self) -> str:
        if self.error_count:
            return "error"
        if self.warning_count:
            return "warning"
        return "ok"


@dataclass
class DuplicateMatch:
    candidate_id: str
    status: str
    reason: str
    source_path: Path | None = None


@dataclass
class RawCaptureDuplicateKeys:
    candidate_ids: set[str] = field(default_factory=set)
    source_urls: set[str] = field(default_factory=set)


@dataclass
class PromotionResult:
    candidate_id: str
    output_path: Path
    route: str
    already_promoted: bool = False
    duplicate_matches: List[DuplicateMatch] = field(default_factory=list)


def candidate_to_dict(candidate: DiscoveryCandidate) -> Dict[str, Any]:
    """Serialize a candidate into a deterministic human-readable dict."""
    data: Dict[str, Any] = {}
    for field_name in CANDIDATE_FIELDS:
        data[field_name] = getattr(candidate, field_name)
    for key in sorted(candidate.extra_fields):
        if key not in data:
            data[key] = candidate.extra_fields[key]
    return data


def candidate_from_dict(data: Mapping[str, Any]) -> DiscoveryCandidate:
    """Build a candidate while preserving unknown optional fields."""
    if not isinstance(data, Mapping):
        raise DiscoveryQueueError("Discovery candidate JSON must be an object.")

    known: Dict[str, Any] = {}
    extra: Dict[str, Any] = {}
    for key, value in data.items():
        if key in CANDIDATE_FIELDS:
            known[key] = value
        else:
            extra[str(key)] = value
    if "public_content_available" in known:
        known["public_content_available"] = _coerce_bool(known["public_content_available"])
    for key, value in list(known.items()):
        if key != "public_content_available" and value is None:
            known[key] = ""
        elif key != "public_content_available":
            known[key] = str(value)
    candidate = DiscoveryCandidate(**known)
    candidate.extra_fields = extra
    return candidate


def save_candidate(candidate: DiscoveryCandidate, path: Path) -> None:
    """Atomically write a candidate JSON file for local use."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(candidate_to_dict(candidate), indent=2, ensure_ascii=False)
    temp_path.write_text(payload + "\n", encoding="utf-8")
    temp_path.replace(path)


def load_candidate(path: Path) -> DiscoveryCandidate:
    """Load one candidate JSON file."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DiscoveryQueueError(f"Malformed discovery candidate JSON: {path}") from exc
    return candidate_from_dict(data)


def validate_candidate_file(path: Path) -> DiscoveryValidationResult:
    """Validate a candidate file, returning structured issues for malformed JSON."""
    return _validate_and_load_candidate_file(path)[0]


def _validate_and_load_candidate_file(
    path: Path,
) -> tuple[DiscoveryValidationResult, DiscoveryCandidate | None]:
    """Validate a candidate file and return the candidate it parsed, if any."""
    path = Path(path)
    result = DiscoveryValidationResult(source_path=path)
    try:
        candidate = load_candidate(path)
    except DiscoveryQueueError as exc:
        result.issues.append(
            DiscoveryValidationIssue(
                severity="error",
                code="malformed_candidate_file",
                field="file",
                message=str(exc),
            )
        )
        return result, None
    result = validate_candidate(candidate)
    result.source_path = path
    expected_statuses = DIRECTORY_STATUS_VALUES.get(path.parent.name)
    if expected_statuses and candidate.discovery_status not in expected_statuses:
        _add_issue(
            result,
            "error",
            "state_directory_mismatch",
            "discovery_status",
            "Candidate discovery_status must agree with its data/discovery state directory.",
        )
    return result, candidate


def validate_candidate(candidate: DiscoveryCandidate) -> DiscoveryValidationResult:
    """Validate discovery candidate structure and human-review state."""
    result = DiscoveryValidationResult(candidate_id=candidate.candidate_id)

    if not candidate.schema_version:
        _add_issue(result, "error", "missing_schema_version", "schema_version", "Schema version is required.")
    elif candidate.schema_version != DISCOVERY_SCHEMA_VERSION:
        _add_issue(
            result,
            "error",
            "unsupported_schema_version",
            "schema_version",
            f"Schema version must be {DISCOVERY_SCHEMA_VERSION}.",
        )
    if not candidate.candidate_id:
        _add_issue(result, "error", "missing_candidate_id", "candidate_id", "Candidate ID is required.")
    else:
        _add_candidate_id_issues(result, candidate.candidate_id, "candidate_id")
    if not candidate.title.strip():
        _add_issue(result, "error", "missing_title", "title", "Title is required.")
    if not candidate.source_name.strip():
        _add_issue(result, "error", "missing_source_name", "source_name", "Source name is required.")
    if not candidate.discovery_status:
        _add_issue(
            result,
            "error",
            "missing_discovery_status",
            "discovery_status",
            "Discovery status is required.",
        )
    elif candidate.discovery_status not in DISCOVERY_STATUSES:
        _add_issue(
            result,
            "error",
            "invalid_discovery_status",
            "discovery_status",
            f"Discovery status must be one of: {', '.join(sorted(DISCOVERY_STATUSES))}.",
        )

    if candidate.source_type and candidate.source_type not in SOURCE_TYPES:
        _add_issue(
            result,
            "error",
            "invalid_source_type",
            "source_type",
            f"Source type must be one of: {', '.join(sorted(SOURCE_TYPES))}.",
        )
    if candidate.source_policy and candidate.source_policy not in SOURCE_POLICIES:
        _add_issue(
            result,
            "error",
            "invalid_source_policy",
            "source_policy",
            f"Source policy must be one of: {', '.join(sorted(SOURCE_POLICIES))}.",
        )

    if not _identity_name(candidate):
        _add_issue(
            result,
            "warning",
            "missing_identity",
            "company",
            "Company, customer, or prime is recommended before review.",
        )
    if not (candidate.canonical_source_url or candidate.lead_source_url):
        _add_issue(
            result,
            "warning",
            "missing_source_url",
            "canonical_source_url",
            "Canonical or lead source URL is recommended for traceability.",
        )
    if not candidate.location.strip():
        _add_issue(result, "warning", "missing_location", "location", "Location should be set or explicitly Unknown.")
    if not candidate.work_model.strip():
        _add_issue(result, "warning", "missing_work_model", "work_model", "Work model should be set or explicitly Unknown.")
    if canonical_opportunity_type(candidate.opportunity_type) == "unknown":
        _add_issue(
            result,
            "warning",
            "missing_opportunity_type",
            "opportunity_type",
            "Opportunity type should be confirmed before promotion.",
        )
    if not candidate.conflict_review_status.strip():
        _add_issue(
            result,
            "warning",
            "missing_conflict_review_status",
            "conflict_review_status",
            "Conflict review status is human-controlled and should be recorded.",
        )
    elif _normalize_conflict(candidate.conflict_review_status) not in CONFLICT_REVIEW_STATUSES:
        _add_issue(
            result,
            "warning",
            "unknown_conflict_review_status",
            "conflict_review_status",
            "Conflict review should be needs review, possible conflict, clear, not applicable, or no conflict.",
        )

    for field_name in ["discovered_at", "source_updated_at", "retrieved_at", "created_at", "updated_at"]:
        value = getattr(candidate, field_name)
        if value and not _valid_iso_timestamp(value):
            _add_issue(
                result,
                "error",
                f"invalid_{field_name}",
                field_name,
                f"{field_name} must use ISO date or timestamp format.",
            )

    for field_name in ["lead_source_url", "canonical_source_url"]:
        value = getattr(candidate, field_name)
        if value and not _valid_http_url(value):
            _add_issue(
                result,
                "error",
                f"invalid_{field_name}",
                field_name,
                f"{field_name} must be an http:// or https:// URL.",
            )

    if candidate.discovery_status == "duplicate":
        if not candidate.duplicate_of:
            _add_issue(
                result,
                "error",
                "missing_duplicate_of",
                "duplicate_of",
                "Duplicate candidates must identify the candidate they duplicate.",
            )
        elif candidate.duplicate_of == candidate.candidate_id:
            _add_issue(
                result,
                "error",
                "self_duplicate",
                "duplicate_of",
                "A candidate cannot be marked duplicate of itself.",
            )
        else:
            _add_candidate_id_issues(result, candidate.duplicate_of, "duplicate_of")

    if candidate.discovery_status == "accepted":
        _merge_issues(result, validate_candidate_for_promotion(candidate))

    return result


def validate_candidate_for_promotion(candidate: DiscoveryCandidate) -> DiscoveryValidationResult:
    """Strict validation required before rendering an accepted Markdown capture."""
    result = DiscoveryValidationResult(candidate_id=candidate.candidate_id)

    route = route_for_candidate(candidate)
    if route == "unknown":
        _add_issue(
            result,
            "error",
            "unknown_promotion_route",
            "opportunity_type",
            "Opportunity type must be confirmed as career or consulting/business before promotion.",
        )
    if not _identity_name(candidate):
        _add_issue(
            result,
            "error",
            "ambiguous_employer_identity",
            "company",
            "Company, customer, or prime must be set before promotion.",
        )
    if not candidate.location.strip():
        _add_issue(
            result,
            "error",
            "missing_promotion_location",
            "location",
            "Location must be set, or explicitly set to Unknown, before promotion.",
        )
    if not candidate.work_model.strip():
        _add_issue(
            result,
            "error",
            "missing_promotion_work_model",
            "work_model",
            "Work model must be set, or explicitly set to Unknown, before promotion.",
        )
    conflict = _normalize_conflict(candidate.conflict_review_status)
    if conflict not in PROMOTION_SAFE_CONFLICTS:
        _add_issue(
            result,
            "error",
            "unresolved_conflict_review",
            "conflict_review_status",
            "Conflict Review must be clear, no conflict, or not applicable before promotion.",
        )

    for field_name in ["lead_source_url", "canonical_source_url"]:
        value = getattr(candidate, field_name)
        if value and not _valid_http_url(value):
            _add_issue(
                result,
                "error",
                f"invalid_{field_name}",
                field_name,
                f"{field_name} must be an http:// or https:// URL.",
            )
    return result


def ensure_candidate_id(candidate: DiscoveryCandidate) -> str:
    """Generate a stable candidate ID if missing."""
    if candidate.candidate_id:
        return candidate.candidate_id

    if candidate.source_name and candidate.source_external_id:
        basis = f"source-id:{_norm(candidate.source_name)}:{_norm(candidate.source_external_id)}"
    elif candidate.canonical_source_url or candidate.lead_source_url:
        basis = f"url:{normalize_url(candidate.canonical_source_url or candidate.lead_source_url)}"
    elif _identity_name(candidate) and candidate.title and candidate.location:
        basis = "identity:{company}:{title}:{location}".format(
            company=_norm(_identity_name(candidate)),
            title=_norm(candidate.title),
            location=_norm(candidate.location),
        )
    else:
        fallback = "|".join(
            value
            for value in [
                candidate.source_name,
                candidate.title,
                candidate.short_excerpt,
                candidate.public_content[:300],
            ]
            if value
        )
        if fallback:
            basis = f"fallback:{_norm(fallback)}"
        else:
            candidate.candidate_id = f"cand-{uuid.uuid4().hex[:16]}"
            return candidate.candidate_id

    candidate.candidate_id = f"cand-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:16]}"
    return candidate.candidate_id


def canonical_opportunity_type(value: str) -> str:
    """Map accepted public-safe type labels onto existing opportunity concepts."""
    text = value.strip().lower()
    if not text:
        return "unknown"
    if "sbir" in text or "sttr" in text:
        return "SBIR/STTR"
    if "sam.gov" in text or "sam gov" in text:
        return "SAM.gov opportunity"
    if any(term in text for term in ["rfi", "rfp", "rfq"]):
        return "RFI/RFP"
    if any(
        term in text
        for term in [
            "subcontract",
            "teaming",
            "consulting lead",
            "chatterguru lead",
            "business lead",
            "prime",
        ]
    ):
        return "prime subcontracting lead"
    if "1099" in text or "independent consultant" in text:
        return "1099 contract"
    if "recruiter" in text or "networking" in text:
        return "networking/recruiter target"
    if any(term in text for term in ["w-2", "w2", "full-time", "employee"]):
        return "W-2 job"
    for known_type in sorted((CAREER_TYPES | BUSINESS_TYPES) - {"unknown"}):
        if text == known_type.lower():
            return known_type
    return "unknown"


def route_for_candidate(candidate: DiscoveryCandidate) -> str:
    canonical_type = canonical_opportunity_type(candidate.opportunity_type)
    if canonical_type in CAREER_CAPTURE_TYPES:
        return "career"
    if canonical_type in BUSINESS_CAPTURE_TYPES:
        return "business"
    return "unknown"


def render_candidate_markdown(candidate: DiscoveryCandidate) -> str:
    """Render a candidate into the existing parser-compatible Markdown capture."""
    canonical_type = canonical_opportunity_type(candidate.opportunity_type)
    source_url = candidate.canonical_source_url or candidate.lead_source_url
    source_name = candidate.canonical_source_name or candidate.source_name or candidate.lead_source_name
    posted_date = _date_part(candidate.source_updated_at)
    saved_date = _date_part(candidate.discovered_at or candidate.created_at or _now_iso())
    body = candidate.public_content.strip() or candidate.short_excerpt.strip() or "Public-safe candidate summary not provided."

    fields = [
        ("Title", candidate.title),
        ("Company", candidate.company),
        ("Customer", candidate.customer),
        ("Prime", candidate.prime),
        ("Location", candidate.location),
        ("Remote", candidate.work_model),
        ("Salary", candidate.compensation_text),
        ("Clearance", candidate.clearance_text),
        ("Opportunity Type", canonical_type),
        ("Source", source_name),
        ("Source URL", source_url),
        ("Lead Source", candidate.lead_source_name),
        ("Lead Source URL", candidate.lead_source_url),
        ("Canonical Source", candidate.canonical_source_name),
        ("Canonical Source URL", candidate.canonical_source_url),
        ("Source External ID", candidate.source_external_id),
        ("Discovery Candidate ID", candidate.candidate_id),
        ("Discovered Date", _date_part(candidate.discovered_at)),
        ("Saved Date", saved_date),
        ("Posted Date", posted_date),
        ("Deadline", candidate.extra_fields.get("deadline", "")),
        ("Conflict Review", candidate.conflict_review_status),
        ("Human Decision", ""),
        ("Human Fit Notes", candidate.human_notes),
        ("Employer Quality Review", candidate.employer_quality_review),
        ("Employer Review Source", candidate.employer_review_source),
    ]

    lines = [f"# {candidate.title}", ""]
    for label, value in fields:
        lines.append(f"{label}: {value}".rstrip())
    lines.extend(["", "## Public Job Description", "", body, ""])
    return "\n".join(lines)


def safe_markdown_filename(candidate: DiscoveryCandidate) -> str:
    identity = _identity_name(candidate) or "unknown"
    suffix = candidate.candidate_id[-8:] or "candidate"
    base = f"{identity}_{candidate.title}"
    safe = re.sub(r"[^a-zA-Z0-9]+", "-", base.lower()).strip("-")
    safe = re.sub(r"-{2,}", "-", safe)[:100].strip("-")
    if not safe:
        safe = "candidate"
    if safe.upper() in _WINDOWS_RESERVED_NAMES:
        safe = f"{safe}-capture"
    return f"{safe}-{suffix}.md"


def normalize_url(value: str) -> str:
    """Conservative URL normalization for duplicate hints."""
    if not value:
        return ""
    parsed = urlparse(value.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    query_pairs = [
        (key, val)
        for key, val in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}
    ]
    query = urlencode(query_pairs)
    return urlunparse((scheme, netloc, path, "", query, ""))


class DiscoveryQueue:
    """Filesystem-backed local review queue for discovery candidates."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.discovery_root = self.root / "data" / "discovery"

    def ensure_dirs(self) -> None:
        for dirname in sorted(set(STATUS_DIRECTORIES.values())):
            (self.discovery_root / dirname).mkdir(parents=True, exist_ok=True)

    def add_candidate(self, candidate: DiscoveryCandidate) -> DiscoveryCandidate:
        self.ensure_dirs()
        ensure_candidate_id(candidate)
        now = _now_iso()
        if not candidate.created_at:
            candidate.created_at = now
        if not candidate.updated_at:
            candidate.updated_at = now
        if not candidate.discovered_at:
            candidate.discovered_at = now
        if not candidate.retrieved_at:
            candidate.retrieved_at = now
        if not candidate.discovery_status:
            candidate.discovery_status = "new"
        if candidate.discovery_status not in INTAKE_STATUSES:
            raise DiscoveryQueueError(
                "Imported or newly added candidates must enter the review queue as new or needs_review."
            )

        result = validate_candidate(candidate)
        if result.error_count:
            raise DiscoveryQueueError(_format_validation_errors(result))
        existing = self._find_candidate_paths(candidate.candidate_id)
        if existing:
            raise DiscoveryQueueError(f"Candidate already exists: {candidate.candidate_id}")
        save_candidate(candidate, self._path_for(candidate))
        return candidate

    def import_candidate(self, path: Path) -> DiscoveryCandidate:
        candidate = load_candidate(path)
        return self.add_candidate(candidate)

    def list_candidates(self, status: str | None = None) -> List[DiscoveryCandidate]:
        candidates: List[DiscoveryCandidate] = []
        statuses = [status] if status else sorted(DISCOVERY_STATUSES)
        # Several statuses share one directory (new and needs_review both live in
        # inbox/), so read each directory once and keep the requested statuses.
        wanted_by_directory: dict[str, set[str]] = {}
        for state in statuses:
            if state not in DISCOVERY_STATUSES:
                raise DiscoveryQueueError(f"Unknown discovery status: {state}")
            wanted_by_directory.setdefault(STATUS_DIRECTORIES[state], set()).add(state)
        for dirname, wanted in wanted_by_directory.items():
            directory = self.discovery_root / dirname
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.json")):
                candidate = self._load_state_candidate(path)
                if candidate.discovery_status in wanted:
                    candidates.append(candidate)
        candidates.sort(key=lambda item: (item.discovery_status, _identity_name(item), item.title, item.candidate_id))
        return candidates

    def get_candidate(self, candidate_id: str) -> DiscoveryCandidate:
        _require_safe_candidate_id(candidate_id)
        paths = self._find_candidate_paths(candidate_id)
        if not paths:
            raise DiscoveryQueueError(f"Candidate not found: {candidate_id}")
        if len(paths) > 1:
            joined = ", ".join(str(path) for path in paths)
            raise DiscoveryQueueError(f"Candidate has conflicting state files: {joined}")
        return load_candidate(paths[0])

    def validate_candidate(self, candidate_id: str) -> DiscoveryValidationResult:
        _require_safe_candidate_id(candidate_id)
        paths = self._find_candidate_paths(candidate_id)
        if not paths:
            raise DiscoveryQueueError(f"Candidate not found: {candidate_id}")
        if len(paths) > 1:
            result = DiscoveryValidationResult(candidate_id=candidate_id)
            _add_issue(
                result,
                "error",
                "conflicting_state_files",
                "candidate_id",
                "Candidate appears in more than one discovery state directory.",
            )
            return result
        return validate_candidate_file(paths[0])

    def validate_all(self) -> List[DiscoveryValidationResult]:
        results: List[DiscoveryValidationResult] = []
        for directory in sorted(set(STATUS_DIRECTORIES.values())):
            for path in sorted((self.discovery_root / directory).glob("*.json")):
                results.append(validate_candidate_file(path))
        return results

    def move_candidate(self, candidate_id: str, new_status: str, reason: str = "") -> DiscoveryCandidate:
        _require_safe_candidate_id(candidate_id)
        if new_status not in DISCOVERY_STATUSES:
            raise DiscoveryQueueError(f"Unknown discovery status: {new_status}")
        old_path = self._single_path(candidate_id)
        candidate = load_candidate(old_path)
        self._require_transition(candidate.discovery_status, new_status)
        candidate.discovery_status = new_status
        candidate.status_reason = reason
        candidate.updated_at = _now_iso()
        result = validate_candidate(candidate)
        if result.error_count:
            raise DiscoveryQueueError(_format_validation_errors(result))
        self._write_and_remove_old(candidate, old_path)
        return candidate

    def reject_candidate(self, candidate_id: str, reason: str) -> DiscoveryCandidate:
        return self.move_candidate(candidate_id, "rejected", reason=reason)

    def defer_candidate(self, candidate_id: str, reason: str) -> DiscoveryCandidate:
        return self.move_candidate(candidate_id, "deferred", reason=reason)

    def requeue_candidate(self, candidate_id: str, reason: str = "") -> DiscoveryCandidate:
        return self.move_candidate(candidate_id, "needs_review", reason=reason)

    def mark_duplicate(self, candidate_id: str, duplicate_of: str, reason: str = "") -> DiscoveryCandidate:
        _require_safe_candidate_id(candidate_id)
        _require_safe_candidate_id(duplicate_of, field_name="duplicate_of")
        if candidate_id == duplicate_of:
            raise DiscoveryQueueError("A candidate cannot be marked duplicate of itself.")
        self.get_candidate(duplicate_of)
        old_path = self._single_path(candidate_id)
        candidate = load_candidate(old_path)
        self._require_transition(candidate.discovery_status, "duplicate")
        candidate.discovery_status = "duplicate"
        candidate.duplicate_of = duplicate_of
        candidate.status_reason = reason
        candidate.updated_at = _now_iso()
        result = validate_candidate(candidate)
        if result.error_count:
            raise DiscoveryQueueError(_format_validation_errors(result))
        self._write_and_remove_old(candidate, old_path)
        return candidate

    def duplicate_hints(self, candidate: DiscoveryCandidate) -> List[DuplicateMatch]:
        matches: List[DuplicateMatch] = []
        for other in self.list_candidates():
            if other.candidate_id == candidate.candidate_id:
                continue
            reason = duplicate_reason(candidate, other)
            if reason:
                matches.append(
                    DuplicateMatch(
                        candidate_id=other.candidate_id,
                        status=other.discovery_status,
                        reason=reason,
                        source_path=self._single_path(other.candidate_id, allow_missing=True),
                    )
                )
        matches.extend(self._raw_capture_duplicate_hints(candidate))
        return matches

    def raw_capture_duplicate_keys(self) -> RawCaptureDuplicateKeys:
        keys = RawCaptureDuplicateKeys()
        for path, default_type in self._raw_capture_paths():
            try:
                opportunity = parse_opportunity_file(path, default_type=default_type)
            except (OSError, UnicodeError):
                continue
            discovery_candidate_id = opportunity.fields.get("discovery_candidate_id", "")
            if discovery_candidate_id:
                keys.candidate_ids.add(discovery_candidate_id)
            for field_name in ["source_url", "lead_source_url", "canonical_source_url"]:
                source_url = normalize_url(opportunity.fields.get(field_name, ""))
                if source_url:
                    keys.source_urls.add(source_url)
        return keys

    def accept_candidate(
        self,
        candidate_id: str,
        *,
        reason: str = "",
        conflict_review_status: str | None = None,
        opportunity_type: str | None = None,
    ) -> PromotionResult:
        """Accept and promote a candidate after explicit human review.

        Optional review overrides are applied only to the in-memory candidate
        used for promotion. They are persisted with the accepted state only
        after promotion succeeds, so validation failures leave queue state and
        raw captures unchanged.
        """
        _require_safe_candidate_id(candidate_id)
        old_path = self._single_path(candidate_id)
        candidate = load_candidate(old_path)
        if candidate.discovery_status != "accepted":
            self._require_transition(candidate.discovery_status, "accepted")
            if conflict_review_status is not None:
                candidate.conflict_review_status = str(conflict_review_status).strip()
            if opportunity_type is not None:
                candidate.opportunity_type = str(opportunity_type).strip()
            if reason:
                candidate.status_reason = str(reason).strip()
        elif reason or conflict_review_status is not None or opportunity_type is not None:
            raise DiscoveryQueueError("An already accepted candidate cannot be changed during idempotent promotion.")
        ensure_candidate_id(candidate)

        promotion_validation = validate_candidate_for_promotion(candidate)
        if promotion_validation.error_count:
            raise DiscoveryQueueError(_format_validation_errors(promotion_validation))

        route = route_for_candidate(candidate)
        target_dir = self._capture_dir(route)
        output_path = target_dir / safe_markdown_filename(candidate)
        existing_capture = self._raw_capture_for_candidate_id(candidate.candidate_id)
        if existing_capture:
            self._validate_existing_capture(existing_capture, candidate, route)
            candidate.discovery_status = "accepted"
            candidate.updated_at = _now_iso()
            self._write_and_remove_old(candidate, old_path)
            return PromotionResult(
                candidate_id=candidate.candidate_id,
                output_path=existing_capture,
                route=route,
                already_promoted=True,
                duplicate_matches=[],
            )

        duplicate_matches = self.duplicate_hints(candidate)
        blockers = [match for match in duplicate_matches if match.reason in HIGH_CONFIDENCE_DUPLICATE_REASONS]
        if blockers:
            details = "; ".join(f"{match.candidate_id} [{match.status}]: {match.reason}" for match in blockers)
            raise DiscoveryQueueError(f"High-confidence duplicate blocks promotion: {details}")

        if output_path.exists():
            existing_text = output_path.read_text(encoding="utf-8")
            if _capture_has_candidate_id(existing_text, candidate.candidate_id):
                self._validate_existing_capture(output_path, candidate, route)
                candidate.discovery_status = "accepted"
                candidate.updated_at = _now_iso()
                self._write_and_remove_old(candidate, old_path)
                return PromotionResult(
                    candidate_id=candidate.candidate_id,
                    output_path=output_path,
                    route=route,
                    already_promoted=True,
                    duplicate_matches=duplicate_matches,
                )
            raise DiscoveryQueueError(f"Refusing to overwrite existing capture: {output_path}")

        markdown = render_candidate_markdown(candidate)
        parsed = parse_opportunity_text(markdown, output_path, default_type=canonical_opportunity_type(candidate.opportunity_type))
        validation = validate_opportunity_capture(parsed)
        if validation.error_count:
            messages = "; ".join(f"{issue.code}: {issue.message}" for issue in validation.issues if issue.severity == "error")
            raise DiscoveryQueueError(f"Rendered Markdown failed opportunity validation: {messages}")

        target_dir.mkdir(parents=True, exist_ok=True)
        output_path.write_text(markdown, encoding="utf-8")
        candidate.discovery_status = "accepted"
        candidate.updated_at = _now_iso()
        try:
            self._write_and_remove_old(candidate, old_path)
        except OSError as exc:
            raise DiscoveryQueueError(f"Markdown capture was written but candidate state update failed: {exc}") from exc

        return PromotionResult(
            candidate_id=candidate.candidate_id,
            output_path=output_path,
            route=route,
            duplicate_matches=duplicate_matches,
        )

    def _capture_dir(self, route: str) -> Path:
        if route == "career":
            return self.root / "data" / "raw" / "job_posts"
        if route == "business":
            return self.root / "data" / "raw" / "contracting_opportunities"
        raise DiscoveryQueueError("Unknown promotion route.")

    def _path_for(self, candidate: DiscoveryCandidate) -> Path:
        dirname = STATUS_DIRECTORIES.get(candidate.discovery_status)
        if not dirname:
            raise DiscoveryQueueError(f"Unknown discovery status: {candidate.discovery_status}")
        return self._candidate_path(dirname, candidate.candidate_id)

    def _paths_for_status(self, status: str) -> List[Path]:
        dirname = STATUS_DIRECTORIES[status]
        directory = self.discovery_root / dirname
        if not directory.exists():
            return []
        paths = sorted(directory.glob("*.json"))
        if dirname == "inbox":
            paths = [path for path in paths if _candidate_file_status(path) == status]
        return paths

    def _find_candidate_paths(self, candidate_id: str) -> List[Path]:
        _require_safe_candidate_id(candidate_id)
        paths: List[Path] = []
        for dirname in sorted(set(STATUS_DIRECTORIES.values())):
            path = self._candidate_path(dirname, candidate_id)
            if path.exists():
                paths.append(path)
        return paths

    def _single_path(self, candidate_id: str, allow_missing: bool = False) -> Path | None:
        paths = self._find_candidate_paths(candidate_id)
        if not paths:
            if allow_missing:
                return None
            raise DiscoveryQueueError(f"Candidate not found: {candidate_id}")
        if len(paths) > 1:
            joined = ", ".join(str(path) for path in paths)
            raise DiscoveryQueueError(f"Candidate has conflicting state files: {joined}")
        return paths[0]

    def _write_and_remove_old(self, candidate: DiscoveryCandidate, old_path: Path) -> None:
        new_path = self._path_for(candidate)
        save_candidate(candidate, new_path)
        if old_path != new_path and old_path.exists():
            self._assert_path_under_directory(old_path, old_path.parent)
            old_path.unlink()

    def _require_transition(self, current: str, target: str) -> None:
        if target not in ALLOWED_TRANSITIONS.get(current, set()):
            raise DiscoveryQueueError(f"Invalid discovery transition: {current} -> {target}")

    def _raw_capture_duplicate_hints(self, candidate: DiscoveryCandidate) -> List[DuplicateMatch]:
        matches: List[DuplicateMatch] = []
        for path, default_type in self._raw_capture_paths():
            try:
                opportunity = parse_opportunity_file(path, default_type=default_type)
            except (OSError, UnicodeError):
                continue
            if opportunity.fields.get("discovery_candidate_id") == candidate.candidate_id:
                matches.append(
                    DuplicateMatch(
                        candidate_id=candidate.candidate_id,
                        status="raw_capture",
                        reason="same discovery candidate ID already exists in raw capture",
                        source_path=path,
                    )
                )
                continue
            source_url = normalize_url(opportunity.fields.get("source_url", ""))
            candidate_url = normalize_url(candidate.canonical_source_url)
            if source_url and candidate_url and source_url == candidate_url:
                matches.append(
                    DuplicateMatch(
                        candidate_id=opportunity.fields.get("discovery_candidate_id", path.stem),
                        status="raw_capture",
                        reason="same canonical source URL already exists in raw capture",
                        source_path=path,
                    )
                )
        return matches

    def _raw_capture_for_candidate_id(self, candidate_id: str) -> Path | None:
        _require_safe_candidate_id(candidate_id)
        for path, default_type in self._raw_capture_paths():
            try:
                opportunity = parse_opportunity_file(path, default_type=default_type)
            except (OSError, UnicodeError):
                continue
            if opportunity.fields.get("discovery_candidate_id") == candidate_id:
                return path
        return None

    def _validate_existing_capture(
        self,
        path: Path,
        candidate: DiscoveryCandidate,
        expected_route: str,
    ) -> None:
        """Reject recovery when a prior capture disagrees with current review values."""
        path = Path(path)
        job_dir = (self.root / "data" / "raw" / "job_posts").resolve()
        business_dir = (
            self.root / "data" / "raw" / "contracting_opportunities"
        ).resolve()
        parent = path.resolve().parent
        if parent == job_dir:
            capture_route = "career"
            default_type = "W-2 job"
        elif parent == business_dir:
            capture_route = "business"
            default_type = "prime subcontracting lead"
        else:
            raise DiscoveryQueueError(
                "Existing promoted capture is outside the supported raw-capture directories."
            )

        try:
            opportunity = parse_opportunity_file(path, default_type=default_type)
        except (OSError, UnicodeError, ValueError) as exc:
            raise DiscoveryQueueError(
                "Existing promoted capture could not be parsed for safe recovery."
            ) from exc
        validation = validate_opportunity_capture(opportunity)
        if validation.error_count:
            messages = "; ".join(
                f"{issue.code}: {issue.message}"
                for issue in validation.issues
                if issue.severity == "error"
            )
            raise DiscoveryQueueError(
                f"Existing promoted capture failed validation: {messages}"
            )

        expected_type = canonical_opportunity_type(candidate.opportunity_type)
        capture_type = canonical_opportunity_type(opportunity.opportunity_type)
        expected_conflict = _normalize_conflict(candidate.conflict_review_status)
        capture_conflict = _normalize_conflict(
            opportunity.fields.get("conflict_review", "")
        )
        capture_candidate_id = opportunity.fields.get(
            "discovery_candidate_id", ""
        ).strip()
        mismatches: List[str] = []
        if capture_route != expected_route:
            mismatches.append(f"route is {capture_route}, expected {expected_route}")
        if capture_type != expected_type:
            mismatches.append(
                f"opportunity type is {capture_type}, expected {expected_type}"
            )
        if capture_conflict != expected_conflict:
            mismatches.append(
                "conflict review is "
                f"{capture_conflict or 'missing'}, expected {expected_conflict or 'missing'}"
            )
        if capture_candidate_id != candidate.candidate_id:
            mismatches.append(
                "internal record ID does not match the candidate being recovered"
            )
        if mismatches:
            raise DiscoveryQueueError(
                "Existing promoted capture conflicts with the current reviewed values: "
                + "; ".join(mismatches)
                + ". Refresh and retry with the values already recorded in the capture, "
                "or inspect the capture before choosing a manual recovery."
            )

    def _raw_capture_paths(self) -> Iterable[tuple[Path, str]]:
        job_dir = self.root / "data" / "raw" / "job_posts"
        contracting_dir = self.root / "data" / "raw" / "contracting_opportunities"
        for path in sorted(job_dir.glob("*.md")):
            yield path, "W-2 job"
        for path in sorted(contracting_dir.glob("*.md")):
            yield path, "prime subcontracting lead"

    def _candidate_path(self, dirname: str, candidate_id: str) -> Path:
        _require_safe_candidate_id(candidate_id)
        directory = self.discovery_root / dirname
        return self._safe_child_path(directory, f"{candidate_id}.json")

    def _safe_child_path(self, directory: Path, filename: str) -> Path:
        directory_resolved = directory.resolve()
        path = (directory / filename).resolve()
        self._assert_path_under_directory(path, directory_resolved)
        return path

    @staticmethod
    def _assert_path_under_directory(path: Path, directory: Path) -> None:
        try:
            path.resolve().relative_to(directory.resolve())
        except ValueError as exc:
            raise DiscoveryQueueError(f"Resolved candidate path escapes expected queue directory: {path}") from exc

    def _load_state_candidate(self, path: Path) -> DiscoveryCandidate:
        # Validate and parse in one read; the file used to be parsed twice.
        result, candidate = _validate_and_load_candidate_file(path)
        if any(issue.code == "state_directory_mismatch" for issue in result.issues):
            raise DiscoveryQueueError(_format_validation_errors(result))
        if result.error_count or candidate is None:
            raise DiscoveryQueueError(_format_validation_errors(result))
        return candidate


def duplicate_reason(left: DiscoveryCandidate, right: DiscoveryCandidate) -> str:
    left_source = _norm(left.source_name)
    right_source = _norm(right.source_name)
    if (
        left_source
        and right_source
        and left_source == right_source
        and left.source_external_id
        and right.source_external_id
        and _norm(left.source_external_id) == _norm(right.source_external_id)
    ):
        return "same source name and external ID"

    left_url = normalize_url(left.canonical_source_url)
    right_url = normalize_url(right.canonical_source_url)
    if left_url and right_url and left_url == right_url:
        return "same normalized canonical source URL"

    if (
        _identity_name(left)
        and _identity_name(right)
        and left.title
        and right.title
        and left.location
        and right.location
        and _norm(_identity_name(left)) == _norm(_identity_name(right))
        and _norm(left.title) == _norm(right.title)
        and _norm(left.location) == _norm(right.location)
    ):
        return "same normalized company, title, and location"
    return ""


def _candidate_file_status(path: Path) -> str:
    try:
        return load_candidate(path).discovery_status
    except DiscoveryQueueError:
        return ""


def _capture_has_candidate_id(text: str, candidate_id: str) -> bool:
    pattern = re.compile(r"^\s*Discovery Candidate ID:\s*(?P<value>\S+)\s*$", re.MULTILINE)
    match = pattern.search(text)
    return bool(match and match.group("value") == candidate_id)


def _format_validation_errors(result: DiscoveryValidationResult) -> str:
    errors = [issue for issue in result.issues if issue.severity == "error"]
    if not errors:
        return "Discovery candidate validation failed."
    return "; ".join(f"{issue.code}: {issue.message}" for issue in errors)


def _require_safe_candidate_id(candidate_id: str, field_name: str = "candidate_id") -> None:
    result = DiscoveryValidationResult(candidate_id=candidate_id)
    _add_candidate_id_issues(result, candidate_id, field_name)
    if result.error_count:
        raise DiscoveryQueueError(_format_validation_errors(result))


def _add_candidate_id_issues(result: DiscoveryValidationResult, candidate_id: str, field_name: str) -> None:
    if not candidate_id:
        _add_issue(result, "error", f"missing_{field_name}", field_name, f"{field_name} is required.")
        return
    if candidate_id != candidate_id.strip():
        _add_issue(
            result,
            "error",
            f"unsafe_{field_name}",
            field_name,
            f"{field_name} must not contain leading or trailing whitespace.",
        )
        return
    if not CANDIDATE_ID_RE.fullmatch(candidate_id):
        _add_issue(
            result,
            "error",
            f"unsafe_{field_name}",
            field_name,
            f"{field_name} must use only letters, numbers, dots, underscores, and hyphens, up to 96 characters.",
        )
        return
    if ".." in candidate_id:
        _add_issue(
            result,
            "error",
            f"unsafe_{field_name}",
            field_name,
            f"{field_name} must not contain '..'.",
        )


def _add_issue(
    result: DiscoveryValidationResult,
    severity: str,
    code: str,
    field: str,
    message: str,
) -> None:
    result.issues.append(DiscoveryValidationIssue(severity=severity, code=code, field=field, message=message))


def _merge_issues(left: DiscoveryValidationResult, right: DiscoveryValidationResult) -> None:
    left.issues.extend(right.issues)


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return bool(value)


def _valid_iso_timestamp(value: str) -> bool:
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _valid_http_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc) and not re.search(r"\s", value)


def _date_part(value: str) -> str:
    if not value:
        return ""
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return parsed.date().isoformat()


def _identity_name(candidate: DiscoveryCandidate) -> str:
    return candidate.company.strip() or candidate.customer.strip() or candidate.prime.strip()


def _normalize_conflict(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.strip().lower()).strip()


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
}
