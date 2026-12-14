"""Unit tests for WorkspaceProfile schema, loader, and legacy adapter (Slice E1.1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from career_intel.workspace_profile import (
    SCHEMA_VERSION,
    CompensationTargets,
    GeographyProfile,
    LaneConfig,
    WorkspaceProfile,
    WorkspaceProfileError,
    load_profile_yaml,
    load_workspace_profile,
    neutral_workspace_profile,
    save_workspace_profile,
    validate_workspace_profile_data,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"


def test_profile_yaml_round_trip_and_helpers(tmp_path):
    profile = WorkspaceProfile(
        schema_version=SCHEMA_VERSION,
        display_name="Morgan Chen",
        business_name="Chen Systems Advisory LLC",
        target_role_families=("Staff Platform Engineer", "Principal Data Architect"),
        domains=("Distributed Systems", "Data Platforms", "Cloud Reliability"),
        dealbreakers=("24/7 primary on-call", "100% onsite outside home metro"),
        geography=GeographyProfile(
            region_label="Austin Metro",
            home_zones=("Austin", "Round Rock"),
            nearby_zones=("Cedar Park", "Pflugerville"),
            moderate_zones=("Georgetown", "San Marcos"),
            long_zones=("San Antonio",),
            broad_region_zones=("Texas",),
            distant_zones=("Seattle", "New York"),
            target_states=("TX",),
            remote_preference="remote_first",
            relocation_policy="avoid",
            relocation_required_signals=("relocation required",),
            relocation_support_signals=("relocation package",),
        ),
        compensation=CompensationTargets(
            currency="USD",
            w2_baseline=190000,
            w2_min=205000,
            w2_target=235000,
            consulting_hourly_baseline=140,
            consulting_hourly_min=165,
            consulting_hourly_target=210,
        ),
        lanes=LaneConfig(
            personal_enabled=True,
            personal_lane_id="personal_career",
            personal_display_name="Full-Time Roles",
            consulting_enabled=True,
            consulting_lane_id="advisory",
            consulting_display_name="Chen Systems Advisory",
            consulting_aliases=("chatterguru",),
        ),
    )

    saved = save_workspace_profile(profile, tmp_path / "profile.yaml")
    assert saved.is_file()

    loaded = load_workspace_profile(tmp_path)
    assert loaded.source_kind == "profile_yaml"
    assert loaded.source_path == saved
    assert loaded.display_name == "Morgan Chen"
    assert loaded.business_name == "Chen Systems Advisory LLC"
    assert loaded.target_role_families == ("Staff Platform Engineer", "Principal Data Architect")
    assert loaded.domains == ("Distributed Systems", "Data Platforms", "Cloud Reliability")
    assert loaded.dealbreakers == ("24/7 primary on-call", "100% onsite outside home metro")
    assert loaded.geography.region_label == "Austin Metro"
    assert loaded.geography.home_zones == ("Austin", "Round Rock")
    assert loaded.geography.remote_preference == "remote_first"
    assert loaded.compensation.w2_min == 205000
    assert loaded.compensation.w2_target == 235000
    assert loaded.enabled_lanes == ("personal_career", "advisory")

    loc_map = loaded.to_career_preferences_locations()
    assert loc_map["very_short"] == ["Austin", "Round Rock"]
    assert loc_map["broad_region"] == ["Texas"]

    scoring_targets = loaded.to_scoring_targets()
    assert scoring_targets == {
        "w2_current_baseline": 190000,
        "w2_min": 205000,
        "w2_target": 235000,
        "consulting_hourly_current_baseline": 140,
        "consulting_hourly_min": 165,
        "consulting_hourly_target": 210,
    }


def test_config_profile_yaml_fallback_location(tmp_path):
    profile = WorkspaceProfile(display_name="Taylor Brooks")
    save_workspace_profile(profile, tmp_path / "config" / "profile.yaml")

    loaded = load_workspace_profile(tmp_path)
    assert loaded.source_kind == "profile_yaml"
    assert loaded.display_name == "Taylor Brooks"
    assert loaded.enabled_lanes == ("personal_career",)


def test_empty_workspace_returns_neutral_defaults_never_demo(tmp_path):
    profile = load_workspace_profile(tmp_path)
    assert profile == neutral_workspace_profile()
    assert profile.source_kind == "neutral_default"
    assert profile.source_path is None
    assert profile.display_name == ""
    assert profile.business_name == ""
    assert profile.domains == ()
    assert profile.target_role_families == ()
    assert profile.geography.home_zones == ()
    assert profile.geography.moderate_zones == ()
    assert profile.compensation.w2_baseline is None
    assert profile.compensation.w2_min is None
    assert profile.compensation.w2_target is None
    assert profile.to_scoring_targets() == {}
    assert profile.lanes.personal_enabled is True
    assert profile.lanes.consulting_enabled is False


def test_legacy_adapter_loads_demo_workspace():
    profile = load_workspace_profile(DEMO_WORKSPACE)
    assert profile.source_kind == "legacy"
    assert profile.display_name == "Jordan Alvarez"
    assert profile.business_name == "Alvarez Systems Consulting LLC"
    assert "Oakridge" in profile.geography.home_zones
    assert "Lakeview" in profile.geography.home_zones
    assert "Metro Center" in profile.geography.moderate_zones
    assert profile.compensation.w2_baseline == 180000
    assert profile.compensation.w2_min == 210000
    assert profile.compensation.w2_target == 245000
    assert profile.compensation.consulting_hourly_baseline == 135
    assert profile.compensation.consulting_hourly_min == 160
    assert profile.compensation.consulting_hourly_target == 220
    assert "Radar systems engineering" in profile.domains
    assert "Radar Algorithms / Phased Array" in profile.target_role_families
    assert profile.lanes.consulting_enabled is True
    assert "chatterguru" in profile.lanes.consulting_aliases


def test_legacy_adapter_does_not_leak_repo_defaults_on_minimal_workspace(tmp_path):
    (tmp_path / "PROFILE.md").write_text(
        "# Casey Rivera - Profile\n\n## Strongest Domains\n\n- Clinical informatics\n",
        encoding="utf-8",
    )
    profile = load_workspace_profile(tmp_path)
    assert profile.source_kind == "legacy"
    assert profile.display_name == "Casey Rivera"
    assert profile.domains == ("Clinical informatics",)
    assert profile.geography.home_zones == ()
    assert profile.compensation.w2_baseline is None
    assert profile.lanes.consulting_enabled is False


@pytest.mark.parametrize(
    "bad_payload,expected_msg",
    [
        ({}, "schema_version is required"),
        ({"schema_version": "2"}, "Unsupported schema_version"),
        ({"schema_version": "1", "unknown_field": 1}, "Unknown key"),
        ({"schema_version": "1", "display_name": 123}, "display_name must be a string"),
        ({"schema_version": "1", "domains": "not-a-list"}, "domains must be a list"),
        (
            {"schema_version": "1", "geography": {"remote_preference": "teleport"}},
            "remote_preference",
        ),
        (
            {"schema_version": "1", "geography": {"relocation_policy": "never_ever"}},
            "relocation_policy",
        ),
        (
            {"schema_version": "1", "compensation": {"currency": "US"}},
            "3-letter ISO",
        ),
        (
            {"schema_version": "1", "compensation": {"w2_min": True}},
            "non-negative integer",
        ),
        (
            {"schema_version": "1", "compensation": {"w2_min": -10}},
            "between 0",
        ),
        (
            {"schema_version": "1", "compensation": {"w2_min": 250000, "w2_target": 200000}},
            "w2_min cannot exceed",
        ),
        (
            {
                "schema_version": "1",
                "compensation": {"consulting_hourly_min": 200, "consulting_hourly_target": 150},
            },
            "consulting_hourly_min cannot exceed",
        ),
        (
            {
                "schema_version": "1",
                "lanes": {"personal_enabled": False, "consulting_enabled": False},
            },
            "At least one career lane",
        ),
        (
            {
                "schema_version": "1",
                "lanes": {"personal_lane_id": "same", "consulting_lane_id": "same"},
            },
            "must differ",
        ),
        (
            {"schema_version": "1", "lanes": {"consulting_lane_id": "Bad Lane!"}},
            "must match",
        ),
    ],
)
def test_validation_errors(bad_payload, expected_msg):
    with pytest.raises(WorkspaceProfileError, match=expected_msg):
        validate_workspace_profile_data(bad_payload)


def test_malformed_yaml_and_non_mapping_rejected(tmp_path):
    bad_file = tmp_path / "profile.yaml"
    bad_file.write_text("- not\n- a\n- mapping\n", encoding="utf-8")
    with pytest.raises(WorkspaceProfileError, match="YAML mapping"):
        load_profile_yaml(bad_file)

    bad_file.write_text("schema_version: [unterminated\n", encoding="utf-8")
    with pytest.raises(WorkspaceProfileError, match="Could not parse"):
        load_profile_yaml(bad_file)


def test_symlink_and_windows_reserved_filename_rejected(tmp_path, monkeypatch):
    profile = WorkspaceProfile(display_name="Alex Kim")

    with pytest.raises(WorkspaceProfileError, match="Windows reserved"):
        save_workspace_profile(profile, tmp_path / "CON.yaml")

    target = tmp_path / "profile.yaml"
    target.write_text("schema_version: '1'\n", encoding="utf-8")

    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == target:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    with pytest.raises(WorkspaceProfileError, match="symlink"):
        load_profile_yaml(target)

    with pytest.raises(WorkspaceProfileError, match="symlink"):
        save_workspace_profile(profile, target)
