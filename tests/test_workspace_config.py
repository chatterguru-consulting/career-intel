"""The app's config loaders: profile-driven only for workspaces with profile.yaml."""

from __future__ import annotations

import shutil
from pathlib import Path

from career_intel.career_preferences import load_career_preferences_config
from career_intel.score import DEFAULT_CONFIG, load_scoring_config
from career_intel.setup_wizard import SetupWizardInput, apply_setup_wizard
from career_intel.workspace_config import (
    workspace_career_preferences,
    workspace_discovery_relevance,
    workspace_scoring_config,
)

DEMO_WORKSPACE = Path(__file__).resolve().parents[1] / "examples" / "demo_workspace"


def test_workspace_without_profile_yaml_loads_exactly_as_before(tmp_path):
    root = tmp_path / "demo"
    shutil.copytree(DEMO_WORKSPACE, root)
    assert not (root / "profile.yaml").exists()

    assert workspace_scoring_config(root) == load_scoring_config(root / "config" / "scoring.yaml")
    assert dict(workspace_career_preferences(root)) == dict(
        load_career_preferences_config(root / "config" / "career_preferences.yaml")
    )


def test_wizard_workspace_is_scored_from_its_profile_not_built_in_defaults(tmp_path):
    root = tmp_path / "alex"
    apply_setup_wizard(
        root,
        SetupWizardInput(
            display_name="Alex Rivera",
            starter_pack_id="software_data",
            target_role_families=("Staff Platform Engineer",),
            domains=("Kubernetes", "PostgreSQL"),
            region_preset_id="austin_tx",
        ),
        confirmed=True,
    )
    assert (root / "profile.yaml").is_file()

    preferences = workspace_career_preferences(root)
    assert preferences["locations"]["very_short"] == ["Austin"]

    # Before this wiring the built-in single-user defaults filled every gap:
    # preferred companies, strategic categories, radar/RF discovery domains
    # and a clearance weight were applied to a stranger's job search.
    scoring = workspace_scoring_config(root)
    built_in_companies = {str(c).casefold() for c in DEFAULT_CONFIG["preferred_companies"]}
    assert not built_in_companies & {str(c).casefold() for c in scoring["preferred_companies"]}
    built_in_places = {
        str(term).casefold() for term in DEFAULT_CONFIG["location_keywords"]
    } - {"remote"}
    assert not built_in_places & {str(t).casefold() for t in scoring["location_keywords"]}

    relevance = workspace_discovery_relevance(root)
    assert "radar" not in relevance["domain_groups"]
    assert "kubernetes" in relevance["domain_groups"]
    assert relevance["weights"]["clearance_alignment"] == 0
