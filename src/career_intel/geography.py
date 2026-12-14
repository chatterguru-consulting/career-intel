"""Public-safe regional geography presets (Slice E1.2a).

Presets are starting points for a workspace profile's geography. Postings are
classified against the active geography by ``discovery_workspace`` (local /
remote / distant / unclear) and ``career_preferences`` (commute tiers); this
module only supplies the presets, so there is one classifier, not two.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .workspace_profile import GeographyProfile

DEFAULT_RELOCATION_REQUIRED_SIGNALS: tuple[str, ...] = (
    "relocation required",
    "must relocate",
    "willingness to relocate required",
    "must be willing to relocate",
)
DEFAULT_RELOCATION_SUPPORT_SIGNALS: tuple[str, ...] = (
    "relocation assistance",
    "relocation assistance available",
    "relocation package",
    "relocation support",
)

class GeographyPresetError(ValueError):
    """Raised when an unknown regional preset identifier is requested."""


@dataclass(frozen=True)
class RegionalPreset:
    """Named, public-safe regional geography preset (zero personal home towns)."""

    preset_id: str
    display_name: str
    description: str
    geography: GeographyProfile


_PRESETS: tuple[RegionalPreset, ...] = (
    RegionalPreset(
        preset_id="remote_us",
        display_name="Remote-Only (United States)",
        description="Remote US roles only; onsite and hybrid regional hubs are treated as distant.",
        geography=GeographyProfile(
            region_label="Remote US",
            home_zones=(),
            nearby_zones=(),
            moderate_zones=(),
            long_zones=(),
            broad_region_zones=(),
            distant_zones=(),
            target_states=(),
            remote_preference="remote_only",
            relocation_policy="avoid",
            relocation_required_signals=DEFAULT_RELOCATION_REQUIRED_SIGNALS,
            relocation_support_signals=DEFAULT_RELOCATION_SUPPORT_SIGNALS,
        ),
    ),
    RegionalPreset(
        preset_id="austin_tx",
        display_name="Austin Metro, TX",
        description="Austin central corridor, northern/southern suburbs, and Central Texas.",
        geography=GeographyProfile(
            region_label="Austin Metro",
            home_zones=("Austin",),
            nearby_zones=("Round Rock", "Cedar Park", "Pflugerville", "Sunset Valley"),
            moderate_zones=("Georgetown", "San Marcos", "Buda", "Leander"),
            long_zones=("San Antonio", "Waco"),
            broad_region_zones=("Texas",),
            distant_zones=(),
            target_states=("TX",),
            remote_preference="remote_first",
            relocation_policy="avoid",
            relocation_required_signals=DEFAULT_RELOCATION_REQUIRED_SIGNALS,
            relocation_support_signals=DEFAULT_RELOCATION_SUPPORT_SIGNALS,
        ),
    ),
    RegionalPreset(
        preset_id="seattle_wa",
        display_name="Seattle / Puget Sound, WA",
        description="Seattle, Bellevue/Eastside tech corridor, and greater Puget Sound.",
        geography=GeographyProfile(
            region_label="Seattle Metro",
            home_zones=("Seattle", "Bellevue"),
            nearby_zones=("Redmond", "Kirkland", "Mercer Island"),
            moderate_zones=("Renton", "Bothell", "Shoreline", "Issaquah"),
            long_zones=("Tacoma", "Everett"),
            broad_region_zones=("Washington", "Washington State"),
            distant_zones=(),
            target_states=("WA",),
            remote_preference="remote_first",
            relocation_policy="avoid",
            relocation_required_signals=DEFAULT_RELOCATION_REQUIRED_SIGNALS,
            relocation_support_signals=DEFAULT_RELOCATION_SUPPORT_SIGNALS,
        ),
    ),
    RegionalPreset(
        preset_id="denver_co",
        display_name="Denver / Front Range, CO",
        description="Denver metro, Boulder corridor, and Colorado Front Range.",
        geography=GeographyProfile(
            region_label="Denver Metro",
            home_zones=("Denver", "Lakewood"),
            nearby_zones=("Golden", "Arvada", "Littleton", "Englewood"),
            moderate_zones=("Boulder", "Broomfield", "Aurora"),
            long_zones=("Colorado Springs", "Fort Collins"),
            broad_region_zones=("Colorado",),
            distant_zones=(),
            target_states=("CO",),
            remote_preference="remote_first",
            relocation_policy="avoid",
            relocation_required_signals=DEFAULT_RELOCATION_REQUIRED_SIGNALS,
            relocation_support_signals=DEFAULT_RELOCATION_SUPPORT_SIGNALS,
        ),
    ),
    RegionalPreset(
        preset_id="dmv",
        display_name="Washington, D.C. Metro (DMV — Generic)",
        description="Generic Washington, D.C., Suburban Maryland, and Northern Virginia regional hubs (customize home_zones to your own area).",
        geography=GeographyProfile(
            region_label="DMV Metro",
            home_zones=(),
            nearby_zones=(
                "Washington DC",
                "District of Columbia",
                "Arlington",
                "Alexandria",
                "Bethesda",
                "Silver Spring",
            ),
            moderate_zones=(
                "Fairfax",
                "Reston",
                "Herndon",
                "Chantilly",
                "McLean",
                "Tysons",
                "Falls Church",
                "Northern Virginia",
                "Columbia",
                "Laurel",
                "College Park",
                "Greenbelt",
            ),
            long_zones=(
                "Baltimore",
                "Annapolis",
                "Frederick",
                "Leesburg",
                "Ashburn",
                "Manassas",
            ),
            broad_region_zones=("Maryland", "Virginia"),
            distant_zones=(),
            target_states=("DC", "MD", "VA"),
            remote_preference="hybrid_preferred",
            relocation_policy="avoid",
            relocation_required_signals=DEFAULT_RELOCATION_REQUIRED_SIGNALS,
            relocation_support_signals=DEFAULT_RELOCATION_SUPPORT_SIGNALS,
        ),
    ),
)

_PRESETS_BY_ID: Mapping[str, RegionalPreset] = {
    preset.preset_id: preset for preset in _PRESETS
}


def list_regional_presets() -> tuple[RegionalPreset, ...]:
    """Return all built-in public-safe regional presets."""
    return _PRESETS


def get_regional_preset(preset_id: str) -> RegionalPreset:
    """Look up a built-in regional preset by identifier."""
    key = str(preset_id or "").strip().lower()
    if key not in _PRESETS_BY_ID:
        available = ", ".join(p.preset_id for p in _PRESETS)
        raise GeographyPresetError(
            f"Unknown regional preset {preset_id!r}. Available presets: {available}."
        )
    return _PRESETS_BY_ID[key]
