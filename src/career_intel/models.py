"""Dataclasses shared by the career intel MVP."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List


CAREER_TYPES = {"W-2 job", "1099 contract", "networking/recruiter target", "unknown"}
BUSINESS_TYPES = {
    "prime subcontracting lead",
    "SBIR/STTR",
    "SAM.gov opportunity",
    "RFI/RFP",
}


@dataclass
class Opportunity:
    source_path: Path
    title: str
    company: str
    location: str
    remote_status: str
    salary_range: str
    clearance: str
    opportunity_type: str
    text: str
    fields: Dict[str, str] = field(default_factory=dict)


@dataclass
class OpportunitySections:
    overview: str = ""
    responsibilities: str = ""
    required_qualifications: str = ""
    preferred_qualifications: str = ""
    other: str = ""
    recognized_sections: List[str] = field(default_factory=list)


@dataclass
class CompensationAssessment:
    score: float = 50.0
    rationale: str = "Compensation/value is unknown; using neutral score."
    floor: float = 0.0
    midpoint: float = 0.0
    ceiling: float = 0.0
    broad_range_review: bool = False
    is_hourly: bool = False


@dataclass
class HardQualificationReview:
    hard_requirement_signals: List[str] = field(default_factory=list)
    potential_hard_gaps: List[str] = field(default_factory=list)
    hard_gap_review_required: bool = False


@dataclass
class ScoreBreakdown:
    technical_match: float
    compensation_fit: float
    location_fit: float
    clearance_leverage: float
    business_development: float
    strategic_career: float
    application_effort: float
    total: float
    matched_keywords: List[str] = field(default_factory=list)
    target_company_matches: List[str] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    compensation_assessment: str = ""
    technical_assessment: str = ""
    hard_requirement_signals: List[str] = field(default_factory=list)
    potential_hard_gaps: List[str] = field(default_factory=list)
    hard_gap_review_required: bool = False


@dataclass
class ResumeTailoringResult:
    primary_angle: str
    contact_profile: str
    suggested_headline: str
    opening_summary: str
    capability_themes_to_emphasize: List[str] = field(default_factory=list)
    evidence_anchors: List[str] = field(default_factory=list)
    areas_to_deemphasize: List[str] = field(default_factory=list)
    human_review_notes: List[str] = field(default_factory=list)
    evidence_strength: str = "weak"
    primary_angle_id: str = ""
    secondary_angle: str = ""
    secondary_angle_id: str = ""


@dataclass
class CommutePreferenceResult:
    score: float = 50.0
    commute_tier: str = "unknown"
    work_model: str = "unknown"
    career_path: str = "unknown"
    relocation_required: bool = False
    relocation_support_offered: bool = False
    matched_location_signals: List[str] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    human_review_notes: List[str] = field(default_factory=list)
    # True when the only matches are whole states/regions from the user's config.
    broad_location_only: bool = False


@dataclass
class ScoredOpportunity:
    opportunity: Opportunity
    score: ScoreBreakdown
    recommended_action: str
    strongest_match: str
    weak_areas: str
    resume_angle: str
    suggested_headline: str
    tailoring: ResumeTailoringResult
    commute_preference: CommutePreferenceResult = field(default_factory=CommutePreferenceResult)
