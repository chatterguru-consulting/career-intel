"""Transparent opportunity parsing and scoring."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .career_preferences import evaluate_commute_lifestyle
from .models import (
    BUSINESS_TYPES,
    CompensationAssessment,
    HardQualificationReview,
    Opportunity,
    OpportunitySections,
    ScoreBreakdown,
    ScoredOpportunity,
)
from .resume_tailoring import (
    resume_angle as tailoring_resume_angle,
    suggested_headline as tailoring_suggested_headline,
    tailor_opportunity,
)
from .simple_yaml import (
    deep_merge as _deep_merge,
    load_simple_yaml as _load_simple_yaml,
)
from .workspace_profile import WorkspaceProfile, load_workspace_profile


DEFAULT_CONFIG: Dict[str, Any] = {
    "weights": {
        "technical_match": 25,
        "compensation_fit": 20,
        "location_fit": 15,
        "clearance_leverage": 15,
        "business_development": 10,
        "strategic_career": 10,
        "application_effort": 5,
    },
    "targets": {
        "w2_current_baseline": 200000,
        "w2_min": 240000,
        "w2_target": 275000,
        "consulting_hourly_current_baseline": 150,
        "consulting_hourly_min": 175,
        "consulting_hourly_target": 250,
        "technical_keyword_target": 8,
        "business_keyword_target": 5,
        "strategic_keyword_target": 6,
        "strategic_category_target": 5,
        "target_company_strategic_bonus": 15,
        "compensation_range_uncertainty_penalty": 10,
        "hard_gap_effort_penalty": 8,
    },
    "technical_keywords": [
        "radar",
        "radar algorithms",
        "phased array",
        "AESA",
        "RF",
        "electronic warfare",
        "EW",
        "SATCOM",
        "MUOS",
        "SDA",
        "LEO",
        "DSP",
        "SDR",
        "MATLAB",
        "Python",
        "C++",
        "MBSE",
        "systems engineering",
        "modeling",
        "simulation",
        "detection",
        "tracking",
        "Kalman",
        "GNSS",
        "GPS",
        "anti-jam",
    ],
    "location_keywords": [
        "remote",
        "Rockville",
        "Germantown",
        "Washington DC",
        "DC",
        "Arlington",
        "Alexandria",
        "Fairfax",
        "Reston",
        "Herndon",
        "Chantilly",
        "McLean",
        "Tysons",
        "Northern Virginia",
        "Virginia",
        "Maryland",
        "Bethesda",
        "Columbia",
        "Laurel",
        "Silver Spring",
    ],
    "business_keywords": [
        "subcontract",
        "prime",
        "teaming",
        "proposal",
        "RFI",
        "RFP",
        "RFQ",
        "SBIR",
        "STTR",
        "SAM.gov",
        "contract",
        "consulting",
        "independent consultant",
        "capture",
        "business development",
        "capability statement",
        "task order",
        "IDIQ",
    ],
    "strategic_keywords": [
        "principal",
        "senior principal",
        "chief engineer",
        "lead engineer",
        "architect",
        "technical director",
        "program",
        "strategy",
        "defense",
        "space",
        "SDA",
        "radar",
        "EW",
        "SATCOM",
        "growth",
        "capture",
        "proposal",
        "leadership",
    ],
    "strategic_categories": {
        "seniority_leadership": [
            "chief engineer",
            "principal",
            "senior principal",
            "lead engineer",
            "technical director",
            "technical leadership",
            "strategy",
        ],
        "core_domain_fit": [
            "radar",
            "RF",
            "EW",
            "electronic warfare",
            "SATCOM",
            "SDA",
            "systems engineering",
            "MBSE",
        ],
        "systems_architecture": [
            "architect",
            "architecture",
            "systems architecture",
            "system design",
            "modeling",
            "simulation",
        ],
        "defense_space_relevance": [
            "defense",
            "space",
            "mission systems",
            "DoD",
            "national security",
            "SDA",
        ],
        "entrepreneurial_chatterguru": [
            "proposal",
            "capture",
            "growth",
            "business development",
            "consulting",
            "customer engagement",
        ],
        "career_expansion": [
            "autonomy",
            "UAS",
            "AI",
            "machine learning",
            "product",
            "R&D",
            "prototype",
        ],
    },
    "section_weights": {
        "overview": 0.55,
        "responsibilities": 1.0,
        "required_qualifications": 0.7,
        "preferred_qualifications": 0.35,
        "other": 0.15,
    },
    "section_heading_aliases": {
        "responsibilities": [
            "responsibilities",
            "duties",
            "what you will do",
            "what you'll do",
            "job responsibilities",
            "role responsibilities",
            "essential functions",
        ],
        "required_qualifications": [
            "required qualifications",
            "minimum qualifications",
            "basic qualifications",
            "required skills",
            "requirements",
            "must have",
        ],
        "preferred_qualifications": [
            "preferred qualifications",
            "preferred skills",
            "nice to have",
            "desired qualifications",
            "bonus qualifications",
        ],
        "other": [
            "about us",
            "about the company",
            "company overview",
            "benefits",
            "equal opportunity",
            "legal",
        ],
    },
    "clearance_negative_signals": [
        "no security clearance required",
        "no clearance required",
        "security clearance not required",
        "no security clearance stated",
        "clearance not required",
        "clearance is not required",
    ],
    "export_control_only_signals": [
        "itar eligibility",
        "itar eligible",
        "export control eligibility",
        "u.s. person",
        "us person",
    ],
    "low_friction_keywords": [
        "remote",
        "recruiter",
        "referral",
        "direct hire",
        "easy apply",
        "incumbent",
        "warm introduction",
    ],
    "high_friction_keywords": [
        "on-site",
        "onsite",
        "relocation",
        "extensive travel",
        "proposal",
        "oral presentation",
        "color team",
        "clearance required",
        "polygraph",
        "full time on site",
    ],
    "preferred_companies": [
        "General Dynamics Mission Systems",
        "Leonardo DRS",
        "Raytheon",
        "RTX",
        "Northrop Grumman",
        "General Atomics",
        "Viasat",
        "Reliable Robotics",
        "Capella Space",
        "MTSI",
        "KBR",
        "Leidos",
        "MITRE",
        "Johns Hopkins APL",
    ],
}


FIELD_ALIASES = {
    "title": "title",
    "role": "title",
    "job title": "title",
    "company": "company",
    "customer": "customer",
    "prime": "prime",
    "customer/prime": "customer_prime",
    "location": "location",
    "remote": "remote_status",
    "remote status": "remote_status",
    "work model": "remote_status",
    "salary": "salary_range",
    "salary range": "salary_range",
    "compensation": "salary_range",
    "hourly rate": "salary_range",
    "estimated value": "salary_range",
    "est. value": "salary_range",
    "value": "salary_range",
    "clearance": "clearance",
    "clearance requirement": "clearance",
    "opportunity type": "opportunity_type",
    "type": "opportunity_type",
    "vehicle": "vehicle",
    "source url": "source_url",
    "source": "source_name",
    "saved date": "saved_date",
    "posted date": "posted_date",
    "deadline": "deadline",
    "contact": "contact",
    "conflict review": "conflict_review",
    "human decision": "human_decision",
    "human fit notes": "human_fit_notes",
    "employer quality review": "employer_quality_review",
    "employer review source": "employer_review_source",
}


FIELD_RE = re.compile(r"^\s*(?:[-*]\s*)?(?P<key>[A-Za-z][A-Za-z0-9 ./_-]{1,45}):\s*(?P<value>.+?)\s*$")
HEADING_RE = re.compile(r"^\s*#{1,3}\s+(?P<title>.+?)\s*$", re.MULTILINE)
MONEY_RE = re.compile(
    r"(?P<dollar>\$)?\s*(?P<num>\d+(?:,\d{3})*(?:\.\d+)?)\s*(?P<suffix>[kKmM])?\s*(?P<hour>/\s*hr|per\s+hour|hourly|hr)?"
)


NEUTRAL_SCORING_CONFIG: Dict[str, Any] = {
    "weights": {
        "technical_match": 30,
        "compensation_fit": 20,
        "location_fit": 20,
        "clearance_leverage": 0,
        "business_development": 5,
        "strategic_career": 20,
        "application_effort": 5,
    },
    "targets": {
        "w2_current_baseline": 0,
        "w2_min": 0,
        "w2_target": 0,
        "consulting_hourly_current_baseline": 0,
        "consulting_hourly_min": 0,
        "consulting_hourly_target": 0,
        "technical_keyword_target": 6,
        "business_keyword_target": 4,
        "strategic_keyword_target": 5,
        "strategic_category_target": 3,
        "target_company_strategic_bonus": 15,
        "compensation_range_uncertainty_penalty": 10,
        "hard_gap_effort_penalty": 8,
    },
    "technical_keywords": [],
    "location_keywords": ["remote"],
    "business_keywords": [
        "consulting",
        "advisory",
        "fractional",
        "contract",
        "proposal",
        "independent consultant",
    ],
    "strategic_keywords": [],
    "strategic_categories": {
        "seniority_leadership": [
            "senior",
            "staff",
            "principal",
            "lead",
            "architect",
            "director",
            "strategy",
        ],
        "core_domain_fit": [],
        "consulting_advisory": [
            "consulting",
            "advisory",
            "fractional",
            "proposal",
            "client engagement",
        ],
    },
    "section_weights": copy.deepcopy(DEFAULT_CONFIG["section_weights"]),
    "section_heading_aliases": copy.deepcopy(DEFAULT_CONFIG["section_heading_aliases"]),
    "clearance_negative_signals": list(DEFAULT_CONFIG["clearance_negative_signals"]),
    "export_control_only_signals": list(DEFAULT_CONFIG["export_control_only_signals"]),
    "low_friction_keywords": list(DEFAULT_CONFIG["low_friction_keywords"]),
    "high_friction_keywords": list(DEFAULT_CONFIG["high_friction_keywords"]),
    "preferred_companies": [],
}


def neutral_scoring_config() -> Dict[str, Any]:
    """Return neutral scoring config with zero founder pay baselines or defense keywords."""
    return copy.deepcopy(NEUTRAL_SCORING_CONFIG)


def scoring_config_from_profile(
    profile: WorkspaceProfile,
    *,
    base_config: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Build an opportunity scoring config driven by an active WorkspaceProfile."""
    config = neutral_scoring_config()
    if base_config:
        config = _deep_merge(config, dict(base_config))

    config["targets"].update(profile.to_scoring_targets())

    profile_terms = unique_preserve_order(
        [*profile.domains, *profile.target_role_families]
    )
    if profile_terms and not config.get("technical_keywords"):
        config["technical_keywords"] = list(profile_terms)

    if profile.domains:
        config.setdefault("strategic_categories", {})["core_domain_fit"] = list(
            profile.domains
        )
    if profile.target_role_families:
        existing_seniority = list(
            config.get("strategic_categories", {}).get("seniority_leadership", [])
        )
        config.setdefault("strategic_categories", {})[
            "seniority_leadership"
        ] = unique_preserve_order([*existing_seniority, *profile.target_role_families])

    geo_terms = unique_preserve_order(
        [
            "remote",
            *profile.geography.home_zones,
            *profile.geography.nearby_zones,
            *profile.geography.moderate_zones,
            *profile.geography.long_zones,
            *profile.geography.broad_region_zones,
        ]
    )
    config["location_keywords"] = geo_terms

    if not profile.lanes.consulting_enabled:
        config["weights"]["business_development"] = 0

    return config


def load_scoring_config_for_workspace(
    root: Path,
    profile: WorkspaceProfile | None = None,
) -> Dict[str, Any]:
    """Load scoring config from profile.yaml, legacy scoring.yaml, or neutral defaults."""
    resolved_profile = profile if profile is not None else load_workspace_profile(root)
    scoring_path = Path(root) / "config" / "scoring.yaml"
    if resolved_profile.source_kind == "profile_yaml":
        overrides = _load_simple_yaml(scoring_path) if scoring_path.is_file() else None
        return scoring_config_from_profile(resolved_profile, base_config=overrides)
    if scoring_path.is_file():
        return load_scoring_config(scoring_path)
    if resolved_profile.source_kind == "legacy":
        return scoring_config_from_profile(resolved_profile)
    return neutral_scoring_config()


def load_scoring_config(path: Path) -> Dict[str, Any]:
    """Load the simple scoring YAML file, falling back to defaults."""
    config = default_config()
    if not path.exists():
        return config
    parsed = _load_simple_yaml(path)
    return _deep_merge(config, parsed)


def default_config() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_CONFIG)


def parse_opportunity_file(path: Path, default_type: str = "unknown") -> Opportunity:
    text = path.read_text(encoding="utf-8")
    return parse_opportunity_text(text=text, source_path=path, default_type=default_type)


def parse_opportunity_text(text: str, source_path: Path, default_type: str = "unknown") -> Opportunity:
    fields = _extract_fields(text)
    title = fields.get("title") or _first_heading(text) or source_path.stem.replace("_", " ").replace("-", " ").title()
    company = fields.get("company") or fields.get("customer") or fields.get("prime") or fields.get("customer_prime", "Unknown")
    location = fields.get("location", "Unknown")
    remote_status = _normalize_remote(fields.get("remote_status", ""), text)
    salary_range = fields.get("salary_range", "Unknown")
    clearance = fields.get("clearance", _infer_clearance(text))
    opportunity_type = _normalize_opportunity_type(fields.get("opportunity_type", default_type), text, default_type)

    return Opportunity(
        source_path=source_path,
        title=title,
        company=company,
        location=location,
        remote_status=remote_status,
        salary_range=salary_range,
        clearance=clearance,
        opportunity_type=opportunity_type,
        text=text,
        fields=fields,
    )


def score_opportunity(
    opportunity: Opportunity,
    config: Optional[Mapping[str, Any]] = None,
    profile_text: str = "",
    master_resume_text: str = "",
    resume_angle_config: Optional[Mapping[str, Any]] = None,
) -> ScoredOpportunity:
    cfg = default_config()
    if config:
        cfg = _deep_merge(cfg, dict(config))

    opportunity_text = "\n".join(
        [
            opportunity.title,
            opportunity.company,
            opportunity.location,
            opportunity.remote_status,
            opportunity.salary_range,
            opportunity.clearance,
            opportunity.opportunity_type,
            opportunity.text,
        ]
    )

    technical, technical_matches, technical_assessment = technical_match_assessment(opportunity, cfg)
    comp_assessment = compensation_assessment(opportunity, cfg)
    compensation = comp_assessment.score
    commute_preference = evaluate_commute_lifestyle(opportunity, cfg.get("career_preferences"))
    location = commute_preference.score
    clearance = clearance_score(opportunity.clearance, opportunity.text, cfg)
    business_matches = keyword_matches(opportunity_text, cfg.get("business_keywords", []))
    business = business_score(opportunity, business_matches, cfg)
    company_matches = target_company_matches(opportunity, cfg)
    strategic, strategic_matches, strategic_assessment = strategic_career_assessment(opportunity_text, cfg, company_matches)
    if company_matches:
        strategic = min(100.0, strategic + float(cfg["targets"].get("target_company_strategic_bonus", 15)))
    effort = effort_score(opportunity_text, cfg)
    hard_review = assess_hard_requirements(opportunity, evidence_text="\n".join([profile_text, master_resume_text]))
    if hard_review.hard_gap_review_required:
        effort = max(0.0, effort - float(cfg["targets"].get("hard_gap_effort_penalty", 8)))

    weights = cfg["weights"]
    total_weight = sum(float(value) for value in weights.values())
    total = (
        technical * weights["technical_match"]
        + compensation * weights["compensation_fit"]
        + location * weights["location_fit"]
        + clearance * weights["clearance_leverage"]
        + business * weights["business_development"]
        + strategic * weights["strategic_career"]
        + effort * weights["application_effort"]
    ) / total_weight

    all_matches = unique_preserve_order(technical_matches + business_matches + strategic_matches)
    breakdown = ScoreBreakdown(
        technical_match=round(technical, 1),
        compensation_fit=round(compensation, 1),
        location_fit=round(location, 1),
        clearance_leverage=round(clearance, 1),
        business_development=round(business, 1),
        strategic_career=round(strategic, 1),
        application_effort=round(effort, 1),
        total=round(total, 1),
        matched_keywords=all_matches,
        target_company_matches=company_matches,
        reasons=score_reasons(
            opportunity,
            all_matches,
            company_matches,
            commute_preference.reasons,
            compensation_rationale=comp_assessment.rationale,
            technical_rationale=technical_assessment,
            strategic_rationale=strategic_assessment,
            hard_review=hard_review,
        ),
        compensation_assessment=comp_assessment.rationale,
        technical_assessment=technical_assessment,
        hard_requirement_signals=hard_review.hard_requirement_signals,
        potential_hard_gaps=hard_review.potential_hard_gaps,
        hard_gap_review_required=hard_review.hard_gap_review_required,
    )

    action = recommend_action(opportunity, breakdown)
    strongest = strongest_match(technical_matches)
    weak = weak_areas(breakdown, opportunity)
    tailoring = tailor_opportunity(
        opportunity=opportunity,
        score=breakdown,
        technical_matches=technical_matches,
        business_matches=business_matches,
        strategic_matches=strategic_matches,
        angle_config=resume_angle_config,
        evidence_text="\n".join([profile_text, master_resume_text]),
    )
    angle = tailoring.primary_angle
    headline = tailoring.suggested_headline

    return ScoredOpportunity(
        opportunity=opportunity,
        score=breakdown,
        recommended_action=action,
        strongest_match=strongest,
        weak_areas=weak,
        resume_angle=angle,
        suggested_headline=headline,
        tailoring=tailoring,
        commute_preference=commute_preference,
    )


def keyword_matches(text: str, terms: Iterable[str]) -> List[str]:
    haystack = text.lower()
    matches: List[str] = []
    for term in terms:
        term_text = str(term).strip()
        if not term_text:
            continue
        needle = term_text.lower()
        if _term_in_text(needle, haystack):
            matches.append(term_text)
    return unique_preserve_order(matches)


def keyword_score(matches: Sequence[str], target_hits: int) -> float:
    if target_hits <= 0:
        return 0.0
    return min(100.0, 100.0 * len(set(m.lower() for m in matches)) / target_hits)


def technical_match_assessment(opportunity: Opportunity, config: Mapping[str, Any]) -> Tuple[float, List[str], str]:
    """Score technical fit with section weighting when headings are recognizable."""
    terms = config.get("technical_keywords", [])
    sections = parse_opportunity_sections(opportunity.text, config)
    target = int(config["targets"]["technical_keyword_target"])

    if not sections.recognized_sections:
        opportunity_text = "\n".join(
            [
                opportunity.title,
                opportunity.company,
                opportunity.location,
                opportunity.remote_status,
                opportunity.salary_range,
                opportunity.clearance,
                opportunity.opportunity_type,
                opportunity.text,
            ]
        )
        matches = keyword_matches(opportunity_text, terms)
        return keyword_score(matches, target), matches, "Unstructured posting; technical keywords scored with legacy flat matching."

    section_weights = _section_weights(config)
    section_texts = {
        "overview": sections.overview,
        "responsibilities": sections.responsibilities,
        "required_qualifications": sections.required_qualifications,
        "preferred_qualifications": sections.preferred_qualifications,
        "other": sections.other,
    }
    weighted_matches: Dict[str, float] = {}
    display: Dict[str, str] = {}
    for term in terms:
        term_text = str(term).strip()
        if not term_text:
            continue
        needle = term_text.lower()
        best_weight = 0.0
        for section_name, section_text in section_texts.items():
            if _term_in_text(needle, section_text.lower()):
                best_weight = max(best_weight, float(section_weights.get(section_name, 0.0)))
        if best_weight > 0:
            weighted_matches[needle] = best_weight
            display[needle] = term_text

    weighted_hits = sum(weighted_matches.values())
    score = min(100.0, 100.0 * weighted_hits / max(target, 1))
    matches = [display[key] for key in weighted_matches]
    rationale = (
        "Section-aware technical score: responsibilities have highest influence, required qualifications are meaningful, "
        "preferred qualifications are discounted, and boilerplate has limited influence."
    )
    return score, unique_preserve_order(matches), rationale


def parse_opportunity_sections(text: str, config: Mapping[str, Any] | None = None) -> OpportunitySections:
    """Split public postings into coarse sections using common heading patterns."""
    cfg = config or DEFAULT_CONFIG
    buckets = {
        "overview": [],
        "responsibilities": [],
        "required_qualifications": [],
        "preferred_qualifications": [],
        "other": [],
    }
    current = "overview"
    recognized: List[str] = []
    for line in text.splitlines():
        section = _section_heading_key(line, cfg)
        if section:
            current = section
            recognized.append(section)
            continue
        buckets[current].append(line)
    return OpportunitySections(
        overview="\n".join(buckets["overview"]),
        responsibilities="\n".join(buckets["responsibilities"]),
        required_qualifications="\n".join(buckets["required_qualifications"]),
        preferred_qualifications="\n".join(buckets["preferred_qualifications"]),
        other="\n".join(buckets["other"]),
        recognized_sections=unique_preserve_order(recognized),
    )


def strategic_career_assessment(
    text: str,
    config: Mapping[str, Any],
    company_matches: Sequence[str] = (),
) -> Tuple[float, List[str], str]:
    """Score strategic value by breadth across independent categories."""
    categories = config.get("strategic_categories", {})
    if not isinstance(categories, Mapping):
        matches = keyword_matches(text, config.get("strategic_keywords", []))
        return keyword_score(matches, int(config["targets"]["strategic_keyword_target"])), matches, "Legacy strategic keyword score."

    matched_categories: List[str] = []
    matched_terms: List[str] = []
    for category, terms in categories.items():
        category_matches = keyword_matches(text, _list_value(terms))
        if category_matches:
            matched_categories.append(str(category))
            matched_terms.extend(category_matches[:3])

    target = int(config["targets"].get("strategic_category_target", 5))
    score = min(100.0, 100.0 * len(matched_categories) / max(target, 1))
    rationale = "Strategic score uses breadth across categories: " + (
        ", ".join(matched_categories) if matched_categories else "no strong strategic category breadth detected"
    )
    if company_matches:
        rationale += "; target-company bonus applied separately"
    return score, unique_preserve_order(matched_terms), rationale


def target_company_matches(opportunity: Opportunity, config: Mapping[str, Any]) -> List[str]:
    """Return canonical target-company matches for an opportunity."""
    structured_values = _target_company_structured_values(opportunity)
    canonical_terms = _target_company_terms(config)
    matches = []
    for canonical, terms in canonical_terms.items():
        if any(_target_company_term_matches_structured_value(term, value) for term in terms for value in structured_values):
            matches.append(canonical)
    return unique_preserve_order(matches)


def compensation_assessment(opportunity: Opportunity, config: Mapping[str, Any]) -> CompensationAssessment:
    values, is_hourly = money_values(opportunity.salary_range)
    if not values:
        return CompensationAssessment()

    targets = config["targets"]
    floor = min(values)
    ceiling = max(values)
    midpoint = sum(values) / len(values) if len(values) == 1 else (floor + ceiling) / 2
    is_business = opportunity.opportunity_type in BUSINESS_TYPES
    is_contract = is_business or "contract" in opportunity.opportunity_type.lower() or is_hourly

    if is_hourly or (is_contract and ceiling < 1000):
        score = _range_target_score(
            floor=floor,
            midpoint=midpoint,
            ceiling=ceiling,
            baseline=float(targets.get("consulting_hourly_current_baseline", 0)),
            minimum=float(targets["consulting_hourly_min"]),
            target=float(targets["consulting_hourly_target"]),
            uncertainty_penalty=float(targets.get("compensation_range_uncertainty_penalty", 10)),
        )
        return CompensationAssessment(
            score=score,
            rationale=_compensation_rationale(floor, midpoint, ceiling, is_hourly=True),
            floor=floor,
            midpoint=midpoint,
            ceiling=ceiling,
            broad_range_review=_broad_range(floor, ceiling),
            is_hourly=True,
        )

    if is_business:
        if ceiling >= 250000:
            score = 100.0
        elif ceiling >= 100000:
            score = 85.0
        elif ceiling >= 50000:
            score = 70.0
        else:
            score = 45.0
        return CompensationAssessment(
            score=score,
            rationale=f"Estimated business value uses stated ceiling ${ceiling:,.0f}; review scope and probability separately.",
            floor=floor,
            midpoint=midpoint,
            ceiling=ceiling,
        )

    score = _range_target_score(
        floor=floor,
        midpoint=midpoint,
        ceiling=ceiling,
        baseline=float(targets.get("w2_current_baseline", 0)),
        minimum=float(targets["w2_min"]),
        target=float(targets["w2_target"]),
        uncertainty_penalty=float(targets.get("compensation_range_uncertainty_penalty", 10)),
    )
    return CompensationAssessment(
        score=score,
        rationale=_compensation_rationale(floor, midpoint, ceiling, is_hourly=False),
        floor=floor,
        midpoint=midpoint,
        ceiling=ceiling,
        broad_range_review=_broad_range(floor, ceiling),
    )


def compensation_score(opportunity: Opportunity, config: Mapping[str, Any]) -> float:
    return compensation_assessment(opportunity, config).score


def location_score(opportunity: Opportunity, config: Mapping[str, Any]) -> float:
    preference_config = config.get("career_preferences", config)
    return evaluate_commute_lifestyle(opportunity, preference_config).score


def clearance_score(clearance: str, text: str, config: Mapping[str, Any] | None = None) -> float:
    cfg = config or DEFAULT_CONFIG
    combined = f"{clearance} {text}".lower()
    if any(_term_in_text(signal, combined) for signal in _list_value(cfg.get("clearance_negative_signals"))):
        return 35.0
    if _export_control_only(combined, cfg):
        return 45.0
    if "ts/sci" in combined or "sci" in combined:
        return 100.0
    if "top secret" in combined or re.search(r"\bts\b", combined):
        return 90.0
    if "secret" in combined:
        return 80.0
    if "clearance" in combined:
        return 70.0
    if "public trust" in combined:
        return 55.0
    if "none" in combined or "not required" in combined:
        return 40.0
    return 50.0


def assess_hard_requirements(opportunity: Opportunity, evidence_text: str = "") -> HardQualificationReview:
    """Surface hard requirements for human verification without declaring the user unqualified."""
    sections = parse_opportunity_sections(opportunity.text, DEFAULT_CONFIG)
    required_text = "\n".join([opportunity.clearance, sections.required_qualifications, _required_like_lines(opportunity.text)]).lower()
    full_text = "\n".join([opportunity.clearance, opportunity.text]).lower()
    evidence = evidence_text.lower()
    signals: List[str] = []
    gaps: List[str] = []

    clearance_level = _active_clearance_requirement(required_text)
    if clearance_level:
        signals.append(f"Active {clearance_level} clearance requirement")
        if not _evidence_supports_clearance(clearance_level, evidence):
            gaps.append(f"Needs human verification: active {clearance_level} clearance requirement.")

    if _recent_sap_requirement(required_text):
        signals.append("Recent SAP experience/access requirement")
        if not _evidence_supports_recent_sap(evidence):
            gaps.append("Needs human verification: recent SAP experience/access requirement.")

    if _mandatory_degree_requirement(required_text):
        signals.append("Mandatory degree requirement")
        if not _degree_evidence(evidence):
            gaps.append("Needs human verification: mandatory degree requirement.")

    if _mandatory_certification_requirement(required_text):
        signals.append("Mandatory certification/license requirement")
        gaps.append("Needs human verification: mandatory certification/license requirement.")

    if not signals and _recent_sap_requirement(full_text):
        signals.append("Recent SAP experience/access requirement")
        gaps.append("Needs human verification: recent SAP experience/access requirement.")

    return HardQualificationReview(
        hard_requirement_signals=unique_preserve_order(signals),
        potential_hard_gaps=unique_preserve_order(gaps),
        hard_gap_review_required=bool(gaps),
    )


def business_score(opportunity: Opportunity, matches: Sequence[str], config: Mapping[str, Any]) -> float:
    base = keyword_score(matches, config["targets"]["business_keyword_target"])
    if opportunity.opportunity_type in BUSINESS_TYPES:
        base += 35.0
    if "chatterguru" in opportunity.text.lower():
        base += 10.0
    return min(100.0, base)


def effort_score(text: str, config: Mapping[str, Any]) -> float:
    score = 70.0
    low = keyword_matches(text, config.get("low_friction_keywords", []))
    high = keyword_matches(text, config.get("high_friction_keywords", []))
    score += min(20.0, 8.0 * len(low))
    score -= min(45.0, 10.0 * len(high))
    return max(0.0, min(100.0, score))


def recommend_action(opportunity: Opportunity, score: ScoreBreakdown) -> str:
    if score.total < 45 or score.technical_match < 25:
        return "skip"
    if opportunity.opportunity_type in BUSINESS_TYPES and score.business_development >= 70:
        return "ChatterGuru lead"
    if score.total >= 80 and score.technical_match >= 70 and score.compensation_fit >= 85:
        return "apply now"
    if score.total >= 68 and score.technical_match >= 60 and score.application_effort >= 60:
        return "tailor resume"
    if score.total >= 60:
        return "network first"
    return "save for later"


def score_reasons(
    opportunity: Opportunity,
    matches: Sequence[str],
    company_matches: Sequence[str] = (),
    commute_reasons: Sequence[str] = (),
    compensation_rationale: str = "",
    technical_rationale: str = "",
    strategic_rationale: str = "",
    hard_review: HardQualificationReview | None = None,
) -> List[str]:
    reasons = []
    if company_matches:
        reasons.append("Target company match: " + ", ".join(company_matches[:5]))
    if matches:
        reasons.append("Matched keywords: " + ", ".join(matches[:8]))
    if technical_rationale:
        reasons.append("Technical assessment: " + technical_rationale)
    if strategic_rationale:
        reasons.append("Strategic assessment: " + strategic_rationale)
    if opportunity.remote_status != "unknown":
        reasons.append(f"Work model: {opportunity.remote_status}")
    if opportunity.salary_range != "Unknown":
        reasons.append(f"Compensation/value: {opportunity.salary_range}")
    if compensation_rationale:
        reasons.append("Compensation assessment: " + compensation_rationale)
    if opportunity.clearance != "Unknown":
        reasons.append(f"Clearance signal: {opportunity.clearance}")
    if hard_review and hard_review.hard_requirement_signals:
        reasons.append("Hard requirement signals: " + ", ".join(hard_review.hard_requirement_signals[:4]))
    if hard_review and hard_review.potential_hard_gaps:
        reasons.append("Hard qualification review: " + "; ".join(hard_review.potential_hard_gaps[:3]))
    reasons.extend(commute_reasons)
    return reasons


def strongest_match(matches: Sequence[str]) -> str:
    if not matches:
        return "No strong technical keyword match found yet"
    return ", ".join(matches[:5])


def weak_areas(score: ScoreBreakdown, opportunity: Opportunity) -> str:
    weak = []
    if score.technical_match < 60:
        weak.append("technical fit needs human review")
    if score.compensation_fit < 60:
        weak.append("compensation/value is missing or below target")
    if score.location_fit < 60:
        weak.append("commute/lifestyle fit needs human review")
    if opportunity.clearance == "Unknown":
        weak.append("clearance requirement is unclear")
    if score.hard_gap_review_required:
        weak.append("hard qualification review needed")
    if not weak:
        return "No major weak area detected from public-safe fields"
    return "; ".join(weak)


def resume_angle(matches: Sequence[str], opportunity: Opportunity) -> str:
    return tailoring_resume_angle(matches, opportunity)


def suggested_headline(matches: Sequence[str], opportunity: Opportunity) -> str:
    return tailoring_suggested_headline(matches, opportunity)


def money_values(text: str) -> Tuple[List[float], bool]:
    if not text or text == "Unknown":
        return [], False

    lower = text.lower()
    hourly = any(token in lower for token in ["/hr", "per hour", "hourly", " hr"])
    global_k = "k" in lower and "rank" not in lower
    values: List[float] = []

    for match in MONEY_RE.finditer(text):
        has_money_signal = bool(match.group("dollar") or match.group("suffix") or match.group("hour"))
        if not has_money_signal and not hourly:
            continue
        raw = float(match.group("num").replace(",", ""))
        suffix = (match.group("suffix") or "").lower()
        if suffix == "m":
            raw *= 1_000_000
        elif suffix == "k" or (global_k and raw < 1000 and not hourly):
            raw *= 1000
        values.append(raw)

    return values, hourly


def unique_preserve_order(values: Iterable[str]) -> List[str]:
    seen = set()
    output = []
    for value in values:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            output.append(value)
    return output


def _target_score(max_value: float, minimum: float, target: float, baseline: float = 0.0) -> float:
    if target <= 0 and minimum <= 0:
        return 50.0
    effective_target = target if target > 0 else minimum
    effective_min = minimum if minimum > 0 else effective_target
    if max_value >= effective_target:
        return 100.0
    if max_value >= effective_min:
        span = max(effective_target - effective_min, 1.0)
        return 75.0 + 25.0 * ((max_value - effective_min) / span)
    if baseline > 0:
        if max_value >= baseline:
            span = max(effective_min - baseline, 1.0)
            return 50.0 + 25.0 * ((max_value - baseline) / span)
        return max(0.0, 50.0 * (max_value / baseline))
    return max(0.0, 75.0 * (max_value / max(effective_min, 1.0)))


def _range_target_score(
    floor: float,
    midpoint: float,
    ceiling: float,
    minimum: float,
    target: float,
    baseline: float = 0.0,
    uncertainty_penalty: float = 10.0,
) -> float:
    if floor == ceiling:
        return _target_score(max_value=ceiling, baseline=baseline, minimum=minimum, target=target)
    floor_score = _target_score(max_value=floor, baseline=baseline, minimum=minimum, target=target)
    midpoint_score = _target_score(max_value=midpoint, baseline=baseline, minimum=minimum, target=target)
    ceiling_score = _target_score(max_value=ceiling, baseline=baseline, minimum=minimum, target=target)
    score = 0.45 * floor_score + 0.40 * midpoint_score + 0.15 * ceiling_score
    if _broad_range(floor, ceiling):
        score -= uncertainty_penalty
    return max(0.0, min(100.0, score))


def _broad_range(floor: float, ceiling: float) -> bool:
    if floor <= 0 or ceiling <= floor:
        return False
    if ceiling - floor >= 100000:
        return True
    return ceiling / floor >= 1.6


def _compensation_rationale(floor: float, midpoint: float, ceiling: float, is_hourly: bool) -> str:
    unit = "/hr" if is_hourly else ""
    if floor == ceiling:
        return f"Single stated value ${ceiling:,.0f}{unit} scored directly against baseline/minimum/target."
    text = f"Range floor ${floor:,.0f}{unit}, midpoint ${midpoint:,.0f}{unit}, and ceiling ${ceiling:,.0f}{unit} all influence the score."
    if _broad_range(floor, ceiling):
        text += " Broad range creates uncertainty; ceiling is treated as upside, not guaranteed compensation."
    return text


def _section_weights(config: Mapping[str, Any]) -> Mapping[str, Any]:
    weights = config.get("section_weights", {})
    if isinstance(weights, Mapping):
        return weights
    return DEFAULT_CONFIG["section_weights"]


def _section_heading_key(line: str, config: Mapping[str, Any]) -> str:
    stripped = line.strip()
    if not stripped:
        return ""
    heading = stripped.lstrip("#").strip()
    if heading.startswith(("-", "*")):
        heading = heading[1:].strip()
    if heading.endswith(":"):
        heading = heading[:-1].strip()
    normalized = re.sub(r"[^a-z0-9]+", " ", heading.lower()).strip()
    if not normalized:
        return ""
    aliases = config.get("section_heading_aliases", DEFAULT_CONFIG["section_heading_aliases"])
    if not isinstance(aliases, Mapping):
        return ""
    for section, values in aliases.items():
        for value in _list_value(values):
            alias = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
            if normalized == alias:
                return str(section)
    return ""


def _extract_fields(text: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for line in text.splitlines():
        match = FIELD_RE.match(line)
        if not match:
            continue
        key = match.group("key").strip().lower()
        value = match.group("value").strip()
        canonical = FIELD_ALIASES.get(key)
        if canonical == "vehicle":
            fields["vehicle"] = value
            if "opportunity_type" not in fields:
                fields["opportunity_type"] = value
        elif canonical:
            fields[canonical] = value
        else:
            fields[_normalize_field_key(key)] = value
    return fields


def _normalize_field_key(key: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")
    return normalized or "field"


def _first_heading(text: str) -> Optional[str]:
    match = HEADING_RE.search(text)
    if match:
        return match.group("title").strip()
    return None


def _normalize_remote(value: str, text: str) -> str:
    direct = value.lower()
    if "hybrid" in direct:
        return "hybrid"
    if "on-site" in direct or "onsite" in direct or "full time on site" in direct:
        return "on-site"
    if "remote" in direct:
        return "remote"

    if _location_field_indicates_remote(text):
        return "remote"

    combined = _text_without_remote_field_lines(text).lower()
    if "hybrid" in combined:
        return "hybrid"
    if "on-site" in combined or "onsite" in combined or "full time on site" in combined:
        return "on-site"
    if _remote_work_signal(combined):
        return "remote"
    return "unknown"


def _location_field_indicates_remote(text: str) -> bool:
    for value in _field_values(text, "location"):
        location = value.lower().strip()
        if location == "remote":
            return True
        if location.startswith(("remote /", "remote,", "remote -", "remote (")):
            return True
    return False


def _remote_work_signal(text: str) -> bool:
    phrases = [
        "100% remote",
        "fully remote",
        "remote work",
        "remote position",
        "remote role",
        "work remotely",
        "remote eligible",
        "remote option",
        "remote-friendly",
        "telework",
        "virtual position",
    ]
    return any(_term_in_text(phrase, text) for phrase in phrases)


def _text_without_remote_field_lines(text: str) -> str:
    lines = []
    for line in text.splitlines():
        match = FIELD_RE.match(line)
        if match and FIELD_ALIASES.get(match.group("key").strip().lower()) == "remote_status":
            continue
        lines.append(line)
    return "\n".join(lines)


def _field_values(text: str, canonical_name: str) -> List[str]:
    values = []
    for line in text.splitlines():
        match = FIELD_RE.match(line)
        if not match:
            continue
        key = match.group("key").strip().lower()
        if FIELD_ALIASES.get(key) == canonical_name:
            values.append(match.group("value").strip())
    return values


def _infer_clearance(text: str) -> str:
    lower = text.lower()
    if any(_term_in_text(signal, lower) for signal in _list_value(DEFAULT_CONFIG.get("clearance_negative_signals"))):
        return "No clearance stated/required"
    if _export_control_only(lower, DEFAULT_CONFIG):
        return "ITAR/export eligibility only"
    if "ts/sci" in lower:
        return "TS/SCI"
    if "top secret" in lower:
        return "Top Secret"
    if "secret" in lower:
        return "Secret"
    if "public trust" in lower:
        return "Public Trust"
    if "clearance" in lower:
        return "Clearance required"
    return "Unknown"


def _normalize_opportunity_type(value: str, text: str, default_type: str) -> str:
    direct_type = _opportunity_type_from_text(value.lower())
    if direct_type != "unknown":
        return direct_type

    combined = text.lower()
    inferred_type = _opportunity_type_from_text(combined)
    if inferred_type != "unknown":
        return inferred_type
    if default_type != "unknown":
        return default_type
    return "unknown"


def _opportunity_type_from_text(text: str) -> str:
    if "sbir" in text or "sttr" in text:
        return "SBIR/STTR"
    if "sam.gov" in text or "sam gov" in text:
        return "SAM.gov opportunity"
    if "rfi" in text or "rfp" in text or "rfq" in text:
        return "RFI/RFP"
    if "subcontract" in text or "teaming" in text or "prime" in text:
        return "prime subcontracting lead"
    if "1099" in text or "independent consultant" in text:
        return "1099 contract"
    if "recruiter" in text or "networking" in text:
        return "networking/recruiter target"
    if "w-2" in text or "w2" in text or "full-time" in text or "employee" in text:
        return "W-2 job"
    return "unknown"


def _term_in_text(needle: str, haystack: str) -> bool:
    if not needle:
        return False
    if len(needle) <= 3 and needle.isalnum():
        return re.search(rf"\b{re.escape(needle)}\b", haystack) is not None
    if needle in {"c++", "c#"}:
        return needle in haystack
    return needle in haystack


def _target_company_term_in_text(term: str, haystack: str) -> bool:
    needle = str(term).strip().lower()
    if not needle:
        return False
    escaped = re.escape(needle).replace(r"\ ", r"\s+")
    if re.fullmatch(r"[a-z0-9]{1,3}", needle):
        return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None
    if needle[0].isalnum() and needle[-1].isalnum():
        return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None
    return needle in haystack


def _target_company_structured_values(opportunity: Opportunity) -> List[str]:
    values = [
        opportunity.company,
        opportunity.fields.get("company", ""),
        opportunity.fields.get("customer", ""),
        opportunity.fields.get("prime", ""),
        opportunity.fields.get("customer_prime", ""),
    ]
    return [value for value in unique_preserve_order(str(value).strip() for value in values) if value and value != "Unknown"]


def _target_company_term_matches_structured_value(term: str, value: str) -> bool:
    needle = _normalize_company_identity(term)
    haystack = _normalize_company_identity(value)
    if not needle or not haystack:
        return False
    if needle == haystack:
        return True
    needle_tokens = needle.split()
    haystack_tokens = set(haystack.split())
    if len(needle_tokens) == 1:
        return needle in haystack_tokens
    escaped = re.escape(needle).replace(r"\ ", r"\s+")
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None


def _normalize_company_identity(value: str) -> str:
    normalized = value.lower().replace("&", " and ")
    normalized = re.sub(r"[/|]+", " ", normalized)
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
    legal_suffixes = {"inc", "llc", "co", "ltd", "limited", "the"}
    tokens = [token for token in normalized.split() if token not in legal_suffixes]
    return " ".join(tokens)


def _export_control_only(text: str, config: Mapping[str, Any]) -> bool:
    export_signals = _list_value(config.get("export_control_only_signals"))
    if not any(_term_in_text(signal, text) for signal in export_signals):
        return False
    clearance_terms = ["secret", "top secret", "ts/sci", "sci", "public trust", "clearance required"]
    return not any(_term_in_text(term, text) for term in clearance_terms)


def _active_clearance_requirement(text: str) -> str:
    text = _non_preferred_requirement_text(text)
    if re.search(r"\b(active|current)\s+ts\s*/?\s*sci\b", text) or re.search(r"\bts\s*/?\s*sci\s+(clearance\s+)?(required|is required)\b", text):
        return "TS/SCI"
    if re.search(r"\b(active|current)\s+(top secret|ts)\b", text) or re.search(r"\b(top secret|ts)\s+clearance\s+(required|is required)\b", text):
        return "Top Secret"
    if re.search(r"\b(active|current)\s+secret\b", text) or re.search(r"\bsecret\s+clearance\s+(required|is required)\b", text):
        return "Secret"
    return ""


def _evidence_supports_clearance(required_level: str, evidence: str) -> bool:
    if not evidence:
        return False
    if required_level == "TS/SCI":
        return "ts/sci" in evidence or "sci" in evidence
    if required_level == "Top Secret":
        return any(term in evidence for term in ["top secret", "ts/sci", "sci"])
    if required_level == "Secret":
        return any(term in evidence for term in ["secret", "top secret", "ts/sci", "sci"])
    return False


def _recent_sap_requirement(text: str) -> bool:
    text = _non_preferred_requirement_text(text)
    if not re.search(r"\bsap\b", text):
        return False
    recent = ["within the last", "within last", "last 3 years", "recent", "months of sap", "sap experience"]
    return any(_term_in_text(term, text) for term in recent)


def _mandatory_degree_requirement(text: str) -> bool:
    for clause in _requirement_clauses(text):
        if any(_term_in_text(term, clause) for term in ["bachelor", "bachelors", "bachelor's", "master", "masters", "master's", "degree"]):
            if any(_term_in_text(term, clause) for term in ["required", "must have", "mandatory", "minimum requirement"]):
                return True
    return False


def _degree_evidence(evidence: str) -> bool:
    return any(term in evidence for term in ["bachelor", "master", "degree", "b.s.", "m.s."])


def _mandatory_certification_requirement(text: str) -> bool:
    for clause in _requirement_clauses(text):
        if any(_term_in_text(term, clause) for term in ["certification", "license", "pmp", "cissp"]):
            if any(_term_in_text(term, clause) for term in ["required", "must have", "mandatory"]):
                return True
    return False


def _required_like_lines(text: str) -> str:
    lines = []
    for line in text.splitlines():
        normalized = line.strip().lower()
        if not normalized or _preferred_wording(normalized):
            continue
        if any(_term_in_text(term, normalized) for term in ["required", "must have", "mandatory", "minimum requirement"]):
            lines.append(line)
    return "\n".join(lines)


def _requirement_clauses(text: str) -> List[str]:
    raw_clauses = re.split(r"[\n.;]+", text.lower())
    return [clause.strip(" -*\t") for clause in raw_clauses if clause.strip() and not _preferred_wording(clause)]


def _non_preferred_requirement_text(text: str) -> str:
    return "\n".join(_requirement_clauses(text))


def _preferred_wording(text: str) -> bool:
    return any(
        _term_in_text(term, text)
        for term in ["preferred", "strongly preferred", "desired", "nice to have", "nice-to-have", "plus"]
    )


def _evidence_supports_recent_sap(evidence: str) -> bool:
    if not evidence:
        return False
    sap_context = "special access program" in evidence or re.search(r"\bsap\b", evidence) is not None
    recent_context = any(
        _term_in_text(term, evidence)
        for term in ["within the last", "last 3 years", "recent", "current", "12 months", "one year"]
    )
    return bool(sap_context and recent_context)


def _list_value(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, tuple):
        return [str(item) for item in value]
    return [str(value)]


def _target_company_terms(config: Mapping[str, Any]) -> Dict[str, List[str]]:
    terms: Dict[str, List[str]] = {}

    for company in config.get("preferred_companies", []):
        company_text = str(company).strip()
        if company_text:
            terms.setdefault(company_text, []).append(company_text)

    target_companies = config.get("target_companies", {})
    if isinstance(target_companies, Mapping):
        for companies in target_companies.values():
            if not isinstance(companies, list):
                continue
            for company in companies:
                company_text = str(company).strip()
                if company_text:
                    terms.setdefault(company_text, []).append(company_text)

    aliases = config.get("target_company_aliases", {})
    if isinstance(aliases, Mapping):
        for canonical, alias_values in aliases.items():
            canonical_text = str(canonical).strip()
            if not canonical_text:
                continue
            terms.setdefault(canonical_text, []).append(canonical_text)
            if isinstance(alias_values, list):
                terms[canonical_text].extend(str(value).strip() for value in alias_values if str(value).strip())
            elif isinstance(alias_values, str) and alias_values.strip():
                terms[canonical_text].append(alias_values.strip())

    return {canonical: unique_preserve_order(values) for canonical, values in terms.items()}


