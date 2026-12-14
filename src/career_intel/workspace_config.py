"""Config loaders the app uses for a workspace (Slice E1.2c wiring).

A workspace with a ``profile.yaml`` (for example one made by the setup
wizard) is scored from its profile on neutral defaults, with its own
``config/*.yaml`` files as overrides. Every other workspace loads exactly as
before, from its ``config/*.yaml`` files on the built-in defaults; removing
those built-in defaults is Slice E0.2's job.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .career_preferences import (
    MergedCareerPreferences,
    load_career_preferences_config,
    load_career_preferences_for_workspace,
)
from .discovery_relevance import (
    MergedRelevanceConfig,
    load_discovery_relevance_config,
    load_discovery_relevance_for_workspace,
)
from .score import load_scoring_config, load_scoring_config_for_workspace
from .workspace_profile import WorkspaceProfile, load_workspace_profile


def _profile_if_configured(root: Path) -> WorkspaceProfile | None:
    profile = load_workspace_profile(Path(root))
    return profile if profile.source_kind == "profile_yaml" else None


def workspace_scoring_config(root: Path) -> dict[str, Any]:
    profile = _profile_if_configured(root)
    if profile is not None:
        return load_scoring_config_for_workspace(Path(root), profile)
    return load_scoring_config(Path(root) / "config" / "scoring.yaml")


def workspace_career_preferences(root: Path) -> MergedCareerPreferences | dict[str, Any]:
    profile = _profile_if_configured(root)
    if profile is not None:
        return load_career_preferences_for_workspace(Path(root), profile)
    return load_career_preferences_config(Path(root) / "config" / "career_preferences.yaml")


def workspace_discovery_relevance(root: Path) -> MergedRelevanceConfig | dict[str, Any]:
    profile = _profile_if_configured(root)
    if profile is not None:
        return load_discovery_relevance_for_workspace(Path(root), profile)
    return load_discovery_relevance_config(Path(root) / "config" / "discovery_relevance.yaml")
