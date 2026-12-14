"""Target company configuration helpers."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from .score import _load_simple_yaml, unique_preserve_order


NOTE_PREFIXES = {
    "applied",
    "application",
    "candidate",
    "contact",
    "friend",
    "follow",
    "followup",
    "follow-up",
    "intro",
    "interview",
    "network",
    "note",
    "notes",
    "pending",
    "recruiter",
    "referral",
    "rejected",
    "screen",
    "skip",
    "source",
    "via",
}


def load_target_companies(
    config_path: Path,
    profile_text: str = "",
    local_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Load committed target companies plus optional local/private additions."""
    raw = _load_simple_yaml(config_path) if config_path.exists() else {}
    categories = _normalise_categories(raw.get("target_companies", {}))
    aliases = _normalise_aliases(raw.get("aliases", {}))
    scoring = dict(raw.get("scoring", {})) if isinstance(raw.get("scoring", {}), Mapping) else {}

    profile_names = extract_profile_preferred_companies(profile_text)
    if profile_names:
        categories["profile_preferred"] = unique_preserve_order(
            categories.get("profile_preferred", []) + profile_names
        )

    if local_path and local_path.exists():
        local_names = extract_company_names_from_markdown(local_path.read_text(encoding="utf-8"))
        if local_names:
            categories["local_private"] = unique_preserve_order(categories.get("local_private", []) + local_names)

    return {"target_companies": categories, "aliases": aliases, "scoring": scoring}


def merge_target_companies_into_scoring_config(
    scoring_config: Mapping[str, Any],
    target_config: Mapping[str, Any],
) -> Dict[str, Any]:
    """Return a scoring config enriched with target-company metadata."""
    merged = copy.deepcopy(dict(scoring_config))
    categories = _normalise_categories(target_config.get("target_companies", {}))
    aliases = _normalise_aliases(target_config.get("aliases", {}))
    merged["target_companies"] = categories
    merged["target_company_aliases"] = aliases
    merged["preferred_companies"] = unique_preserve_order(
        list(merged.get("preferred_companies", [])) + list(target_company_terms(target_config).keys())
    )

    scoring = target_config.get("scoring", {})
    if isinstance(scoring, Mapping) and "strategic_bonus" in scoring:
        merged.setdefault("targets", {})
        merged["targets"]["target_company_strategic_bonus"] = scoring["strategic_bonus"]

    return merged


def target_company_terms(target_config: Mapping[str, Any]) -> Dict[str, List[str]]:
    """Flatten categories and aliases into canonical company -> match terms."""
    categories = _normalise_categories(target_config.get("target_companies", {}))
    aliases = _normalise_aliases(target_config.get("aliases", {}))
    terms: Dict[str, List[str]] = {}

    for companies in categories.values():
        for company in companies:
            terms.setdefault(company, [])
            terms[company].append(company)

    for canonical, values in aliases.items():
        terms.setdefault(canonical, [])
        terms[canonical].extend(values)

    return {company: unique_preserve_order(values) for company, values in terms.items()}


def extract_profile_preferred_companies(profile_text: str) -> List[str]:
    """Extract the preferred-company bullet list from PROFILE.md text."""
    names: List[str] = []
    in_section = False
    for raw_line in profile_text.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            in_section = line.lower() == "## preferred companies and organizations"
            continue
        if in_section and line.startswith("- "):
            names.append(line[2:].strip())
        elif in_section and line.startswith("## "):
            break
    return unique_preserve_order(name for name in names if name)


def extract_company_names_from_markdown(text: str) -> List[str]:
    """Extract one-company-per-line local list entries without preserving notes."""
    names: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^[-*]\s+", "", line)
        line = re.sub(r"^\d+[.)]\s+", "", line)
        if ":" in line and len(line.split(":", 1)[0].split()) <= 4:
            line = line.split(":", 1)[1].strip()
        line = _strip_private_note_suffix(line)
        line = line.strip("`*_ ")
        if line:
            names.append(line)
    return unique_preserve_order(names)


def _strip_private_note_suffix(line: str) -> str:
    """Strip note-like suffixes without assuming every dash is commentary."""
    cleaned = re.sub(r"\s+[–—]\s+", " - ", line.strip())
    for separator in (" -- ", " - "):
        if separator not in cleaned:
            continue
        left, right = cleaned.split(separator, 1)
        first_word = re.sub(r"[^A-Za-z0-9+&/]", "", right.strip().split(maxsplit=1)[0]).lower()
        if first_word in NOTE_PREFIXES:
            return left.strip()
    return cleaned


def _normalise_categories(value: Any) -> Dict[str, List[str]]:
    if not isinstance(value, Mapping):
        return {}
    output: Dict[str, List[str]] = {}
    for category, companies in value.items():
        output[str(category)] = _as_list(companies)
    return output


def _normalise_aliases(value: Any) -> Dict[str, List[str]]:
    if not isinstance(value, Mapping):
        return {}
    output: Dict[str, List[str]] = {}
    for canonical, aliases in value.items():
        output[str(canonical)] = _as_list(aliases)
    return output


def _as_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return unique_preserve_order(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, Iterable):
        return unique_preserve_order(str(item).strip() for item in value if str(item).strip())
    return []
