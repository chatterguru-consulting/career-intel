"""Tests for multi-workspace discovery, session isolation, and Streamlit sidebar switcher (Slice E1.3b)."""

from __future__ import annotations

from pathlib import Path

import pytest

from career_intel.starter_packs import initialize_workspace_from_pack
from career_intel.workspace_profile import GeographyProfile, WorkspaceProfile, save_workspace_profile
from career_intel.workspaces import (
    SWITCHER_PRESERVED_SESSION_KEYS,
    clear_workspace_session_state,
    discover_workspaces,
    is_workspace_directory,
)

APP_TEST_TIMEOUT_SECONDS = 30


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _switcher_app(base_dir_str: str) -> None:
    from pathlib import Path

    import streamlit as st

    from career_intel.dashboard import load_dashboard
    from career_intel.ui.workspace_switcher import (
        render_no_workspace_onboarding,
        render_sidebar_workspace_switcher,
    )

    base_dir = Path(base_dir_str)
    with st.sidebar:
        active_root, _ = render_sidebar_workspace_switcher(
            default_root=base_dir,
            workspaces_dir=base_dir,
        )
    if active_root is None:
        render_no_workspace_onboarding(base_dir)
        return

    model = load_dashboard(active_root)
    st.subheader(f"Active: {active_root.name}")
    for row in model.opportunities:
        st.write(f"OPP: {row.title}")
    st.write(f"HAS_STALE_NOTE: {'workspace_scoped_note' in st.session_state}")


def test_discover_workspaces_is_read_only_and_skips_non_workspaces_and_symlinks(
    tmp_path, monkeypatch
):
    base = tmp_path / "workspaces"
    base.mkdir()

    ws_a = base / "alpha_ws"
    ws_a.mkdir()
    save_workspace_profile(
        WorkspaceProfile(
            display_name="Morgan Chen",
            geography=GeographyProfile(region_label="Austin Metro"),
        ),
        ws_a / "profile.yaml",
    )

    ws_b = base / "beta_ws"
    ws_b.mkdir()
    (ws_b / "PROFILE.md").write_text("# Taylor Brooks - Profile\n", encoding="utf-8")

    (base / "random_notes").mkdir()
    (base / ".hidden_ws").mkdir()
    (base / ".hidden_ws" / "PROFILE.md").write_text("# Hidden\n", encoding="utf-8")

    sneaky_link = base / "symlink_ws"
    sneaky_link.mkdir()
    (sneaky_link / "PROFILE.md").write_text("# Linked\n", encoding="utf-8")

    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == sneaky_link:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    before = _snapshot(tmp_path)
    entries = discover_workspaces(base)
    assert _snapshot(tmp_path) == before

    assert [e.workspace_id for e in entries] == ["alpha_ws", "beta_ws"]
    assert entries[0].region_label == "Austin Metro"
    assert "Austin Metro" in entries[0].label
    assert is_workspace_directory(ws_a) is True
    assert is_workspace_directory(base / "random_notes") is False


def test_clear_workspace_session_state_isolates_workspace_keys():
    state = {
        "career_intel_workspaces_dir": "/tmp/ws",
        "career_intel_active_workspace": "/tmp/ws/one",
        "career_intel_workspace_selector": "/tmp/ws/one",
        "career_intel_nav_page": "Overview",
        "preview_geography_123": "local_remote",
        "selected_candidate_id": "cand-1",
        "resume_draft_note": "private note",
    }
    removed = clear_workspace_session_state(state, keep_keys=SWITCHER_PRESERVED_SESSION_KEYS)
    assert removed == (
        "preview_geography_123",
        "resume_draft_note",
        "selected_candidate_id",
    )
    assert set(state.keys()) == set(SWITCHER_PRESERVED_SESSION_KEYS)


def test_apptest_switching_two_fake_workspaces_leaks_zero_state_and_writes_nothing(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    base = tmp_path / "workspaces"
    ws_sw = base / "01_software"
    ws_hc = base / "02_healthcare"
    initialize_workspace_from_pack("software_data", ws_sw, confirmed=True)
    initialize_workspace_from_pack("healthcare_clinical", ws_hc, confirmed=True)

    before = _snapshot(base)

    app = AppTest.from_function(_switcher_app, args=(str(base),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception

    # First workspace selected deterministically (Devon Park — 01_software).
    body_text_1 = "\n".join(m.value for m in app.markdown)
    assert "OPP: Staff Distributed Platform Engineer" in body_text_1
    assert "Director of Clinical Operations & Informatics" not in body_text_1

    # Inject a workspace-scoped session_state key and switch to the healthcare workspace.
    app.session_state["workspace_scoped_note"] = "should_not_leak_to_workspace_2"
    selector = app.sidebar.selectbox(key="career_intel_workspace_selector")
    selector.select_index(1).run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert not app.exception
    body_text_2 = "\n".join(m.value for m in app.markdown)
    assert "OPP: Director of Clinical Operations & Informatics" in body_text_2
    assert "Staff Distributed Platform Engineer" not in body_text_2
    assert "HAS_STALE_NOTE: False" in body_text_2
    assert "workspace_scoped_note" not in app.session_state

    # Verify switching performed zero disk writes.
    assert _snapshot(base) == before


def test_apptest_empty_workspaces_dir_shows_onboarding_and_writes_nothing(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    empty_dir = tmp_path / "empty_workspaces"
    empty_dir.mkdir()
    before = _snapshot(tmp_path)

    app = AppTest.from_function(_switcher_app, args=(str(empty_dir),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    assert any("Welcome to Career Intel" in t.value for t in app.title)
    assert any("No workspace found" in s.value for s in app.subheader)
    assert any("Software & Data Engineering" in m.value for m in app.markdown)
    assert _snapshot(tmp_path) == before
