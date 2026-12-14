"""Unit and Streamlit AppTest suite for the 5-minute Setup Wizard (Slice E2.2)."""

from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from career_intel.career_preferences import load_career_preferences_config
from career_intel.dashboard import load_dashboard
from career_intel.report import build_report
from career_intel.score import load_scoring_config
from career_intel.setup_wizard import (
    SetupWizardError,
    SetupWizardInput,
    apply_setup_wizard,
    build_wizard_preview,
    parse_comma_or_line_list,
)
from career_intel.workspace_profile import load_workspace_profile

APP_TEST_TIMEOUT_SECONDS = 30


def _wizard_app(dest_str: str) -> None:
    from pathlib import Path

    from career_intel.ui.pages.setup_wizard import _render_setup_wizard

    _render_setup_wizard(Path(dest_str))


def test_parse_comma_or_line_list_deduplicates_preserving_order():
    assert parse_comma_or_line_list("Python, Go; python\nSQL,  ") == (
        "Python",
        "Go",
        "SQL",
    )


def test_wizard_preview_validation_and_confirmation_gate(tmp_path, monkeypatch):
    with pytest.raises(SetupWizardError, match="Enter your name"):
        build_wizard_preview(SetupWizardInput(display_name=""))

    with pytest.raises(SetupWizardError, match="w2_min cannot exceed"):
        build_wizard_preview(
            SetupWizardInput(
                display_name="Morgan Chen",
                w2_min=260_000,
                w2_target=210_000,
            )
        )

    valid_input = SetupWizardInput(
        display_name="Morgan Chen",
        starter_pack_id="software_data",
        target_role_families=("Staff Platform Engineer",),
        domains=("Python", "PostgreSQL", "Kubernetes"),
        region_preset_id="austin_tx",
        remote_preference="remote_first",
        w2_baseline=180_000,
        w2_min=195_000,
        w2_target=230_000,
        dealbreakers=("24/7 primary on-call rotation",),
        consulting_enabled=True,
        business_name="Chen Systems Advisory LLC",
        consulting_hourly_min=160,
        consulting_hourly_target=210,
    )
    preview = build_wizard_preview(valid_input)
    assert preview.profile.display_name == "Morgan Chen"
    assert preview.profile.geography.home_zones == ("Austin",)
    assert "Travel over 15%" in preview.profile.dealbreakers
    assert preview.profile.lanes.consulting_enabled is True

    dest = tmp_path / "ws_unconfirmed"
    with pytest.raises(SetupWizardError, match="Explicit confirmation"):
        apply_setup_wizard(dest, valid_input, confirmed=False)
    assert not dest.exists()

    with pytest.raises(SetupWizardError, match="Windows reserved"):
        apply_setup_wizard(tmp_path / "CON", valid_input, confirmed=True)

    symlink_dest = tmp_path / "symlink_dest"
    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == symlink_dest:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    with pytest.raises(SetupWizardError, match="symlink"):
        apply_setup_wizard(symlink_dest, valid_input, confirmed=True)


def test_apptest_wizard_completes_end_to_end_and_ranks_opportunities(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    unrelated_sibling = tmp_path / "keep_me.txt"
    unrelated_sibling.write_text("unrelated file must stay intact", encoding="utf-8")
    dest = tmp_path / "morgan_workspace"

    app = AppTest.from_function(_wizard_app, args=(str(dest),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception

    # Step 1: Goals & seniority
    app.text_input(key="wizard_display_name").input("Morgan Chen")
    app.text_input(key="wizard_roles").input("Staff Platform Engineer, Principal Data Architect")
    app.text_input(key="wizard_domains").input("Python, PostgreSQL, Kubernetes, Distributed Systems")

    # Step 2: Location preset (Austin TX is index 1)
    app.selectbox(key="wizard_region_preset").select_index(1)

    # Step 3: Compensation floor & target
    app.number_input(key="wizard_w2_baseline").set_value(180_000)
    app.number_input(key="wizard_w2_min").set_value(195_000)
    app.number_input(key="wizard_w2_target").set_value(230_000)

    # Step 4: Dealbreakers
    app.text_input(key="wizard_dealbreakers_custom").input("No equity-only roles")

    # Step 5: Enable consulting lane and run to render consulting fields
    app.checkbox(key="wizard_consulting_enabled").check().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    app.text_input(key="wizard_business_name").input("Chen Systems Advisory LLC")
    app.number_input(key="wizard_consulting_min").set_value(160)
    app.number_input(key="wizard_consulting_target").set_value(210)
    app.run(timeout=APP_TEST_TIMEOUT_SECONDS)

    # Clicking Save before confirmation must fail cleanly and write nothing.
    app.button(key="wizard_save_button").click().run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert any("Explicit confirmation" in err.value for err in app.error)
    assert not dest.exists()

    # Check confirmation box and click Save.
    app.checkbox(key="wizard_confirm_save").check()
    app.button(key="wizard_save_button").click().run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert not app.exception
    assert any("Saved workspace for Morgan Chen" in msg.value for msg in app.success)

    # Verify unrelated sibling file was untouched.
    assert unrelated_sibling.read_text(encoding="utf-8") == "unrelated file must stay intact"

    # Verify written workspace validates cleanly and immediately ranks demo opportunities.
    loaded_profile = load_workspace_profile(dest)
    assert loaded_profile.source_kind == "profile_yaml"
    assert loaded_profile.display_name == "Morgan Chen"
    assert loaded_profile.business_name == "Chen Systems Advisory LLC"
    assert loaded_profile.geography.home_zones == ("Austin",)
    assert loaded_profile.compensation.w2_min == 195_000
    assert loaded_profile.compensation.w2_target == 230_000
    assert loaded_profile.lanes.consulting_enabled is True

    scoring = load_scoring_config(dest / "config" / "scoring.yaml")
    assert scoring["targets"]["w2_min"] == 195_000
    assert scoring["targets"]["w2_target"] == 230_000

    prefs = load_career_preferences_config(dest / "config" / "career_preferences.yaml")
    assert "Austin" in prefs["locations"]["very_short"]

    dashboard = load_dashboard(dest)
    assert dashboard.opportunity_count == 1
    assert dashboard.opportunities[0].title == "Staff Distributed Platform Engineer"

    report = build_report(root=dest, week="2026-W32", generated_date=date(2026, 8, 8))
    assert "Staff Distributed Platform Engineer" in report


def test_setup_wizard_page_module_is_isolated_from_app_shell():
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import career_intel.ui.pages.setup_wizard; "
                "assert 'career_intel.ui.app' not in sys.modules"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _wizard_page_app(base_str: str) -> None:
    from pathlib import Path

    from career_intel.ui.pages.setup_wizard import render_setup_wizard_page

    render_setup_wizard_page(Path(base_str))


def _switcher_app(root_str: str) -> None:
    from pathlib import Path

    import streamlit as st

    from career_intel.ui.workspace_switcher import render_sidebar_workspace_switcher

    _, entries = render_sidebar_workspace_switcher(default_root=Path(root_str))
    for entry in entries:
        st.write(f"WS: {entry.path.name}")


def test_new_workspaces_base_prefers_workspaces_dir(tmp_path):
    from career_intel.workspaces import new_workspaces_base

    assert new_workspaces_base(tmp_path, tmp_path / "elsewhere") == tmp_path / "elsewhere"
    assert new_workspaces_base(tmp_path) == tmp_path / "workspaces"


def test_wizard_page_refuses_a_folder_that_already_holds_files(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    existing = tmp_path / "my-job-search"
    existing.mkdir()
    (existing / "PROFILE.md").write_text("existing workspace", encoding="utf-8")

    app = AppTest.from_function(_wizard_page_app, args=(str(tmp_path),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    assert any("never overwrites" in w.value for w in app.warning)
    assert not [t for t in app.text_input if t.key == "wizard_display_name"]

    app.text_input(key="wizard_workspace_name").input("../escape").run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not [t for t in app.text_input if t.key == "wizard_display_name"]

    app.text_input(key="wizard_workspace_name").input("fresh-search").run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert [t for t in app.text_input if t.key == "wizard_display_name"]
    assert (existing / "PROFILE.md").read_text(encoding="utf-8") == "existing workspace"
    assert not (tmp_path / "fresh-search").exists()


def test_switcher_lists_wizard_workspaces_under_root(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config" / "scoring.yaml").write_text("targets: {}\n", encoding="utf-8")
    created = root / "workspaces" / "fresh-search"
    created.mkdir(parents=True)
    (created / "profile.yaml").write_text(
        'schema_version: "1"\ndisplay_name: Fresh Search\n', encoding="utf-8"
    )

    app = AppTest.from_function(_switcher_app, args=(str(root),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    names = {m.value for m in app.markdown}
    assert "WS: app" in names
    assert "WS: fresh-search" in names


def test_app_navigation_offers_setup_page():
    source = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "src" / "career_intel" / "ui" / "app.py"
    ).read_text(encoding="utf-8")
    assert '"Set Up Workspace"' in source
    assert "render_setup_wizard_page(new_workspaces_base(root, workspaces_dir))" in source
