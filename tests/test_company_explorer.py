"""Tests for offline Discover Companies Explorer UI and watchlist writer (Slice E3.4)."""

from __future__ import annotations

import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from career_intel.company_directory import (
    DirectoryCompany,
    filter_directory_companies,
    load_all_directory_packs,
)
from career_intel.company_explorer import (
    CompanyExplorerError,
    add_directory_company_to_watchlist,
    company_matches_workspace_region,
    existing_watchlist_keys,
)
from career_intel.company_sources import (
    load_company_career_source_registry,
    validate_company_source_registry,
)
from career_intel.starter_packs import initialize_workspace_from_pack
from career_intel.workspace_profile import GeographyProfile, WorkspaceProfile

APP_TEST_TIMEOUT_SECONDS = 30


def _discover_app(root_str: str) -> None:
    from pathlib import Path

    from career_intel.ui.pages.discover_companies import render_discover_companies_page

    render_discover_companies_page(Path(root_str))


def test_company_matches_workspace_region_for_austin_and_remote_only():
    packs = load_all_directory_packs()
    cloudflare = filter_directory_companies(packs, text_query="Cloudflare")[0]
    tailscale = filter_directory_companies(packs, text_query="Tailscale")[0]
    mit_ll = filter_directory_companies(packs, text_query="MIT Lincoln")[0]

    austin_profile = WorkspaceProfile(
        display_name="Devon Park",
        geography=GeographyProfile(
            region_label="Austin Metro",
            home_zones=("Austin",),
            target_states=("TX",),
            remote_preference="remote_first",
        ),
        source_kind="profile_yaml",
    )
    assert company_matches_workspace_region(cloudflare, austin_profile) is True
    assert company_matches_workspace_region(tailscale, austin_profile) is True
    assert company_matches_workspace_region(mit_ll, austin_profile) is False

    remote_only = WorkspaceProfile(
        display_name="Taylor Brooks",
        geography=GeographyProfile(
            region_label="Remote US",
            remote_preference="remote_only",
        ),
        source_kind="profile_yaml",
    )
    assert company_matches_workspace_region(tailscale, remote_only) is True
    assert company_matches_workspace_region(cloudflare, remote_only) is False


def test_add_directory_company_to_watchlist_confirmation_validation_and_dedupe(
    tmp_path, monkeypatch
):
    ws = tmp_path / "ws"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    registry_path = ws / "config" / "company_career_sources.yaml"
    before_bytes = registry_path.read_bytes()

    packs = load_all_directory_packs()
    fervo = filter_directory_companies(packs, text_query="Fervo")[0]

    with pytest.raises(CompanyExplorerError, match="Confirm before adding"):
        add_directory_company_to_watchlist(ws, fervo, confirmed=False)
    assert registry_path.read_bytes() == before_bytes

    result = add_directory_company_to_watchlist(ws, fervo, confirmed=True)
    assert result.canonical_company_name == "Fervo Energy"
    assert result.total_companies == 3

    registry = load_company_career_source_registry(registry_path)
    validation = validate_company_source_registry(registry)
    assert validation.error_count == 0
    added = next(c for c in registry.companies if c.canonical_company_name == "Fervo Energy")
    assert added.source_policy_status == "needs_review"
    assert added.enabled is False

    with pytest.raises(CompanyExplorerError, match="already on your watchlist"):
        add_directory_company_to_watchlist(ws, fervo, confirmed=True)

    # Symlink registry refusal
    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == registry_path:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    other = filter_directory_companies(packs, text_query="Linear")[0]
    with pytest.raises(CompanyExplorerError, match="symlinked"):
        add_directory_company_to_watchlist(ws, other, confirmed=True)


def test_apptest_discover_companies_offline_filter_and_confirmed_add(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Discover Companies must never access the network.")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    ws = tmp_path / "fresh_ws"
    ws.mkdir()

    app = AppTest.from_function(_discover_app, args=(str(ws),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert int(metrics["Curated employers"]) >= 36
    assert metrics["On your watchlist"] == "0"

    # Filter offline by keyword "tokamak"
    app.text_input(key="discover_companies_query").input("tokamak").run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    table = app.dataframe[0].value
    assert set(table["Company"]) == {"Commonwealth Fusion Systems"}

    # Without confirmation the add button is disabled and nothing is written.
    assert app.button(key="discover_companies_add_button").disabled
    assert not (ws / "config" / "company_career_sources.yaml").exists()

    # Confirm and add Commonwealth Fusion Systems.
    app.checkbox(key="discover_companies_confirm_add_commonwealth_fusion_systems").check().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    app.button(key="discover_companies_add_button").click().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    assert any("Added Commonwealth Fusion Systems" in msg.value for msg in app.success)
    # The page refreshes, so the counts already include the new entry.
    assert {m.label: m.value for m in app.metric}["On your watchlist"] == "1"

    names, _ = existing_watchlist_keys(ws)
    assert "commonwealth fusion systems" in names

    registry = load_company_career_source_registry(
        ws / "config" / "company_career_sources.yaml"
    )
    assert validate_company_source_registry(registry).error_count == 0


def test_discover_companies_page_is_isolated_from_app_shell():
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import career_intel.ui.pages.discover_companies; "
                "assert 'career_intel.ui.app' not in sys.modules"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _owner_style_registry(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    registry = ws / "config" / "company_career_sources.yaml"
    registry.write_text(
        """# My tracked employers. Keep this comment.
schema_version: "1"

companies:
  # Primary target
  - canonical_company_name: Example Systems
    aliases: []
    official_careers_url: https://careers.example.com/
    careers_domain: careers.example.com
    discovery_provider: unknown
    application_ats_provider: unknown
    provider_evidence_url: ""
    discovery_mode: public_career_page
    source_identifier: ""
    source_policy_status: needs_review
    source_policy_notes: "A long note that a full YAML rewrite would wrap or re-quote, so it must stay exactly as typed."
    source_policy_reviewed_at: ""
    priority: high
    enabled: false
    location_filters: []
    domain_filters: []
    notes: ""
""",
        encoding="utf-8",
    )
    return ws


def test_watchlist_add_appends_and_keeps_the_users_comments_and_layout(tmp_path):
    ws = _owner_style_registry(tmp_path)
    registry = ws / "config" / "company_career_sources.yaml"
    before = registry.read_text(encoding="utf-8")
    company = filter_directory_companies(load_all_directory_packs(), text_query="Cloudflare")[0]

    add_directory_company_to_watchlist(ws, company, confirmed=True)

    after = registry.read_text(encoding="utf-8")
    assert after.startswith(before)
    assert "canonical_company_name: Cloudflare" in after[len(before):]
    parsed = load_company_career_source_registry(registry)
    assert [c.canonical_company_name for c in parsed.companies] == ["Example Systems", "Cloudflare"]


def test_existing_registry_problems_do_not_block_an_addition(tmp_path):
    ws = _owner_style_registry(tmp_path)
    registry = ws / "config" / "company_career_sources.yaml"
    # A pre-existing error in the user's own entry (structured mode without approval).
    registry.write_text(
        registry.read_text(encoding="utf-8").replace(
            "discovery_mode: public_career_page", "discovery_mode: structured_api"
        ),
        encoding="utf-8",
    )
    assert validate_company_source_registry(
        load_company_career_source_registry(registry)
    ).error_count > 0
    company = filter_directory_companies(load_all_directory_packs(), text_query="Cloudflare")[0]

    result = add_directory_company_to_watchlist(ws, company, confirmed=True)
    assert result.total_companies == 2


def _board_company(name: str, token: str) -> DirectoryCompany:
    return DirectoryCompany(
        pack_id="custom_detected",
        canonical_company_name=name,
        official_careers_url=f"https://boards.greenhouse.io/{token}",
        careers_domain="boards.greenhouse.io",
        mission_summary="Synthetic test employer.",
        size_band="",
        remote_posture="hybrid",
        hub_metros=("Remote / Unspecified",),
        industry_tags=(),
        discovery_provider="greenhouse",
        source_identifier=token,
    )


def test_companies_sharing_an_ats_host_are_told_apart_by_board(tmp_path):
    ws = tmp_path / "ws_ats"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)

    first = add_directory_company_to_watchlist(
        ws, _board_company("Alphaco Labs", "alphacolabs"), confirmed=True,
        origin_note="Added from detected careers URL https://alphaco.example/careers",
    )
    second = add_directory_company_to_watchlist(
        ws, _board_company("Betaco Systems", "betacosystems"), confirmed=True
    )
    assert second.total_companies == first.total_companies + 1

    # The shared provider host never counts as an employer domain.
    _, domains = existing_watchlist_keys(ws)
    assert "boards.greenhouse.io" not in domains

    # The same board under another name is still a duplicate.
    with pytest.raises(CompanyExplorerError, match="already on your watchlist"):
        add_directory_company_to_watchlist(
            ws, _board_company("Betaco Renamed", "BetacoSystems"), confirmed=True
        )

    registry = load_company_career_source_registry(ws / "config" / "company_career_sources.yaml")
    by_name = {entry.canonical_company_name: entry for entry in registry.companies}
    assert by_name["Alphaco Labs"].source_policy_notes.startswith(
        "Added from detected careers URL https://alphaco.example/careers; verify live URL"
    )
    assert by_name["Betaco Systems"].source_policy_notes.startswith(
        "Drafted from curated directory pack 'custom_detected'"
    )
    assert validate_company_source_registry(registry).error_count == 0
