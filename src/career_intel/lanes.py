"""Generalized career/consulting lanes and reason tags with legacy aliases (Slice E1.3a)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from .workspace_profile import WorkspaceProfile

CANONICAL_OPPORTUNITY_LANES: tuple[str, ...] = (
    "personal_career",
    "consulting",
    "both",
)
DASHBOARD_OPPORTUNITY_LANES: tuple[str, ...] = (
    "personal_career",
    "consulting",
    "both",
    "unknown",
)
OPPORTUNITY_LANE_ALIASES: dict[str, str] = {
    "chatterguru": "consulting",
    "chatterguru_business": "consulting",
}

CANONICAL_REASON_TAGS: tuple[str, ...] = (
    "wrong_location",
    "wrong_seniority",
    "wrong_discipline",
    "incidental_keyword_match",
    "compensation_too_low",
    "clearance_mismatch",
    "strong_domain_fit",
    "strong_transferable_fit",
    "technical_leadership",
    "remote_or_local",
    "strategic_consulting_fit",
    "other",
)
REASON_TAG_ALIASES: dict[str, str] = {
    "remote_or_dmv": "remote_or_local",
    "strategic_chatterguru_fit": "strategic_consulting_fit",
}


def normalize_opportunity_lane(
    value: str,
    *,
    allow_unknown: bool = False,
) -> str:
    """Resolve canonical opportunity lane IDs and legacy aliases (e.g. chatterguru)."""
    cleaned = str(value or "").strip()
    mapped = OPPORTUNITY_LANE_ALIASES.get(cleaned, cleaned)
    allowed = DASHBOARD_OPPORTUNITY_LANES if allow_unknown else CANONICAL_OPPORTUNITY_LANES
    if mapped in allowed:
        return mapped
    return cleaned


def is_valid_opportunity_lane(value: str, *, allow_unknown: bool = False) -> bool:
    cleaned = str(value or "").strip()
    mapped = OPPORTUNITY_LANE_ALIASES.get(cleaned, cleaned)
    allowed = DASHBOARD_OPPORTUNITY_LANES if allow_unknown else CANONICAL_OPPORTUNITY_LANES
    return mapped in allowed


def normalize_reason_tag(tag: str) -> str:
    """Resolve canonical feedback reason tags and legacy aliases (e.g. remote_or_dmv)."""
    cleaned = str(tag or "").strip()
    return REASON_TAG_ALIASES.get(cleaned, cleaned)


def normalize_reason_tags(tags: Iterable[str]) -> list[str]:
    """Normalize and deduplicate reason tags in canonical display order."""
    normalized_set: set[str] = set()
    unknown: list[str] = []
    for raw in tags:
        cleaned = normalize_reason_tag(raw)
        if not cleaned:
            continue
        if cleaned in CANONICAL_REASON_TAGS:
            normalized_set.add(cleaned)
        elif cleaned not in unknown:
            unknown.append(cleaned)
    ordered = [tag for tag in CANONICAL_REASON_TAGS if tag in normalized_set]
    ordered.extend(unknown)
    return ordered


def lane_display_name(
    lane: str,
    profile: WorkspaceProfile | None = None,
) -> str:
    """Return a plain-language display label for a lane using the active profile."""
    canonical = normalize_opportunity_lane(lane, allow_unknown=True)
    if canonical == "personal_career":
        if profile is not None and profile.lanes.personal_display_name:
            return profile.lanes.personal_display_name
        return "Personal career"
    if canonical == "consulting":
        if (
            profile is not None
            and profile.source_kind != "neutral_default"
            and profile.lanes.consulting_display_name
        ):
            return profile.lanes.consulting_display_name
        return "Consulting"
    if canonical == "both":
        return "Both"
    if canonical == "unknown":
        return "Not recorded"
    return str(lane or "Not recorded").strip() or "Not recorded"


def reason_tag_display_name(
    tag: str,
    profile: WorkspaceProfile | None = None,
) -> str:
    """Return a plain-language display label for a reason tag using the active profile."""
    canonical = normalize_reason_tag(tag)
    if canonical == "remote_or_local":
        region = (
            profile.geography.region_label.strip()
            if profile is not None and profile.geography.region_label
            else ""
        )
        return f"Remote or {region}" if region else "Remote or local"
    if canonical == "strategic_consulting_fit":
        if (
            profile is not None
            and profile.source_kind != "neutral_default"
            and profile.lanes.consulting_display_name
            and profile.lanes.consulting_display_name != "Consulting & Advisory"
        ):
            return f"Strategic {profile.lanes.consulting_display_name} fit"
        return "Strategic consulting fit"
    return canonical.replace("_", " ").capitalize() if canonical else ""
