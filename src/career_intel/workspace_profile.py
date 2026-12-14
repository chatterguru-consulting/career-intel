"""Versioned multi-user WorkspaceProfile schema, loader, and legacy adapter (Slice E1.1)."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from .simple_yaml import load_simple_yaml

SCHEMA_VERSION = "1"

VALID_REMOTE_PREFERENCES = frozenset(
    {"remote_only", "remote_first", "hybrid_preferred", "onsite_preferred", "open"}
)
VALID_RELOCATION_POLICIES = frozenset(
    {"avoid", "exceptional_only", "open", "willing"}
)
VALID_SOURCE_KINDS = frozenset({"profile_yaml", "legacy", "neutral_default"})

_LANE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "display_name",
        "business_name",
        "target_role_families",
        "domains",
        "dealbreakers",
        "geography",
        "compensation",
        "lanes",
    }
)
_ALLOWED_GEOGRAPHY_KEYS = frozenset(
    {
        "region_label",
        "home_zones",
        "nearby_zones",
        "moderate_zones",
        "long_zones",
        "broad_region_zones",
        "distant_zones",
        "target_states",
        "remote_preference",
        "relocation_policy",
        "relocation_required_signals",
        "relocation_support_signals",
    }
)
_ALLOWED_COMPENSATION_KEYS = frozenset(
    {
        "currency",
        "w2_baseline",
        "w2_min",
        "w2_target",
        "consulting_hourly_baseline",
        "consulting_hourly_min",
        "consulting_hourly_target",
    }
)
_ALLOWED_LANES_KEYS = frozenset(
    {
        "personal_enabled",
        "personal_lane_id",
        "personal_display_name",
        "consulting_enabled",
        "consulting_lane_id",
        "consulting_display_name",
        "consulting_aliases",
    }
)

_MAX_SHORT_TEXT = 160
_MAX_LIST_ITEMS = 100
_MAX_ITEM_LENGTH = 240
_MAX_COMP_VALUE = 10_000_000


class WorkspaceProfileError(ValueError):
    """Raised when a workspace profile file is malformed, unsafe, or invalid."""


@dataclass(frozen=True)
class GeographyProfile:
    """User-defined commute, regional, remote, and relocation preferences."""

    region_label: str = ""
    home_zones: tuple[str, ...] = ()
    nearby_zones: tuple[str, ...] = ()
    moderate_zones: tuple[str, ...] = ()
    long_zones: tuple[str, ...] = ()
    broad_region_zones: tuple[str, ...] = ()
    distant_zones: tuple[str, ...] = ()
    target_states: tuple[str, ...] = ()
    remote_preference: str = "open"
    relocation_policy: str = "avoid"
    relocation_required_signals: tuple[str, ...] = ()
    relocation_support_signals: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "region_label": self.region_label,
            "home_zones": list(self.home_zones),
            "nearby_zones": list(self.nearby_zones),
            "moderate_zones": list(self.moderate_zones),
            "long_zones": list(self.long_zones),
            "broad_region_zones": list(self.broad_region_zones),
            "distant_zones": list(self.distant_zones),
            "target_states": list(self.target_states),
            "remote_preference": self.remote_preference,
            "relocation_policy": self.relocation_policy,
            "relocation_required_signals": list(self.relocation_required_signals),
            "relocation_support_signals": list(self.relocation_support_signals),
        }


@dataclass(frozen=True)
class CompensationTargets:
    """Optional annual W-2 and consulting hourly rate thresholds (never fabricated)."""

    currency: str = "USD"
    w2_baseline: int | None = None
    w2_min: int | None = None
    w2_target: int | None = None
    consulting_hourly_baseline: int | None = None
    consulting_hourly_min: int | None = None
    consulting_hourly_target: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "w2_baseline": self.w2_baseline,
            "w2_min": self.w2_min,
            "w2_target": self.w2_target,
            "consulting_hourly_baseline": self.consulting_hourly_baseline,
            "consulting_hourly_min": self.consulting_hourly_min,
            "consulting_hourly_target": self.consulting_hourly_target,
        }


@dataclass(frozen=True)
class LaneConfig:
    """Configurable career and consulting lanes with legacy alias support."""

    personal_enabled: bool = True
    personal_lane_id: str = "personal_career"
    personal_display_name: str = "Personal Career"
    consulting_enabled: bool = False
    consulting_lane_id: str = "consulting"
    consulting_display_name: str = "Consulting & Advisory"
    consulting_aliases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "personal_enabled": self.personal_enabled,
            "personal_lane_id": self.personal_lane_id,
            "personal_display_name": self.personal_display_name,
            "consulting_enabled": self.consulting_enabled,
            "consulting_lane_id": self.consulting_lane_id,
            "consulting_display_name": self.consulting_display_name,
            "consulting_aliases": list(self.consulting_aliases),
        }


@dataclass(frozen=True)
class WorkspaceProfile:
    """Versioned user workspace profile loaded from profile.yaml or legacy files."""

    schema_version: str = SCHEMA_VERSION
    display_name: str = ""
    business_name: str = ""
    target_role_families: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    dealbreakers: tuple[str, ...] = ()
    geography: GeographyProfile = field(default_factory=GeographyProfile)
    compensation: CompensationTargets = field(default_factory=CompensationTargets)
    lanes: LaneConfig = field(default_factory=LaneConfig)
    source_kind: str = "neutral_default"
    source_path: Path | None = None

    @property
    def enabled_lanes(self) -> tuple[str, ...]:
        active: list[str] = []
        if self.lanes.personal_enabled:
            active.append(self.lanes.personal_lane_id)
        if self.lanes.consulting_enabled:
            active.append(self.lanes.consulting_lane_id)
        return tuple(active)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "display_name": self.display_name,
            "business_name": self.business_name,
            "target_role_families": list(self.target_role_families),
            "domains": list(self.domains),
            "dealbreakers": list(self.dealbreakers),
            "geography": self.geography.to_dict(),
            "compensation": self.compensation.to_dict(),
            "lanes": self.lanes.to_dict(),
        }

    def to_yaml(self) -> str:
        return render_profile_yaml(self)

    def to_career_preferences_locations(self) -> dict[str, list[str]]:
        """Map geography zones to the legacy career_preferences locations shape."""
        return {
            "very_short": list(self.geography.home_zones),
            "nearby": list(self.geography.nearby_zones),
            "moderate": list(self.geography.moderate_zones),
            "long": list(self.geography.long_zones),
            "broad_region": list(self.geography.broad_region_zones),
            "distant_us": list(self.geography.distant_zones),
        }

    def to_scoring_targets(self) -> dict[str, int]:
        """Return non-empty compensation targets keyed for scoring.yaml compatibility."""
        mapping = {
            "w2_current_baseline": self.compensation.w2_baseline,
            "w2_min": self.compensation.w2_min,
            "w2_target": self.compensation.w2_target,
            "consulting_hourly_current_baseline": self.compensation.consulting_hourly_baseline,
            "consulting_hourly_min": self.compensation.consulting_hourly_min,
            "consulting_hourly_target": self.compensation.consulting_hourly_target,
        }
        return {key: value for key, value in mapping.items() if value is not None}


def neutral_workspace_profile() -> WorkspaceProfile:
    """Return an empty, neutral profile with zero personal or regional defaults."""
    return WorkspaceProfile(source_kind="neutral_default", source_path=None)


def _check_unknown_keys(
    mapping: Mapping[str, Any], allowed: frozenset[str], section: str
) -> None:
    unknown = sorted(str(k) for k in mapping.keys() if str(k) not in allowed)
    if unknown:
        raise WorkspaceProfileError(
            f"Unknown key(s) in {section}: {', '.join(unknown)}"
        )


def _validate_str(
    value: Any, field_name: str, *, max_len: int = _MAX_SHORT_TEXT
) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise WorkspaceProfileError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise WorkspaceProfileError(
            f"{field_name} exceeds maximum length of {max_len} characters."
        )
    return cleaned


def _validate_str_list(
    value: Any, field_name: str, *, max_items: int = _MAX_LIST_ITEMS
) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise WorkspaceProfileError(f"{field_name} must be a list of strings.")
    if len(value) > max_items:
        raise WorkspaceProfileError(
            f"{field_name} exceeds maximum length of {max_items} items."
        )
    result: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(value):
        if not isinstance(item, str):
            raise WorkspaceProfileError(
                f"{field_name}[{idx}] must be a string."
            )
        cleaned = item.strip()
        if not cleaned:
            continue
        if len(cleaned) > _MAX_ITEM_LENGTH:
            raise WorkspaceProfileError(
                f"{field_name}[{idx}] exceeds maximum length of {_MAX_ITEM_LENGTH} characters."
            )
        folded = cleaned.casefold()
        if folded not in seen:
            seen.add(folded)
            result.append(cleaned)
    return tuple(result)


def _validate_optional_int(value: Any, field_name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkspaceProfileError(f"{field_name} must be a non-negative integer.")
    if value < 0 or value > _MAX_COMP_VALUE:
        raise WorkspaceProfileError(
            f"{field_name} must be between 0 and {_MAX_COMP_VALUE}."
        )
    return value


def _validate_bool(value: Any, field_name: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise WorkspaceProfileError(f"{field_name} must be a boolean.")
    return value


def _validate_lane_id(value: Any, field_name: str, default: str) -> str:
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        raise WorkspaceProfileError(f"{field_name} must be a string.")
    cleaned = value.strip().lower()
    if not _LANE_ID_RE.match(cleaned):
        raise WorkspaceProfileError(
            f"{field_name} must match ^[a-z][a-z0-9_-]{{0,47}}$ (got {cleaned!r})."
        )
    return cleaned


def _parse_geography(raw: Any) -> GeographyProfile:
    if raw is None:
        return GeographyProfile()
    if not isinstance(raw, Mapping):
        raise WorkspaceProfileError("geography must be a mapping.")
    _check_unknown_keys(raw, _ALLOWED_GEOGRAPHY_KEYS, "geography")

    remote_pref = _validate_str(raw.get("remote_preference", "open"), "geography.remote_preference") or "open"
    if remote_pref not in VALID_REMOTE_PREFERENCES:
        raise WorkspaceProfileError(
            f"geography.remote_preference must be one of {sorted(VALID_REMOTE_PREFERENCES)}."
        )

    reloc_policy = _validate_str(raw.get("relocation_policy", "avoid"), "geography.relocation_policy") or "avoid"
    if reloc_policy not in VALID_RELOCATION_POLICIES:
        raise WorkspaceProfileError(
            f"geography.relocation_policy must be one of {sorted(VALID_RELOCATION_POLICIES)}."
        )

    return GeographyProfile(
        region_label=_validate_str(raw.get("region_label"), "geography.region_label"),
        home_zones=_validate_str_list(raw.get("home_zones"), "geography.home_zones"),
        nearby_zones=_validate_str_list(raw.get("nearby_zones"), "geography.nearby_zones"),
        moderate_zones=_validate_str_list(raw.get("moderate_zones"), "geography.moderate_zones"),
        long_zones=_validate_str_list(raw.get("long_zones"), "geography.long_zones"),
        broad_region_zones=_validate_str_list(raw.get("broad_region_zones"), "geography.broad_region_zones"),
        distant_zones=_validate_str_list(raw.get("distant_zones"), "geography.distant_zones"),
        target_states=_validate_str_list(raw.get("target_states"), "geography.target_states"),
        remote_preference=remote_pref,
        relocation_policy=reloc_policy,
        relocation_required_signals=_validate_str_list(
            raw.get("relocation_required_signals"), "geography.relocation_required_signals"
        ),
        relocation_support_signals=_validate_str_list(
            raw.get("relocation_support_signals"), "geography.relocation_support_signals"
        ),
    )


def _parse_compensation(raw: Any) -> CompensationTargets:
    if raw is None:
        return CompensationTargets()
    if not isinstance(raw, Mapping):
        raise WorkspaceProfileError("compensation must be a mapping.")
    _check_unknown_keys(raw, _ALLOWED_COMPENSATION_KEYS, "compensation")

    currency = (_validate_str(raw.get("currency", "USD"), "compensation.currency") or "USD").upper()
    if not _CURRENCY_RE.match(currency):
        raise WorkspaceProfileError("compensation.currency must be a 3-letter ISO code (e.g., USD).")

    w2_baseline = _validate_optional_int(raw.get("w2_baseline"), "compensation.w2_baseline")
    w2_min = _validate_optional_int(raw.get("w2_min"), "compensation.w2_min")
    w2_target = _validate_optional_int(raw.get("w2_target"), "compensation.w2_target")
    if w2_min is not None and w2_target is not None and w2_min > w2_target:
        raise WorkspaceProfileError("compensation.w2_min cannot exceed compensation.w2_target.")

    c_baseline = _validate_optional_int(
        raw.get("consulting_hourly_baseline"), "compensation.consulting_hourly_baseline"
    )
    c_min = _validate_optional_int(
        raw.get("consulting_hourly_min"), "compensation.consulting_hourly_min"
    )
    c_target = _validate_optional_int(
        raw.get("consulting_hourly_target"), "compensation.consulting_hourly_target"
    )
    if c_min is not None and c_target is not None and c_min > c_target:
        raise WorkspaceProfileError(
            "compensation.consulting_hourly_min cannot exceed compensation.consulting_hourly_target."
        )

    return CompensationTargets(
        currency=currency,
        w2_baseline=w2_baseline,
        w2_min=w2_min,
        w2_target=w2_target,
        consulting_hourly_baseline=c_baseline,
        consulting_hourly_min=c_min,
        consulting_hourly_target=c_target,
    )


def _parse_lanes(raw: Any) -> LaneConfig:
    if raw is None:
        return LaneConfig()
    if not isinstance(raw, Mapping):
        raise WorkspaceProfileError("lanes must be a mapping.")
    _check_unknown_keys(raw, _ALLOWED_LANES_KEYS, "lanes")

    personal_enabled = _validate_bool(raw.get("personal_enabled"), "lanes.personal_enabled", True)
    consulting_enabled = _validate_bool(raw.get("consulting_enabled"), "lanes.consulting_enabled", False)
    if not personal_enabled and not consulting_enabled:
        raise WorkspaceProfileError("At least one career lane (personal or consulting) must be enabled.")

    personal_lane_id = _validate_lane_id(
        raw.get("personal_lane_id"), "lanes.personal_lane_id", "personal_career"
    )
    consulting_lane_id = _validate_lane_id(
        raw.get("consulting_lane_id"), "lanes.consulting_lane_id", "consulting"
    )
    if personal_lane_id == consulting_lane_id:
        raise WorkspaceProfileError("lanes.personal_lane_id and lanes.consulting_lane_id must differ.")

    raw_aliases = _validate_str_list(raw.get("consulting_aliases"), "lanes.consulting_aliases")
    validated_aliases: list[str] = []
    for idx, alias in enumerate(raw_aliases):
        validated_aliases.append(_validate_lane_id(alias, f"lanes.consulting_aliases[{idx}]", alias))

    return LaneConfig(
        personal_enabled=personal_enabled,
        personal_lane_id=personal_lane_id,
        personal_display_name=_validate_str(
            raw.get("personal_display_name", "Personal Career"), "lanes.personal_display_name"
        )
        or "Personal Career",
        consulting_enabled=consulting_enabled,
        consulting_lane_id=consulting_lane_id,
        consulting_display_name=_validate_str(
            raw.get("consulting_display_name", "Consulting & Advisory"),
            "lanes.consulting_display_name",
        )
        or "Consulting & Advisory",
        consulting_aliases=tuple(validated_aliases),
    )


def validate_workspace_profile_data(
    data: Mapping[str, Any],
    *,
    source_kind: str = "profile_yaml",
    source_path: Path | None = None,
) -> WorkspaceProfile:
    """Validate a raw mapping into a strongly-typed WorkspaceProfile."""
    if not isinstance(data, Mapping):
        raise WorkspaceProfileError("Workspace profile root must be a YAML mapping.")
    if source_kind not in VALID_SOURCE_KINDS:
        raise WorkspaceProfileError(f"Unsupported source_kind: {source_kind!r}")

    _check_unknown_keys(data, _ALLOWED_TOP_LEVEL_KEYS, "workspace profile")

    raw_version = data.get("schema_version")
    if raw_version is None:
        raise WorkspaceProfileError("schema_version is required.")
    version = str(raw_version).strip()
    if version != SCHEMA_VERSION:
        raise WorkspaceProfileError(
            f"Unsupported schema_version {version!r}; expected {SCHEMA_VERSION!r}."
        )

    return WorkspaceProfile(
        schema_version=version,
        display_name=_validate_str(data.get("display_name"), "display_name"),
        business_name=_validate_str(data.get("business_name"), "business_name"),
        target_role_families=_validate_str_list(
            data.get("target_role_families"), "target_role_families"
        ),
        domains=_validate_str_list(data.get("domains"), "domains"),
        dealbreakers=_validate_str_list(data.get("dealbreakers"), "dealbreakers"),
        geography=_parse_geography(data.get("geography")),
        compensation=_parse_compensation(data.get("compensation")),
        lanes=_parse_lanes(data.get("lanes")),
        source_kind=source_kind,
        source_path=source_path,
    )


def load_profile_yaml(path: Path) -> WorkspaceProfile:
    """Load and validate a versioned profile.yaml file."""
    if path.is_symlink():
        raise WorkspaceProfileError(f"Refusing to load symlinked profile file: {path}")
    if not path.is_file():
        raise WorkspaceProfileError(f"Workspace profile file not found: {path}")
    try:
        raw_text = path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw_text)
    except (OSError, yaml.YAMLError) as exc:
        raise WorkspaceProfileError(f"Could not parse workspace profile YAML: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise WorkspaceProfileError("profile.yaml must contain a YAML mapping at the top level.")
    return validate_workspace_profile_data(
        parsed, source_kind="profile_yaml", source_path=path
    )


def _extract_markdown_sections(text: str) -> tuple[str, dict[str, list[str]]]:
    title = ""
    sections: dict[str, list[str]] = {}
    current_heading = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not title and line.startswith("# ") and not line.startswith("## "):
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            current_heading = line[3:].strip().casefold()
            sections.setdefault(current_heading, [])
            continue
        if current_heading and line.startswith("- "):
            item = line[2:].strip()
            if item:
                sections[current_heading].append(item)
    return title, sections


def _clean_legacy_display_name(raw_title: str) -> str:
    if not raw_title:
        return ""
    head = re.split(r"\s+[/|-]\s+", raw_title, maxsplit=1)[0].strip()
    if head.casefold() in {"profile", "workspace profile", "demo workspace profile"}:
        return ""
    return head[:_MAX_SHORT_TEXT]


def _extract_resume_identity(resume_path: Path) -> tuple[str, str]:
    """Read optional display_name and consulting company name from MASTER_RESUME.md."""
    if not resume_path.is_file() or resume_path.is_symlink():
        return "", ""
    try:
        text = resume_path.read_text(encoding="utf-8")
    except OSError:
        return "", ""

    display_name = ""
    business_name = ""
    for line in text.splitlines():
        stripped = line.strip().lstrip("-").strip()
        if not display_name and stripped.startswith("Name:"):
            display_name = stripped[len("Name:") :].strip()[:_MAX_SHORT_TEXT]
        elif not business_name and stripped.startswith("Company:"):
            business_name = stripped[len("Company:") :].strip()[:_MAX_SHORT_TEXT]
        if display_name and business_name:
            break
    return display_name, business_name


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value >= 0 else None
    if isinstance(value, str):
        digits = re.sub(r"[^\d]", "", value)
        if digits:
            return int(digits)
    return None


def _parse_legacy_comp_from_bullets(bullets: Sequence[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    patterns = (
        ("w2_baseline", r"w-?2.*baseline"),
        ("w2_min", r"w-?2.*(?:minimum|min)"),
        ("w2_target", r"w-?2.*target"),
        ("consulting_hourly_baseline", r"(?:contract|consulting).*hourly.*baseline"),
        ("consulting_hourly_min", r"(?:contract|consulting).*hourly.*(?:minimum|min)"),
        ("consulting_hourly_target", r"(?:contract|consulting).*hourly.*target"),
    )
    for bullet in bullets:
        lower = bullet.casefold()
        if ":" not in bullet:
            continue
        _, rhs = bullet.split(":", 1)
        num = _coerce_int(rhs)
        if num is None:
            continue
        for key, pattern in patterns:
            if key not in found and re.search(pattern, lower):
                found[key] = num
    return found


def _load_legacy_workspace_profile(root: Path) -> WorkspaceProfile | None:
    """Adapt legacy PROFILE.md + config/{scoring,career_preferences}.yaml without repo defaults."""
    profile_md = root / "PROFILE.md"
    scoring_yaml = root / "config" / "scoring.yaml"
    prefs_yaml = root / "config" / "career_preferences.yaml"
    master_resume = root / "resumes" / "source" / "MASTER_RESUME.md"

    has_any = any(
        p.is_file() and not p.is_symlink()
        for p in (profile_md, scoring_yaml, prefs_yaml)
    )
    if not has_any:
        return None

    display_name = ""
    business_name = ""
    domains: list[str] = []
    role_families: list[str] = []
    comp_map: dict[str, int] = {}

    resume_name, resume_business = _extract_resume_identity(master_resume)
    display_name = resume_name
    business_name = resume_business

    if profile_md.is_file() and not profile_md.is_symlink():
        title, sections = _extract_markdown_sections(profile_md.read_text(encoding="utf-8"))
        if not display_name:
            display_name = _clean_legacy_display_name(title)
        domains = sections.get("strongest domains", [])
        role_families = sections.get("resume angles", [])
        comp_map.update(_parse_legacy_comp_from_bullets(sections.get("compensation targets", [])))

    if scoring_yaml.is_file() and not scoring_yaml.is_symlink():
        raw_scoring = load_simple_yaml(scoring_yaml)
        targets = raw_scoring.get("targets", {})
        if isinstance(targets, Mapping):
            target_pairs = (
                ("w2_baseline", "w2_current_baseline"),
                ("w2_min", "w2_min"),
                ("w2_target", "w2_target"),
                ("consulting_hourly_baseline", "consulting_hourly_current_baseline"),
                ("consulting_hourly_min", "consulting_hourly_min"),
                ("consulting_hourly_target", "consulting_hourly_target"),
            )
            for dest_key, src_key in target_pairs:
                val = _coerce_int(targets.get(src_key))
                if val is not None:
                    comp_map[dest_key] = val

    geo_data: dict[str, Any] = {}
    consulting_signals = bool(business_name) or any(
        comp_map.get(k) for k in ("consulting_hourly_baseline", "consulting_hourly_min", "consulting_hourly_target")
    )
    consulting_aliases: list[str] = []

    if prefs_yaml.is_file() and not prefs_yaml.is_symlink():
        raw_prefs = load_simple_yaml(prefs_yaml)
        locations = raw_prefs.get("locations", {})
        if isinstance(locations, Mapping):
            loc_pairs = (
                ("home_zones", "very_short"),
                ("nearby_zones", "nearby"),
                ("moderate_zones", "moderate"),
                ("long_zones", "long"),
                ("broad_region_zones", "broad_region"),
                ("distant_zones", "distant_us"),
            )
            for dest_key, src_key in loc_pairs:
                items = locations.get(src_key)
                if isinstance(items, list):
                    geo_data[dest_key] = [str(x).strip() for x in items if str(x).strip()]
        for sig_key in ("relocation_required_signals", "relocation_support_signals"):
            vals = raw_prefs.get(sig_key)
            if isinstance(vals, list):
                geo_data[sig_key] = [str(x).strip() for x in vals if str(x).strip()]
        scores = raw_prefs.get("scores", {})
        if isinstance(scores, Mapping):
            if any(str(k).startswith("chatterguru_") for k in scores):
                consulting_signals = True
                consulting_aliases = ["chatterguru", "chatterguru_business"]
            elif any(str(k).startswith("business_") for k in scores):
                consulting_signals = True

    if consulting_signals and not consulting_aliases:
        consulting_aliases = ["chatterguru", "chatterguru_business"]

    lanes_data: dict[str, Any] = {
        "personal_enabled": True,
        "personal_lane_id": "personal_career",
        "personal_display_name": "Personal Career",
        "consulting_enabled": consulting_signals,
        "consulting_lane_id": "consulting",
        "consulting_display_name": business_name or "Consulting & Advisory",
        "consulting_aliases": consulting_aliases if consulting_signals else [],
    }

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "display_name": display_name,
        "business_name": business_name,
        "target_role_families": role_families[:_MAX_LIST_ITEMS],
        "domains": domains[:_MAX_LIST_ITEMS],
        "dealbreakers": [],
        "geography": geo_data,
        "compensation": comp_map,
        "lanes": lanes_data,
    }
    anchor_path = profile_md if profile_md.is_file() else (scoring_yaml if scoring_yaml.is_file() else prefs_yaml)
    return validate_workspace_profile_data(
        payload, source_kind="legacy", source_path=anchor_path
    )


def find_profile_yaml(root: Path) -> Path | None:
    """Locate profile.yaml inside a workspace root (`profile.yaml` or `config/profile.yaml`)."""
    for candidate in (root / "profile.yaml", root / "config" / "profile.yaml"):
        if candidate.exists() or candidate.is_symlink():
            return candidate
    return None


def load_workspace_profile(root: Path) -> WorkspaceProfile:
    """Load a workspace profile from profile.yaml, legacy files, or neutral empty defaults.

    Never reads examples/ or package defaults when the target workspace is empty.
    """
    profile_path = find_profile_yaml(root)
    if profile_path is not None:
        return load_profile_yaml(profile_path)

    legacy = _load_legacy_workspace_profile(root)
    if legacy is not None:
        return legacy

    return neutral_workspace_profile()


def render_profile_yaml(profile: WorkspaceProfile) -> str:
    """Render a validated WorkspaceProfile to deterministic UTF-8 YAML."""
    validated = validate_workspace_profile_data(
        profile.to_dict(),
        source_kind=profile.source_kind,
        source_path=profile.source_path,
    )
    return yaml.safe_dump(
        validated.to_dict(),
        sort_keys=False,
        allow_unicode=False,
        default_flow_style=False,
    )


def _check_safe_output_path(path: Path) -> None:
    if path.is_symlink():
        raise WorkspaceProfileError(f"Refusing to overwrite symlink: {path}")
    if path.parent.is_symlink():
        raise WorkspaceProfileError(f"Refusing to write beneath symlinked directory: {path.parent}")
    stem_upper = path.stem.upper()
    name_upper = path.name.upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES or name_upper in _WINDOWS_RESERVED_NAMES:
        raise WorkspaceProfileError(f"Refusing to write Windows reserved filename: {path.name}")


def save_workspace_profile(profile: WorkspaceProfile, path: Path) -> Path:
    """Atomically write a validated WorkspaceProfile to disk (temp file + fsync + replace)."""
    _check_safe_output_path(path)
    rendered = render_profile_yaml(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".profile_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return path
