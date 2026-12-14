"""Deterministic, read-only filtering for the Find Jobs workspace."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence

from .discovery_preview import (
    DISCOVERY_PREVIEW_SORTS,
    DiscoveryCandidatePreview,
    sort_discovery_candidate_previews,
)
from .discovery_relevance import REVIEW_BANDS
from .workspace_profile import GeographyProfile, WorkspaceProfile

DISCOVERY_GEOGRAPHY_VIEWS = (
    "local_remote",
    "remote_only",
    "local_only",
    "local_remote_unclear",
    "all",
)
DISCOVERY_GEOGRAPHY_VIEW_ALIASES = {
    "dmv_remote": "local_remote",
    "dmv_only": "local_only",
    "dmv_remote_unclear": "local_remote_unclear",
}
DISCOVERY_GEOGRAPHY_CATEGORIES = ("remote", "local", "unclear", "distant")
DISCOVERY_WORKSPACE_SORTS = (
    "fit_desc",
    "annual_ceiling_desc",
    "annual_ceiling_evidence_desc",
    "required_evidence_review",
)

_UNKNOWN_LOCATION_VALUES = {
    "",
    "unknown",
    "not stated",
    "not available",
    "n a",
    "na",
    "tbd",
    "to be determined",
}
_BROAD_LOCATION_VALUES = {
    "united states",
    "united states of america",
    "usa",
    "us",
    "nationwide",
    "nationwide us",
    "north america",
}
_BROAD_LOCATION_MARKERS = (
    "multiple location",
    "multiple office",
    "various location",
    "several location",
    "location varies",
)

_US_STATE_NAMES_BY_ABBR: dict[str, str] = {
    "AL": "alabama",
    "AK": "alaska",
    "AZ": "arizona",
    "AR": "arkansas",
    "CA": "california",
    "CO": "colorado",
    "CT": "connecticut",
    "DE": "delaware",
    "DC": "district of columbia",
    "FL": "florida",
    "GA": "georgia",
    "HI": "hawaii",
    "ID": "idaho",
    "IL": "illinois",
    "IN": "indiana",
    "IA": "iowa",
    "KS": "kansas",
    "KY": "kentucky",
    "LA": "louisiana",
    "ME": "maine",
    "MD": "maryland",
    "MA": "massachusetts",
    "MI": "michigan",
    "MN": "minnesota",
    "MS": "mississippi",
    "MO": "missouri",
    "MT": "montana",
    "NE": "nebraska",
    "NV": "nevada",
    "NH": "new hampshire",
    "NJ": "new jersey",
    "NM": "new mexico",
    "NY": "new york",
    "NC": "north carolina",
    "ND": "north dakota",
    "OH": "ohio",
    "OK": "oklahoma",
    "OR": "oregon",
    "PA": "pennsylvania",
    "RI": "rhode island",
    "SC": "south carolina",
    "SD": "south dakota",
    "TN": "tennessee",
    "TX": "texas",
    "UT": "utah",
    "VT": "vermont",
    "VA": "virginia",
    "WA": "washington",
    "WV": "west virginia",
    "WI": "wisconsin",
    "WY": "wyoming",
}
_US_STATE_ABBR_BY_NAME: dict[str, str] = {
    name: abbr for abbr, name in _US_STATE_NAMES_BY_ABBR.items()
}

# Fallback geography used only when callers omit an explicit profile/geography.
_LEGACY_FALLBACK_GEOGRAPHY = GeographyProfile(
    region_label="DMV",
    home_zones=(),
    nearby_zones=(
        "Washington DC",
        "District of Columbia",
        "Rockville",
        "Germantown",
        "Bethesda",
        "North Bethesda",
        "Chevy Chase",
        "Potomac",
        "Gaithersburg",
        "Derwood",
        "Kensington",
        "Silver Spring",
        "Montgomery County",
        "Arlington",
        "Alexandria",
    ),
    moderate_zones=(
        "Northern Virginia",
        "Fairfax",
        "Reston",
        "Herndon",
        "Chantilly",
        "McLean",
        "Tysons",
        "Falls Church",
        "Springfield",
        "Vienna",
        "Ashburn",
        "Dulles",
        "Leesburg",
        "Sterling",
        "Manassas",
        "Quantico",
        "Fort Belvoir",
        "Loudoun County",
        "Prince William County",
        "Columbia",
        "Laurel",
        "Fulton",
        "Maple Lawn",
        "Annapolis Junction",
        "Fort Meade",
        "Greenbelt",
        "College Park",
        "Suitland",
    ),
    long_zones=("Baltimore", "Annapolis", "Frederick"),
    broad_region_zones=("Maryland", "Virginia"),
    target_states=("DC", "MD", "VA"),
    remote_preference="open",
)


def normalize_geography_view(geography_view: str) -> str:
    """Resolve canonical geography views and saved legacy aliases (e.g. dmv_remote)."""
    raw = str(geography_view or "").strip()
    canonical = DISCOVERY_GEOGRAPHY_VIEW_ALIASES.get(raw, raw)
    if canonical not in DISCOVERY_GEOGRAPHY_VIEWS:
        raise ValueError(f"Unsupported discovery geography view: {geography_view}")
    return canonical


def geography_view_labels(region_label: str = "") -> dict[str, str]:
    """Return user-facing labels for geography views tailored to the active region."""
    local_name = str(region_label or "").strip() or "Local"
    return {
        "local_remote": f"{local_name} + Remote",
        "remote_only": "Remote only",
        "local_only": f"{local_name} only",
        "local_remote_unclear": f"{local_name} + Remote + unclear",
        "all": "All locations",
    }


def _resolve_geography(
    geography: GeographyProfile | WorkspaceProfile | None,
) -> GeographyProfile:
    if isinstance(geography, WorkspaceProfile):
        return geography.geography
    if isinstance(geography, GeographyProfile):
        return geography
    return _LEGACY_FALLBACK_GEOGRAPHY


def _effective_target_states(geo: GeographyProfile) -> frozenset[str]:
    states = {
        code.strip().upper()
        for code in geo.target_states
        if code.strip().upper() in _US_STATE_NAMES_BY_ABBR
    }
    if not states and geo.broad_region_zones:
        for zone in geo.broad_region_zones:
            cleaned = str(zone).strip()
            abbr = _US_STATE_ABBR_BY_NAME.get(cleaned.casefold())
            if abbr:
                states.add(abbr)
            elif cleaned.upper() in _US_STATE_NAMES_BY_ABBR:
                states.add(cleaned.upper())
    return frozenset(states)


def _extract_state_codes(raw: str, normalized: str) -> tuple[str, ...]:
    found: list[str] = []

    def _add(code: str) -> None:
        if code not in found:
            found.append(code)

    is_dc = (
        "washington dc" in normalized
        or "district of columbia" in normalized
        or _term_in_text("dc", normalized)
    )
    if is_dc:
        _add("DC")

    if _term_in_text("washington state", normalized):
        _add("WA")

    for state_name, abbr in _US_STATE_ABBR_BY_NAME.items():
        if abbr in {"DC", "WA"}:
            continue
        if _term_in_text(state_name, normalized):
            _add(abbr)

    if not is_dc and _term_in_text("washington", normalized):
        _add("WA")

    all_abbrs = "|".join(_US_STATE_NAMES_BY_ABBR.keys())
    for match in re.finditer(
        rf",\s*({all_abbrs})(?=\s*,|\s|$|[)\-/;|])",
        raw,
        flags=re.IGNORECASE,
    ):
        _add(match.group(1).upper())

    for match in re.finditer(
        rf"(?:\s+|\()({all_abbrs})(?=\s*,|\s|$|[)\-/;|])",
        raw,
    ):
        _add(match.group(1))

    stripped = raw.strip()
    if len(stripped) == 2 and stripped.isupper() and stripped in _US_STATE_NAMES_BY_ABBR:
        _add(stripped)

    return tuple(found)


def classify_discovery_geography(
    candidate: DiscoveryCandidatePreview,
    *,
    geography: GeographyProfile | WorkspaceProfile | None = None,
) -> str:
    """Classify a normalized preview against the active profile geography."""
    work_model = _normalize(candidate.work_model)
    remote = "remote" in work_model
    hybrid_or_onsite = any(
        marker in work_model for marker in ("hybrid", "onsite", "on site")
    )
    if remote and not hybrid_or_onsite:
        return "remote"

    raw_location = str(candidate.location or "").strip()
    location = _normalize(raw_location)
    if location in _UNKNOWN_LOCATION_VALUES:
        return "unclear"
    if _is_multi_location(raw_location, location):
        return "unclear"
    if location in _BROAD_LOCATION_VALUES:
        return "unclear"
    if any(marker in location for marker in _BROAD_LOCATION_MARKERS):
        return "unclear"
    if "remote" in location:
        return "unclear"

    geo = _resolve_geography(geography)
    local_terms = (
        *geo.home_zones,
        *geo.nearby_zones,
        *geo.moderate_zones,
        *geo.long_zones,
    )
    has_local_zones = bool(local_terms)
    target_states = _effective_target_states(geo)
    mentioned_states = _extract_state_codes(raw_location, location)

    if target_states and mentioned_states:
        if any(state not in target_states for state in mentioned_states):
            return "distant"

    if has_local_zones:
        if "DC" in target_states and _is_dc_location(location):
            return "local"
        if _has_term(location, local_terms):
            return "local"

    if geo.distant_zones and _has_term(location, geo.distant_zones):
        return "distant"

    if geo.broad_region_zones and _has_term(location, geo.broad_region_zones):
        return "unclear"

    if target_states and mentioned_states and all(
        state in target_states for state in mentioned_states
    ):
        return "unclear"

    if geo.remote_preference == "remote_only" and not has_local_zones:
        return "distant"

    return "distant" if (has_local_zones or target_states) else "unclear"


def filter_discovery_candidate_previews(
    candidates: Sequence[DiscoveryCandidatePreview],
    *,
    geography_view: str = "local_remote",
    geography: GeographyProfile | WorkspaceProfile | None = None,
    dispositions: Iterable[str] | None = ("potential_new",),
    minimum_annual_ceiling: float | None = None,
    known_annual_pay_only: bool = False,
    fit_bands: Iterable[str] | None = None,
    maximum_unresolved_required: int | None = None,
    text_query: str = "",
    sort_by: str = "fit_desc",
) -> tuple[DiscoveryCandidatePreview, ...]:
    """Filter and sort immutable previews while keeping unknown evidence unknown."""
    canonical_view = normalize_geography_view(geography_view)
    if sort_by not in DISCOVERY_WORKSPACE_SORTS:
        raise ValueError(f"Unsupported workspace sort: {sort_by}")
    if sort_by not in DISCOVERY_PREVIEW_SORTS:
        raise ValueError(f"Unsupported discovery preview sort: {sort_by}")

    allowed_dispositions = (
        None
        if dispositions is None
        else frozenset(str(value) for value in dispositions)
    )
    if allowed_dispositions is not None and not allowed_dispositions <= {
        "potential_new",
        "already_known",
    }:
        raise ValueError("Unsupported discovery disposition.")

    allowed_fit_bands = (
        None if fit_bands is None else frozenset(str(value) for value in fit_bands)
    )
    if allowed_fit_bands is not None and not allowed_fit_bands <= {
        *REVIEW_BANDS,
        "unavailable",
    }:
        raise ValueError("Unsupported discovery fit band.")

    if minimum_annual_ceiling is not None:
        if (
            isinstance(minimum_annual_ceiling, bool)
            or not isinstance(minimum_annual_ceiling, (int, float))
            or not math.isfinite(float(minimum_annual_ceiling))
            or minimum_annual_ceiling < 0
        ):
            raise ValueError("Minimum annual ceiling must be a non-negative number.")
        minimum_annual_ceiling = float(minimum_annual_ceiling)

    if maximum_unresolved_required is not None and (
        isinstance(maximum_unresolved_required, bool)
        or not isinstance(maximum_unresolved_required, int)
        or maximum_unresolved_required < 0
    ):
        raise ValueError(
            "Maximum unresolved required count must be a non-negative whole number."
        )

    terms = search_terms(text_query)
    visible_geographies = {
        "local_remote": {"local", "remote"},
        "remote_only": {"remote"},
        "local_only": {"local"},
        "local_remote_unclear": {"local", "remote", "unclear"},
        "all": set(DISCOVERY_GEOGRAPHY_CATEGORIES),
    }[canonical_view]

    rows: list[DiscoveryCandidatePreview] = []
    for candidate in candidates:
        if (
            allowed_dispositions is not None
            and candidate.disposition not in allowed_dispositions
        ):
            continue
        if (
            classify_discovery_geography(candidate, geography=geography)
            not in visible_geographies
        ):
            continue
        if (
            allowed_fit_bands is not None
            and candidate.fit_band not in allowed_fit_bands
        ):
            continue

        annual_ceiling = candidate.annual_compensation_ceiling
        if known_annual_pay_only and annual_ceiling is None:
            continue
        if minimum_annual_ceiling is not None and (
            annual_ceiling is None or annual_ceiling < minimum_annual_ceiling
        ):
            continue

        if maximum_unresolved_required is not None:
            evidence_is_known = (
                candidate.qualification_analysis_available
                and candidate.qualification_required_count > 0
            )
            if (
                not evidence_is_known
                or candidate.qualification_unresolved_required_count
                > maximum_unresolved_required
            ):
                continue

        if terms and not _matches_text(candidate, terms):
            continue
        rows.append(candidate)

    return sort_discovery_candidate_previews(rows, sort_by=sort_by)


def _is_dc_location(location: str) -> bool:
    return (
        "washington dc" in location
        or "district of columbia" in location
        or _term_in_text("dc", location)
    )


def _is_multi_location(raw: str, normalized: str) -> bool:
    if any(separator in raw for separator in (";", "|", " / ")):
        return True
    if re.search(r"\s+(?:or|and)\s+", raw, flags=re.IGNORECASE):
        return True
    return any(marker in normalized for marker in _BROAD_LOCATION_MARKERS)


def search_terms(query: str) -> tuple[str, ...]:
    """Split a free-text search into normalized terms (``D.C.`` becomes ``dc``)."""
    return tuple(_normalize(query).split())


def text_matches_terms(parts: Iterable[str], terms: tuple[str, ...]) -> bool:
    """Return True when every term appears somewhere in the normalized parts."""
    if not terms:
        return True
    haystack = _normalize(" ".join(str(part or "") for part in parts))
    return all(term in haystack for term in terms)


def _matches_text(
    candidate: DiscoveryCandidatePreview,
    terms: tuple[str, ...],
) -> bool:
    return text_matches_terms(
        [
            candidate.title,
            candidate.company,
            candidate.location,
            candidate.work_model,
            candidate.public_preview,
            *candidate.fit_reasons,
        ],
        terms,
    )


def _has_term(text: str, terms: Iterable[str]) -> bool:
    return any(_term_in_text(term, text) for term in terms)


def _term_in_text(term: str, text: str) -> bool:
    escaped = re.escape(_normalize(term)).replace(r"\ ", r"\s+")
    if not escaped:
        return False
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text) is not None


def _normalize(value: str) -> str:
    normalized = re.sub(r"\bd\s*\.?\s*c\s*\.?\b", "dc", str(value).casefold())
    return re.sub(r"[^a-z0-9]+", " ", normalized).strip()
