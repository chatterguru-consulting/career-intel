"""Evidence-based confidence that a public job listing is actionable.

Listing confidence is intentionally separate from role fit. It describes the
public evidence attached to a normalized posting; it does not predict an
interview, an offer, or whether an employer will ultimately fill the role.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone

from .discovery import DiscoveryCandidate

LISTING_CONFIDENCE_LEVELS = (
    "high",
    "medium",
    "low",
    "needs_verification",
    "unavailable",
)

OFFICIAL_STRUCTURED_POLICIES = {
    "approved_structured_public",
    "tier_1_structured_public",
}
OFFICIAL_PUBLIC_PAGE_POLICIES = {
    "approved_public_page",
    "tier_2_public_company_page",
}

_WARNING_ORDER = (
    "contingent_award",
    "pending_funding",
    "customer_approval",
    "evergreen_posting",
    "future_opportunity",
    "general_application",
    "candidate_pipeline",
    "future_dated",
    "older_posting",
    "aging_posting",
    "posting_date_unavailable",
)

_WARNING_LABELS = {
    "contingent_award": "Contingent on a contract or task-order award",
    "pending_funding": "Pending or subject to funding",
    "customer_approval": "Pending or subject to customer approval",
    "evergreen_posting": "Evergreen or continuous-recruitment posting",
    "future_opportunity": "Future opportunity rather than a confirmed immediate opening",
    "general_application": "General application or talent-community intake",
    "candidate_pipeline": "Candidate-pipeline posting",
    "future_dated": "Public source date is in the future",
    "older_posting": "Public source date is more than 180 days old",
    "aging_posting": "Public source date is more than 90 days old",
    "posting_date_unavailable": "Public posting date is not available",
}

_MATERIAL_WARNING_CODES = {
    "contingent_award",
    "pending_funding",
    "customer_approval",
    "evergreen_posting",
    "future_opportunity",
    "general_application",
    "candidate_pipeline",
    "future_dated",
    "older_posting",
}

_SIGNAL_PATTERNS = {
    "contingent_award": (
        re.compile(
            r"\bcontingent\s+(?:on|upon)\s+(?:the\s+)?"
            r"(?:(?:successful|pending|receipt\s+of|company(?:'s)?)\s+)?"
            r"(?:contract|task\s+order|program)\s+award\b"
        ),
        re.compile(
            r"\bcontingent\s+(?:on|upon)\s+(?:the\s+)?"
            r"(?:(?:successful|pending|receipt\s+of|company(?:'s)?)\s+)?"
            r"award\s+(?:of|for)\s+(?:the\s+)?"
            r"(?:contract|task\s+order|program)\b"
        ),
        re.compile(
            r"\b(?:pending|subject\s+to)\s+(?:a\s+|the\s+)?"
            r"(?:contract|task\s+order|program)\s+award\b"
        ),
        re.compile(
            r"\b(?:pending|subject\s+to)\s+(?:a\s+|the\s+)?"
            r"award\s+(?:of|for)\s+(?:the\s+)?"
            r"(?:contract|task\s+order|program)\b"
        ),
    ),
    "pending_funding": (
        re.compile(
            r"\b(?:contingent\s+(?:on|upon)|subject\s+to|pending|dependent\s+on)"
            r"\s+(?:the\s+)?(?:availability\s+of\s+)?funding\b"
        ),
        re.compile(r"\bfunding\s+(?:approval|availability)\s+(?:is\s+)?required\b"),
    ),
    "customer_approval": (
        re.compile(
            r"\b(?:contingent\s+(?:on|upon)|subject\s+to|pending|requires?)"
            r"\s+(?:the\s+)?customer\s+approval\b"
        ),
        re.compile(r"\bcustomer\s+approval\s+(?:is\s+)?required\b"),
    ),
    "evergreen_posting": (
        re.compile(r"\bevergreen\s+(?:requisition|position|posting|role)\b"),
        re.compile(r"\bcontinuous\s+(?:recruitment|hiring)\b"),
        re.compile(r"\bongoing\s+hiring\s+need\b"),
    ),
    "future_opportunity": (
        re.compile(r"\bfuture\s+(?:job\s+)?opportunit(?:y|ies)\b"),
        re.compile(r"\bnot\s+(?:an\s+)?immediate\s+opening\b"),
        re.compile(r"\bposition\s+is\s+not\s+currently\s+open\b"),
        re.compile(r"\banticipated\s+future\s+(?:opening|role|position)\b"),
    ),
    "general_application": (
        re.compile(r"\bgeneral\s+application\b"),
        re.compile(r"\bjoin\s+(?:our\s+)?talent\s+(?:community|network)\b"),
        re.compile(r"\bsubmit\s+(?:your\s+)?resume\s+for\s+future\s+consideration\b"),
    ),
    "candidate_pipeline": (
        re.compile(r"\b(?:candidate|talent)\s+pipeline\b"),
        re.compile(r"\bpipeline\s+(?:requisition|posting|position)\b"),
        re.compile(r"\bbuild(?:ing)?\s+(?:a\s+)?pipeline\s+of\s+candidates\b"),
    ),
}

_NEGATED_CONTINGENCY_PATTERNS = (
    re.compile(
        r"\b(?:not|no\s+longer)\s+contingent\s+(?:on|upon)\b.{0,80}"
        r"\b(?:award|funding|customer\s+approval)\b"
    ),
    re.compile(
        r"\bnot\s+subject\s+to\b.{0,80}" r"\b(?:award|funding|customer\s+approval)\b"
    ),
)


@dataclass(frozen=True)
class ListingConfidenceResult:
    level: str
    evidence: tuple[str, ...] = ()
    warning_codes: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    source_date: str = ""
    source_date_kind: str = ""
    age_days: int | None = None

    @property
    def summary(self) -> str:
        if self.warnings:
            return self.warnings[0]
        if self.evidence:
            return self.evidence[0]
        return "Verify the public listing before acting."


def assess_listing_confidence(
    candidate: DiscoveryCandidate,
    *,
    verified_job_url: str = "",
    assessed_at: datetime | None = None,
) -> ListingConfidenceResult:
    """Assess normalized public evidence without changing candidate state."""
    now = _utc_datetime(assessed_at or datetime.now(timezone.utc))
    evidence: list[str] = []
    warning_codes = list(_posting_language_warning_codes(candidate))

    official_structured_source = (
        candidate.source_type == "structured_public_api"
        and candidate.source_policy in OFFICIAL_STRUCTURED_POLICIES
    )
    official_public_page = (
        candidate.source_type == "public_career_page"
        and candidate.source_policy in OFFICIAL_PUBLIC_PAGE_POLICIES
    )
    official_source = official_structured_source or official_public_page
    stable_identity = bool(
        str(candidate.source_external_id or "").strip()
        and str(candidate.candidate_id or "").strip()
    )
    verified_job_link = bool(str(verified_job_url or "").strip())
    public_content = bool(
        candidate.public_content_available
        and str(candidate.public_content or "").strip()
    )

    if official_structured_source:
        evidence.append("Official structured public source")
    elif official_public_page:
        evidence.append("Official employer public career page")
    if stable_identity:
        evidence.append("Stable provider job identity")
    if verified_job_link:
        evidence.append("Verified public job link")
    if public_content:
        evidence.append("Public job description available")

    source_date, source_date_kind = _candidate_source_date(candidate)
    parsed_date = _parse_timestamp(source_date)
    age_days: int | None = None
    if parsed_date is not None:
        age_days = (now.date() - parsed_date.date()).days
        if age_days < -1:
            warning_codes.append("future_dated")
        elif age_days > 180:
            warning_codes.append("older_posting")
        elif age_days > 90:
            warning_codes.append("aging_posting")
        else:
            evidence.append(
                f"Public {_date_kind_label(source_date_kind)} is {max(0, age_days)} days old"
            )
    else:
        source_date = ""
        source_date_kind = ""
        warning_codes.append("posting_date_unavailable")

    warning_codes = _ordered_unique(warning_codes, _WARNING_ORDER)
    warnings = tuple(_WARNING_LABELS[code] for code in warning_codes)

    if any(code in _MATERIAL_WARNING_CODES for code in warning_codes):
        level = "low"
    elif (
        official_source
        and stable_identity
        and verified_job_link
        and public_content
        and parsed_date is not None
        and age_days is not None
        and 0 <= age_days <= 90
    ):
        level = "high"
    elif official_source and stable_identity and verified_job_link:
        level = "medium"
    else:
        level = "needs_verification"

    return ListingConfidenceResult(
        level=level,
        evidence=tuple(_unique(evidence)),
        warning_codes=tuple(warning_codes),
        warnings=warnings,
        source_date=source_date,
        source_date_kind=source_date_kind,
        age_days=age_days,
    )


def _posting_language_warning_codes(
    candidate: DiscoveryCandidate,
) -> tuple[str, ...]:
    text = _listing_text(candidate)
    if not text:
        return ()
    contingency_text = text
    for pattern in _NEGATED_CONTINGENCY_PATTERNS:
        contingency_text = pattern.sub(" ", contingency_text)

    matched: list[str] = []
    for code, patterns in _SIGNAL_PATTERNS.items():
        search_text = (
            contingency_text
            if code in {"contingent_award", "pending_funding", "customer_approval"}
            else text
        )
        if any(pattern.search(search_text) for pattern in patterns):
            matched.append(code)
    return tuple(_ordered_unique(matched, _WARNING_ORDER))


def _listing_text(candidate: DiscoveryCandidate) -> str:
    values = (
        candidate.title,
        candidate.short_excerpt,
        candidate.public_content,
    )
    return " ".join(
        " ".join(str(value or "").casefold().split())
        for value in values
        if str(value or "").strip()
    )


def _candidate_source_date(candidate: DiscoveryCandidate) -> tuple[str, str]:
    provider_dates = (
        ("greenhouse_first_published", "published"),
        ("ashby_published_at", "published"),
        ("lever_created_at", "published"),
        ("successfactors_date_posted", "published"),
        ("smartrecruiters_released_date", "published"),
    )
    for key, kind in provider_dates:
        value = candidate.extra_fields.get(key)
        if isinstance(value, str) and _parse_timestamp(value) is not None:
            return value.strip(), kind
    if _parse_timestamp(candidate.source_updated_at) is not None:
        return candidate.source_updated_at.strip(), "updated"
    return "", ""


def _parse_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _utc_datetime(parsed)


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _date_kind_label(value: str) -> str:
    return "posting date" if value == "published" else "source update"


def _ordered_unique(values: Iterable[str], order: Iterable[str]) -> list[str]:
    present = set(values)
    return [value for value in order if value in present]


def _unique(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result
