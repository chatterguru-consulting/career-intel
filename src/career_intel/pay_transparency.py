"""Pay transparency view comparing posted ranges against user floor and target (Slice E7.3).

Normalizes posted USD annual and hourly ranges strictly as written, without
ever converting between annual and hourly rates or estimating unposted pay.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .compensation import (
    STATUS_POSTED,
    STATUS_UNKNOWN,
    WARNING_MULTIPLE_ANNUAL,
    WARNING_MULTIPLE_HOURLY,
    CompensationAnalysis,
    analyze_candidate_compensation,
    format_annual_range,
    format_hourly_range,
)
from .discovery import DiscoveryCandidate
from .public_job_index import PublicJobPosting
from .workspace_profile import CompensationTargets, WorkspaceProfile

VALID_PAY_POSITIONS = frozenset(
    {
        "meets_target",
        "above_floor",
        "straddles_floor",
        "below_target",
        "below_floor",
        "no_target_configured",
        "unknown",
    }
)
VALID_PAY_UNITS = frozenset({"annual", "hourly", "mixed", "unknown"})

_POSITION_BADGES = {
    "meets_target": "Meets target",
    "above_floor": "Above floor",
    "straddles_floor": "Straddles floor",
    "below_target": "Below target",
    "below_floor": "Below floor",
    "no_target_configured": "Posted (no target set)",
    "unknown": "Pay not posted",
}


@dataclass(frozen=True)
class PayTransparencyEntry:
    """One posting's pay transparency assessment against the user's targets."""

    item_id: str
    company: str
    title: str
    status: str  # posted | unknown
    unit: str  # annual | hourly | mixed | unknown
    display_range: str
    annual_floor: float | None
    annual_ceiling: float | None
    hourly_floor: float | None
    hourly_ceiling: float | None
    user_floor: int | None
    user_target: int | None
    position: str
    badge: str
    summary: str
    has_bonus: bool = False
    has_equity: bool = False
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "company": self.company,
            "title": self.title,
            "status": self.status,
            "unit": self.unit,
            "display_range": self.display_range,
            "annual_floor": self.annual_floor,
            "annual_ceiling": self.annual_ceiling,
            "hourly_floor": self.hourly_floor,
            "hourly_ceiling": self.hourly_ceiling,
            "user_floor": self.user_floor,
            "user_target": self.user_target,
            "position": self.position,
            "badge": self.badge,
            "summary": self.summary,
            "has_bonus": self.has_bonus,
            "has_equity": self.has_equity,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class PayTransparencySummary:
    """Aggregate pay transparency statistics across a set of job postings."""

    total_count: int
    posted_count: int
    unknown_count: int
    transparency_rate_pct: float
    annual_count: int
    hourly_count: int
    mixed_count: int
    position_counts: dict[str, int]
    entries: tuple[PayTransparencyEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_count": self.total_count,
            "posted_count": self.posted_count,
            "unknown_count": self.unknown_count,
            "transparency_rate_pct": self.transparency_rate_pct,
            "annual_count": self.annual_count,
            "hourly_count": self.hourly_count,
            "mixed_count": self.mixed_count,
            "position_counts": dict(self.position_counts),
            "entries": [entry.to_dict() for entry in self.entries],
        }


WARNING_TWO_UNITS_POSTED = (
    "Annual and hourly pay were both posted; each unit was compared only with its own "
    "profile values and the better position is shown."
)

# Higher rank is a better fit; mirrors score._target_score (target 100, minimum 75, below 75).
_POSITION_RANK = {
    "meets_target": 5,
    "above_floor": 4,
    "straddles_floor": 3,
    "below_target": 2,
    "below_floor": 1,
    "no_target_configured": 0,
}


def _fmt_target(value: int, unit: str) -> str:
    if unit == "hourly":
        return f"${value:,}/hr"
    return f"${value:,}"


def _compare_range_to_targets(
    *,
    posted_floor: float,
    posted_ceiling: float,
    user_floor: int | None,
    user_target: int | None,
    unit: str,
    display_range: str,
    other_unit_configured: bool,
) -> tuple[str, str]:
    if user_floor is None and user_target is None:
        if other_unit_configured:
            other_label = "annual" if unit == "hourly" else "hourly"
            return (
                "no_target_configured",
                f"Posted {unit} ({display_range}); no {unit} minimum or target configured "
                f"({other_label} targets are not converted).",
            )
        return (
            "no_target_configured",
            f"Posted {unit} ({display_range}); set a {unit} minimum or target to compare.",
        )

    if user_floor is None:
        # Target configured without a floor: never describe a floor that does not exist.
        target_text = _fmt_target(user_target or 0, unit)
        if posted_floor >= (user_target or 0):
            return (
                "meets_target",
                f"Entire posted range ({display_range}) meets or exceeds your {target_text} target.",
            )
        if posted_ceiling >= (user_target or 0):
            return (
                "meets_target",
                f"Posted {display_range} reaches your {target_text} target.",
            )
        return (
            "below_target",
            f"Posted {display_range} is below your {target_text} target.",
        )

    floor_text = _fmt_target(user_floor, unit)
    if posted_ceiling < user_floor:
        return (
            "below_floor",
            f"Posted {display_range} is below your {floor_text} floor.",
        )

    if posted_floor < user_floor <= posted_ceiling:
        if user_target is not None and posted_ceiling >= user_target:
            return (
                "straddles_floor",
                f"Wide band ({display_range}) starts below your {floor_text} "
                f"floor but reaches your {_fmt_target(user_target, unit)} target.",
            )
        return (
            "straddles_floor",
            f"Posted {display_range} straddles your {floor_text} floor.",
        )

    if user_target is not None and posted_ceiling >= user_target:
        if posted_floor >= user_target:
            return (
                "meets_target",
                f"Entire posted range ({display_range}) meets or exceeds your "
                f"{_fmt_target(user_target, unit)} target.",
            )
        return (
            "meets_target",
            f"Posted {display_range} clears your {floor_text} floor and reaches your "
            f"{_fmt_target(user_target, unit)} target.",
        )

    return (
        "above_floor",
        f"Posted {display_range} clears your {floor_text} floor.",
    )


def _extras_suffix(has_bonus: bool, has_equity: bool) -> str:
    extras: list[str] = []
    if has_bonus:
        extras.append("bonus")
    if has_equity:
        extras.append("equity")
    if not extras:
        return ""
    return f" (+ {' & '.join(extras)} mentioned)"


def _multiple_bands_note(warnings: Sequence[str]) -> str:
    units: list[str] = []
    if WARNING_MULTIPLE_ANNUAL in warnings:
        units.append("annual")
    if WARNING_MULTIPLE_HOURLY in warnings:
        units.append("hourly")
    if not units:
        return ""
    return (
        f"Multiple {' and '.join(units)} pay bands were posted; "
        "the range shown spans all of them."
    )


def _join_sentences(*parts: str) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip())


def evaluate_pay_transparency(
    analysis: CompensationAnalysis,
    targets: CompensationTargets,
    *,
    item_id: str = "",
    company: str = "",
    title: str = "",
    opportunity_type: str = "W-2 job",
) -> PayTransparencyEntry:
    """Compare one CompensationAnalysis against CompensationTargets without converting units."""
    has_annual = analysis.has_annual_range
    has_hourly = analysis.has_hourly_range

    if analysis.status != STATUS_POSTED or (not has_annual and not has_hourly):
        return PayTransparencyEntry(
            item_id=item_id,
            company=company,
            title=title,
            status=STATUS_UNKNOWN,
            unit="unknown",
            display_range="Unknown (not posted)",
            annual_floor=None,
            annual_ceiling=None,
            hourly_floor=None,
            hourly_ceiling=None,
            user_floor=None,
            user_target=None,
            position="unknown",
            badge=_POSITION_BADGES["unknown"],
            summary="Compensation is not posted; shown as unknown and never estimated.",
            has_bonus=analysis.has_bonus,
            has_equity=analysis.has_equity,
            warnings=analysis.warnings,
        )

    annual_text = format_annual_range(analysis.annual_floor, analysis.annual_ceiling)
    hourly_text = format_hourly_range(analysis.hourly_floor, analysis.hourly_ceiling)
    is_consulting = any(
        token in str(opportunity_type or "").casefold()
        for token in ("consult", "contract", "1099", "c2c", "hourly")
    )

    if has_annual and has_hourly:
        unit = "mixed"
        display_range = f"{annual_text} | {hourly_text}"
    elif has_annual:
        unit = "annual"
        display_range = annual_text
    else:
        unit = "hourly"
        display_range = hourly_text

    suffix = _extras_suffix(analysis.has_bonus, analysis.has_equity)
    bands_note = _multiple_bands_note(analysis.warnings)
    warnings = list(analysis.warnings)

    currency = str(targets.currency or "USD").strip().upper()
    if currency != "USD":
        warnings.append(
            f"Profile targets are in {currency} but posted pay is USD; no currency "
            "conversion was applied, so no comparison was made."
        )
        base = (
            f"Posted {display_range} (USD); your targets are in {currency} and are not "
            "converted, so no comparison was made."
        )
        if suffix:
            base = f"{base.rstrip('.')}{suffix}."
        return PayTransparencyEntry(
            item_id=item_id,
            company=company,
            title=title,
            status=STATUS_POSTED,
            unit=unit,
            display_range=display_range,
            annual_floor=analysis.annual_floor,
            annual_ceiling=analysis.annual_ceiling,
            hourly_floor=analysis.hourly_floor,
            hourly_ceiling=analysis.hourly_ceiling,
            user_floor=None,
            user_target=None,
            position="no_target_configured",
            badge=_POSITION_BADGES["no_target_configured"],
            summary=_join_sentences(base, bands_note),
            has_bonus=analysis.has_bonus,
            has_equity=analysis.has_equity,
            warnings=tuple(warnings),
        )

    has_annual_targets = targets.w2_min is not None or targets.w2_target is not None
    has_hourly_targets = (
        targets.consulting_hourly_min is not None
        or targets.consulting_hourly_target is not None
    )

    # (unit, position, summary, user_floor, user_target) per posted unit, preferred unit first.
    evaluations: list[tuple[str, str, str, int | None, int | None]] = []
    unit_order = ("hourly", "annual") if is_consulting else ("annual", "hourly")
    for eval_unit in unit_order:
        if eval_unit == "annual" and has_annual:
            user_floor, user_target = targets.w2_min, targets.w2_target
            position, summary = _compare_range_to_targets(
                posted_floor=float(analysis.annual_floor or 0.0),
                posted_ceiling=float(analysis.annual_ceiling or 0.0),
                user_floor=user_floor,
                user_target=user_target,
                unit="annual",
                display_range=annual_text,
                other_unit_configured=has_hourly_targets,
            )
        elif eval_unit == "hourly" and has_hourly:
            user_floor = targets.consulting_hourly_min
            user_target = targets.consulting_hourly_target
            position, summary = _compare_range_to_targets(
                posted_floor=float(analysis.hourly_floor or 0.0),
                posted_ceiling=float(analysis.hourly_ceiling or 0.0),
                user_floor=user_floor,
                user_target=user_target,
                unit="hourly",
                display_range=hourly_text,
                other_unit_configured=has_annual_targets,
            )
        else:
            continue
        evaluations.append((eval_unit, position, summary, user_floor, user_target))

    # Best rank wins; ties keep the preferred unit for this opportunity type (stable sort).
    best_unit, position, summary, user_floor, user_target = sorted(
        evaluations, key=lambda entry: -_POSITION_RANK[entry[1]]
    )[0]
    if suffix:
        summary = f"{summary.rstrip('.')}{suffix}."

    two_units_note = ""
    if len(evaluations) > 1:
        two_units_note = (
            "Annual and hourly pay were both posted; each was compared with its own "
            f"targets and the better ({best_unit}) result is shown."
        )
        warnings.append(WARNING_TWO_UNITS_POSTED)

    return PayTransparencyEntry(
        item_id=item_id,
        company=company,
        title=title,
        status=STATUS_POSTED,
        unit=unit,
        display_range=display_range,
        annual_floor=analysis.annual_floor,
        annual_ceiling=analysis.annual_ceiling,
        hourly_floor=analysis.hourly_floor,
        hourly_ceiling=analysis.hourly_ceiling,
        user_floor=user_floor,
        user_target=user_target,
        position=position,
        badge=_POSITION_BADGES[position],
        summary=_join_sentences(summary, two_units_note, bands_note),
        has_bonus=analysis.has_bonus,
        has_equity=analysis.has_equity,
        warnings=tuple(warnings),
    )


def evaluate_candidate_pay_transparency(
    candidate: DiscoveryCandidate,
    profile: WorkspaceProfile,
) -> PayTransparencyEntry:
    """Evaluate pay transparency for one DiscoveryCandidate against a WorkspaceProfile."""
    analysis = analyze_candidate_compensation(candidate)
    return evaluate_pay_transparency(
        analysis,
        profile.compensation,
        item_id=candidate.candidate_id,
        company=candidate.company,
        title=candidate.title,
        opportunity_type=candidate.opportunity_type,
    )


def evaluate_public_posting_pay_transparency(
    posting: PublicJobPosting,
    profile: WorkspaceProfile,
) -> PayTransparencyEntry:
    """Evaluate pay transparency for one PublicJobPosting against a WorkspaceProfile."""
    probe = DiscoveryCandidate(
        candidate_id=posting.posting_id,
        source_name=f"{posting.provider}:{posting.pack_id}",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        source_external_id=posting.posting_id,
        canonical_source_url=posting.canonical_url,
        company=posting.company,
        title=posting.title,
        location=posting.location,
        work_model=posting.work_model,
        compensation_text=posting.compensation_text,
        short_excerpt=posting.short_excerpt,
        public_content=posting.short_excerpt,
        public_content_available=bool(posting.short_excerpt),
        opportunity_type="W-2 job",
    )
    return evaluate_candidate_pay_transparency(probe, profile)


def summarize_pay_transparency(
    entries: Sequence[PayTransparencyEntry],
) -> PayTransparencySummary:
    """Summarize pay transparency counts and rates across postings."""
    entry_tuple = tuple(entries)
    total = len(entry_tuple)
    posted = sum(1 for item in entry_tuple if item.status == STATUS_POSTED)
    unknown = total - posted
    rate = round((posted / total) * 100.0, 1) if total else 0.0

    position_counts = {key: 0 for key in sorted(VALID_PAY_POSITIONS)}
    for item in entry_tuple:
        if item.position in position_counts:
            position_counts[item.position] += 1

    return PayTransparencySummary(
        total_count=total,
        posted_count=posted,
        unknown_count=unknown,
        transparency_rate_pct=rate,
        annual_count=sum(1 for item in entry_tuple if item.unit == "annual"),
        hourly_count=sum(1 for item in entry_tuple if item.unit == "hourly"),
        mixed_count=sum(1 for item in entry_tuple if item.unit == "mixed"),
        position_counts=position_counts,
        entries=entry_tuple,
    )
