"""Tests for the read-only Companies and Source Coverage workspace."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import urllib.request
from datetime import date
from pathlib import Path

import pytest

from career_intel.company_coverage import (
    filter_company_coverage,
    load_company_coverage_workspace,
    safe_official_careers_url,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_TEST_TIMEOUT_SECONDS = 15


def _write_fake_configs(root: Path) -> None:
    config_dir = root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "target_companies.yaml").write_text(
        """
target_companies:
  radar_specialists:
    - Alpha Radar Systems
    - Beta Defense Corp
    - Beta Avionics Unit
    - Gamma Manual Labs
    - Delta Disabled Co
    - Epsilon Uncovered Inc
aliases:
  Alpha Radar Systems:
    - Alpha Radar
  Epsilon Uncovered Inc:
    - Epsilon Inc
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (config_dir / "company_career_sources.yaml").write_text(
        """
schema_version: "1"
companies:
  - canonical_company_name: Alpha Radar Systems
    aliases: [ARS]
    official_careers_url: https://careers.alpha.example/jobs
    careers_domain: careers.alpha.example
    discovery_provider: greenhouse
    application_ats_provider: greenhouse
    provider_evidence_url: https://job-boards.greenhouse.io/alpharadar
    discovery_mode: structured_api
    source_identifier: alpharadar
    source_policy_status: approved_structured_public
    source_policy_reviewed_at: 2026-07-20
    priority: critical
    enabled: true
    location_filters: [Remote, Maryland]
    domain_filters: [radar, RF]
  - canonical_company_name: Beta Defense Corp
    aliases: [Beta Corp]
    official_careers_url: https://careers.beta.example/global
    careers_domain: careers.beta.example
    discovery_provider: unknown
    application_ats_provider: unknown
    discovery_mode: public_career_page
    source_policy_status: needs_review
    source_policy_reviewed_at: 2025-01-01
    priority: high
    enabled: true
    location_filters: [Virginia]
    domain_filters: [systems engineering]
  - canonical_company_name: Beta Avionics Unit
    aliases: []
    official_careers_url: https://careers.beta.example/avionics
    careers_domain: careers.beta.example
    discovery_provider: unknown
    application_ats_provider: unknown
    discovery_mode: public_career_page
    source_policy_status: needs_review
    source_policy_reviewed_at: 2026-07-01
    priority: medium
    enabled: true
    parent_company: Beta Defense Corp
    shared_source_with: Beta Defense Corp
    notes: Business unit sharing parent careers source.
  - canonical_company_name: Gamma Manual Labs
    aliases: []
    official_careers_url: https://jobs.gamma.example
    careers_domain: jobs.gamma.example
    discovery_provider: custom
    application_ats_provider: custom
    provider_evidence_url: https://jobs.gamma.example/openings
    discovery_mode: manual_only
    source_policy_status: manual_only
    source_policy_reviewed_at: 2026-07-10
    priority: watch
    enabled: true
  - canonical_company_name: Delta Disabled Co
    aliases: []
    official_careers_url: https://careers.delta.example
    careers_domain: careers.delta.example
    discovery_provider: unknown
    application_ats_provider: unknown
    discovery_mode: unknown
    source_policy_status: disabled
    priority: watch
    enabled: false
""".strip()
        + "\n",
        encoding="utf-8",
    )


def test_registry_state_mapping_counts_order_and_relationships(tmp_path):
    _write_fake_configs(tmp_path)
    workspace = load_company_coverage_workspace(tmp_path, today=date(2026, 8, 8))

    assert workspace.registry_available is True
    assert workspace.target_config_available is True
    assert workspace.summary.total_targets == 6
    assert workspace.summary.matched_targets == 5
    assert workspace.summary.uncovered_targets == 1
    assert workspace.summary.registry_entries == 5
    assert workspace.summary.automation_ready_count == 1
    assert workspace.summary.manual_only_count == 1
    assert workspace.summary.needs_review_count == 2
    assert workspace.summary.disabled_count == 1
    assert workspace.summary.validation_error_count == 0

    ordered_names = [row.company for row in workspace.rows]
    assert ordered_names == [
        "Alpha Radar Systems",
        "Gamma Manual Labs",
        "Beta Defense Corp",
        "Beta Avionics Unit",
        "Delta Disabled Co",
        "Epsilon Uncovered Inc",
    ]

    by_name = {row.company: row for row in workspace.rows}
    alpha = by_name["Alpha Radar Systems"]
    assert alpha.readiness == "automation_ready"
    assert alpha.aliases == ("ARS", "Alpha Radar")
    assert alpha.review_freshness == "fresh"
    assert alpha.location_hints == ("Remote", "Maryland")
    assert alpha.domain_hints == ("radar", "RF")

    beta_unit = by_name["Beta Avionics Unit"]
    assert beta_unit.relationship == (
        "Parent: Beta Defense Corp | Shared source: Beta Defense Corp"
    )
    beta_parent = by_name["Beta Defense Corp"]
    assert beta_parent.relationship == "Shared domain with: Beta Avionics Unit"
    assert beta_parent.review_freshness == "stale"

    uncovered = by_name["Epsilon Uncovered Inc"]
    assert uncovered.readiness == "uncovered_target"
    assert uncovered.scan_priority == "unlisted"
    assert uncovered.aliases == ("Epsilon Inc",)
    assert "no registry entry" in uncovered.gap_reason.casefold()


def test_deterministic_filters_by_readiness_provider_priority_and_search(tmp_path):
    _write_fake_configs(tmp_path)
    workspace = load_company_coverage_workspace(tmp_path, today=date(2026, 8, 8))

    ready = filter_company_coverage(workspace.rows, readiness=("automation_ready",))
    assert [row.company for row in ready] == ["Alpha Radar Systems"]

    by_provider = filter_company_coverage(workspace.rows, providers=("custom",))
    assert [row.company for row in by_provider] == ["Gamma Manual Labs"]

    by_priority = filter_company_coverage(
        workspace.rows, priorities=("high", "critical")
    )
    assert [row.company for row in by_priority] == [
        "Alpha Radar Systems",
        "Beta Defense Corp",
    ]

    by_search = filter_company_coverage(workspace.rows, search_query="avionics")
    assert [row.company for row in by_search] == [
        "Beta Defense Corp",
        "Beta Avionics Unit",
    ]

    by_alias = filter_company_coverage(workspace.rows, search_query="Epsilon Inc")
    assert [row.company for row in by_alias] == ["Epsilon Uncovered Inc"]


def test_safe_links_and_validation_error_downgrade(tmp_path):
    assert safe_official_careers_url("https://careers.example.com/jobs") == (
        "https://careers.example.com/jobs"
    )
    assert safe_official_careers_url("https://www.linkedin.com/jobs/view/1") == ""
    assert safe_official_careers_url("https://user:pass@careers.example.com/jobs") == ""
    assert safe_official_careers_url("https://careers.example.com/jobs#frag") == ""
    assert safe_official_careers_url("javascript:alert(1)") == ""

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "target_companies.yaml").write_text(
        "target_companies:\n  defense: [Broken Approved Co]\n",
        encoding="utf-8",
    )
    (config_dir / "company_career_sources.yaml").write_text(
        """
schema_version: "1"
companies:
  - canonical_company_name: Broken Approved Co
    official_careers_url: https://www.linkedin.com/company/broken/jobs
    careers_domain: www.linkedin.com
    discovery_provider: greenhouse
    application_ats_provider: greenhouse
    provider_evidence_url: https://job-boards.greenhouse.io/broken
    discovery_mode: structured_api
    source_identifier: broken
    source_policy_status: approved_structured_public
    source_policy_reviewed_at: 2026-07-20
    priority: high
    enabled: true
""".strip()
        + "\n",
        encoding="utf-8",
    )

    workspace = load_company_coverage_workspace(tmp_path, today=date(2026, 8, 8))
    row = workspace.rows[0]
    assert row.readiness == "needs_review"
    assert row.official_careers_url == ""
    assert workspace.summary.automation_ready_count == 0
    assert workspace.summary.validation_error_count >= 1
    assert "Aggregator URLs" in row.gap_reason


def test_malformed_registry_and_private_notes_boundary(tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "target_companies.yaml").write_text(
        "target_companies:\n  defense: [Public Target Co]\n",
        encoding="utf-8",
    )
    (config_dir / "company_career_sources.yaml").write_text(
        "schema_version: '1'\ncompanies: [unclosed\n",
        encoding="utf-8",
    )
    private_dir = tmp_path / "data" / "profile" / "company_lists"
    private_dir.mkdir(parents=True)
    (private_dir / "target_companies.md").write_text(
        "- Secret Private Company - note: never expose\n",
        encoding="utf-8",
    )

    workspace = load_company_coverage_workspace(tmp_path, today=date(2026, 8, 8))
    assert workspace.registry_available is False
    assert any(notice.severity == "error" for notice in workspace.notices)
    assert [row.company for row in workspace.rows] == ["Public Target Co"]
    assert all("Secret Private" not in row.company for row in workspace.rows)


def test_committed_repository_coverage_loads_cleanly():
    if not (REPO_ROOT / "config" / "company_career_sources.yaml").is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    workspace = load_company_coverage_workspace(REPO_ROOT, today=date(2026, 8, 8))
    assert workspace.registry_available is True
    assert workspace.target_config_available is True
    assert workspace.summary.validation_error_count == 0
    assert workspace.summary.automation_ready_count >= 18
    assert workspace.summary.total_targets > 0


def test_companies_page_apptest_is_read_only_no_network_and_filters(
    tmp_path, monkeypatch
):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    _write_fake_configs(tmp_path)
    before_files = sorted(
        (str(path.relative_to(tmp_path)), path.read_bytes())
        for path in tmp_path.rglob("*")
        if path.is_file()
    )

    def forbid_network(*args, **kwargs):
        raise AssertionError("Companies & Source Coverage must not access the network.")

    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)

    def render_page(root_text: str):
        from datetime import date as _date
        from pathlib import Path as _Path

        from career_intel.ui.pages.companies import _render_companies_coverage

        _render_companies_coverage(_Path(root_text), today=_date(2026, 8, 8))

    app = AppTest.from_function(render_page, args=(str(tmp_path),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )

    assert not app.exception
    assert len(app.button) == 0
    assert any(
        "Scan priority controls deterministic scan order only" in item.value
        for item in app.info
    )
    metrics = {item.label: item.value for item in app.metric}
    assert metrics["Target companies"] == "6"
    assert metrics["Automated sources"] == "1"
    assert metrics["Uncovered targets"] == "1"

    table = app.dataframe[0].value
    assert list(table["Company"]) == [
        "Alpha Radar Systems",
        "Gamma Manual Labs",
        "Beta Defense Corp",
        "Beta Avionics Unit",
        "Delta Disabled Co",
        "Epsilon Uncovered Inc",
    ]

    app.multiselect(key="companies_coverage_readiness").set_value(
        ["automation_ready"]
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert not app.exception
    assert list(app.dataframe[0].value["Company"]) == ["Alpha Radar Systems"]

    after_files = sorted(
        (str(path.relative_to(tmp_path)), path.read_bytes())
        for path in tmp_path.rglob("*")
        if path.is_file()
    )
    assert after_files == before_files


def test_companies_page_apptest_displays_malformed_registry_error(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "company_career_sources.yaml").write_text(
        "schema_version: '1'\ncompanies: [bad\n",
        encoding="utf-8",
    )

    def render_page(root_text: str):
        from datetime import date as _date
        from pathlib import Path as _Path

        from career_intel.ui.pages.companies import _render_companies_coverage

        _render_companies_coverage(_Path(root_text), today=_date(2026, 8, 8))

    app = AppTest.from_function(render_page, args=(str(tmp_path),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    assert any("could not be loaded" in item.value for item in app.error)
    assert len(app.button) == 0


def test_companies_page_module_import_does_not_import_app_shell():
    source_root = REPO_ROOT / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import career_intel.ui.pages.companies; "
                "assert 'career_intel.ui.app' not in sys.modules"
            ),
        ],
        capture_output=True,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                value
                for value in (str(source_root), os.environ.get("PYTHONPATH", ""))
                if value
            ),
        },
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
