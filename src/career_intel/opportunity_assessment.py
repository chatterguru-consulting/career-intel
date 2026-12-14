"""Deterministic, evidence-grounded selected-opportunity assessment."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .compensation import (
    CompensationAnalysis,
    analyze_candidate_compensation,
    format_annual_range,
    format_hourly_range,
)
from .discovery import DiscoveryCandidate
from .listing_confidence import ListingConfidenceResult, assess_listing_confidence
from .qualification_evidence import (
    QualificationEvidenceAnalysis,
    QualificationRequirementResult,
)
from .score import load_scoring_config

EVIDENCE_LABELS = {
    "evidence_found": "Direct evidence",
    "partial_evidence": "Adjacent evidence",
    "verification_required": "Verify",
    "no_configured_evidence": "Verify",
}


@dataclass(frozen=True)
class RequirementCoverageSummary:
    total: int = 0
    direct: int = 0
    adjacent: int = 0
    verify: int = 0


@dataclass(frozen=True)
class AssessmentRequirement:
    statement: str
    requirement_type: str
    evidence_state: str
    evidence_label: str
    capability_ids: tuple[str, ...] = ()
    capability_labels: tuple[str, ...] = ()
    evidence_anchors: tuple[str, ...] = ()
    cautions: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpportunityAssessment:
    strongest_capabilities: tuple[str, ...]
    requirements: tuple[AssessmentRequirement, ...]
    questions: tuple[str, ...]
    compensation: str
    compensation_position: str
    location_work_model: str
    clearance_leverage: str
    listing_confidence: str
    seniority_fit: str = "Not established from deterministic public evidence"
    required_coverage: RequirementCoverageSummary = RequirementCoverageSummary()
    preferred_coverage: RequirementCoverageSummary = RequirementCoverageSummary()


def build_opportunity_assessment(
    candidate: DiscoveryCandidate,
    qualification: QualificationEvidenceAnalysis | None,
    *,
    config_path: Path,
    scoring_targets: Mapping[str, Any] | None = None,
    location_reasons: tuple[str, ...] = (),
    clearance_current_status: str = "Verify",
    matched_seniority: tuple[str, ...] = (),
    assessed_at=None,
) -> OpportunityAssessment:
    compensation = analyze_candidate_compensation(candidate)
    requirements = _requirements(qualification)
    return OpportunityAssessment(
        strongest_capabilities=_capabilities(requirements),
        requirements=requirements,
        questions=_questions(requirements, compensation, candidate),
        compensation=_compensation_text(compensation),
        compensation_position=_compensation_position(
            compensation,
            candidate.opportunity_type,
            config_path,
            scoring_targets=scoring_targets,
        ),
        location_work_model=_location_fit(candidate, location_reasons),
        clearance_leverage=_clearance_leverage(candidate, clearance_current_status),
        listing_confidence=_listing_text(
            assess_listing_confidence(candidate, assessed_at=assessed_at)
        ),
        seniority_fit=(
            "Matched seniority signals: " + ", ".join(matched_seniority)
            if matched_seniority
            else "Not established from deterministic public evidence"
        ),
        required_coverage=_coverage_summary(requirements, "required"),
        preferred_coverage=_coverage_summary(requirements, "preferred"),
    )


def _coverage_summary(
    requirements: tuple[AssessmentRequirement, ...], requirement_type: str
) -> RequirementCoverageSummary:
    matching = [item for item in requirements if item.requirement_type == requirement_type]
    direct = sum(1 for item in matching if item.evidence_state == "evidence_found")
    adjacent = sum(1 for item in matching if item.evidence_state == "partial_evidence")
    verify = len(matching) - direct - adjacent
    return RequirementCoverageSummary(
        total=len(matching),
        direct=direct,
        adjacent=adjacent,
        verify=verify,
    )


def _requirements(
    analysis: QualificationEvidenceAnalysis | None,
) -> tuple[AssessmentRequirement, ...]:
    if analysis is None:
        return ()
    order = {"required": 0, "preferred": 1}
    items = sorted(
        analysis.requirements,
        key=lambda item: (order.get(item.requirement_type, 2), item.statement.casefold()),
    )
    return tuple(_requirement(item) for item in items)


def _requirement(item: QualificationRequirementResult) -> AssessmentRequirement:
    return AssessmentRequirement(
        item.statement,
        item.requirement_type,
        item.evidence_state,
        EVIDENCE_LABELS.get(item.evidence_state, "Verify"),
        item.capability_ids,
        item.capability_labels,
        item.evidence_anchors,
        item.cautions,
    )


def _capabilities(requirements: tuple[AssessmentRequirement, ...]) -> tuple[str, ...]:
    values: list[str] = []
    for item in requirements:
        if item.evidence_state == "evidence_found":
            values.extend(item.capability_labels)
    return tuple(dict.fromkeys(values))[:6]


def _questions(
    requirements: tuple[AssessmentRequirement, ...],
    compensation: CompensationAnalysis,
    candidate: DiscoveryCandidate,
) -> tuple[str, ...]:
    values: list[str] = []
    for item in requirements:
        if item.evidence_state != "evidence_found":
            values.append(
                f"{item.requirement_type.title()}: {item.statement} — {item.evidence_label}."
            )
        values.extend(item.cautions)
    if compensation.status == "unknown":
        values.append("Verify posted compensation; no usable annual or hourly range was found.")
    if not str(candidate.clearance_text or "").strip():
        values.append("Verify whether a clearance is required.")
    return tuple(dict.fromkeys(values))[:8]


def _compensation_text(value: CompensationAnalysis) -> str:
    annual = format_annual_range(value.annual_floor, value.annual_ceiling)
    hourly = format_hourly_range(value.hourly_floor, value.hourly_ceiling)
    if annual != "Unknown" and hourly != "Unknown":
        return f"Annual {annual}; hourly {hourly} (kept separate)"
    if annual != "Unknown":
        return f"Annual {annual}"
    if hourly != "Unknown":
        return f"Hourly {hourly} (not annualized)"
    return "Unknown"


def _compensation_position(
    value: CompensationAnalysis,
    opportunity_type: str,
    config_path: Path,
    *,
    scoring_targets: Mapping[str, Any] | None = None,
) -> str:
    if scoring_targets is None:
        try:
            targets = load_scoring_config(config_path).get("targets", {})
        except (OSError, ValueError, TypeError):
            return "Unknown; configured compensation thresholds unavailable"
    else:
        targets = scoring_targets
    if not isinstance(targets, Mapping):
        return "Unknown; configured compensation thresholds unavailable"
    consulting = "1099" in opportunity_type.casefold() or "consult" in opportunity_type.casefold()
    if consulting:
        if not value.has_hourly_range:
            return "Unknown; no comparable posted hourly range"
        try:
            baseline, minimum, target = (
                float(targets[key])
                for key in (
                    "consulting_hourly_current_baseline",
                    "consulting_hourly_min",
                    "consulting_hourly_target",
                )
            )
        except (KeyError, TypeError, ValueError):
            return "Unknown; configured compensation thresholds unavailable"
        amount = next(
            (
                number
                for number in (value.hourly_midpoint, value.hourly_floor, value.hourly_ceiling)
                if number is not None
            ),
            None,
        )
        unit = "/hr"
    else:
        if not value.has_annual_range:
            return "Unknown; no comparable posted annual range"
        try:
            baseline, minimum, target = (
                float(targets[key])
                for key in ("w2_current_baseline", "w2_min", "w2_target")
            )
        except (KeyError, TypeError, ValueError):
            return "Unknown; configured compensation thresholds unavailable"
        amount = next(
            (
                number
                for number in (value.annual_midpoint, value.annual_floor, value.annual_ceiling)
                if number is not None
            ),
            None,
        )
        unit = ""
    if amount is None:
        return "Unknown; no comparable posted range"
    label = (
        "below baseline"
        if amount < baseline
        else "baseline"
        if amount < minimum
        else "worthwhile"
        if amount < target
        else "target"
    )
    return (
        f"{label.title()} relative to configured thresholds "
        f"(${baseline:,.0f}/${minimum:,.0f}/${target:,.0f}{unit})"
    )


def _location_fit(candidate: DiscoveryCandidate, reasons: tuple[str, ...]) -> str:
    commute = next(
        (
            reason
            for reason in reasons
            if any(
                token in reason.casefold()
                for token in ("commute", "remote", "dmv", "hybrid", "on-site", "onsite")
            )
        ),
        "",
    )
    if commute:
        return "Configured commute/work-model fit: " + commute
    return f"{candidate.location or 'Unknown'} | {candidate.work_model or 'Unknown'}; configured commute fit unavailable—verify."


def _clearance_leverage(candidate: DiscoveryCandidate, status: str) -> str:
    posting = str(candidate.clearance_text or "").strip() or "not stated"
    candidate_state = "Direct evidence recorded; verify current status" if status == "Direct" else "Verify; no current-clearance claim is established"
    return f"Posting clearance requirement: {posting}. Candidate clearance: {candidate_state}."


def _listing_text(value: ListingConfidenceResult) -> str:
    return f"{value.level.replace('_', ' ').title()}: {value.summary}"
