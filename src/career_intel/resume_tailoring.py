"""Opportunity-specific resume positioning recommendations."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .models import BUSINESS_TYPES, Opportunity, ResumeTailoringResult, ScoreBreakdown
from .simple_yaml import load_simple_yaml as _load_simple_yaml
from .text_helpers import (
    list_value as _list_value,
    unique_lower as _unique,
)


CONTACT_PROFILE_PERSONAL = "personal_career"
CONTACT_PROFILE_CHATTERGURU = "chatterguru_business"
_DEFAULT_ANGLE_CONFIG_CACHE: Optional[Dict[str, Any]] = None


FALLBACK_ANGLE = {
    "display_name": "Human Review Required / No Strong Supported Angle",
    "preferred_contact_profile": CONTACT_PROFILE_PERSONAL,
    "suggested_headline": "Principal Systems Engineer | Radar/RF/DSP/MBSE Technical Leadership",
    "opening_summary": (
        "The opportunity does not present a strong supported resume angle from the current public-safe master "
        "resume. Review the posting manually before positioning or applying."
    ),
    "capability_themes": ["manual fit review", "supported defense systems engineering evidence only"],
    "evidence_anchors": ["MASTER_RESUME.md human-review notes", "PROFILE.md public-safe capability summary"],
    "areas_to_deemphasize": ["unsupported domain claims", "claims copied from the opportunity but not backed by evidence"],
    "weak_evidence_notes": ["No strong supported angle was detected from configured opportunity signals."],
}


def load_resume_angle_config(path: Path) -> Dict[str, Any]:
    """Load resume-angle configuration, returning an empty config if absent."""
    if not path.exists():
        return {"angles": {}}
    parsed = _load_simple_yaml(path)
    if "angles" not in parsed or not isinstance(parsed["angles"], Mapping):
        parsed["angles"] = {}
    return parsed


def default_resume_angle_config() -> Dict[str, Any]:
    """Load the repository default resume-angle config for programmatic callers.

    Without a repository config this is empty; it never falls back to the
    fictional demo workspace.
    """
    global _DEFAULT_ANGLE_CONFIG_CACHE
    if _DEFAULT_ANGLE_CONFIG_CACHE is None:
        config_path = Path(__file__).resolve().parents[2] / "config" / "resume_angles.yaml"
        _DEFAULT_ANGLE_CONFIG_CACHE = load_resume_angle_config(config_path)
    return copy_config(_DEFAULT_ANGLE_CONFIG_CACHE)


def tailor_opportunity(
    opportunity: Opportunity,
    score: Optional[ScoreBreakdown] = None,
    technical_matches: Sequence[str] = (),
    business_matches: Sequence[str] = (),
    strategic_matches: Sequence[str] = (),
    angle_config: Optional[Mapping[str, Any]] = None,
    evidence_text: str = "",
) -> ResumeTailoringResult:
    """Recommend opportunity-specific resume positioning using configured angles."""
    config = dict(angle_config) if angle_config is not None else default_resume_angle_config()
    angles = _angles(config)
    opportunity_text = _opportunity_text(opportunity, technical_matches, business_matches, strategic_matches)
    evidence_haystack = evidence_text.lower()

    scored = [
        _score_angle(angle_id, angle, opportunity, opportunity_text, evidence_haystack)
        for angle_id, angle in angles.items()
    ]
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)

    business_angle = _business_angle_match(scored)
    if _is_business_lead(opportunity) and business_angle and business_angle[0] > 0:
        primary_score, _, primary_id, primary_angle = business_angle
    elif scored and scored[0][0] >= 1.0:
        primary_score, _, primary_id, primary_angle = scored[0]
    else:
        return _fallback_result(opportunity)

    secondary_id = ""
    secondary_angle: Optional[Mapping[str, Any]] = None
    for signal_score, _, angle_id, angle in scored:
        if angle_id == primary_id:
            continue
        if _is_meaningful_secondary(signal_score, primary_score, primary_id, angle_id):
            secondary_id = angle_id
            secondary_angle = angle
            break

    evidence_strength = _evidence_strength(primary_angle, evidence_haystack, primary_score)
    contact_profile = _contact_profile(opportunity, primary_angle)
    review_notes = _human_review_notes(
        opportunity=opportunity,
        primary_angle=primary_angle,
        primary_score=primary_score,
        evidence_strength=evidence_strength,
        contact_profile=contact_profile,
        secondary_angle=secondary_angle,
    )

    return ResumeTailoringResult(
        primary_angle=str(primary_angle.get("display_name", primary_id)),
        primary_angle_id=primary_id,
        secondary_angle=str(secondary_angle.get("display_name", "")) if secondary_angle else "",
        secondary_angle_id=secondary_id,
        contact_profile=contact_profile,
        suggested_headline=str(primary_angle.get("suggested_headline", FALLBACK_ANGLE["suggested_headline"])),
        opening_summary=str(primary_angle.get("opening_summary", FALLBACK_ANGLE["opening_summary"])),
        capability_themes_to_emphasize=_list_value(primary_angle.get("capability_themes"))[:5],
        evidence_anchors=_list_value(primary_angle.get("evidence_anchors"))[:5],
        areas_to_deemphasize=_list_value(primary_angle.get("areas_to_deemphasize"))[:4],
        evidence_strength=evidence_strength,
        human_review_notes=review_notes,
    )


def resume_angle(matches: Sequence[str], opportunity: Opportunity) -> str:
    """Compatibility wrapper for the previous flat resume-angle helper."""
    return tailor_opportunity(opportunity=opportunity, technical_matches=matches).primary_angle


def suggested_headline(matches: Sequence[str], opportunity: Opportunity) -> str:
    """Compatibility wrapper for the previous flat headline helper."""
    return tailor_opportunity(opportunity=opportunity, technical_matches=matches).suggested_headline


def _score_angle(
    angle_id: str,
    angle: Mapping[str, Any],
    opportunity: Opportunity,
    opportunity_text: str,
    evidence_haystack: str,
) -> Tuple[float, float, str, Mapping[str, Any]]:
    if angle_id == "chatterguru_business" and _is_explicit_personal_career_opportunity(opportunity):
        return 0.0, 0.0, angle_id, angle

    keywords = _list_value(angle.get("opportunity_keywords"))
    keyword_hits = [term for term in keywords if _term_in_text(term, opportunity_text)]
    required_hits = [term for term in _list_value(angle.get("required_signal_keywords")) if _term_in_text(term, opportunity_text)]
    if angle.get("required_signal_keywords") and not required_hits:
        return 0.0, 0.0, angle_id, angle
    signal_score = float(len(keyword_hits))

    relevant_types = _list_value(angle.get("relevant_opportunity_types"))
    if opportunity.opportunity_type in relevant_types:
        signal_score += 0.75
    elif relevant_types and angle_id == "chatterguru_business" and _is_business_lead(opportunity):
        signal_score += 1.5

    if angle_id == "chatterguru_business" and _is_business_lead(opportunity):
        signal_score += 3.0
    if angle_id != "chatterguru_business" and _is_business_lead(opportunity):
        signal_score *= 0.65

    evidence_hits = _evidence_hits(angle, evidence_haystack)
    evidence_score = min(3.0, float(len(evidence_hits)))
    return signal_score, evidence_score, angle_id, angle


def _is_meaningful_secondary(signal_score: float, primary_score: float, primary_id: str, angle_id: str) -> bool:
    if signal_score < 2.0:
        return False
    if signal_score < primary_score * 0.30:
        return False
    if primary_id == "chatterguru_business" and angle_id != "systems_mbse_chief":
        return signal_score >= 4.0
    return True


def _evidence_strength(angle: Mapping[str, Any], evidence_haystack: str, signal_score: float) -> str:
    if signal_score < 1.0:
        return "weak"
    hits = _evidence_hits(angle, evidence_haystack)
    if len(hits) >= 3:
        return "strong"
    if len(hits) >= 1:
        return "partial"
    return "weak"


def _evidence_hits(angle: Mapping[str, Any], evidence_haystack: str) -> List[str]:
    if not evidence_haystack:
        return []
    return [term for term in _list_value(angle.get("evidence_keywords")) if _term_in_text(term, evidence_haystack)]


def _human_review_notes(
    opportunity: Opportunity,
    primary_angle: Mapping[str, Any],
    primary_score: float,
    evidence_strength: str,
    contact_profile: str,
    secondary_angle: Optional[Mapping[str, Any]],
) -> List[str]:
    notes = list(_list_value(primary_angle.get("weak_evidence_notes")))
    if evidence_strength == "weak":
        notes.insert(0, "Evidence is weak or ambiguous; verify against MASTER_RESUME.md before external use.")
    elif evidence_strength == "partial":
        notes.insert(0, "Evidence is partial or adjacent; tailor carefully and verify exact wording.")
    if primary_score < 2.0:
        notes.insert(0, "Opportunity signals are sparse; review manually before applying or outreach.")
    if opportunity.opportunity_type == "1099 contract" and contact_profile == CONTACT_PROFILE_PERSONAL:
        notes.append("1099/contact-profile choice needs human review before outreach.")
    if contact_profile == CONTACT_PROFILE_CHATTERGURU:
        notes.append("Review possible conflict-of-interest and customer-claim boundaries before outreach.")
    if secondary_angle:
        notes.append(f"Secondary angle is optional: {secondary_angle.get('display_name')}.")
    return _unique(notes)[:6]


def _contact_profile(opportunity: Opportunity, primary_angle: Mapping[str, Any]) -> str:
    if _is_explicit_personal_career_opportunity(opportunity):
        return CONTACT_PROFILE_PERSONAL
    if _is_business_lead(opportunity):
        return CONTACT_PROFILE_CHATTERGURU
    if opportunity.opportunity_type == "1099 contract":
        return CONTACT_PROFILE_PERSONAL
    value = str(primary_angle.get("preferred_contact_profile", CONTACT_PROFILE_PERSONAL)).strip()
    if value in {CONTACT_PROFILE_PERSONAL, CONTACT_PROFILE_CHATTERGURU}:
        return value
    return CONTACT_PROFILE_PERSONAL


def _business_angle_match(scored: Sequence[Tuple[float, float, str, Mapping[str, Any]]]):
    for item in scored:
        if item[2] == "chatterguru_business":
            return item
    return None


def _is_business_lead(opportunity: Opportunity) -> bool:
    if opportunity.opportunity_type in BUSINESS_TYPES:
        return True
    if opportunity.opportunity_type in {"W-2 job", "1099 contract", "networking/recruiter target"}:
        return False
    text = _opportunity_text(opportunity).lower()
    if _explicit_business_vehicle(opportunity, text):
        return True
    return _business_signal_count(text) >= 3


def _is_explicit_personal_career_opportunity(opportunity: Opportunity) -> bool:
    return opportunity.opportunity_type in {"W-2 job", "networking/recruiter target"}


def _fallback_result(opportunity: Opportunity) -> ResumeTailoringResult:
    contact_profile = CONTACT_PROFILE_CHATTERGURU if _is_business_lead(opportunity) else CONTACT_PROFILE_PERSONAL
    notes = list(FALLBACK_ANGLE["weak_evidence_notes"])
    notes.append("Do not mirror opportunity requirements as resume claims without source support.")
    return ResumeTailoringResult(
        primary_angle=str(FALLBACK_ANGLE["display_name"]),
        primary_angle_id="human_review",
        contact_profile=contact_profile,
        suggested_headline=str(FALLBACK_ANGLE["suggested_headline"]),
        opening_summary=str(FALLBACK_ANGLE["opening_summary"]),
        capability_themes_to_emphasize=list(FALLBACK_ANGLE["capability_themes"]),
        evidence_anchors=list(FALLBACK_ANGLE["evidence_anchors"]),
        areas_to_deemphasize=list(FALLBACK_ANGLE["areas_to_deemphasize"]),
        evidence_strength="weak",
        human_review_notes=notes,
    )


def _angles(config: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    angles = config.get("angles", {})
    if not isinstance(angles, Mapping):
        return {}
    return {str(key): dict(value) for key, value in angles.items() if isinstance(value, Mapping)}


def _opportunity_text(
    opportunity: Opportunity,
    technical_matches: Sequence[str] = (),
    business_matches: Sequence[str] = (),
    strategic_matches: Sequence[str] = (),
) -> str:
    return "\n".join(
        [
            opportunity.title,
            opportunity.company,
            opportunity.location,
            opportunity.remote_status,
            opportunity.salary_range,
            opportunity.clearance,
            opportunity.opportunity_type,
            opportunity.text,
            " ".join(technical_matches),
            " ".join(business_matches),
            " ".join(strategic_matches),
        ]
    ).lower()


def _term_in_text(term: str, haystack: str) -> bool:
    needle = str(term).strip().lower()
    if not needle:
        return False
    escaped = re.escape(needle).replace(r"\ ", r"\s+")
    if re.fullmatch(r"[a-z0-9+#]{1,3}", needle):
        return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None
    if needle[0].isalnum() and needle[-1].isalnum():
        return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None
    return needle in haystack


def copy_config(config: Mapping[str, Any]) -> Dict[str, Any]:
    copied: Dict[str, Any] = {}
    for key, value in config.items():
        if isinstance(value, Mapping):
            copied[str(key)] = copy_config(value)
        elif isinstance(value, list):
            copied[str(key)] = list(value)
        else:
            copied[str(key)] = value
    return copied


def _explicit_business_vehicle(opportunity: Opportunity, text: str) -> bool:
    vehicle = opportunity.fields.get("vehicle", "")
    if vehicle and _business_signal_count(vehicle.lower()) >= 1:
        return True
    return any(term in text for term in ["sam.gov", "sbir", "sttr", "rfi/rfp", "rfi", "rfp", "rfq"])


def _business_signal_count(text: str) -> int:
    signals = [
        "teaming",
        "subcontract",
        "proposal",
        "capture",
        "rfi",
        "rfp",
        "rfq",
        "sam.gov",
        "sbir",
        "sttr",
        "capability statement",
        "prime",
        "task order",
        "idiq",
        "consulting",
    ]
    return sum(1 for signal in signals if _term_in_text(signal, text))


