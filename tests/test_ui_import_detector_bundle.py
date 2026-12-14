"""Streamlit AppTest coverage for Slice E8.3 (Resume Import, ATS Detector & Portable Bundle UI)."""

from __future__ import annotations

import socket
import urllib.request

import yaml
from streamlit.testing.v1 import AppTest

from career_intel.bundle import export_workspace_bundle
from career_intel.company_detector import CompanyDetectorPolicyError, DetectedCompanySource
from career_intel.hosted_session import SessionRateLimiter, reset_global_rate_limiter
from career_intel.starter_packs import initialize_workspace_from_pack


def _render_setup_page(base_str: str, active_str: str):
    from pathlib import Path as _Path

    from career_intel.ui.pages.setup_wizard import render_setup_wizard_page

    render_setup_wizard_page(_Path(base_str), active_root=_Path(active_str))


def _render_discover_page(root_str: str):
    from pathlib import Path as _Path

    from career_intel.ui.pages.discover_companies import render_discover_companies_page

    render_discover_companies_page(_Path(root_str))


def test_offline_resume_import_and_portable_bundle_export_in_setup_ui(tmp_path, monkeypatch):
    def forbid_network(*args, **kwargs):
        raise AssertionError("Offline resume import and bundle export must never touch network.")

    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)

    ws_base = tmp_path / "workspaces"
    ws = ws_base / "devon_ws"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)

    app = AppTest.from_function(_render_setup_page, args=(str(ws_base), str(ws))).run(timeout=25)
    assert not app.exception

    # 1. Offline Resume Import via pasted text -> extract -> approve -> confirmed save.
    sample_resume = (
        "# Alex Rivera\n"
        "## Experience\n"
        "- Built distributed Python microservices and Kubernetes pipelines on AWS.\n"
        "- Designed PostgreSQL data warehouses and CI/CD automation.\n"
        "## Skills\n"
        "Python, Kubernetes, AWS, PostgreSQL, Docker, Terraform\n"
    )
    app.text_area(key="resume_import_pasted_text").set_value(sample_resume).run(timeout=25)
    app.button(key="resume_import_extract_btn").click().run(timeout=25)
    assert not app.exception
    assert any(m.label == "Extracted capabilities" and int(m.value) >= 2 for m in app.metric)

    # Nothing is pre-approved, and each row shows the resume lines behind it.
    cap_boxes = [c for c in app.checkbox if str(c.key).startswith("resume_import_cap_")]
    assert len(cap_boxes) >= 2
    assert all(c.value is False for c in cap_boxes)
    assert any("Evidence from your resume:" in m.value for m in app.markdown)
    assert any(c.value.startswith("Caution:") for c in app.caption)

    # Saving stays disabled until at least one item is approved.
    app.checkbox(key="resume_import_confirm_save").check().run(timeout=25)
    assert app.button(key="resume_import_save_btn").disabled

    approved_key = str(cap_boxes[0].key)
    approved_id = approved_key.removeprefix("resume_import_cap_")
    app.checkbox(key=approved_key).check().run(timeout=25)
    app.checkbox(key="resume_import_replace_existing").check().run(timeout=25)
    app.button(key="resume_import_save_btn").click().run(timeout=25)
    assert not app.exception
    assert any("Saved 1 approved capability entries" in s.value for s in app.success)

    saved = yaml.safe_load(
        (ws / "config" / "qualification_evidence.yaml").read_text(encoding="utf-8")
    )
    saved_ids = [cap["id"] for cap in saved["capabilities"]]
    # Only the approved item, plus the mandatory years-of-experience safeguard.
    assert saved_ids == [approved_id, "quantified_experience"]
    assert saved["capabilities"][0]["evidence_anchors"]

    # 2. Portable Bundle Export -> confirmed prepare -> download button appears.
    app.checkbox(key="bundle_export_confirm").check().run(timeout=25)
    app.button(key="bundle_export_prepare_btn").click().run(timeout=25)
    assert not app.exception
    dl_buttons = app.get("download_button")
    assert any(".careerbundle.zip" in b.proto.label for b in dl_buttons)


def test_add_any_company_detector_confirmation_rate_limit_and_watchlist_save(tmp_path, monkeypatch):
    import career_intel.ui.pages.discover_companies as dc_page

    ws = tmp_path / "ws_detect"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    reset_global_rate_limiter(max_calls=10, window_seconds=3600)

    calls: list[str] = []

    def _fake_detect(url: str, *, company_name: str = "", confirmed: bool = False, **kwargs):
        assert confirmed is True
        calls.append(url)
        return DetectedCompanySource(
            requested_url=url,
            final_url="https://boards.greenhouse.io/solarisrobotics",
            canonical_company_name=company_name or "Solaris Robotics",
            careers_domain="boards.greenhouse.io",
            discovery_provider="greenhouse",
            source_identifier="solarisrobotics",
            board_url="https://boards.greenhouse.io/solarisrobotics",
            has_supported_adapter=True,
            approval_status="needs_review",
            redirect_chain=(url, "https://boards.greenhouse.io/solarisrobotics"),
            evidence=("Detected Greenhouse board token 'solarisrobotics'",),
            warnings=(),
        )

    monkeypatch.setattr(dc_page, "detect_company_careers_source", _fake_detect)

    app = AppTest.from_function(_render_discover_page, args=(str(ws),)).run(timeout=25)
    assert not app.exception
    assert calls == []

    # Exhaust hosted rate limiter -> detector MUST block without calling detect_company_careers_source.
    exhausted = SessionRateLimiter(max_calls=1, window_seconds=3600)
    exhausted.check_and_record()
    app.session_state["career_intel_hosted_mode"] = True
    app.session_state["career_intel_hosted_rate_limiter"] = exhausted

    app.text_input(key="company_detector_url").set_value("https://solarisrobotics.example/careers").run(timeout=25)
    app.checkbox(key="company_detector_confirm_probe").check().run(timeout=25)
    app.button(key="company_detector_run_btn").click().run(timeout=25)
    assert not app.exception
    assert calls == []
    assert any("rate limit" in e.value.casefold() for e in app.error)

    # Restore local mode -> probe succeeds and confirmed save adds needs_review entry.
    app.session_state["career_intel_hosted_mode"] = False
    app.button(key="company_detector_run_btn").click().run(timeout=25)
    assert not app.exception
    assert calls == ["https://solarisrobotics.example/careers"]

    app.checkbox(key="company_detector_confirm_save").check().run(timeout=25)
    app.button(key="company_detector_save_btn").click().run(timeout=25)
    assert not app.exception
    registry_text = (ws / "config" / "company_career_sources.yaml").read_text(encoding="utf-8")
    assert "Solaris Robotics" in registry_text
    assert "needs_review" in registry_text
    reset_global_rate_limiter()



def _synthetic_board_source(url: str, company_name: str, token: str) -> DetectedCompanySource:
    board = f"https://boards.greenhouse.io/{token}"
    return DetectedCompanySource(
        requested_url=url,
        final_url=board,
        canonical_company_name=company_name,
        careers_domain="boards.greenhouse.io",
        discovery_provider="greenhouse",
        source_identifier=token,
        board_url=board,
        has_supported_adapter=True,
        approval_status="pending_review",
        redirect_chain=(url, board),
        evidence=(f"Detected Greenhouse board token {token!r}",),
        warnings=(),
    )


def _detect_and_save(app, url: str, name: str = "") -> None:
    app.text_input(key="company_detector_url").set_value(url)
    app.text_input(key="company_detector_name").set_value(name).run(timeout=25)
    app.checkbox(key="company_detector_confirm_probe").check().run(timeout=25)
    app.button(key="company_detector_run_btn").click().run(timeout=25)
    assert not app.exception
    app.checkbox(key="company_detector_confirm_save").check().run(timeout=25)
    app.button(key="company_detector_save_btn").click().run(timeout=25)
    assert not app.exception


def test_detector_adds_two_companies_on_one_ats_host_and_refuses_a_real_duplicate(
    tmp_path, monkeypatch
):
    import career_intel.ui.pages.discover_companies as dc_page

    ws = tmp_path / "ws_two"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    boards = {
        "https://alphaco.example/careers": ("Alphaco Labs", "alphacolabs"),
        "https://boards.greenhouse.io/betacosystems": ("Betaco Systems", "betacosystems"),
    }

    def _fake_detect(url: str, *, company_name: str = "", confirmed: bool = False, **kwargs):
        assert confirmed is True
        default_name, token = boards[url]
        return _synthetic_board_source(url, company_name or default_name, token)

    monkeypatch.setattr(dc_page, "detect_company_careers_source", _fake_detect)
    app = AppTest.from_function(_render_discover_page, args=(str(ws),)).run(timeout=25)
    assert not app.exception

    _detect_and_save(app, "https://alphaco.example/careers")
    _detect_and_save(app, "https://boards.greenhouse.io/betacosystems")
    assert not app.error

    registry_path = ws / "config" / "company_career_sources.yaml"
    entries = {
        entry["canonical_company_name"]: entry
        for entry in yaml.safe_load(registry_path.read_text(encoding="utf-8"))["companies"]
    }
    alpha, beta = entries["Alphaco Labs"], entries["Betaco Systems"]
    # The employer's own host is kept; a provider host is never used as a company domain.
    assert alpha["careers_domain"] == "alphaco.example"
    assert beta["careers_domain"] == ""
    assert alpha["discovery_provider"] == beta["discovery_provider"] == "greenhouse"
    assert alpha["domain_filters"] == []
    assert alpha["source_policy_notes"].startswith(
        "Added from detected careers URL https://alphaco.example/careers;"
    )
    before = registry_path.read_bytes()

    # Same board under a different name is a real duplicate and is refused.
    _detect_and_save(app, "https://boards.greenhouse.io/betacosystems", name="Betaco Renamed")
    assert any("already on your watchlist" in e.value for e in app.error)
    assert registry_path.read_bytes() == before


def test_detector_error_path_and_stale_result_is_cleared(tmp_path, monkeypatch):
    import career_intel.ui.pages.discover_companies as dc_page

    ws = tmp_path / "ws_err"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    registry_path = ws / "config" / "company_career_sources.yaml"
    before = registry_path.read_bytes() if registry_path.exists() else None

    def _fake_detect(url: str, *, company_name: str = "", confirmed: bool = False, **kwargs):
        if "aggregator" in url:
            raise CompanyDetectorPolicyError("Refusing job aggregator domain 'aggregator.example'.")
        return _synthetic_board_source(url, company_name or "Gammaco", "gammaco")

    monkeypatch.setattr(dc_page, "detect_company_careers_source", _fake_detect)
    app = AppTest.from_function(_render_discover_page, args=(str(ws),)).run(timeout=25)

    app.text_input(key="company_detector_url").set_value("https://aggregator.example/jobs").run(timeout=25)
    app.checkbox(key="company_detector_confirm_probe").check().run(timeout=25)
    app.button(key="company_detector_run_btn").click().run(timeout=25)
    assert not app.exception
    assert any("Refusing job aggregator domain" in e.value for e in app.error)
    assert not any(m.label == "Detected company" for m in app.metric)
    assert not any(b.key == "company_detector_save_btn" for b in app.button)

    # A good detection, then an edited URL: the old result must not stay saveable.
    app.text_input(key="company_detector_url").set_value("https://gammaco.example/careers").run(timeout=25)
    app.button(key="company_detector_run_btn").click().run(timeout=25)
    assert any(m.label == "Detected company" for m in app.metric)
    app.text_input(key="company_detector_url").set_value("https://deltaco.example/careers").run(timeout=25)
    assert not any(m.label == "Detected company" for m in app.metric)
    assert not any(b.key == "company_detector_save_btn" for b in app.button)
    after = registry_path.read_bytes() if registry_path.exists() else None
    assert after == before


def test_bundle_import_happy_path_and_hosted_over_quota_refusal(tmp_path, monkeypatch):
    import career_intel.ui.pages.setup_wizard as sw_page

    ws_base = tmp_path / "workspaces"
    source = ws_base / "source_ws"
    initialize_workspace_from_pack("software_data", source, confirmed=True)
    bundle = export_workspace_bundle(source)
    upload = ("source_ws.careerbundle.zip", bundle.bundle_bytes, "application/zip")

    # Local mode: verified, confirmed import writes a new workspace.
    app = AppTest.from_function(_render_setup_page, args=(str(ws_base), str(source))).run(timeout=25)
    app.file_uploader(key="bundle_import_uploader").set_value(upload).run(timeout=25)
    assert not app.exception
    app.text_input(key="bundle_import_target_name").set_value("restored-ws").run(timeout=25)
    app.checkbox(key="bundle_import_confirm").check().run(timeout=25)
    app.button(key="bundle_import_submit_btn").click().run(timeout=25)
    assert not app.exception
    assert any("Imported" in s.value and "restored-ws" in s.value for s in app.success)
    restored = ws_base / "restored-ws"
    for entry in bundle.files:
        assert (restored / entry.rel_path).is_file()

    # Hosted mode with the session nearly full: refused before anything is written.
    monkeypatch.setattr(sw_page, "MAX_SESSION_STORAGE_BYTES", bundle.total_bytes)
    hosted = AppTest.from_function(_render_setup_page, args=(str(ws_base), str(source)))
    hosted.session_state["career_intel_hosted_mode"] = True
    hosted.run(timeout=25)
    hosted.file_uploader(key="bundle_import_uploader").set_value(upload).run(timeout=25)
    assert not hosted.exception
    assert any("Nothing was imported" in e.value for e in hosted.error)
    assert not any(b.key == "bundle_import_submit_btn" for b in hosted.button)
    assert not (ws_base / "imported-workspace").exists()
