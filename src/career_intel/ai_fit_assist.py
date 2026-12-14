"""Optional AI fit commentary and badged company/title discovery suggestions (Slice E4.3).

Keeps optional AI commentary strictly separate from deterministic rule-based
scores, posted pay, and listing confidence. Every AI-suggested company or
adjacent title is permanently badged ``AI suggestion: verify official source``
with ``verification_status="unverified_ai_suggestion"`` and must route through
official-source verification (E3.5) before any scanning or watchlist addition.

Outbound privacy contract for ``model_fn``: this module never talks to a
provider itself. It hands ``model_fn`` a JSON string whose top-level keys are
all members of ``career_intel.ai_provider.ALLOWED_EVIDENCE_FIELDS`` (see
``FIT_ASSIST_PAYLOAD_KEYS`` and ``COMPANY_DISCOVERY_PAYLOAD_KEYS``). Callers
MUST supply a ``model_fn`` that routes that payload through the AI provider
layer: build an exact preview with ``ai_provider.build_outbound_preview``, show
it to the user, and only send via ``ai_provider.invoke_ai_request`` with
``preview_approved=True`` and the approved ``payload_sha256``. A ``model_fn``
that calls a provider SDK or HTTP endpoint directly bypasses the payload
firewall, key isolation, cost caps, and preview consent, and is not allowed.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .company_directory import BLOCKED_AGGREGATOR_DOMAINS, _is_private_or_local_host
from .discovery import DiscoveryCandidate
from .listing_confidence import ListingConfidenceResult, assess_listing_confidence
from .models import ScoredOpportunity
from .workspace_profile import WorkspaceProfile

AI_FIT_ASSIST_SCHEMA_VERSION = "1"
AI_COMMENTARY_BADGE = "AI commentary (separate from score, pay, and listing confidence)"
AI_SUGGESTION_BADGE = "AI suggestion: verify official source"
UNVERIFIED_AI_STATUS = "unverified_ai_suggestion"

_ALLOWED_FIT_KEYS = frozenset({"transferable_skills", "adjacent_fit_notes", "caution_notes"})
_FORBIDDEN_OVERRIDE_KEYS = frozenset(
    {"score", "total_score", "pay", "salary", "compensation", "listing_confidence", "confidence_level"}
)
_ALLOWED_SUGGESTION_ROOT_KEYS = frozenset({"companies", "adjacent_titles"})
_ALLOWED_COMPANY_ITEM_KEYS = frozenset({"company_name", "rationale", "suggested_official_url", "adjacent_titles"})
MAX_SUGGESTIONS = 12

# Top-level keys this module sends to ``model_fn``. Every key must stay within
# ``career_intel.ai_provider.ALLOWED_EVIDENCE_FIELDS`` so the payload passes the
# provider firewall unchanged.
FIT_ASSIST_PAYLOAD_KEYS = frozenset(
    {"workflow", "target_role", "target_company", "approved_capabilities"}
)
COMPANY_DISCOVERY_PAYLOAD_KEYS = frozenset({"workflow", "approved_profile_summary"})
_NUMERIC_LABEL_RE = re.compile(r"(?:0x[0-9a-f]*|[0-9]+)")


class AIFitAssistError(ValueError):
    """Raised when optional AI fit or discovery suggestion payloads violate safety rules."""


@dataclass(frozen=True)
class DeterministicFactsSnapshot:
    """Immutable rule-based facts preserved separately from optional AI commentary."""

    total_score: float | None
    compensation_text: str
    listing_confidence_level: str
    listing_confidence_warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_score": self.total_score,
            "compensation_text": self.compensation_text,
            "listing_confidence_level": self.listing_confidence_level,
            "listing_confidence_warnings": list(self.listing_confidence_warnings),
        }


@dataclass(frozen=True)
class AIFitOverlay:
    """Optional transferable-fit notes kept strictly separate from rule-based facts."""

    facts: DeterministicFactsSnapshot
    ai_enabled: bool
    commentary_badge: str
    transferable_skills: tuple[str, ...] = ()
    adjacent_fit_notes: tuple[str, ...] = ()
    caution_notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": AI_FIT_ASSIST_SCHEMA_VERSION,
            "deterministic_facts": self.facts.to_dict(),
            "ai_commentary": {
                "enabled": self.ai_enabled,
                "badge": self.commentary_badge,
                "transferable_skills": list(self.transferable_skills),
                "adjacent_fit_notes": list(self.adjacent_fit_notes),
                "caution_notes": list(self.caution_notes),
            },
        }


@dataclass(frozen=True)
class AICompanySuggestion:
    """One AI-suggested employer permanently marked unverified until E3.5 verification."""

    company_name: str
    rationale: str
    suggested_official_url: str = ""
    adjacent_titles: tuple[str, ...] = ()
    badge: str = AI_SUGGESTION_BADGE
    verification_status: str = UNVERIFIED_AI_STATUS

    def __post_init__(self) -> None:
        name = " ".join(str(self.company_name or "").split()).strip()
        if not name:
            raise AIFitAssistError("AICompanySuggestion.company_name must be non-empty.")
        object.__setattr__(self, "company_name", name[:120])

        rationale_clean = " ".join(str(self.rationale or "").split()).strip()
        if not rationale_clean:
            raise AIFitAssistError("AICompanySuggestion.rationale must be non-empty.")
        object.__setattr__(self, "rationale", rationale_clean[:400])

        if self.badge != AI_SUGGESTION_BADGE:
            raise AIFitAssistError(f"AICompanySuggestion.badge must be {AI_SUGGESTION_BADGE!r}.")
        if self.verification_status != UNVERIFIED_AI_STATUS:
            raise AIFitAssistError(
                f"AICompanySuggestion.verification_status must be {UNVERIFIED_AI_STATUS!r}; "
                "route through official-source verification (E3.5) before scanning."
            )

        url = str(self.suggested_official_url or "").strip()
        if url:
            parsed = urlparse(url)
            host = (parsed.hostname or "").strip().lower().rstrip(".")
            if parsed.scheme.lower() != "https" or not host or "." not in host:
                raise AIFitAssistError(
                    f"Suggested official URL must be an https:// public domain URL, got {url!r}."
                )
            if parsed.username or parsed.password:
                raise AIFitAssistError("Suggested official URL must not embed credentials.")
            if _is_ip_literal_host(host):
                raise AIFitAssistError(
                    f"Suggested official URL must use a domain name, not an IP literal: {host!r}."
                )
            if _is_private_or_local_host(host) or host.endswith(".localhost"):
                raise AIFitAssistError(
                    f"Suggested official URL must not point to a local/private host: {host!r}."
                )
            for blocked in BLOCKED_AGGREGATOR_DOMAINS:
                if host == blocked or host.endswith(f".{blocked}"):
                    raise AIFitAssistError(
                        f"AI company suggestion cannot point to aggregator domain {host!r}."
                    )
        object.__setattr__(self, "suggested_official_url", url)

    def to_dict(self) -> dict[str, Any]:
        return {
            "company_name": self.company_name,
            "rationale": self.rationale,
            "suggested_official_url": self.suggested_official_url,
            "adjacent_titles": list(self.adjacent_titles),
            "badge": self.badge,
            "verification_status": self.verification_status,
            "requires_e3_5_verification": True,
        }


@dataclass(frozen=True)
class AIAdjacentTitleSuggestion:
    """One AI-suggested adjacent title, badged and unverified like company suggestions."""

    title: str
    badge: str = AI_SUGGESTION_BADGE
    verification_status: str = UNVERIFIED_AI_STATUS

    def __post_init__(self) -> None:
        if not isinstance(self.title, str):
            raise AIFitAssistError("AIAdjacentTitleSuggestion.title must be a string.")
        title = " ".join(self.title.split()).strip()
        if not title:
            raise AIFitAssistError("AIAdjacentTitleSuggestion.title must be non-empty.")
        object.__setattr__(self, "title", title[:240])
        if self.badge != AI_SUGGESTION_BADGE:
            raise AIFitAssistError(
                f"AIAdjacentTitleSuggestion.badge must be {AI_SUGGESTION_BADGE!r}."
            )
        if self.verification_status != UNVERIFIED_AI_STATUS:
            raise AIFitAssistError(
                f"AIAdjacentTitleSuggestion.verification_status must be {UNVERIFIED_AI_STATUS!r}."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "badge": self.badge,
            "verification_status": self.verification_status,
        }


@dataclass(frozen=True)
class AIDiscoverySuggestions:
    """Badged company and adjacent-title suggestions from optional AI assist."""

    ai_enabled: bool
    badge: str
    companies: tuple[AICompanySuggestion, ...] = ()
    adjacent_titles: tuple[AIAdjacentTitleSuggestion, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": AI_FIT_ASSIST_SCHEMA_VERSION,
            "ai_enabled": self.ai_enabled,
            "badge": self.badge,
            "companies": [c.to_dict() for c in self.companies],
            "adjacent_titles": [t.to_dict() for t in self.adjacent_titles],
            "warnings": list(self.warnings),
        }


def _is_ip_literal_host(host: str) -> bool:
    """True for IPv4/IPv6 literals, including short or hex forms like ``127.1``."""
    bare = host.strip("[]")
    try:
        ipaddress.ip_address(bare)
        return True
    except ValueError:
        pass
    last_label = bare.rsplit(".", 1)[-1]
    return bool(_NUMERIC_LABEL_RE.fullmatch(last_label))


def _strip_json_fences(raw_json: str) -> str:
    text = str(raw_json or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    return text


def _clean_list(raw: Any, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise AIFitAssistError(f"Field '{field_name}' must be a list of strings.")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        cleaned = " ".join(item.split()).strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            out.append(cleaned[:240])
    return tuple(out[:MAX_SUGGESTIONS])


def build_fit_assist_overlay(
    *,
    scored: ScoredOpportunity | None = None,
    candidate: DiscoveryCandidate | None = None,
    listing_confidence: ListingConfidenceResult | None = None,
    profile: WorkspaceProfile | None = None,
    model_fn: Callable[[str], str] | None = None,
) -> AIFitOverlay:
    """Attach optional AI transferable-fit commentary without mutating deterministic facts.

    ``model_fn`` receives a JSON string with only ``FIT_ASSIST_PAYLOAD_KEYS``
    and must route it through ``ai_provider.build_outbound_preview`` plus
    user approval and ``ai_provider.invoke_ai_request``; it must never call a
    provider directly. ``None`` keeps the offline path (no AI commentary).
    """
    conf = listing_confidence
    if conf is None and candidate is not None:
        conf = assess_listing_confidence(candidate)

    total_score = round(float(scored.score.total), 1) if scored is not None else None
    comp_text = ""
    if candidate is not None and candidate.compensation_text:
        comp_text = candidate.compensation_text
    elif scored is not None and scored.opportunity.salary_range:
        comp_text = scored.opportunity.salary_range

    facts = DeterministicFactsSnapshot(
        total_score=total_score,
        compensation_text=comp_text or "Unknown (not posted)",
        listing_confidence_level=conf.level if conf is not None else "unavailable",
        listing_confidence_warnings=conf.warnings if conf is not None else (),
    )

    if model_fn is None:
        return AIFitOverlay(
            facts=facts,
            ai_enabled=False,
            commentary_badge=AI_COMMENTARY_BADGE,
        )

    prompt_payload = {
        "workflow": "fit_assist",
        "target_role": (
            candidate.title if candidate is not None else (scored.opportunity.title if scored is not None else "")
        ),
        "target_company": (
            candidate.company if candidate is not None else (scored.opportunity.company if scored is not None else "")
        ),
        "approved_capabilities": list(profile.domains) if profile is not None else [],
    }
    raw = model_fn(json.dumps(prompt_payload, sort_keys=True))
    try:
        parsed = json.loads(_strip_json_fences(raw))
    except json.JSONDecodeError as exc:
        raise AIFitAssistError(f"AI fit assist response was not valid JSON: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise AIFitAssistError("AI fit assist JSON root must be an object.")

    keys = {str(k) for k in parsed.keys()}
    forbidden = sorted(keys & _FORBIDDEN_OVERRIDE_KEYS)
    if forbidden:
        raise AIFitAssistError(
            f"AI fit commentary must not override deterministic fields: {', '.join(forbidden)}."
        )
    unknown = sorted(keys - _ALLOWED_FIT_KEYS)
    if unknown:
        raise AIFitAssistError(
            f"AI fit commentary contained unsupported keys: {', '.join(unknown)}."
        )

    return AIFitOverlay(
        facts=facts,
        ai_enabled=True,
        commentary_badge=AI_COMMENTARY_BADGE,
        transferable_skills=_clean_list(parsed.get("transferable_skills"), "transferable_skills"),
        adjacent_fit_notes=_clean_list(parsed.get("adjacent_fit_notes"), "adjacent_fit_notes"),
        caution_notes=_clean_list(parsed.get("caution_notes"), "caution_notes"),
    )


def build_ai_company_suggestions(
    profile: WorkspaceProfile,
    *,
    model_fn: Callable[[str], str] | None = None,
) -> AIDiscoverySuggestions:
    """Return badged AI company and adjacent-title suggestions routed to E3.5 verification.

    ``model_fn`` receives a JSON string with only
    ``COMPANY_DISCOVERY_PAYLOAD_KEYS`` and must route it through
    ``ai_provider.build_outbound_preview`` plus user approval and
    ``ai_provider.invoke_ai_request``; it must never call a provider directly.
    ``None`` keeps the offline path (no suggestions).

    Company items whose ``company_name``, ``rationale`` or
    ``suggested_official_url`` is not a string (null, number, object, list)
    are skipped and reported in ``warnings``.
    """
    if model_fn is None:
        return AIDiscoverySuggestions(ai_enabled=False, badge=AI_SUGGESTION_BADGE)

    prompt_payload = {
        "workflow": "company_discovery_assist",
        "approved_profile_summary": {
            "target_role_families": list(profile.target_role_families),
            "domains": list(profile.domains),
            "region_label": profile.geography.region_label,
            "remote_preference": profile.geography.remote_preference,
        },
    }
    raw = model_fn(json.dumps(prompt_payload, sort_keys=True))
    try:
        parsed = json.loads(_strip_json_fences(raw))
    except json.JSONDecodeError as exc:
        raise AIFitAssistError(f"AI company suggestion response was not valid JSON: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise AIFitAssistError("AI company suggestion JSON root must be an object.")

    unknown_root = sorted({str(k) for k in parsed.keys()} - _ALLOWED_SUGGESTION_ROOT_KEYS)
    if unknown_root:
        raise AIFitAssistError(
            f"AI company suggestion JSON contained unsupported keys: {', '.join(unknown_root)}."
        )

    raw_companies = parsed.get("companies") or []
    if not isinstance(raw_companies, list):
        raise AIFitAssistError("Field 'companies' must be a list of company suggestion objects.")

    suggestions: list[AICompanySuggestion] = []
    warnings: list[str] = []
    seen_names: set[str] = set()
    for idx, item in enumerate(raw_companies[:MAX_SUGGESTIONS]):
        if not isinstance(item, Mapping):
            raise AIFitAssistError("Each item in 'companies' must be an object.")
        unknown_item = sorted({str(k) for k in item.keys()} - _ALLOWED_COMPANY_ITEM_KEYS)
        if unknown_item:
            raise AIFitAssistError(
                f"Company suggestion contained unsupported keys: {', '.join(unknown_item)}."
            )
        company_name = item.get("company_name")
        rationale = item.get("rationale")
        official_url = item.get("suggested_official_url", "")
        bad_fields = [
            name
            for name, value in (
                ("company_name", company_name),
                ("rationale", rationale),
                ("suggested_official_url", official_url),
            )
            if not isinstance(value, str)
        ]
        if bad_fields:
            warnings.append(
                f"Skipped company suggestion #{idx + 1}: {', '.join(bad_fields)} "
                "must be a string."
            )
            continue
        sug = AICompanySuggestion(
            company_name=company_name,
            rationale=rationale,
            suggested_official_url=official_url,
            adjacent_titles=_clean_list(item.get("adjacent_titles"), "adjacent_titles"),
            badge=AI_SUGGESTION_BADGE,
            verification_status=UNVERIFIED_AI_STATUS,
        )
        key = sug.company_name.casefold()
        if key not in seen_names:
            seen_names.add(key)
            suggestions.append(sug)

    return AIDiscoverySuggestions(
        ai_enabled=True,
        badge=AI_SUGGESTION_BADGE,
        companies=tuple(suggestions),
        adjacent_titles=tuple(
            AIAdjacentTitleSuggestion(title=title)
            for title in _clean_list(parsed.get("adjacent_titles"), "adjacent_titles")
        ),
        warnings=tuple(warnings),
    )
