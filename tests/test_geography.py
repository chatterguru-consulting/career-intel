"""Tests for public-safe regional geography presets (Slice E1.2a).

Postings are classified by the app's real classifier,
``discovery_workspace.classify_discovery_geography``, using each preset.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from career_intel.career_preferences import load_career_preferences_config
from career_intel.discovery_preview import DiscoveryCandidatePreview
from career_intel.discovery_workspace import classify_discovery_geography
from career_intel.geography import (
    GeographyPresetError,
    get_regional_preset,
    list_regional_presets,
)
from career_intel.workspace_profile import GeographyProfile, WorkspaceProfile

REPO_ROOT = Path(__file__).resolve().parents[1]


def _classify(preset_or_geography, location: str, work_model: str) -> str:
    geography = (
        get_regional_preset(preset_or_geography).geography
        if isinstance(preset_or_geography, str)
        else preset_or_geography
    )
    preview = DiscoveryCandidatePreview(
        candidate_id="cand-geo",
        disposition="potential_new",
        title="Fake Role",
        company="Example Co",
        location=location,
        work_model=work_model,
        compensation="",
        source_url="https://jobs.example/geo",
        public_preview="Fake public-safe role.",
        fit_score=50,
        fit_band="possible_match",
        fit_reasons=(),
        annual_compensation_ceiling=None,
        qualification_analysis_available=False,
        qualification_required_count=0,
        qualification_unresolved_required_count=0,
    )
    return classify_discovery_geography(preview, geography=geography)


def test_list_and_lookup_regional_presets():
    presets = list_regional_presets()
    ids = tuple(p.preset_id for p in presets)
    assert ids == ("remote_us", "austin_tx", "seattle_wa", "denver_co", "dmv")

    for preset in presets:
        assert preset.display_name
        assert preset.description
        assert get_regional_preset(preset.preset_id) == preset
        WorkspaceProfile(geography=preset.geography)  # each preset is a valid profile geography

    with pytest.raises(GeographyPresetError, match="Unknown regional preset"):
        get_regional_preset("atlantis_99")


@pytest.mark.parametrize(
    ("location", "work_model", "expected"),
    [
        ("Austin, TX", "Hybrid", "local"),
        ("Round Rock, Texas", "Onsite", "local"),
        ("San Antonio, TX", "Onsite", "local"),
        ("Texas", "Hybrid", "unclear"),
        ("Austin, MN", "Onsite", "distant"),
        ("Seattle, WA", "Onsite", "distant"),
        ("New York, NY", "Remote", "remote"),
    ],
)
def test_austin_preset(location, work_model, expected):
    assert _classify("austin_tx", location, work_model) == expected


@pytest.mark.parametrize(
    ("location", "work_model", "expected"),
    [
        ("Seattle, WA", "Hybrid", "local"),
        ("Redmond, WA", "Onsite", "local"),
        ("Washington, DC", "Onsite", "distant"),
        ("Washington State", "Hybrid", "unclear"),
    ],
)
def test_seattle_preset_tells_washington_state_from_dc(location, work_model, expected):
    assert _classify("seattle_wa", location, work_model) == expected


@pytest.mark.parametrize(
    ("location", "work_model", "expected"),
    [
        ("United States", "Remote", "remote"),
        ("Multiple Locations", "Hybrid", "unclear"),
        ("Austin, TX", "Onsite", "distant"),
    ],
)
def test_remote_only_preset(location, work_model, expected):
    assert _classify("remote_us", location, work_model) == expected


@pytest.mark.parametrize(
    ("location", "work_model", "expected"),
    [
        ("Washington, DC", "Hybrid", "local"),
        ("Arlington, VA", "Onsite", "local"),
        ("Arlington, TX", "Onsite", "distant"),
        ("Reston, Virginia", "Hybrid", "local"),
        ("Baltimore, MD", "Onsite", "local"),
    ],
)
def test_generic_dmv_preset(location, work_model, expected):
    assert _classify("dmv", location, work_model) == expected


def test_dmv_preset_has_no_owner_home_towns():
    """Owner home towns are read at test time only, never written into the repo."""
    preset = get_regional_preset("dmv")
    assert preset.geography.home_zones == ()
    owner_home_towns: set[str] = set()
    owner_prefs = REPO_ROOT / "config" / "career_preferences.yaml"
    if owner_prefs.is_file():
        cfg = load_career_preferences_config(owner_prefs)
        owner_home_towns.update(
            str(t).strip().casefold()
            for t in cfg.get("locations", {}).get("very_short", [])
            if str(t).strip()
        )
    env_list = os.environ.get("CAREER_INTEL_PRIVATE_STRINGS")
    if env_list and Path(env_list).is_file():
        owner_home_towns.update(
            line.strip().casefold()
            for line in Path(env_list).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )
    all_preset_terms = " ".join(
        [
            *preset.geography.home_zones,
            *preset.geography.nearby_zones,
            *preset.geography.moderate_zones,
            *preset.geography.long_zones,
        ]
    ).casefold()
    for private_term in owner_home_towns:
        assert private_term not in all_preset_terms


def test_custom_profile_geography():
    geography = GeographyProfile(
        region_label="Custom Midwest",
        home_zones=("Madison",),
        broad_region_zones=("Wisconsin",),
        distant_zones=("Miami",),
        target_states=("WI",),
    )
    assert _classify(geography, "Madison, WI", "Hybrid") == "local"
    assert _classify(geography, "Miami, FL", "Onsite") == "distant"
    assert _classify(GeographyProfile(), "Remote", "Remote") == "remote"
