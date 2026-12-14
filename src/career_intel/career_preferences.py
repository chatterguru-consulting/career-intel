"""Public-safe commute, lifestyle, and career-preference scoring."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

from .models import BUSINESS_TYPES, CommutePreferenceResult, Opportunity
from .simple_yaml import (
    deep_merge as _deep_merge,
    load_simple_yaml as _load_simple_yaml,
)
from .text_helpers import (
    list_value as _list_value,
    unique_lower as _unique,
)
from .workspace_profile import WorkspaceProfile, load_workspace_profile


DEFAULT_CAREER_PREFERENCES: Dict[str, Any] = {
    "scores": {
        "remote": 94,
        "relocation": 15,
        "unknown": 50,
        "broad_region": 50,
        "very_short_onsite": 98,
        "very_short_hybrid": 100,
        "very_short_unknown": 92,
        "nearby_onsite": 84,
        "nearby_hybrid": 88,
        "nearby_unknown": 82,
        "moderate_onsite": 55,
        "moderate_hybrid": 70,
        "moderate_unknown": 60,
        "long_onsite": 25,
        "long_hybrid": 45,
        "long_unknown": 35,
        "distant_onsite": 15,
        "distant_hybrid": 25,
        "distant_unknown": 30,
        "business_remote": 95,
        "business_unknown": 65,
        "business_onsite_unknown": 60,
        "business_required_onsite": 55,
        "business_local_onsite": 85,
        "business_moderate_onsite": 70,
    },
    "locations": {
        "very_short": ["Rockville", "Germantown"],
        "nearby": [
            "Bethesda",
            "North Bethesda",
            "Potomac",
            "Gaithersburg",
            "Derwood",
            "Kensington",
            "Silver Spring",
            "Montgomery County",
        ],
        "moderate": [
            "Washington DC",
            "District of Columbia",
            "Columbia",
            "Laurel",
            "Fulton",
            "Maple Lawn",
            "Arlington",
            "Alexandria",
            "Fairfax",
            "Reston",
            "Herndon",
            "Chantilly",
            "McLean",
            "Tysons",
            "Northern Virginia",
        ],
        "long": ["Baltimore", "Annapolis", "Frederick"],
        "broad_region": ["Maryland", "Virginia"],
        "distant_us": [
            "San Francisco",
            "San Francisco Bay Area",
            "Bay Area",
            "Seattle",
            "Colorado Springs",
        ],
    },
    "relocation_required_signals": [
        "relocation required",
        "must relocate",
        "willingness to relocate required",
        "must be willing to relocate",
    ],
    "relocation_non_required_signals": [
        "no relocation required",
        "relocation not required",
    ],
    "relocation_support_signals": [
        "relocation assistance",
        "relocation assistance available",
        "relocation package",
        "relocation support",
    ],
    "relocation_support_negative_signals": [
        "no relocation assistance",
        "relocation assistance not available",
        "no relocation package",
        "no relocation support",
        "relocation support not available",
    ],
}


class MergedCareerPreferences(dict):
    """Career preferences already merged over the defaults.

    ``evaluate_commute_lifestyle`` reuses it as-is instead of deep-copying and
    re-merging the defaults for every opportunity. Treat it as read-only.
    """


NEUTRAL_CAREER_PREFERENCES: Dict[str, Any] = {
    "scores": copy.deepcopy(DEFAULT_CAREER_PREFERENCES["scores"]),
    "locations": {
        "very_short": [],
        "nearby": [],
        "moderate": [],
        "long": [],
        "broad_region": [],
        "distant_us": [],
    },
    "relocation_required_signals": list(DEFAULT_CAREER_PREFERENCES["relocation_required_signals"]),
    "relocation_non_required_signals": list(DEFAULT_CAREER_PREFERENCES["relocation_non_required_signals"]),
    "relocation_support_signals": list(DEFAULT_CAREER_PREFERENCES["relocation_support_signals"]),
    "relocation_support_negative_signals": list(
        DEFAULT_CAREER_PREFERENCES["relocation_support_negative_signals"]
    ),
}


def neutral_career_preferences_config() -> MergedCareerPreferences:
    """Return neutral commute preferences with zero hardcoded locations."""
    return MergedCareerPreferences(copy.deepcopy(NEUTRAL_CAREER_PREFERENCES))


def career_preferences_from_profile(
    profile: WorkspaceProfile,
    *,
    base_config: Mapping[str, Any] | None = None,
) -> MergedCareerPreferences:
    """Build commute/lifestyle preferences driven by an active WorkspaceProfile."""
    config = copy.deepcopy(NEUTRAL_CAREER_PREFERENCES)
    if base_config:
        config = _deep_merge(config, dict(base_config))
    config["locations"] = profile.to_career_preferences_locations()
    if profile.geography.relocation_required_signals:
        config["relocation_required_signals"] = list(
            profile.geography.relocation_required_signals
        )
    if profile.geography.relocation_support_signals:
        config["relocation_support_signals"] = list(
            profile.geography.relocation_support_signals
        )
    if profile.geography.remote_preference == "remote_only":
        config["scores"]["remote"] = 100
        config["scores"]["very_short_onsite"] = 35
        config["scores"]["very_short_hybrid"] = 45
        config["scores"]["very_short_unknown"] = 40
        config["scores"]["nearby_onsite"] = 30
        config["scores"]["nearby_hybrid"] = 40
        config["scores"]["nearby_unknown"] = 35
        config["scores"]["moderate_onsite"] = 25
        config["scores"]["moderate_hybrid"] = 35
        config["scores"]["moderate_unknown"] = 30
    return MergedCareerPreferences(config)


def load_career_preferences_for_workspace(
    root: Path,
    profile: WorkspaceProfile | None = None,
) -> MergedCareerPreferences:
    """Load commute preferences from profile.yaml, legacy config, or neutral defaults."""
    resolved_profile = profile if profile is not None else load_workspace_profile(root)
    prefs_path = Path(root) / "config" / "career_preferences.yaml"
    if resolved_profile.source_kind == "profile_yaml":
        overrides = _load_simple_yaml(prefs_path) if prefs_path.is_file() else None
        return career_preferences_from_profile(resolved_profile, base_config=overrides)
    if prefs_path.is_file():
        return MergedCareerPreferences(load_career_preferences_config(prefs_path))
    if resolved_profile.source_kind == "legacy":
        return career_preferences_from_profile(resolved_profile)
    return neutral_career_preferences_config()


def load_career_preferences_config(path: Path) -> Dict[str, Any]:
    """Load public-safe career preferences, falling back to transparent defaults."""
    config = copy.deepcopy(DEFAULT_CAREER_PREFERENCES)
    if not path.exists():
        return MergedCareerPreferences(config)
    parsed = _load_simple_yaml(path)
    return MergedCareerPreferences(_deep_merge(config, parsed))


def evaluate_commute_lifestyle(
    opportunity: Opportunity,
    config: Mapping[str, Any] | None = None,
) -> CommutePreferenceResult:
    """Evaluate commute/lifestyle fit without pretending to compute exact travel time."""
    if isinstance(config, MergedCareerPreferences):
        cfg = config
    else:
        cfg = _deep_merge(copy.deepcopy(DEFAULT_CAREER_PREFERENCES), dict(config or {}))
    work_model = _work_model(opportunity)
    career_path = _career_path(opportunity)
    relocation_text = _opportunity_text(opportunity)
    relocation_required = _relocation_required(relocation_text, cfg)
    relocation_support = _relocation_support_offered(relocation_text, cfg)
    commute_tier, matched = _commute_tier(_location_text(opportunity), cfg)
    notes: List[str] = []

    if relocation_required:
        reasons = ["Relocation appears required; human review needed."]
        notes.append(
            "Relocation is generally not preferred; only a no-brainer compensation, role-quality, "
            "and strategic-upside case should proceed."
        )
        if relocation_support:
            notes.append("Relocation support is offered and may improve an exceptional-match case.")
        return _result(cfg, "relocation", work_model, career_path, True, relocation_support, matched, reasons, notes)

    if career_path == "chatterguru_business":
        return _business_result(cfg, commute_tier, work_model, career_path, matched)

    if work_model == "remote":
        return _result(
            cfg,
            "remote",
            work_model,
            career_path,
            False,
            relocation_support,
            matched,
            ["Remote work strongly matches flexibility preference, but is not treated as automatic maximum fit."],
            notes,
        )

    distant_matched = _distant_location(_location_text(opportunity), cfg)
    if commute_tier == "unknown" and distant_matched and work_model in {"hybrid", "onsite"}:
        reasons = ["Distant hybrid/onsite location implies relocation or exceptional travel review."]
        notes.append("Clearly nonlocal hybrid/onsite role for a Maryland-based user; review only for exceptional upside.")
        return _result(
            cfg,
            _score_key("distant", work_model),
            work_model,
            career_path,
            False,
            relocation_support,
            distant_matched,
            reasons,
            notes,
            commute_tier="distant",
        )

    if commute_tier == "unknown":
        notes.append("Location or work model is too ambiguous for confident commute/lifestyle scoring.")
        if matched:
            notes.append("Broad regional location was detected; do not treat it as a short local commute.")
        reasons = ["Location or work model is too ambiguous for confident scoring."]
        return _result(cfg, "unknown", work_model, career_path, False, relocation_support, matched, reasons, notes)

    key = _score_key(commute_tier, work_model)
    reasons = [_personal_reason(commute_tier, work_model)]
    if work_model == "unknown":
        notes.append("Work model is unclear; verify remote, hybrid, or onsite expectations.")
    if commute_tier == "long":
        notes.append("Longer commutes require compensating value in pay, role quality, autonomy, or strategic upside.")
    return _result(
        cfg,
        key,
        work_model,
        career_path,
        False,
        relocation_support,
        matched,
        reasons,
        notes,
        commute_tier=commute_tier,
    )


def _business_result(
    cfg: Mapping[str, Any],
    commute_tier: str,
    work_model: str,
    career_path: str,
    matched: List[str],
) -> CommutePreferenceResult:
    notes: List[str] = []
    if work_model == "remote":
        return _result(
            cfg,
            "business_remote",
            work_model,
            career_path,
            False,
            False,
            matched,
            ["Remote delivery strongly supports ChatterGuru business-development fit."],
            notes,
            commute_tier="remote",
        )
    if work_model == "unknown":
        notes.append("Delivery location is unclear; review before treating it like a personal daily commute.")
        return _result(
            cfg,
            "business_unknown",
            work_model,
            career_path,
            False,
            False,
            matched,
            ["ChatterGuru opportunity has unclear delivery location; use neutral business-delivery scoring."],
            notes,
            commute_tier=commute_tier,
        )
    if commute_tier in {"very_short", "nearby"}:
        key = "business_local_onsite"
    elif commute_tier == "moderate":
        key = "business_moderate_onsite"
    elif commute_tier == "unknown":
        key = "business_onsite_unknown"
    else:
        key = "business_required_onsite"
    notes.append("Required recurring onsite travel should be reviewed for ChatterGuru delivery fit.")
    return _result(
        cfg,
        key,
        work_model,
        career_path,
        False,
        False,
        matched,
        ["ChatterGuru business opportunities use delivery-fit scoring rather than personal W-2 commute scoring."],
        notes,
        commute_tier=commute_tier,
    )


def _result(
    cfg: Mapping[str, Any],
    score_key: str,
    work_model: str,
    career_path: str,
    relocation_required: bool,
    relocation_support_offered: bool,
    matched: List[str],
    reasons: List[str],
    notes: List[str],
    commute_tier: str | None = None,
) -> CommutePreferenceResult:
    score = float(_scores(cfg).get(score_key, 50))
    tier = commute_tier or score_key
    if score_key == "remote":
        tier = "remote"
    if score_key == "relocation":
        tier = "relocation"
    if score_key == "unknown":
        tier = "unknown"
    return CommutePreferenceResult(
        score=round(score, 1),
        commute_tier=tier,
        work_model=work_model,
        career_path=career_path,
        relocation_required=relocation_required,
        relocation_support_offered=relocation_support_offered,
        matched_location_signals=matched,
        reasons=_unique(reasons),
        human_review_notes=_unique(notes),
    )


def _personal_reason(commute_tier: str, work_model: str) -> str:
    if commute_tier == "very_short":
        return "Very short commute supports quality of life and meaningful in-person collaboration."
    if commute_tier == "nearby":
        return "Nearby Montgomery County location is a strong lifestyle fit."
    if commute_tier == "moderate" and work_model == "hybrid":
        return "Hybrid schedule partially offsets a moderate commute."
    if commute_tier == "moderate":
        return "Moderate commute requires compensating value in role quality, flexibility, or upside."
    if commute_tier == "long" and work_model == "hybrid":
        return "Hybrid schedule helps but does not erase a long commute."
    if commute_tier == "long":
        return "Long daily onsite commute requires compensating upside."
    if commute_tier == "distant":
        return "Distant hybrid/onsite role implies relocation or exceptional travel review."
    return "Commute/lifestyle fit requires human review."


def _score_key(commute_tier: str, work_model: str) -> str:
    suffix = "onsite" if work_model == "onsite" else work_model
    if suffix not in {"onsite", "hybrid", "unknown"}:
        suffix = "unknown"
    return f"{commute_tier}_{suffix}"


def _commute_tier(text: str, cfg: Mapping[str, Any]) -> Tuple[str, List[str]]:
    locations = cfg.get("locations", {})
    if not isinstance(locations, Mapping):
        return "unknown", []
    haystack = _normalize_location_text(text)
    for tier in ["very_short", "nearby", "moderate", "long"]:
        terms = _list_value(locations.get(tier))
        matched = [term for term in terms if _term_in_text(_normalize_location_text(term), haystack)]
        if matched:
            return tier, matched
    broad = [term for term in _list_value(locations.get("broad_region")) if _term_in_text(_normalize_location_text(term), haystack)]
    if broad:
        return "unknown", broad
    return "unknown", []


def _distant_location(text: str, cfg: Mapping[str, Any]) -> List[str]:
    if not text:
        return []
    locations = cfg.get("locations", {})
    if not isinstance(locations, Mapping):
        return []
    haystack = _normalize_location_text(text)
    terms = _list_value(locations.get("distant_us"))
    return [term for term in terms if _term_in_text(_normalize_location_text(term), haystack)]


def _work_model(opportunity: Opportunity) -> str:
    remote = opportunity.remote_status.lower().strip()
    if remote == "on-site":
        return "onsite"
    if remote in {"remote", "hybrid", "unknown"}:
        return remote
    return "unknown"


def _career_path(opportunity: Opportunity) -> str:
    if opportunity.opportunity_type in BUSINESS_TYPES:
        return "chatterguru_business"
    if opportunity.opportunity_type == "1099 contract":
        return "personal_contract"
    if opportunity.opportunity_type in {"W-2 job", "networking/recruiter target"}:
        return "personal_w2"
    return "unknown"


def _relocation_required(text: str, cfg: Mapping[str, Any]) -> bool:
    required = _list_value(cfg.get("relocation_required_signals"))
    non_required = _list_value(cfg.get("relocation_non_required_signals"))
    if any(_term_in_text(signal, text) for signal in non_required):
        return False
    if any(_term_in_text(signal, text) for signal in required):
        return True
    return False


def _relocation_support_offered(text: str, cfg: Mapping[str, Any]) -> bool:
    negative = _list_value(cfg.get("relocation_support_negative_signals"))
    if any(_term_in_text(signal, text) for signal in negative):
        return False
    support = _list_value(cfg.get("relocation_support_signals"))
    return any(_term_in_text(signal, text) for signal in support)


def _opportunity_text(opportunity: Opportunity) -> str:
    return "\n".join(
        [
            opportunity.title,
            opportunity.company,
            opportunity.location,
            opportunity.remote_status,
            opportunity.opportunity_type,
            opportunity.text,
        ]
    ).lower()


def _location_text(opportunity: Opportunity) -> str:
    if opportunity.location == "Unknown":
        return ""
    return opportunity.location.lower()


def _normalize_location_text(value: str) -> str:
    normalized = re.sub(r"\bd\s*\.?\s*c\.?\b", "dc", value.lower())
    return re.sub(r"[\s,./()_-]+", " ", normalized).strip()


def _scores(cfg: Mapping[str, Any]) -> Mapping[str, Any]:
    scores = cfg.get("scores", {})
    if isinstance(scores, Mapping):
        return scores
    return {}


def _term_in_text(term: str, haystack: str) -> bool:
    needle = str(term).strip().lower()
    if not needle:
        return False
    escaped = re.escape(needle).replace(r"\ ", r"\s+")
    if needle[0].isalnum() and needle[-1].isalnum():
        return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None
    return needle in haystack


