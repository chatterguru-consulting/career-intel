"""Shared test setup: point built-in defaults at the fictional demo workspace.

Product code falls back to the repository's own `config/` files when a caller
gives no workspace, and to empty defaults when those files are absent. Tests
must not depend on the owner's private files, so every test sees the demo
workspace's evidence catalog and resume angles as the defaults instead.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from career_intel import qualification_evidence, resume_tailoring

DEMO_CONFIG = Path(__file__).resolve().parents[1] / "examples" / "demo_workspace" / "config"


@pytest.fixture(autouse=True)
def _demo_workspace_defaults(monkeypatch):
    monkeypatch.setattr(
        qualification_evidence,
        "_DEFAULT_CATALOG",
        qualification_evidence.load_qualification_evidence_catalog(
            DEMO_CONFIG / "qualification_evidence.yaml"
        ),
    )
    monkeypatch.setattr(
        resume_tailoring,
        "_DEFAULT_ANGLE_CONFIG_CACHE",
        resume_tailoring.load_resume_angle_config(DEMO_CONFIG / "resume_angles.yaml"),
    )
