"""Guided 5-minute criteria & lifestyle setup wizard domain service (Slice E2.2)."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from .geography import list_regional_presets
from .starter_packs import (
    StarterPackError,
    get_starter_pack,
    initialize_workspace_from_pack,
)
from .workspace_profile import (
    SCHEMA_VERSION,
    CompensationTargets,
    GeographyProfile,
    LaneConfig,
    WorkspaceProfile,
    WorkspaceProfileError,
    render_profile_yaml,
    save_workspace_profile,
    validate_workspace_profile_data,
)

SENIORITY_LEVELS: tuple[tuple[str, str], ...] = (
    ("individual_contributor", "Individual Contributor (Mid / Senior)"),
    ("senior_staff", "Staff / Senior Lead"),
    ("principal_architect", "Principal / Chief Architect"),
    ("people_manager", "Engineering / Operations Manager"),
    ("executive_advisor", "Director / VP / Fractional Advisor"),
)
SENIORITY_KEYWORDS: Mapping[str, tuple[str, ...]] = {
    "individual_contributor": ("senior", "engineer", "specialist"),
    "senior_staff": ("staff", "senior", "lead"),
    "principal_architect": ("principal", "architect", "lead", "chief"),
    "people_manager": ("manager", "engineering manager", "lead", "leadership"),
    "executive_advisor": ("director", "vp", "principal", "strategy", "advisor"),
}

REMOTE_PREFERENCE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("remote_first", "Remote-first (open to low-commute hybrid)"),
    ("remote_only", "Remote only"),
    ("hybrid_preferred", "Hybrid preferred"),
    ("onsite_preferred", "Onsite preferred"),
    ("open", "Open to remote, hybrid, or onsite"),
)

RELOCATION_POLICY_OPTIONS: tuple[tuple[str, str], ...] = (
    ("avoid", "Avoid relocation"),
    ("exceptional_only", "Only for an exceptional role & pay package"),
    ("open", "Open to relocation with assistance"),
    ("willing", "Willing to relocate"),
)

COMMON_DEALBREAKERS: tuple[str, ...] = (
    "24/7 primary on-call rotation",
    "Over 25% travel",
    "100% onsite outside home metro",
    "Unposted compensation range",
    "Contingent / unfunded contract",
    "Relocation required",
)

_GEOGRAPHY_FIELDS: tuple[str, ...] = (
    "region_label",
    "home_zones",
    "nearby_zones",
    "moderate_zones",
    "long_zones",
    "broad_region_zones",
    "target_states",
    "remote_preference",
)


def _wizard_region_presets() -> dict[str, dict[str, object]]:
    """Wizard choices: the shared regional presets plus a blank custom region."""
    presets: dict[str, dict[str, object]] = {}
    for preset in list_regional_presets():
        entry: dict[str, object] = {"display_name": preset.display_name}
        for name in _GEOGRAPHY_FIELDS:
            entry[name] = getattr(preset.geography, name)
        presets[preset.preset_id] = entry
    presets["custom"] = {
        "display_name": "Custom Location / Metro",
        "region_label": "",
        "home_zones": (),
        "nearby_zones": (),
        "moderate_zones": (),
        "long_zones": (),
        "broad_region_zones": (),
        "target_states": (),
        "remote_preference": "open",
    }
    return presets


WIZARD_REGION_PRESETS: Mapping[str, dict[str, object]] = _wizard_region_presets()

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


class SetupWizardError(ValueError):
    """Controlled validation or persistence error raised by the setup wizard."""


@dataclass(frozen=True)
class SetupWizardInput:
    """Structured user answers across the 5 criteria & lifestyle wizard steps."""

    # Step 1: Goals & seniority
    display_name: str = ""
    starter_pack_id: str = "software_data"
    seniority_level: str = "senior_staff"
    target_role_families: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()

    # Step 2: Location, commute & travel
    region_preset_id: str = "remote_us"
    region_label: str = ""
    home_zones: tuple[str, ...] = ()
    nearby_zones: tuple[str, ...] = ()
    moderate_zones: tuple[str, ...] = ()
    long_zones: tuple[str, ...] = ()
    broad_region_zones: tuple[str, ...] = ()
    target_states: tuple[str, ...] = ()
    remote_preference: str = "remote_first"
    relocation_policy: str = "avoid"
    max_travel_percent: int = 15

    # Step 3: Compensation floor & target
    w2_baseline: int | None = None
    w2_min: int | None = None
    w2_target: int | None = None
    consulting_hourly_baseline: int | None = None
    consulting_hourly_min: int | None = None
    consulting_hourly_target: int | None = None

    # Step 4: Dealbreakers
    dealbreakers: tuple[str, ...] = ()

    # Step 5: Optional consulting lane
    consulting_enabled: bool = False
    business_name: str = ""
    consulting_display_name: str = ""


@dataclass(frozen=True)
class SetupWizardPreview:
    """Read-only preview of all validated config files the wizard will write."""

    profile: WorkspaceProfile
    profile_yaml: str
    scoring_yaml: str
    career_preferences_yaml: str
    starter_pack_id: str
    files_to_write: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class SetupWizardResult:
    """Result of a confirmed atomic setup wizard save."""

    destination: Path
    profile: WorkspaceProfile
    files_written: tuple[str, ...]


def parse_comma_or_line_list(raw: str) -> tuple[str, ...]:
    """Parse comma- or newline-separated user entries into deduplicated strings."""
    items: list[str] = []
    seen: set[str] = set()
    for token in re.split(r"[,;\r\n]+", str(raw or "")):
        cleaned = token.strip()
        if not cleaned:
            continue
        folded = cleaned.casefold()
        if folded not in seen:
            seen.add(folded)
            items.append(cleaned)
    return tuple(items)


def _format_inline_yaml_list(items: Sequence[str]) -> str:
    safe_items = [
        re.sub(r"[\[\],\r\n]+", " ", str(item)).strip()
        for item in items
        if str(item).strip()
    ]
    return "[" + ", ".join(safe_items) + "]"


def _render_scoring_yaml(
    profile: WorkspaceProfile,
    seniority_level: str,
) -> str:
    w2_base = profile.compensation.w2_baseline or 0
    w2_min = profile.compensation.w2_min or 0
    w2_target = profile.compensation.w2_target or 0
    c_base = profile.compensation.consulting_hourly_baseline or 0
    c_min = profile.compensation.consulting_hourly_min or 0
    c_target = profile.compensation.consulting_hourly_target or 0

    tech_keywords = list(dict.fromkeys([*profile.domains, *profile.target_role_families]))
    loc_keywords = list(
        dict.fromkeys(
            [
                "Remote",
                *profile.geography.home_zones,
                *profile.geography.nearby_zones,
                *profile.geography.moderate_zones,
                *profile.geography.long_zones,
                *profile.geography.broad_region_zones,
            ]
        )
    )
    seniority_words = list(SENIORITY_KEYWORDS.get(seniority_level, ("senior", "lead")))
    strategic_keywords = list(dict.fromkeys([*seniority_words, *profile.domains[:4]]))
    biz_weight = 10 if profile.lanes.consulting_enabled else 0
    tech_weight = 30 if not profile.lanes.consulting_enabled else 25
    strat_weight = 25 if not profile.lanes.consulting_enabled else 20

    lines = [
        "# Generated by Career Intel Setup Wizard (Slice E2.2).",
        "",
        "weights:",
        f"  technical_match: {tech_weight}",
        "  compensation_fit: 20",
        "  location_fit: 20",
        "  clearance_leverage: 0",
        f"  business_development: {biz_weight}",
        f"  strategic_career: {strat_weight}",
        "  application_effort: 5",
        "",
        "targets:",
        f"  w2_current_baseline: {w2_base}",
        f"  w2_min: {w2_min}",
        f"  w2_target: {w2_target}",
        f"  consulting_hourly_current_baseline: {c_base}",
        f"  consulting_hourly_min: {c_min}",
        f"  consulting_hourly_target: {c_target}",
        f"  technical_keyword_target: {max(3, min(8, len(tech_keywords) or 5))}",
        "  business_keyword_target: 4",
        "  strategic_keyword_target: 5",
        "  strategic_category_target: 4",
        "  target_company_strategic_bonus: 15",
        "  compensation_range_uncertainty_penalty: 10",
        "  hard_gap_effort_penalty: 8",
        "",
        f"technical_keywords: {_format_inline_yaml_list(tech_keywords)}",
        f"location_keywords: {_format_inline_yaml_list(loc_keywords)}",
        "business_keywords: [consulting, advisory, fractional, contract, proposal]",
        f"strategic_keywords: {_format_inline_yaml_list(strategic_keywords)}",
        "",
    ]
    return "\n".join(lines)


def _render_career_preferences_yaml(profile: WorkspaceProfile) -> str:
    remote_only = profile.geography.remote_preference == "remote_only"
    scores = {
        "remote": 100 if remote_only else 96,
        "very_short_onsite": 35 if remote_only else 92,
        "very_short_hybrid": 45 if remote_only else 96,
        "nearby_onsite": 30 if remote_only else 82,
        "nearby_hybrid": 40 if remote_only else 88,
        "moderate_onsite": 25 if remote_only else 62,
        "moderate_hybrid": 35 if remote_only else 74,
        "long_onsite": 20 if remote_only else 38,
        "long_hybrid": 28 if remote_only else 52,
        "distant_us": 20,
        "relocation_required": 15 if profile.geography.relocation_policy in {"avoid", "exceptional_only"} else 65,
        "unknown": 55,
    }
    lines = [
        "# Generated by Career Intel Setup Wizard (Slice E2.2).",
        "",
        "scores:",
        *(f"  {key}: {value}" for key, value in scores.items()),
        "",
        "locations:",
        f"  very_short: {_format_inline_yaml_list(profile.geography.home_zones)}",
        f"  nearby: {_format_inline_yaml_list(profile.geography.nearby_zones)}",
        f"  moderate: {_format_inline_yaml_list(profile.geography.moderate_zones)}",
        f"  long: {_format_inline_yaml_list(profile.geography.long_zones)}",
        f"  broad_region: {_format_inline_yaml_list(profile.geography.broad_region_zones)}",
        f"  distant_us: {_format_inline_yaml_list(profile.geography.distant_zones)}",
        "",
        "relocation_required_signals: [relocation required, must relocate, willing to relocate]",
        "relocation_support_signals: [relocation assistance available, relocation package available]",
        "",
    ]
    return "\n".join(lines)


def build_wizard_preview(wizard_input: SetupWizardInput) -> SetupWizardPreview:
    """Validate wizard answers and generate a deterministic read-only preview."""
    display_name = str(wizard_input.display_name or "").strip()
    if not display_name:
        raise SetupWizardError("Enter your name or workspace label to continue.")

    try:
        get_starter_pack(wizard_input.starter_pack_id)
    except StarterPackError as exc:
        raise SetupWizardError(str(exc)) from exc

    if wizard_input.region_preset_id not in WIZARD_REGION_PRESETS:
        raise SetupWizardError(
            f"Unknown region preset: {wizard_input.region_preset_id!r}"
        )
    if wizard_input.max_travel_percent < 0 or wizard_input.max_travel_percent > 100:
        raise SetupWizardError("Maximum travel percentage must be between 0 and 100.")

    preset = WIZARD_REGION_PRESETS[wizard_input.region_preset_id]
    home_zones = wizard_input.home_zones or tuple(preset["home_zones"])  # type: ignore[arg-type]
    nearby_zones = wizard_input.nearby_zones or tuple(preset["nearby_zones"])  # type: ignore[arg-type]
    moderate_zones = wizard_input.moderate_zones or tuple(preset["moderate_zones"])  # type: ignore[arg-type]
    long_zones = wizard_input.long_zones or tuple(preset["long_zones"])  # type: ignore[arg-type]
    broad_region_zones = wizard_input.broad_region_zones or tuple(preset["broad_region_zones"])  # type: ignore[arg-type]
    target_states = wizard_input.target_states or tuple(preset["target_states"])  # type: ignore[arg-type]
    region_label = str(wizard_input.region_label or "").strip() or str(preset["region_label"])

    dealbreakers = list(wizard_input.dealbreakers)
    if wizard_input.max_travel_percent < 100:
        travel_note = f"Travel over {wizard_input.max_travel_percent}%"
        if not any("travel" in item.casefold() for item in dealbreakers):
            dealbreakers.append(travel_note)

    business_name = (
        str(wizard_input.business_name or "").strip()
        if wizard_input.consulting_enabled
        else ""
    )
    consulting_display = (
        str(wizard_input.consulting_display_name or "").strip()
        or business_name
        or "Consulting & Advisory"
    )

    profile_candidate = WorkspaceProfile(
        schema_version=SCHEMA_VERSION,
        display_name=display_name,
        business_name=business_name,
        target_role_families=tuple(wizard_input.target_role_families),
        domains=tuple(wizard_input.domains),
        dealbreakers=tuple(dealbreakers),
        geography=GeographyProfile(
            region_label=region_label,
            home_zones=home_zones,
            nearby_zones=nearby_zones,
            moderate_zones=moderate_zones,
            long_zones=long_zones,
            broad_region_zones=broad_region_zones,
            target_states=target_states,
            remote_preference=wizard_input.remote_preference,
            relocation_policy=wizard_input.relocation_policy,
        ),
        compensation=CompensationTargets(
            currency="USD",
            w2_baseline=wizard_input.w2_baseline,
            w2_min=wizard_input.w2_min,
            w2_target=wizard_input.w2_target,
            consulting_hourly_baseline=(
                wizard_input.consulting_hourly_baseline
                if wizard_input.consulting_enabled
                else None
            ),
            consulting_hourly_min=(
                wizard_input.consulting_hourly_min
                if wizard_input.consulting_enabled
                else None
            ),
            consulting_hourly_target=(
                wizard_input.consulting_hourly_target
                if wizard_input.consulting_enabled
                else None
            ),
        ),
        lanes=LaneConfig(
            personal_enabled=True,
            personal_lane_id="personal_career",
            personal_display_name="Personal Career",
            consulting_enabled=bool(wizard_input.consulting_enabled),
            consulting_lane_id="consulting",
            consulting_display_name=consulting_display,
        ),
        source_kind="profile_yaml",
    )

    try:
        validated = validate_workspace_profile_data(
            profile_candidate.to_dict(), source_kind="profile_yaml"
        )
        profile_yaml = render_profile_yaml(validated)
    except WorkspaceProfileError as exc:
        raise SetupWizardError(str(exc)) from exc

    scoring_yaml = _render_scoring_yaml(validated, wizard_input.seniority_level)
    prefs_yaml = _render_career_preferences_yaml(validated)

    return SetupWizardPreview(
        profile=validated,
        profile_yaml=profile_yaml,
        scoring_yaml=scoring_yaml,
        career_preferences_yaml=prefs_yaml,
        starter_pack_id=wizard_input.starter_pack_id,
        files_to_write=(
            "profile.yaml",
            "config/scoring.yaml",
            "config/career_preferences.yaml",
        ),
    )


def _check_safe_destination(dest: Path) -> None:
    if dest.is_symlink():
        raise SetupWizardError(f"Refusing to write to symlink destination: {dest}")
    if dest.parent.exists() and dest.parent.is_symlink():
        raise SetupWizardError(
            f"Refusing to write beneath symlinked directory: {dest.parent}"
        )
    for part in dest.parts:
        stem = Path(part).stem.upper()
        if stem in _WINDOWS_RESERVED_NAMES or part.upper() in _WINDOWS_RESERVED_NAMES:
            raise SetupWizardError(
                f"Destination path contains Windows reserved name: {part!r}"
            )
    if dest.exists() and not dest.is_dir():
        raise SetupWizardError(f"Destination exists and is not a directory: {dest}")


def _atomic_write_text(path: Path, text: str) -> None:
    if path.is_symlink():
        raise SetupWizardError(f"Refusing to overwrite symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wizard_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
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


def apply_setup_wizard(
    destination: Path,
    wizard_input: SetupWizardInput,
    *,
    confirmed: bool = False,
    include_starter_files: bool = True,
) -> SetupWizardResult:
    """Atomically write validated wizard config after explicit user confirmation."""
    if confirmed is not True:
        raise SetupWizardError(
            "Explicit confirmation is required before saving workspace setup."
        )

    preview = build_wizard_preview(wizard_input)
    dest = Path(destination)
    _check_safe_destination(dest)

    written: list[str] = []
    dest_is_empty = (not dest.exists()) or (not any(dest.iterdir()))
    if include_starter_files and dest_is_empty:
        init_result = initialize_workspace_from_pack(
            preview.starter_pack_id,
            dest,
            confirmed=True,
        )
        written.extend(init_result.files_written)
    else:
        dest.mkdir(parents=True, exist_ok=True)

    save_workspace_profile(preview.profile, dest / "profile.yaml")
    _atomic_write_text(dest / "config" / "scoring.yaml", preview.scoring_yaml)
    _atomic_write_text(
        dest / "config" / "career_preferences.yaml", preview.career_preferences_yaml
    )

    for rel in preview.files_to_write:
        if rel not in written:
            written.append(rel)

    return SetupWizardResult(
        destination=dest,
        profile=preview.profile,
        files_written=tuple(sorted(written)),
    )
