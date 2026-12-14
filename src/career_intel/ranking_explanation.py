"""Plain-language ranking explanations and confirmed criteria suggestions (Slice E2.4)."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .career_preferences import _normalize_location_text
from .career_preferences import _term_in_text as _location_term_in_text
from .models import ScoredOpportunity
from .qualification_evidence import QualificationEvidenceAnalysis
from .score import money_values
from .workspace_profile import (
    WorkspaceProfile,
    WorkspaceProfileError,
    find_profile_yaml,
    load_workspace_profile,
    save_workspace_profile,
    validate_workspace_profile_data,
)

VALID_FEEDBACK_SIGNALS = frozenset(
    {
        "pay_too_strict",
        "pay_too_low",
        "location_acceptable",
        "wrong_location",
        "missing_skill_interest",
        "dealbreaker_hit",
    }
)


class RankingExplanationError(ValueError):
    """Controlled failure when generating or applying a criteria adjustment suggestion."""


@dataclass(frozen=True)
class DimensionExplanation:
    """Plain-language explanation for one rule-based scoring dimension."""

    dimension: str  # pay | location | skills | requirements | strategic
    stance: str  # strength | tradeoff | unknown
    score: float | None
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "stance": self.stance,
            "score": self.score,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class RankingExplanation:
    """Deterministic plain-language 'Why did this rank here?' breakdown."""

    total_score: float
    headline: str
    strengths: tuple[str, ...]
    tradeoffs: tuple[str, ...]
    unknowns: tuple[str, ...]
    dimensions: tuple[DimensionExplanation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_score": self.total_score,
            "headline": self.headline,
            "strengths": list(self.strengths),
            "tradeoffs": list(self.tradeoffs),
            "unknowns": list(self.unknowns),
            "dimensions": [d.to_dict() for d in self.dimensions],
        }


@dataclass(frozen=True)
class CriteriaAdjustmentSuggestion:
    """Reviewable, single-field criteria change suggested from user feedback."""

    suggestion_id: str
    signal: str
    field_path: str
    summary: str
    rationale: str
    before_value: Any
    after_value: Any

    def to_dict(self) -> dict[str, Any]:
        return {
            "suggestion_id": self.suggestion_id,
            "signal": self.signal,
            "field_path": self.field_path,
            "summary": self.summary,
            "rationale": self.rationale,
            "before_value": self.before_value,
            "after_value": self.after_value,
        }


# The rule-based scorer maps pay at the configured minimum to 75 and pay at
# the target to 100 (see ``score._target_score``); a broad range loses a
# further uncertainty penalty. Explanations use the same anchors so they can
# never claim a floor was cleared when the score says otherwise.
_PAY_TARGET_SCORE = 100.0
_PAY_FLOOR_SCORE = 75.0


def _pay_dimension(
    scored: ScoredOpportunity,
    profile: WorkspaceProfile | None,
) -> DimensionExplanation:
    comp_score = float(scored.score.compensation_fit)
    salary_raw = str(scored.opportunity.salary_range or "").strip()
    rationale = str(scored.score.compensation_assessment or "")
    values, is_hourly = money_values(salary_raw)

    if not values:
        return DimensionExplanation(
            dimension="pay",
            stance="unknown",
            score=comp_score,
            summary="Pay is not posted in a usable form; scored neutrally instead of guessing.",
        )

    if rationale.startswith("Estimated business value"):
        return DimensionExplanation(
            dimension="pay",
            stance="strength" if comp_score >= 70 else "tradeoff",
            score=comp_score,
            summary=f"Business opportunity value is scored from its stated ceiling ({salary_raw}).",
        )

    broad = "Broad range" in rationale
    broad_note = " The range is broad, so the score treats its top as upside, not a promise." if broad else ""
    low, high = min(values), max(values)
    single = low == high
    shown = f"({salary_raw})"

    # W-2 dollar figures are only compared for W-2 salaries; hourly and
    # contract rates are scored against separate consulting thresholds.
    is_rate = is_hourly or "/hr" in rationale
    w2_min = profile.compensation.w2_min if profile is not None and not is_rate else None
    w2_target = profile.compensation.w2_target if profile is not None and not is_rate else None
    if w2_min and w2_target:
        if low >= w2_target:
            stance, text = "strength", f"Meets your pay target (${w2_target:,}) {shown}."
        elif low >= w2_min:
            reach = "is below" if single else "does not all reach"
            stance, text = "strength", f"Clears your pay floor (${w2_min:,}) but {reach} your target (${w2_target:,}) {shown}."
        elif high >= w2_min:
            stance, text = "tradeoff", f"Only part of the posted range {shown} clears your pay floor (${w2_min:,})."
        else:
            stance, text = "tradeoff", f"Posted pay {shown} falls below your pay floor (${w2_min:,})."
        return DimensionExplanation(
            dimension="pay", stance=stance, score=comp_score, summary=text + broad_note
        )

    noun = "rate" if is_rate else "pay"
    if profile is None:
        # Without the profile we cannot tell whether thresholds exist, so
        # report the score itself rather than a floor that may not be set.
        return DimensionExplanation(
            dimension="pay",
            stance="strength" if comp_score >= _PAY_FLOOR_SCORE else "tradeoff",
            score=comp_score,
            summary=f"Posted {noun} {shown} scores {comp_score:g}/100 for pay fit." + broad_note,
        )
    comp = profile.compensation
    floor_value, target_value = (
        (comp.consulting_hourly_min, comp.consulting_hourly_target)
        if is_rate
        else (comp.w2_min, comp.w2_target)
    )
    if not floor_value and not target_value and comp_score == 50.0:
        # The scorer gives a neutral 50 when nothing is configured. Thresholds
        # can also come from config/scoring.yaml rather than the profile, so a
        # non-neutral score falls through to the score-band wording below.
        return DimensionExplanation(
            dimension="pay",
            stance="unknown",
            score=comp_score,
            summary=f"No {noun} floor or target is configured, so posted {noun} {shown} is scored neutrally.",
        )

    if not floor_value and not target_value:
        return DimensionExplanation(
            dimension="pay",
            stance="strength" if comp_score >= _PAY_FLOOR_SCORE else "tradeoff",
            score=comp_score,
            summary=f"Posted {noun} {shown} scores {comp_score:g}/100 for pay fit." + broad_note,
        )
    # Only one threshold is set: describe the score band the scorer used
    # (floor = 75, target = 100) rather than quoting a missing figure.
    if comp_score >= _PAY_TARGET_SCORE:
        stance, text = "strength", f"Posted {noun} {shown} scores at your {noun} target."
    elif comp_score >= _PAY_FLOOR_SCORE:
        stance, text = "strength", f"Posted {noun} {shown} scores between your {noun} floor and target."
    else:
        stance, text = "tradeoff", f"Posted {noun} {shown} scores below your {noun} floor."
    return DimensionExplanation(
        dimension="pay", stance=stance, score=comp_score, summary=text + broad_note
    )


def _location_dimension(scored: ScoredOpportunity) -> DimensionExplanation:
    commute = scored.commute_preference
    loc_score = float(scored.score.location_fit)
    tier = str(commute.commute_tier or "unknown").strip().lower()
    work_model = str(commute.work_model or scored.opportunity.remote_status or "unknown").strip().lower()

    if commute.relocation_required:
        suffix = " (relocation assistance mentioned)." if commute.relocation_support_offered else "."
        return DimensionExplanation(
            dimension="location",
            stance="tradeoff",
            score=loc_score,
            summary=f"Appears to require relocation{suffix}",
        )
    if tier == "remote" or work_model == "remote":
        return DimensionExplanation(
            dimension="location",
            stance="strength",
            score=loc_score,
            summary="Matches remote work preference.",
        )
    if tier in {"very_short", "nearby"}:
        matched = ", ".join(commute.matched_location_signals[:2]) or scored.opportunity.location
        if loc_score < 60:
            # e.g. remote_only: a short commute still scores low for on-site work.
            return DimensionExplanation(
                dimension="location",
                stance="tradeoff",
                score=loc_score,
                summary=f"Short commute to {matched}, but {work_model} work scores low under your remote preference.",
            )
        return DimensionExplanation(
            dimension="location",
            stance="strength",
            score=loc_score,
            summary=f"Short commute match in {matched} ({work_model}).",
        )
    if tier in {"moderate", "long", "distant", "distant_us"}:
        loc_text = scored.opportunity.location or "listed location"
        return DimensionExplanation(
            dimension="location",
            stance="tradeoff",
            score=loc_score,
            summary=f"Longer commute or distant location ({loc_text}, {work_model}).",
        )
    return DimensionExplanation(
        dimension="location",
        stance="unknown",
        score=loc_score,
        summary="Location or work model is unclear; verify remote/commute details.",
    )


def _skills_dimension(scored: ScoredOpportunity) -> DimensionExplanation:
    tech_score = float(scored.score.technical_match)
    matches = list(scored.score.matched_keywords or [])
    sample = ", ".join(matches[:4])
    if tech_score >= 70:
        return DimensionExplanation(
            dimension="skills",
            stance="strength",
            score=tech_score,
            summary=f"Strong skill alignment ({len(matches)} matches: {sample})." if sample else "Strong skill alignment.",
        )
    if tech_score >= 40:
        return DimensionExplanation(
            dimension="skills",
            stance="tradeoff",
            score=tech_score,
            summary=(
                f"Partial skill alignment ({len(matches)} matches: {sample})."
                if sample
                else "Partial skill alignment."
            ),
        )
    return DimensionExplanation(
        dimension="skills",
        stance="tradeoff",
        score=tech_score,
        summary="Low overlap with your configured target skills and domains.",
    )


def _requirements_dimension(
    scored: ScoredOpportunity,
    qualification_analysis: QualificationEvidenceAnalysis | None,
) -> DimensionExplanation | None:
    if qualification_analysis is not None and qualification_analysis.required:
        total_req = len(qualification_analysis.required)
        unresolved = qualification_analysis.unresolved_required_count
        if unresolved == 0:
            return DimensionExplanation(
                dimension="requirements",
                stance="strength",
                score=100.0,
                summary=f"All {total_req} extracted required qualification(s) map to verified evidence.",
            )
        return DimensionExplanation(
            dimension="requirements",
            stance="tradeoff",
            score=max(0.0, 100.0 * (total_req - unresolved) / total_req),
            summary=f"{unresolved} of {total_req} required qualification(s) need human verification.",
        )

    hard_gaps = list(scored.score.potential_hard_gaps or [])
    if hard_gaps:
        return DimensionExplanation(
            dimension="requirements",
            stance="tradeoff",
            score=None,
            summary=f"{len(hard_gaps)} hard requirement(s) flagged for review.",
        )
    return None


def _strategic_dimension(scored: ScoredOpportunity) -> DimensionExplanation:
    strat_score = float(scored.score.strategic_career)
    targets = list(scored.score.target_company_matches or [])
    if targets:
        return DimensionExplanation(
            dimension="strategic",
            stance="strength",
            score=strat_score,
            summary=f"Matches target employer list ({targets[0]}) and strategic career scope.",
        )
    if strat_score >= 65:
        return DimensionExplanation(
            dimension="strategic",
            stance="strength",
            score=strat_score,
            summary="Strong role scope and seniority alignment.",
        )
    return DimensionExplanation(
        dimension="strategic",
        stance="tradeoff",
        score=strat_score,
        summary="Limited strategic scope or seniority signals detected.",
    )


def explain_opportunity_ranking(
    scored: ScoredOpportunity,
    *,
    profile: WorkspaceProfile | None = None,
    qualification_analysis: QualificationEvidenceAnalysis | None = None,
) -> RankingExplanation:
    """Build a deterministic plain-language 'Why did this rank here?' explanation."""
    dims: list[DimensionExplanation] = [
        _pay_dimension(scored, profile),
        _location_dimension(scored),
        _skills_dimension(scored),
        _strategic_dimension(scored),
    ]
    req_dim = _requirements_dimension(scored, qualification_analysis)
    if req_dim is not None:
        dims.append(req_dim)

    strengths = tuple(d.summary for d in dims if d.stance == "strength")
    tradeoffs = tuple(d.summary for d in dims if d.stance == "tradeoff")
    unknowns = tuple(d.summary for d in dims if d.stance == "unknown")

    total = round(float(scored.score.total), 1)
    if total >= 75:
        tier_label = "Strong fit"
    elif total >= 55:
        tier_label = "Possible fit"
    else:
        tier_label = "Lower priority"

    parts: list[str] = []
    if strengths:
        parts.append(strengths[0].rstrip("."))
    if tradeoffs:
        parts.append(tradeoffs[0].rstrip("."))
    elif unknowns:
        parts.append(unknowns[0].rstrip("."))
    detail = "; ".join(parts) if parts else "Review posting details directly"
    headline = f"{tier_label} ({total:g}/100): {detail}."

    return RankingExplanation(
        total_score=total,
        headline=headline,
        strengths=strengths,
        tradeoffs=tradeoffs,
        unknowns=unknowns,
        dimensions=tuple(dims),
    )


_LOCAL_ZONE_FIELDS = ("home_zones", "nearby_zones", "moderate_zones", "long_zones")
_ZONE_FIELD_PATHS = {f"geography.{name}" for name in (*_LOCAL_ZONE_FIELDS, "distant_zones")}


def _money(value: int | None) -> str:
    return "not set" if value is None else f"${value:,}"


def _local_zones_matching(
    profile: WorkspaceProfile, probes: list[str]
) -> tuple[str, tuple[str, ...]]:
    """Return the first local zone list holding zones found in any probe text."""
    # Match exactly as the commute scorer does (whole words on normalized
    # text), so "Austin" is never blamed for "Austintown, OH".
    haystacks = [_normalize_location_text(p) for p in probes if p and p.strip()]
    for name in _LOCAL_ZONE_FIELDS:
        hits = tuple(
            zone
            for zone in getattr(profile.geography, name)
            if zone.strip()
            and any(_location_term_in_text(_normalize_location_text(zone), h) for h in haystacks)
        )
        if hits:
            return name, hits
    return "", ()


def _current_field_value(profile: WorkspaceProfile, field_path: str) -> Any:
    if field_path == "compensation.w2_min":
        return profile.compensation.w2_min
    if field_path.startswith("geography."):
        value = getattr(profile.geography, field_path.split(".", 1)[1])
    else:
        value = getattr(profile, field_path)
    return list(value) if isinstance(value, tuple) else value


_WORK_MODEL_PREFIX_RE = re.compile(
    r"^\s*(?:remote|hybrid|on[- ]?site|in[- ]office)\s*(?:[-–—:/|]\s*|\s+in\s+)", re.IGNORECASE
)
_NON_CITY_TOKENS = frozenset(
    {"remote", "hybrid", "onsite", "on-site", "unknown", "united states", "us", "usa", "anywhere"}
)


def _extract_city_token(location: str) -> str:
    raw = str(location or "").strip()
    if not raw:
        return ""
    # Drop work-model prefixes such as "Hybrid - Arlington, VA".
    raw = _WORK_MODEL_PREFIX_RE.sub("", raw).strip()
    head = raw.split(",")[0].split("(")[0].strip()
    if head.casefold() in _NON_CITY_TOKENS or _WORK_MODEL_PREFIX_RE.match(head + " -"):
        return ""
    return head


def suggest_criteria_adjustments(
    feedback_signal: str,
    *,
    profile: WorkspaceProfile,
    scored: ScoredOpportunity | None = None,
    custom_value: str | int | None = None,
) -> tuple[CriteriaAdjustmentSuggestion, ...]:
    """Generate reviewable criteria change suggestions from one-click user feedback."""
    signal = str(feedback_signal or "").strip().lower()
    if signal not in VALID_FEEDBACK_SIGNALS:
        raise RankingExplanationError(
            f"Unsupported feedback signal {feedback_signal!r}. Allowed: {sorted(VALID_FEEDBACK_SIGNALS)}."
        )

    suggestions: list[CriteriaAdjustmentSuggestion] = []

    custom_int: int | None = None
    if custom_value is not None and signal in {"pay_too_strict", "pay_too_low"}:
        if isinstance(custom_value, bool) or not isinstance(custom_value, int) or custom_value < 0:
            raise RankingExplanationError("A custom W-2 floor must be a non-negative whole number.")
        custom_int = custom_value

    if signal == "pay_too_strict":
        current_min = profile.compensation.w2_min
        if custom_int is not None:
            proposed: int | None = custom_int
        elif current_min is not None and current_min > 0:
            proposed = max(0, current_min - 15_000)
        else:
            proposed = None
        if proposed is not None and current_min is not None and proposed >= current_min:
            raise RankingExplanationError(
                f"A lower floor must be below the current W-2 floor ({current_min:,})."
            )
        if proposed is not None and proposed != current_min:
            suggestions.append(
                CriteriaAdjustmentSuggestion(
                    suggestion_id="adjust_w2_min_down",
                    signal=signal,
                    field_path="compensation.w2_min",
                    summary=f"Lower W-2 floor from {_money(current_min)} to {_money(proposed)}",
                    rationale="Broadens pay fit for strong roles just below your current floor.",
                    before_value=current_min,
                    after_value=proposed,
                )
            )

    elif signal == "pay_too_low":
        current_min = profile.compensation.w2_min
        if custom_int is not None:
            proposed = custom_int
        elif current_min is not None and current_min > 0:
            proposed = current_min + 15_000
        else:
            # No floor is set yet, so there is nothing to raise from; inventing
            # a figure would be a guess. Ask the user for one instead.
            raise RankingExplanationError(
                "No W-2 floor is set yet; provide the floor you want as a whole number."
            )
        if current_min is not None and proposed <= current_min:
            raise RankingExplanationError(
                f"A higher floor must be above the current W-2 floor ({current_min:,})."
            )
        summary = f"Raise W-2 floor from {_money(current_min)} to {_money(proposed)}"
        target = profile.compensation.w2_target
        if target is not None and proposed > target:
            summary += f" (your W-2 target also rises from {_money(target)} to match)"
        suggestions.append(
            CriteriaAdjustmentSuggestion(
                suggestion_id="adjust_w2_min_up",
                signal=signal,
                field_path="compensation.w2_min",
                summary=summary,
                rationale="Deprioritizes roles below your desired compensation floor.",
                before_value=current_min,
                after_value=proposed,
            )
        )

    elif signal == "location_acceptable":
        city = (
            str(custom_value).strip()
            if isinstance(custom_value, str) and custom_value.strip()
            else (_extract_city_token(scored.opportunity.location) if scored is not None else "")
        )
        if not city:
            raise RankingExplanationError(
                "Provide a city or metro name to add to nearby commute zones."
            )
        before = list(profile.geography.nearby_zones)
        if city.casefold() not in {z.casefold() for z in before}:
            after = [*before, city]
            suggestions.append(
                CriteriaAdjustmentSuggestion(
                    suggestion_id="add_nearby_zone",
                    signal=signal,
                    field_path="geography.nearby_zones",
                    summary=f"Add '{city}' to nearby commute zones",
                    rationale="Treats postings in this city as an acceptable local commute.",
                    before_value=before,
                    after_value=after,
                )
            )

    elif signal == "wrong_location":
        if scored is not None and str(scored.commute_preference.work_model).lower() == "remote":
            # A remote role has no commute to correct; switching to remote_only
            # would be the opposite of what this feedback means.
            return ()
        city = (
            str(custom_value).strip()
            if isinstance(custom_value, str) and custom_value.strip()
            else (_extract_city_token(scored.opportunity.location) if scored is not None else "")
        )
        probes = [city] if city else []
        if scored is not None and not (isinstance(custom_value, str) and custom_value.strip()):
            probes.extend(scored.commute_preference.matched_location_signals)
            probes.append(str(scored.opportunity.location or ""))
        local_field, local_hits = _local_zones_matching(profile, probes)
        if local_field:
            # Local zones are matched (by substring) before distant ones, so
            # marking the city distant would change nothing; take the zone
            # that actually matched out of the local list instead.
            before = list(getattr(profile.geography, local_field))
            hit_folded = {z.casefold() for z in local_hits}
            suggestions.append(
                CriteriaAdjustmentSuggestion(
                    suggestion_id="remove_local_zone",
                    signal=signal,
                    field_path=f"geography.{local_field}",
                    summary=f"Remove {', '.join(repr(z) for z in local_hits)} from your {local_field.replace('_', ' ')}",
                    rationale="Stops treating onsite/hybrid roles there as a local commute.",
                    before_value=before,
                    after_value=[z for z in before if z.casefold() not in hit_folded],
                )
            )
        elif city:
            before = list(profile.geography.distant_zones)
            if city.casefold() not in {z.casefold() for z in before}:
                suggestions.append(
                    CriteriaAdjustmentSuggestion(
                        suggestion_id="add_distant_zone",
                        signal=signal,
                        field_path="geography.distant_zones",
                        summary=f"Mark '{city}' as a distant location",
                        rationale="Keeps onsite/hybrid roles in this city ranked below local and remote matches.",
                        before_value=before,
                        after_value=[*before, city],
                    )
                )
        elif profile.geography.remote_preference != "remote_only":
            suggestions.append(
                CriteriaAdjustmentSuggestion(
                    suggestion_id="set_remote_only",
                    signal=signal,
                    field_path="geography.remote_preference",
                    summary="Switch remote preference to remote_only",
                    rationale="Prioritizes explicit remote roles when onsite locations are not workable.",
                    before_value=profile.geography.remote_preference,
                    after_value="remote_only",
                )
            )

    elif signal == "missing_skill_interest":
        term = str(custom_value or "").strip()
        if not term:
            raise RankingExplanationError("Provide a skill or domain to add to your profile.")
        before = list(profile.domains)
        if term.casefold() not in {d.casefold() for d in before}:
            suggestions.append(
                CriteriaAdjustmentSuggestion(
                    suggestion_id="add_domain",
                    signal=signal,
                    field_path="domains",
                    summary=f"Add '{term}' to your target domains",
                    rationale="Includes this skill when scoring and triaging future opportunities.",
                    before_value=before,
                    after_value=[*before, term],
                )
            )

    elif signal == "dealbreaker_hit":
        rule = str(custom_value or "").strip()
        if not rule:
            raise RankingExplanationError("Provide a dealbreaker description to add.")
        before = list(profile.dealbreakers)
        if rule.casefold() not in {d.casefold() for d in before}:
            suggestions.append(
                CriteriaAdjustmentSuggestion(
                    suggestion_id="add_dealbreaker",
                    signal=signal,
                    field_path="dealbreakers",
                    summary=f"Add dealbreaker '{rule}'",
                    rationale="Records this constraint explicitly in your workspace profile.",
                    before_value=before,
                    after_value=[*before, rule],
                )
            )

    return tuple(suggestions)


def apply_criteria_suggestion(
    workspace_root: Path,
    suggestion: CriteriaAdjustmentSuggestion,
    *,
    confirmed: bool = False,
) -> WorkspaceProfile:
    """Apply one reviewed CriteriaAdjustmentSuggestion to profile.yaml atomically.

    Requires ``confirmed=True``; writes nothing without explicit confirmation.
    """
    if confirmed is not True:
        raise RankingExplanationError(
            "Explicit confirmation (confirmed=True) is required before updating profile criteria."
        )

    root = Path(workspace_root)
    profile = load_workspace_profile(root)
    field_path = suggestion.field_path
    value = suggestion.after_value

    supported = {
        "compensation.w2_min",
        "geography.remote_preference",
        "domains",
        "dealbreakers",
        *_ZONE_FIELD_PATHS,
    }
    if field_path not in supported:
        raise RankingExplanationError(f"Unsupported criteria field_path: {field_path!r}")

    # A suggestion carries the value it was computed from. If the profile has
    # changed since (another suggestion applied, or a manual edit), applying
    # its after_value would silently undo that change.
    current = _current_field_value(profile, field_path)
    before = suggestion.before_value
    if isinstance(before, tuple):
        before = list(before)
    if current != before:
        raise RankingExplanationError(
            f"{field_path} has changed since this suggestion was made; "
            "generate a fresh suggestion and review it again."
        )

    def _require_str_tuple(raw_val: Any, label: str) -> tuple[str, ...]:
        if not isinstance(raw_val, (list, tuple)) or any(not isinstance(x, str) for x in raw_val):
            raise RankingExplanationError(f"{label} must be a list or tuple of strings.")
        return tuple(raw_val)

    if field_path == "compensation.w2_min":
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise RankingExplanationError("compensation.w2_min must be an integer or None.")
        new_min = value
        new_target = profile.compensation.w2_target
        if new_min is not None and new_target is not None and new_min > new_target:
            new_target = new_min
        updated = replace(
            profile,
            compensation=replace(profile.compensation, w2_min=new_min, w2_target=new_target),
        )
    elif field_path in _ZONE_FIELD_PATHS:
        zone_field = field_path.split(".", 1)[1]
        updated = replace(
            profile,
            geography=replace(
                profile.geography, **{zone_field: _require_str_tuple(value, field_path)}
            ),
        )
    elif field_path == "geography.remote_preference":
        updated = replace(
            profile,
            geography=replace(profile.geography, remote_preference=str(value)),
        )
    elif field_path == "domains":
        updated = replace(profile, domains=_require_str_tuple(value, field_path))
    elif field_path == "dealbreakers":
        updated = replace(profile, dealbreakers=_require_str_tuple(value, field_path))
    else:
        raise RankingExplanationError(f"Unsupported criteria field_path: {field_path!r}")

    try:
        validated = validate_workspace_profile_data(
            updated.to_dict(), source_kind="profile_yaml"
        )
        # Write back to the profile.yaml that was loaded (root or config/), so a
        # second copy never shadows or goes stale beside the first.
        save_workspace_profile(validated, find_profile_yaml(root) or root / "profile.yaml")
    except WorkspaceProfileError as exc:
        raise RankingExplanationError(str(exc)) from exc

    return load_workspace_profile(root)
