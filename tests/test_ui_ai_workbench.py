"""Streamlit AppTest coverage for Slice E8.4 (Optional AI Workbench UI)."""

from __future__ import annotations

import socket
import urllib.request
from pathlib import Path

from streamlit.testing.v1 import AppTest

from career_intel.ai_provider import load_ai_provider_config
from career_intel.starter_packs import initialize_workspace_from_pack
from career_intel.workspace_profile import load_workspace_profile


def _render_ai_page(root_str: str, hosted: bool):
    from pathlib import Path as _Path

    from career_intel.ui.pages.ai_workbench import render_ai_workbench_page

    render_ai_workbench_page(_Path(root_str), hosted_mode=hosted)


def test_ai_workbench_offline_criteria_coach_fit_assist_and_claim_verifier(tmp_path, monkeypatch):
    def forbid_network(*args, **kwargs):
        raise AssertionError("Default provider: none must never touch the network.")

    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)

    ws = tmp_path / "ws_e84"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)

    app = AppTest.from_function(_render_ai_page, args=(str(ws), False)).run(timeout=25)
    assert not app.exception

    # 1. Criteria Coach: propose diff from natural goals, verify confirmation gate, apply to profile.yaml.
    goals = (
        "I want remote staff platform roles in climate or distributed systems, "
        "minimum $195,000 and target $235,000, with no heavy travel."
    )
    app.text_area(key="ai_coach_goals").set_value(goals).run(timeout=25)
    app.button(key="ai_coach_generate_btn").click().run(timeout=25)
    assert not app.exception
    assert "ai_coach_last_diff" in app.session_state

    app.checkbox(key="ai_coach_confirm_apply").check().run(timeout=25)
    app.button(key="ai_coach_apply_btn").click().run(timeout=25)
    assert not app.exception
    assert any("Applied confirmed criteria updates" in s.value for s in app.success)

    updated = load_workspace_profile(ws)
    assert updated.compensation.w2_min == 195000
    assert any("climate" in d.casefold() for d in updated.domains)

    # 2. Fit & Company Assist offline preview renders with explicit verification badge
    # and an explicit "no suggestions offline" message (fails if the tab breaks).
    assert not any("Badge:" in box.value for box in app.info)
    app.button(key="ai_fit_preview_btn").click().run(timeout=25)
    assert not app.exception
    suggestions = app.session_state["ai_fit_last_suggestions"]
    assert suggestions.ai_enabled is False
    assert any(
        "Badge:" in box.value and suggestions.badge in box.value and "AI enabled: `False`" in box.value
        for box in app.info
    )
    assert any("No suggestions offline" in box.value and "later slice" in box.value for box in app.info)

    # 3. Deterministic Claim Verifier flags fabricated metrics/employers against MASTER_RESUME.md.
    fabricated = "Increased revenue by 999% at FakeMegaCorp after earning a PhD in Quantum Basketweaving in 2011."
    app.text_area(key="claim_verifier_input").set_value(fabricated).run(timeout=25)
    app.button(key="claim_verifier_run_btn").click().run(timeout=25)
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert metrics.get("Strict check") == "Flagged"
    assert int(metrics.get("Flagged violations", "0")) >= 1


def test_ai_workbench_hosted_mode_disables_cloud_api_key_providers(tmp_path):
    ws = tmp_path / "ws_e84_hosted"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)

    app = AppTest.from_function(_render_ai_page, args=(str(ws), True)).run(timeout=25)
    assert not app.exception
    assert any("disables cloud BYOK API key entry" in box.value for box in app.info)
    provider_select = app.selectbox(key="ai_wb_provider")
    assert provider_select.value == "none"
    assert len(provider_select.options) == 1


def _write_ai_config(ws: Path, text: str) -> Path:
    cfg = ws / "config" / "ai_provider.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(text, encoding="utf-8")
    return cfg


def _save_provider_settings(app):
    app.checkbox(key="ai_wb_confirm_save_cfg").check().run(timeout=25)
    app.button(key="ai_wb_save_cfg_btn").click().run(timeout=25)
    assert not app.exception
    return app


def test_ai_workbench_save_preserves_fields_and_renders_out_of_range_caps(tmp_path):
    ws = tmp_path / "ws_e84_caps"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    cfg = _write_ai_config(
        ws,
        "provider: none\n"
        "model: ''\n"
        "max_input_tokens: 128000\n"
        "max_output_tokens: 2048\n"
        "max_estimated_cost_usd: 10.0\n"
        "cost_per_1k_input_usd: 0.5\n"
        "cost_per_1k_output_usd: 1.5\n"
        "timeout_seconds: 60\n",
    )

    app = AppTest.from_function(_render_ai_page, args=(str(ws), False)).run(timeout=25)
    assert not app.exception
    assert app.number_input(key="ai_wb_max_input_tokens").value == 128000
    assert app.number_input(key="ai_wb_max_cost").value == 10.0

    _save_provider_settings(app)
    assert any("Saved non-secret provider config" in s.value for s in app.success)

    saved = load_ai_provider_config(cfg)
    assert saved.provider == "none"
    assert saved.max_input_tokens == 128000
    assert saved.max_estimated_cost_usd == 10.0
    assert saved.max_output_tokens == 2048
    assert saved.cost_per_1k_input_usd == 0.5
    assert saved.cost_per_1k_output_usd == 1.5
    assert saved.timeout_seconds == 60


def test_ai_workbench_switching_ollama_to_none_saves_without_endpoint(tmp_path):
    ws = tmp_path / "ws_e84_none"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    cfg = _write_ai_config(
        ws,
        "provider: ollama\n"
        "model: llama3.1:8b\n"
        "endpoint_url: http://127.0.0.1:11434/api/chat\n",
    )

    app = AppTest.from_function(_render_ai_page, args=(str(ws), False)).run(timeout=25)
    assert not app.exception
    assert app.selectbox(key="ai_wb_provider").value == "ollama"
    assert not [w for w in app.text_input if w.key == "ai_wb_session_api_key"]

    app.selectbox(key="ai_wb_provider").set_value("none").run(timeout=25)
    assert not app.exception
    _save_provider_settings(app)
    assert not app.error
    assert any("Saved non-secret provider config" in s.value for s in app.success)

    saved = load_ai_provider_config(cfg)
    assert saved.provider == "none"
    assert saved.model == ""
    assert saved.endpoint_url == ""


def test_ai_workbench_invalid_yaml_warns_and_leaves_file_untouched(tmp_path):
    ws = tmp_path / "ws_e84_badyaml"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    bad_text = "provider: [unclosed\nmodel: : :\n"
    cfg = _write_ai_config(ws, bad_text)

    app = AppTest.from_function(_render_ai_page, args=(str(ws), False)).run(timeout=25)
    assert not app.exception
    assert any(
        "could not be loaded" in w.value and "will replace the invalid file" in w.value
        for w in app.warning
    )
    assert app.selectbox(key="ai_wb_provider").value == "none"
    assert cfg.read_text(encoding="utf-8") == bad_text
