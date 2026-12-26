"""Lightweight discovery-inbox relevance triage.

Discovery relevance is a human-review priority for ignored queue candidates.
It intentionally does not replace the final opportunity score.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from .career_preferences import (
    CareerPreferencesConfigError,
    load_career_preferences_config,
    load_career_preferences_for_workspace,
)
from .company_sources import CompanyCareerSource, CompanySourceRegistryError, load_company_career_source_registry
from .discovery import DiscoveryCandidate, DiscoveryQueue, candidate_to_dict
from .models import Opportunity
from .score import clearance_score, money_values
from .simple_yaml import deep_merge as _deep_merge, safe_load_yaml
from .text_helpers import (
    alnum_words as _norm,
    list_value as _list_value,
)
from .workspace_profile import WorkspaceProfile, WorkspaceProfileError, find_profile_yaml, load_workspace_profile


SHORTLIST_REVIEW_NOTE = (
    "Review gaps: verify remote geography, work authorization, years of experience and skills "
    "before assuming eligibility."
)
REVIEW_BANDS = ["strong_match", "possible_match", "stretch_match", "insufficient_data", "low_priority"]
DISPLAY_BANDS = {"strong_match", "possible_match", "stretch_match", "insufficient_data"}

DEFAULT_DISCOVERY_RELEVANCE_CONFIG: dict[str, Any] = {
    "default_limit": 20,
    "thresholds": {
        "strong_match": 68,
        "possible_match": 50,
        "stretch_match": 32,
    },
    "weights": {
        "base": 15,
        "domain_group": 9,
        "max_domain_points": 45,
        "seniority": 12,
        "chief_or_director": 18,
        "technical_applications": 6,
        "technical_business_development": 7,
        "target_company": 5,
        "registry_domain_hint": 4,
        "registry_location_hint": 3,
        "high_compensation": 5,
        "clearance_alignment": 4,
        "remote": 18,
        "very_short": 18,
        "nearby": 14,
        "moderate_hybrid": 9,
        "moderate_onsite": 5,
        "unknown_location": 0,
        "distant_nonremote": -12,
        "foreign_nonremote": -30,
        "foreign_unknown_work_model": -18,
        "generic_business_development": -12,
        "low_priority_role": -30,
        "junior_role": -22,
    },
    "domain_groups": {
        "radar": ["radar", "radar algorithms", "AESA", "phased array", "phased arrays", "seeker", "missile defense", "remote sensing"],
        "rf_ew": ["RF", "radio frequency", "microwave", "EW", "electronic warfare", "electronic protection", "spectrum", "SIGINT"],
        "satcom_sda_space": ["SATCOM", "MUOS", "SDA", "LEO", "space ground", "satellite", "ground system", "space systems"],
        "dsp_signal_processing": ["DSP", "signal processing", "SDR", "waveform", "MATLAB", "Python", "C++", "algorithm"],
        "sensors_tracking": ["sensor", "sensors", "tracking", "detection", "Kalman", "sensor fusion"],
        "modeling_simulation": ["modeling", "modelling", "simulation", "model-based", "digital engineering"],
        "systems_mbse": ["systems engineering", "system engineering", "MBSE", "SysML", "architecture", "systems architecture", "integration"],
        "autonomy_c2": ["autonomy", "autonomous", "UAS", "UAV", "flight test", "C2", "command and control", "mission systems"],
    },
    "seniority_terms": ["senior", "staff", "principal", "lead", "architect", "distinguished"],
    "chief_or_director_terms": ["chief engineer", "technical director", "director of engineering", "chief architect"],
    "technical_applications_terms": ["applications engineer", "field applications engineer", "solutions engineer"],
    "business_development_terms": ["business development", "capture", "proposal", "customer engagement", "partnerships", "sales"],
    "defense_business_terms": ["defense", "DoD", "national security", "mission", "radar", "RF", "EW", "SATCOM", "systems engineering"],
    "low_priority_terms": ["recruiter", "talent acquisition", "human resources", "HR", "finance", "accounting", "legal", "facilities", "office manager", "administrative"],
    "junior_terms": ["intern", "internship", "entry level", "entry-level", "new graduate", "university graduate", "associate engineer"],
    "generic_sales_terms": ["account executive", "sales representative", "sales manager", "channel sales"],
    "foreign_location_terms": [
        "Helsinki",
        "Finland",
        "Europe",
        "European Union",
        "Germany",
        "France",
        "United Kingdom",
        "London",
        "Canada",
        "Toronto",
        "Australia",
        "India",
        "Israel",
        "Japan",
        "Tallinn",
        "Estonia",
        "Madrid",
        "Spain",
        "Singapore",
        "Abu Dhabi",
        "UAE",
        "United Arab Emirates",
    ],
    "distant_us_terms": ["California", "San Diego", "Los Angeles", "San Francisco", "Bay Area", "Seattle", "Washington State", "Colorado", "Colorado Springs", "Texas", "Huntsville", "Alabama", "Arizona"],
}

ROLE_METADATA_KEYS = ("role_family", "job_family", "job_function", "function")

CLEARANCE_NEGATION_PATTERNS = [
    re.compile(r"\bno\s+(?:current\s+|active\s+)?(?:security\s+)?clearance(?:\s+(?:required|stated|needed))?\b"),
    re.compile(r"\b(?:security\s+)?clearance\s+(?:is\s+)?not\s+required\b"),
    re.compile(r"\bdoes\s+not\s+require\s+(?:an?\s+)?(?:security\s+)?clearance\b"),
    re.compile(r"\bnot\s+required\s+to\s+hold\s+(?:an?\s+)?(?:security\s+)?clearance\b"),
]


NEUTRAL_DISCOVERY_RELEVANCE_CONFIG: dict[str, Any] = {
    "default_limit": DEFAULT_DISCOVERY_RELEVANCE_CONFIG["default_limit"],
    "thresholds": copy.deepcopy(DEFAULT_DISCOVERY_RELEVANCE_CONFIG["thresholds"]),
    "weights": {
        **copy.deepcopy(DEFAULT_DISCOVERY_RELEVANCE_CONFIG["weights"]),
        "clearance_alignment": 0,
    },
    "domain_groups": {},
    "seniority_terms": list(DEFAULT_DISCOVERY_RELEVANCE_CONFIG["seniority_terms"]),
    "chief_or_director_terms": list(
        DEFAULT_DISCOVERY_RELEVANCE_CONFIG["chief_or_director_terms"]
    ),
    "technical_applications_terms": list(
        DEFAULT_DISCOVERY_RELEVANCE_CONFIG["technical_applications_terms"]
    ),
    "business_development_terms": list(
        DEFAULT_DISCOVERY_RELEVANCE_CONFIG["business_development_terms"]
    ),
    "defense_business_terms": [],
    "low_priority_terms": list(DEFAULT_DISCOVERY_RELEVANCE_CONFIG["low_priority_terms"]),
    "junior_terms": list(DEFAULT_DISCOVERY_RELEVANCE_CONFIG["junior_terms"]),
    "generic_sales_terms": list(DEFAULT_DISCOVERY_RELEVANCE_CONFIG["generic_sales_terms"]),
    "foreign_location_terms": list(
        DEFAULT_DISCOVERY_RELEVANCE_CONFIG["foreign_location_terms"]
    ),
    "distant_us_terms": [],
}


def neutral_discovery_relevance_config() -> MergedRelevanceConfig:
    """Return neutral discovery relevance defaults without defense or DMV assumptions."""
    return MergedRelevanceConfig(copy.deepcopy(NEUTRAL_DISCOVERY_RELEVANCE_CONFIG))


def _profile_domain_groups(profile: WorkspaceProfile) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for idx, domain in enumerate(profile.domains, start=1):
        text = str(domain).strip()
        if not text:
            continue
        slug = re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_") or f"domain_{idx}"
        terms = [text]
        # Also split slash/comma sub-terms (e.g., "Python / Go / Distributed Systems")
        for part in re.split(r"[,/|]+", text):
            cleaned = part.strip()
            if len(cleaned) >= 2 and cleaned.casefold() != text.casefold():
                terms.append(cleaned)
        groups[slug[:48]] = terms
    if profile.target_role_families:
        groups["target_roles"] = [
            str(role).strip() for role in profile.target_role_families if str(role).strip()
        ]
    return groups


def discovery_relevance_config_from_profile(
    profile: WorkspaceProfile,
    *,
    base_config: Mapping[str, Any] | None = None,
) -> MergedRelevanceConfig:
    """Build discovery relevance triage config from an active WorkspaceProfile."""
    config = copy.deepcopy(NEUTRAL_DISCOVERY_RELEVANCE_CONFIG)
    if base_config:
        config = _deep_merge(config, dict(base_config))
    if not config.get("domain_groups"):
        config["domain_groups"] = _profile_domain_groups(profile)
    if profile.domains and not config.get("defense_business_terms"):
        config["defense_business_terms"] = list(profile.domains)
    if profile.geography.distant_zones:
        config["distant_us_terms"] = list(profile.geography.distant_zones)
    return MergedRelevanceConfig(config)


def load_discovery_relevance_for_workspace(
    root: Path,
    profile: WorkspaceProfile | None = None,
) -> MergedRelevanceConfig:
    """Load discovery relevance config from profile.yaml, legacy YAML, or neutral defaults."""
    resolved_profile = profile if profile is not None else load_workspace_profile(root)
    rel_path = Path(root) / "config" / "discovery_relevance.yaml"
    if resolved_profile.source_kind == "profile_yaml":
        overrides = None
        if rel_path.is_file():
            raw = safe_load_yaml(rel_path.read_text(encoding="utf-8"))
            if raw is not None and not isinstance(raw, Mapping):
                raise DiscoveryRelevanceConfigError("Discovery relevance config must be a YAML mapping.")
            overrides = raw
        return discovery_relevance_config_from_profile(
            resolved_profile, base_config=overrides
        )
    if rel_path.is_file():
        return MergedRelevanceConfig(load_discovery_relevance_config(rel_path))
    if resolved_profile.source_kind == "legacy":
        # Preserve legacy default radar/RF triage when a legacy workspace has no custom file.
        return MergedRelevanceConfig(load_discovery_relevance_config(rel_path))
    return neutral_discovery_relevance_config()


class DiscoveryRelevanceConfigError(RuntimeError):
    """Controlled relevance-config failure surfaced by the CLI."""


@dataclass
class DiscoveryRelevanceResult:
    candidate_id: str
    company: str
    title: str
    location: str
    work_model: str
    canonical_url: str
    relevance: float
    band: str
    reasons: list[str] = field(default_factory=list)
    matched_domains: list[str] = field(default_factory=list)
    matched_seniority: list[str] = field(default_factory=list)
    location_signals: list[str] = field(default_factory=list)
    caution_signals: list[str] = field(default_factory=list)
    source_name: str = ""

    @property
    def why(self) -> str:
        if not self.reasons:
            return "human review needed"
        return "; ".join(self.reasons[:4])


@dataclass
class DiscoveryShortlistResult:
    inbox_count: int
    results: list[DiscoveryRelevanceResult]
    displayed_results: list[DiscoveryRelevanceResult]
    limit: int
    show_low_priority: bool = False
    output_path: Path | None = None

    @property
    def counts_by_band(self) -> dict[str, int]:
        counts = {band: 0 for band in REVIEW_BANDS}
        for result in self.results:
            counts[result.band] = counts.get(result.band, 0) + 1
        return counts

    @property
    def hidden_low_priority_count(self) -> int:
        if self.show_low_priority:
            return 0
        return sum(1 for result in self.results if result.band == "low_priority")


class MergedRelevanceConfig(dict):
    """Relevance config already merged over the defaults.

    ``triage_discovery_candidate`` reuses it as-is instead of deep-copying and
    re-merging the defaults for every candidate, which dominated the cost of
    ranking a few hundred records. Treat it as read-only.
    """


def _merged_relevance_config(config: Mapping[str, Any] | None) -> dict[str, Any]:
    if isinstance(config, MergedRelevanceConfig):
        return config
    return _deep_merge(copy.deepcopy(DEFAULT_DISCOVERY_RELEVANCE_CONFIG), dict(config or {}))


def load_discovery_relevance_config(path: Path) -> dict[str, Any]:
    config = MergedRelevanceConfig(copy.deepcopy(DEFAULT_DISCOVERY_RELEVANCE_CONFIG))
    path = Path(path)
    if not path.exists():
        return config
    try:
        parsed = safe_load_yaml(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise DiscoveryRelevanceConfigError(f"Malformed discovery relevance config: {path}") from exc
    except OSError as exc:
        raise DiscoveryRelevanceConfigError(f"Could not read discovery relevance config: {path}") from exc
    if parsed is None:
        return config
    if not isinstance(parsed, Mapping):
        raise DiscoveryRelevanceConfigError("Discovery relevance config must be a YAML mapping.")
    merged = MergedRelevanceConfig(_deep_merge(config, parsed))
    _validate_config(merged)
    return merged


def build_discovery_shortlist(
    root: Path,
    *,
    limit: int | None = None,
    show_low_priority: bool = False,
    config: Mapping[str, Any] | None = None,
) -> DiscoveryShortlistResult:
    root = Path(root)
    # Keep historical defaults for unprofiled CLI workspaces.
    if find_profile_yaml(root) is not None:
        try:
            profile = load_workspace_profile(root)
            career_preferences = load_career_preferences_for_workspace(root, profile)
            if not isinstance(config, MergedRelevanceConfig):
                active = load_discovery_relevance_for_workspace(root, profile)
                config = _deep_merge(active, config) if config is not None else active
        except (CareerPreferencesConfigError, WorkspaceProfileError, yaml.YAMLError, OSError) as exc:
            raise DiscoveryRelevanceConfigError(f"Invalid workspace configuration: {exc}") from exc
    else:
        career_preferences = load_career_preferences_config(root / "config" / "career_preferences.yaml")
    if config is None:
        cfg = load_discovery_relevance_config(root / "config" / "discovery_relevance.yaml")
    else:
        cfg = MergedRelevanceConfig(_merged_relevance_config(config))
    _validate_config(cfg)
    result_limit = int(limit if limit is not None else cfg.get("default_limit", 20))
    if result_limit < 1:
        raise DiscoveryRelevanceConfigError("Shortlist limit must be at least 1.")

    queue = DiscoveryQueue(root)
    candidates = _inbox_candidates(queue)
    registry = _load_optional_company_registry(root)
    results = [
        triage_discovery_candidate(
            candidate,
            config=cfg,
            career_preferences=career_preferences,
            company_registry=registry,
        )
        for candidate in candidates
    ]
    ranked = rank_discovery_relevance(results)
    display_pool = ranked if show_low_priority else [result for result in ranked if result.band in DISPLAY_BANDS]
    displayed = display_pool[:result_limit]
    return DiscoveryShortlistResult(
        inbox_count=len(candidates),
        results=ranked,
        displayed_results=displayed,
        limit=result_limit,
        show_low_priority=show_low_priority,
    )


def triage_discovery_candidate(
    candidate: DiscoveryCandidate,
    *,
    config: Mapping[str, Any] | None = None,
    career_preferences: Mapping[str, Any] | None = None,
    company_registry=None,
) -> DiscoveryRelevanceResult:
    cfg = _merged_relevance_config(config)
    _validate_config(cfg)
    weights = cfg["weights"]
    text = _candidate_relevance_text(candidate)
    role_text = _candidate_role_family_text(candidate)
    location_text = _norm(candidate.location)
    company = _candidate_company(candidate)
    work_model = _normalized_work_model(candidate)
    score = float(weights["base"])
    reasons: list[str] = []
    cautions: list[str] = []

    domain_matches = _domain_matches(text, cfg)
    domain_points = min(
        float(weights["max_domain_points"]),
        float(weights["domain_group"]) * len(domain_matches),
    )
    score += domain_points
    if domain_matches:
        reasons.append(_domain_reason(domain_matches))

    chief_matches = _matches(role_text, cfg.get("chief_or_director_terms", []))
    seniority_matches = chief_matches or _matches(role_text, cfg.get("seniority_terms", []))
    if chief_matches:
        score += float(weights["chief_or_director"])
        reasons.append("chief/technical leadership")
    elif seniority_matches:
        score += float(weights["seniority"])
        reasons.append(f"{seniority_matches[0]} seniority")

    commute = _commute_result(candidate, career_preferences or {})
    location_reason, location_points, location_signals = _location_assessment(
        candidate,
        commute,
        cfg,
        work_model=work_model,
    )
    score += location_points
    if location_reason:
        reasons.append(location_reason)

    registry_source = _registry_source_for_candidate(candidate, company_registry)
    if registry_source:
        score += float(weights["target_company"])
        reasons.append("target-company source")
        registry_domain_matches = _registry_filter_matches(text, registry_source.domain_filters)
        if registry_domain_matches:
            score += float(weights["registry_domain_hint"])
            reasons.append(f"registry domain hint: {registry_domain_matches[0]}")
        registry_location_matches = _registry_filter_matches(location_text + " " + work_model, registry_source.location_filters)
        if registry_location_matches:
            score += float(weights["registry_location_hint"])

    technical_applications = _matches(role_text, cfg.get("technical_applications_terms", []))
    if technical_applications and domain_matches:
        score += float(weights["technical_applications"])
        reasons.append("technical applications role")

    business_matches = _matches(role_text, cfg.get("business_development_terms", []))
    defense_business_matches = _matches(text, cfg.get("defense_business_terms", []))
    generic_sales = _matches(role_text, cfg.get("generic_sales_terms", []))
    if business_matches and (domain_matches or defense_business_matches):
        score += float(weights["technical_business_development"])
        reasons.append("technical defense BD/capture signal")
    elif business_matches or generic_sales:
        score += float(weights["generic_business_development"])
        cautions.append("generic business-development/sales signal")

    low_priority_matches = _matches(role_text, cfg.get("low_priority_terms", []))
    if low_priority_matches:
        score += float(weights["low_priority_role"])
        cautions.append(f"low-priority role family: {low_priority_matches[0]}")

    junior_matches = _matches(role_text, cfg.get("junior_terms", []))
    if junior_matches:
        score += float(weights["junior_role"])
        cautions.append(f"junior role signal: {junior_matches[0]}")

    foreign_matches = _matches(location_text, cfg.get("foreign_location_terms", []))
    distant_matches = _matches(location_text, cfg.get("distant_us_terms", []))
    if foreign_matches and work_model in {"onsite", "hybrid"}:
        score += float(weights["foreign_nonremote"])
        cautions.append(f"foreign {work_model}: {foreign_matches[0]}")
    elif foreign_matches and work_model == "unknown":
        score += float(weights["foreign_unknown_work_model"])
        cautions.append(f"foreign location with unclear work model: {foreign_matches[0]}")
    elif distant_matches and work_model in {"onsite", "hybrid"}:
        score += float(weights["distant_nonremote"])
        cautions.append(f"distant {work_model}: {distant_matches[0]}")

    compensation_reason = _compensation_reason(candidate)
    if compensation_reason:
        score += float(weights["high_compensation"])
        reasons.append(compensation_reason)

    clearance_reason = _clearance_reason(candidate)
    if clearance_reason:
        score += float(weights["clearance_alignment"])
        reasons.append(clearance_reason)

    insufficient_data = _insufficient_data(candidate, domain_matches, seniority_matches, low_priority_matches)
    final_score = round(max(0.0, min(100.0, score)), 1)
    band = "insufficient_data" if insufficient_data else _band_for_score(final_score, cfg)
    if band == "low_priority" and not cautions:
        cautions.append("few strong relevance signals")
    if cautions:
        reasons.extend(cautions[:2])

    return DiscoveryRelevanceResult(
        candidate_id=candidate.candidate_id,
        company=company or "Unknown",
        title=candidate.title or "Unknown",
        location=candidate.location or "Unknown",
        work_model=work_model,
        canonical_url=candidate.canonical_source_url or candidate.lead_source_url or "",
        relevance=final_score,
        band=band,
        reasons=_unique(reasons),
        matched_domains=domain_matches,
        matched_seniority=seniority_matches,
        location_signals=location_signals,
        caution_signals=cautions,
        source_name=candidate.canonical_source_name or candidate.source_name,
    )


def rank_discovery_relevance(results: Sequence[DiscoveryRelevanceResult]) -> list[DiscoveryRelevanceResult]:
    return sorted(
        results,
        key=lambda result: (
            -result.relevance,
            REVIEW_BANDS.index(result.band) if result.band in REVIEW_BANDS else len(REVIEW_BANDS),
            result.company.casefold(),
            result.title.casefold(),
            result.candidate_id.casefold(),
        ),
    )


def render_discovery_shortlist_markdown(
    result: DiscoveryShortlistResult,
    *,
    generated_at: datetime | None = None,
) -> str:
    generated = generated_at or datetime.now(timezone.utc).replace(microsecond=0)
    counts = result.counts_by_band
    lines = [
        "# Discovery Relevance Shortlist",
        "",
        f"Generated: {generated.isoformat().replace('+00:00', 'Z')}",
        "",
        "This is discovery triage for human review. It is not the final opportunity score.",
        SHORTLIST_REVIEW_NOTE,
        "",
        "## Summary",
        "",
        f"- Inbox candidates: {result.inbox_count}",
        f"- Strong matches: {counts.get('strong_match', 0)}",
        f"- Possible matches: {counts.get('possible_match', 0)}",
        f"- Stretch matches: {counts.get('stretch_match', 0)}",
        f"- Low priority: {counts.get('low_priority', 0)}",
        f"- Insufficient data: {counts.get('insufficient_data', 0)}",
        f"- Displayed rows: {len(result.displayed_results)}",
        "",
        "## Ranked Shortlist",
        "",
        "| Rank | Band | Relevance | Candidate ID | Company | Title | Location | Work Model | Why | Source URL |",
        "|---:|---|---:|---|---|---|---|---|---|---|",
    ]
    if result.displayed_results:
        for rank, item in enumerate(result.displayed_results, start=1):
            lines.append(_shortlist_row(rank, item))
    else:
        lines.append("| - | - | - | No displayed candidates | - | - | - | - | - | - |")

    if result.hidden_low_priority_count:
        lines.extend(
            [
                "",
                "## Low-Priority Summary",
                "",
                f"- {result.hidden_low_priority_count} low-priority candidates are hidden from the default shortlist.",
                "- Re-run with `python -m career_intel.cli discovery shortlist --show-low-priority` to display them.",
            ]
        )

    lines.extend(
        [
            "",
            "## Review Commands",
            "",
            "- Inspect a candidate: `python -m career_intel.cli discovery show <candidate-id>`",
            "- Accept after human review: `python -m career_intel.cli discovery accept <candidate-id>`",
            "- Defer after human review: `python -m career_intel.cli discovery defer <candidate-id> --reason \"...\"`",
            "",
            "No queue lifecycle state is changed by this report.",
            "",
        ]
    )
    return "\n".join(lines)


def write_discovery_shortlist_report(result: DiscoveryShortlistResult, output_path: Path, root: Path) -> Path:
    path = _safe_shortlist_report_path(output_path, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    report = render_discovery_shortlist_markdown(result)
    path.write_text(report, encoding="utf-8")
    result.output_path = path
    return path


def _inbox_candidates(queue: DiscoveryQueue) -> list[DiscoveryCandidate]:
    return queue.list_candidates(status="new") + queue.list_candidates(status="needs_review")


def _load_optional_company_registry(root: Path):
    try:
        return load_company_career_source_registry(Path(root) / "config" / "company_career_sources.yaml")
    except CompanySourceRegistryError:
        return None


def _registry_source_for_candidate(candidate: DiscoveryCandidate, registry) -> CompanyCareerSource | None:
    if registry is None:
        return None
    company = _candidate_company(candidate)
    if not company:
        return None
    try:
        return registry.find(company)
    except CompanySourceRegistryError:
        return None


def _candidate_company(candidate: DiscoveryCandidate) -> str:
    return candidate.company.strip() or candidate.customer.strip() or candidate.prime.strip()


def _candidate_relevance_text(candidate: DiscoveryCandidate) -> str:
    values = [
        candidate.title,
        _candidate_company(candidate),
        candidate.location,
        candidate.work_model,
        candidate.compensation_text,
        candidate.clearance_text,
        candidate.opportunity_type,
        candidate.short_excerpt,
        candidate.public_content,
    ]
    return "\n".join(value for value in values if value).lower()


def _candidate_role_family_text(candidate: DiscoveryCandidate) -> str:
    values = [candidate.title]
    for key in ROLE_METADATA_KEYS:
        value = candidate.extra_fields.get(key)
        if isinstance(value, str):
            values.append(value)
    return _norm(" ".join(value for value in values if value))


def _normalized_work_model(candidate: DiscoveryCandidate) -> str:
    direct = _norm(candidate.work_model)
    location = _norm(candidate.location)
    if "hybrid" in direct:
        return "hybrid"
    if direct in {"on site", "onsite"} or "on site" in direct or "onsite" in direct:
        return "onsite"
    if "remote" in direct:
        return "remote"
    if location == "remote" or location.startswith("remote "):
        return "remote"
    return "unknown"


def _commute_result(candidate: DiscoveryCandidate, career_preferences: Mapping[str, Any]):
    remote_status = {
        "onsite": "on-site",
        "hybrid": "hybrid",
        "remote": "remote",
    }.get(_normalized_work_model(candidate), "unknown")
    opportunity = Opportunity(
        source_path=Path(candidate.candidate_id or "discovery_candidate.json"),
        title=candidate.title or "Unknown",
        company=_candidate_company(candidate) or "Unknown",
        location=candidate.location or "Unknown",
        remote_status=remote_status,
        salary_range=candidate.compensation_text or "Unknown",
        clearance=candidate.clearance_text or "Unknown",
        opportunity_type=candidate.opportunity_type or "unknown",
        text="\n".join([candidate.short_excerpt, candidate.public_content]),
        fields={key: str(value) for key, value in candidate_to_dict(candidate).items() if value},
    )
    from .career_preferences import evaluate_commute_lifestyle

    return evaluate_commute_lifestyle(opportunity, career_preferences)


def _location_assessment(candidate, commute, cfg: Mapping[str, Any], *, work_model: str) -> tuple[str, float, list[str]]:
    weights = cfg["weights"]
    location_signals = list(commute.matched_location_signals)
    if work_model == "remote":
        return "remote work", float(weights["remote"]), location_signals
    if commute.commute_tier == "very_short":
        return "home-area commute", float(weights["very_short"]), location_signals
    if commute.commute_tier == "nearby":
        return "nearby commute", float(weights["nearby"]), location_signals
    if commute.commute_tier == "moderate" and work_model == "hybrid":
        return "reasonable hybrid commute", float(weights["moderate_hybrid"]), location_signals
    if commute.commute_tier == "moderate":
        return "regional commute", float(weights["moderate_onsite"]), location_signals
    if not candidate.location.strip():
        return "location unclear", float(weights["unknown_location"]), []
    return "", float(weights["unknown_location"]), location_signals


def _domain_matches(text: str, cfg: Mapping[str, Any]) -> list[str]:
    groups = cfg.get("domain_groups", {})
    if not isinstance(groups, Mapping):
        return []
    matches: list[str] = []
    for group_name, terms in groups.items():
        if _matches(text, terms):
            matches.append(str(group_name))
    return matches


def _domain_reason(matches: Sequence[str]) -> str:
    labels = [match.replace("_", "/") for match in matches[:3]]
    return " + ".join(labels)


def _registry_filter_matches(text: str, terms: Sequence[str]) -> list[str]:
    return _matches(text, terms)


def _compensation_reason(candidate: DiscoveryCandidate) -> str:
    values, hourly = money_values(candidate.compensation_text)
    if not values:
        return ""
    ceiling = max(values)
    if hourly and ceiling >= 175:
        return "strong hourly compensation signal"
    if not hourly and ceiling >= 240000:
        return "strong compensation signal"
    return ""


def _clearance_reason(candidate: DiscoveryCandidate) -> str:
    text = _norm(candidate.clearance_text)
    if not text or _clearance_is_negated(text):
        return ""
    if clearance_score(candidate.clearance_text, "") >= 70:
        return "clearance alignment signal"
    return ""


def _clearance_is_negated(text: str) -> bool:
    return any(pattern.search(text) for pattern in CLEARANCE_NEGATION_PATTERNS)


def _insufficient_data(
    candidate: DiscoveryCandidate,
    domain_matches: Sequence[str],
    seniority_matches: Sequence[str],
    low_priority_matches: Sequence[str],
) -> bool:
    has_content = bool(candidate.short_excerpt.strip() or candidate.public_content.strip())
    has_identity = bool(candidate.title.strip() and _candidate_company(candidate))
    if has_identity and (domain_matches or seniority_matches or low_priority_matches):
        return False
    if has_identity and has_content:
        return False
    return True


def _band_for_score(score: float, cfg: Mapping[str, Any]) -> str:
    thresholds = cfg["thresholds"]
    if score >= float(thresholds["strong_match"]):
        return "strong_match"
    if score >= float(thresholds["possible_match"]):
        return "possible_match"
    if score >= float(thresholds["stretch_match"]):
        return "stretch_match"
    return "low_priority"


def _matches(text: str, terms: Any) -> list[str]:
    matches: list[str] = []
    for term in _list_value(terms):
        if _term_in_text(term, text):
            matches.append(term)
    return _unique(matches)


def _term_in_text(term: str, text: str) -> bool:
    needle = str(term).strip().lower()
    haystack = _lowered(str(text))
    if not needle or not haystack:
        return False
    pattern = _term_pattern(needle)
    if pattern is not None:
        return pattern.search(haystack) is not None
    return needle in haystack


@lru_cache(maxsize=4096)
def _term_pattern(needle: str) -> re.Pattern[str] | None:
    """Compiled whole-word pattern for an alphanumeric-bounded term, else None."""
    if not (needle[0].isalnum() and needle[-1].isalnum()):
        return None
    escaped = re.escape(needle).replace(r"\ ", r"[\s/._-]+")
    return re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")


@lru_cache(maxsize=1024)
def _lowered(text: str) -> str:
    # The same candidate text is matched against dozens of terms.
    return text.lower()


def _validate_config(config: Mapping[str, Any]) -> None:
    if not isinstance(config.get("thresholds"), Mapping):
        raise DiscoveryRelevanceConfigError("Discovery relevance config requires thresholds.")
    if not isinstance(config.get("weights"), Mapping):
        raise DiscoveryRelevanceConfigError("Discovery relevance config requires weights.")
    for key in ["strong_match", "possible_match", "stretch_match"]:
        _require_number(config["thresholds"], key, f"thresholds.{key}")
    thresholds = config["thresholds"]
    strong = float(thresholds["strong_match"])
    possible = float(thresholds["possible_match"])
    stretch = float(thresholds["stretch_match"])
    if not strong > possible > stretch:
        raise DiscoveryRelevanceConfigError("thresholds must descend: strong_match > possible_match > stretch_match.")
    for key in DEFAULT_DISCOVERY_RELEVANCE_CONFIG["weights"]:
        _require_number(config["weights"], key, f"weights.{key}")
    try:
        default_limit = int(config.get("default_limit", 0))
    except (TypeError, ValueError) as exc:
        raise DiscoveryRelevanceConfigError("default_limit must be an integer at least 1.") from exc
    if default_limit < 1:
        raise DiscoveryRelevanceConfigError("default_limit must be at least 1.")


def _safe_shortlist_report_path(output_path: Path, root: Path) -> Path:
    root_path = Path(root).resolve()
    reports_dir = (root_path / "reports").resolve()
    path = Path(output_path)
    candidate_path = (path if path.is_absolute() else root_path / path).resolve()
    if candidate_path.suffix.casefold() != ".md":
        raise DiscoveryRelevanceConfigError("Shortlist report output must be a Markdown .md file under reports/.")
    try:
        reports_dir.relative_to(root_path)
        candidate_path.relative_to(reports_dir)
    except ValueError as exc:
        raise DiscoveryRelevanceConfigError("Shortlist report output must be a Markdown .md file under reports/.") from exc
    return candidate_path


def _require_number(mapping: Mapping[str, Any], key: str, label: str) -> None:
    try:
        float(mapping[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise DiscoveryRelevanceConfigError(f"{label} must be numeric.") from exc


def _unique(values: Sequence[str]) -> list[str]:
    seen = set()
    output: list[str] = []
    for value in values:
        clean = str(value).strip()
        key = clean.casefold()
        if clean and key not in seen:
            seen.add(key)
            output.append(clean)
    return output


def _shortlist_row(rank: int, item: DiscoveryRelevanceResult) -> str:
    return (
        f"| {rank} | {_cell(item.band)} | {item.relevance:.1f} | {_cell(item.candidate_id)} | "
        f"{_cell(item.company)} | {_cell(item.title)} | {_cell(item.location)} | "
        f"{_cell(item.work_model)} | {_cell(item.why)} | {_cell(item.canonical_url or 'Unknown')} |"
    )


def _cell(value: object) -> str:
    text = str(value).replace("\n", " ").strip()
    return text.replace("|", "/")
