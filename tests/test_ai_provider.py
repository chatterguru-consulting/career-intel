"""Tests for optional AI provider layer, key isolation, and outbound preview (Slice E4.1)."""

from __future__ import annotations

import pytest

from career_intel.ai_provider import (
    AIKeyStore,
    AIProviderApprovalError,
    AIProviderAuthError,
    AIProviderConfig,
    AIProviderError,
    AIProviderFirewallError,
    AIProviderLimitError,
    AIProviderPolicyError,
    AIProviderRequest,
    build_outbound_preview,
    invoke_ai_request,
    load_ai_provider_config,
    save_ai_provider_config,
)


class _MemoryKeyring:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str) -> str | None:
        return self.data.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self.data[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        self.data.pop((service_name, username), None)


def _approved_payload() -> dict[str, object]:
    return {
        "instruction": "Explain transferable strengths from verified evidence only.",
        "target_role": "Staff Platform Engineer",
        "target_company": "Cedar Cloud",
        "approved_capabilities": ["Distributed backend systems (Python and Go)"],
        "approved_evidence_anchors": [
            "MASTER_RESUME: Core Positioning — Python and Go distributed backend services."
        ],
    }


def test_default_provider_none_makes_zero_network_calls():
    cfg = AIProviderConfig()
    assert cfg.provider == "none"

    called = False

    def _forbidden_transport(req: AIProviderRequest) -> str:
        nonlocal called
        called = True
        return "should never run"

    preview = build_outbound_preview(cfg, workflow="fit_assist", payload=_approved_payload())
    assert preview.will_send_network is False

    response = invoke_ai_request(cfg, preview, transport=_forbidden_transport)
    assert called is False
    assert response.used_network is False
    assert response.fallback_used is True
    assert response.provider == "none"


def test_firewall_blocks_raw_resumes_private_notes_contact_pii_and_secrets():
    cfg = AIProviderConfig(provider="openai", model="gpt-4.1-mini")

    # Forbidden keys
    for forbidden_key in ("raw_resume", "private_notes", "human_notes", "api_key"):
        bad_payload = dict(_approved_payload())
        bad_payload[forbidden_key] = "sensitive content"
        with pytest.raises(AIProviderFirewallError):
            build_outbound_preview(cfg, workflow="fit_assist", payload=bad_payload)

    # Unlisted key rejected by allowlist
    unknown_payload = dict(_approved_payload())
    unknown_payload["arbitrary_blob"] = "unapproved"
    with pytest.raises(AIProviderFirewallError, match="allowlist"):
        build_outbound_preview(cfg, workflow="fit_assist", payload=unknown_payload)

    # Embedded email, phone, raw resume heading, or API key inside an allowed field
    for bad_text in (
        "Contact jordan.alvarez@example.com for details",
        "Call (555) 555-0142 anytime",
        "# Jordan Alvarez - Master Resume Source\nExperience...",
        "Token sk-1234567890abcdefghijklmnop leaked",
    ):
        leaked = dict(_approved_payload())
        leaked["approved_profile_summary"] = bad_text
        with pytest.raises(AIProviderFirewallError):
            build_outbound_preview(cfg, workflow="fit_assist", payload=leaked)


def test_cloud_provider_requires_desktop_tier_approval_and_key_isolation():
    cfg = AIProviderConfig(
        provider="anthropic",
        model="claude-sonnet-4-5",
        max_input_tokens=2000,
        max_output_tokens=600,
        max_estimated_cost_usd=0.10,
        cost_per_1k_input_usd=0.003,
        cost_per_1k_output_usd=0.015,
    )

    # Cloud providers are blocked on the web tier in v1.
    with pytest.raises(AIProviderPolicyError, match="desktop app"):
        build_outbound_preview(
            cfg, workflow="criteria_coach", payload=_approved_payload(), runtime_tier="web"
        )

    preview = build_outbound_preview(
        cfg, workflow="criteria_coach", payload=_approved_payload(), runtime_tier="desktop"
    )
    assert preview.will_send_network is True
    assert preview.estimated_input_tokens > 0
    assert preview.estimated_cost_usd <= cfg.max_estimated_cost_usd

    captured: list[AIProviderRequest] = []

    def _mock_transport(req: AIProviderRequest) -> str:
        captured.append(req)
        return '{"ok": true}'

    # Unapproved call must fail and never call transport.
    with pytest.raises(AIProviderApprovalError):
        invoke_ai_request(cfg, preview, preview_approved=False, transport=_mock_transport)
    assert captured == []

    # Mismatched preview hash must fail.
    with pytest.raises(AIProviderApprovalError):
        invoke_ai_request(
            cfg,
            preview,
            preview_approved=True,
            approved_payload_sha256="deadbeef",
            transport=_mock_transport,
        )
    assert captured == []

    # Missing key fails cleanly.
    keyring = _MemoryKeyring()
    store = AIKeyStore(keyring_backend=keyring)
    with pytest.raises(AIProviderAuthError):
        invoke_ai_request(
            cfg,
            preview,
            key_store=store,
            preview_approved=True,
            approved_payload_sha256=preview.payload_sha256,
            transport=_mock_transport,
        )

    # Key stored in OS keyring works and never appears in repr/config/errors.
    secret_key = "sk-ant-testkey1234567890abcdef"
    store.set_key("anthropic", secret_key, persist_to_keyring=True)
    assert secret_key not in repr(store)
    assert secret_key not in str(cfg.to_safe_dict())

    resp = invoke_ai_request(
        cfg,
        preview,
        key_store=store,
        preview_approved=True,
        approved_payload_sha256=preview.payload_sha256,
        transport=_mock_transport,
    )
    assert resp.used_network is True
    assert resp.text == '{"ok": true}'
    assert len(captured) == 1
    assert captured[0].headers["x-api-key"] == secret_key

    # Transport error scrubs the key before raising.
    def _failing_transport(req: AIProviderRequest) -> str:
        raise RuntimeError(f"upstream failed for key {secret_key}")

    with pytest.raises(AIProviderError) as exc_info:
        invoke_ai_request(
            cfg,
            preview,
            key_store=store,
            preview_approved=True,
            approved_payload_sha256=preview.payload_sha256,
            transport=_failing_transport,
        )
    assert secret_key not in str(exc_info.value)


def test_ollama_loopback_enforcement_caps_and_yaml_secret_rejection(tmp_path):
    # Non-loopback Ollama endpoint must be rejected.
    with pytest.raises(AIProviderPolicyError, match="loopback"):
        AIProviderConfig(
            provider="ollama",
            model="llama3.2",
            endpoint_url="http://192.168.1.50:11434/api/chat",
        )

    # Missing or unsafe model name for non-none provider is rejected (never hardcoded).
    with pytest.raises(AIProviderPolicyError, match="model name"):
        AIProviderConfig(provider="ollama", model="")
    with pytest.raises(AIProviderPolicyError, match="Invalid model name"):
        AIProviderConfig(provider="gemini", model="../../evil?key=x")

    # Local Ollama works with zero API keys after preview approval.
    local_cfg = AIProviderConfig(provider="ollama", model="llama3.2", max_input_tokens=500)
    preview = build_outbound_preview(local_cfg, workflow="fit_assist", payload=_approved_payload())
    resp = invoke_ai_request(
        local_cfg,
        preview,
        preview_approved=True,
        approved_payload_sha256=preview.payload_sha256,
        transport=lambda req: f"local:{req.model}",
    )
    assert resp.used_network is True
    assert resp.text == "local:llama3.2"

    # Token cap enforcement.
    tiny_cfg = AIProviderConfig(provider="ollama", model="llama3.2", max_input_tokens=5)
    with pytest.raises(AIProviderLimitError, match="max_input_tokens"):
        build_outbound_preview(tiny_cfg, workflow="fit_assist", payload=_approved_payload())

    # YAML round-trip never writes keys and refuses loading YAML with secret keys.
    cfg_path = tmp_path / "ai_config.yaml"
    save_ai_provider_config(local_cfg, cfg_path)
    loaded = load_ai_provider_config(cfg_path)
    assert loaded == local_cfg

    bad_yaml = tmp_path / "bad_ai_config.yaml"
    bad_yaml.write_text("provider: openai\nmodel: gpt-4.1\napi_key: sk-shouldneverload1234567890\n", encoding="utf-8")
    with pytest.raises(AIProviderPolicyError, match="Refusing to load secret key"):
        load_ai_provider_config(bad_yaml)


def _approved_cloud_setup():
    cfg = AIProviderConfig(provider="anthropic", model="claude-sonnet-4-5")
    preview = build_outbound_preview(cfg, workflow="fit_assist", payload=_approved_payload())
    store = AIKeyStore()
    store.set_key("anthropic", "fake-session-key-devon-park-0001")
    return cfg, preview, store


def test_transport_failure_does_not_chain_original_exception_with_key():
    import traceback

    cfg = AIProviderConfig(provider="anthropic", model="claude-sonnet-4-5")
    preview = build_outbound_preview(cfg, workflow="fit_assist", payload=_approved_payload())
    keyring = _MemoryKeyring()
    secret_key = "fake-keyring-only-key-devon-park-42"
    # Key lives only in the keyring, so the session-key redaction cannot see it.
    keyring.set_password(AIKeyStore.SERVICE_NAME, "anthropic", secret_key)
    store = AIKeyStore(keyring_backend=keyring)

    def _leaky_transport(req: AIProviderRequest) -> str:
        raise RuntimeError(f"headers={dict(req.headers)}")

    with pytest.raises(AIProviderError) as exc_info:
        invoke_ai_request(
            cfg,
            preview,
            key_store=store,
            preview_approved=True,
            approved_payload_sha256=preview.payload_sha256,
            transport=_leaky_transport,
        )
    err = exc_info.value
    assert err.__cause__ is None
    assert err.__context__ is None
    rendered = "".join(traceback.format_exception(type(err), err, err.__traceback__))
    assert secret_key not in rendered
    assert "RuntimeError" in rendered


def test_provider_request_repr_masks_credential_headers():
    cfg, preview, store = _approved_cloud_setup()
    captured: list[AIProviderRequest] = []
    invoke_ai_request(
        cfg,
        preview,
        key_store=store,
        preview_approved=True,
        approved_payload_sha256=preview.payload_sha256,
        transport=lambda req: captured.append(req) or "ok",
    )
    req = captured[0]
    secret_key = "fake-session-key-devon-park-0001"
    assert req.headers["x-api-key"] == secret_key
    for rendered in (repr(req), str(req), f"{req}"):
        assert secret_key not in rendered
        assert "x-api-key" in rendered

    openai_req = AIProviderRequest(
        provider="openai",
        model="gpt-4.1-mini",
        endpoint="https://api.openai.com/v1/chat/completions",
        headers={"Authorization": "Bearer fake-bearer-value-123", "Content-Type": "application/json"},
        body_json="{}",
        timeout_seconds=30,
    )
    assert "fake-bearer-value-123" not in repr(openai_req)
    assert "application/json" in repr(openai_req)


def test_invoke_rejects_preview_tampered_after_approval():
    import dataclasses
    import hashlib
    import json

    cfg, preview, store = _approved_cloud_setup()
    captured: list[AIProviderRequest] = []

    def _transport(req: AIProviderRequest) -> str:
        captured.append(req)
        return "ok"

    def _call(p, approved_sha):
        return invoke_ai_request(
            cfg,
            p,
            key_store=store,
            preview_approved=True,
            approved_payload_sha256=approved_sha,
            transport=_transport,
        )

    # 1. payload_json swapped but stored hash left as the approved one.
    swapped = json.loads(preview.payload_json)
    swapped["instruction"] = "Something the user never saw."
    swapped_json = json.dumps(swapped, sort_keys=True, indent=2)
    tampered = dataclasses.replace(preview, payload_json=swapped_json)
    with pytest.raises(AIProviderApprovalError, match="SHA-256"):
        _call(tampered, preview.payload_sha256)

    # 2. Forbidden content with a self-consistent hash still fails the firewall.
    bad = json.loads(preview.payload_json)
    bad["approved_profile_summary"] = "Reach Devon Park at devon.park@example.com"
    bad_json = json.dumps(bad, sort_keys=True, indent=2)
    bad_sha = hashlib.sha256(bad_json.encode("utf-8")).hexdigest()
    forged = dataclasses.replace(preview, payload_json=bad_json, payload_sha256=bad_sha)
    with pytest.raises(AIProviderFirewallError):
        _call(forged, bad_sha)

    # Unlisted key with a self-consistent hash fails the allowlist.
    extra = json.loads(preview.payload_json)
    extra["arbitrary_blob"] = "unapproved"
    extra_json = json.dumps(extra, sort_keys=True, indent=2)
    extra_sha = hashlib.sha256(extra_json.encode("utf-8")).hexdigest()
    forged_extra = dataclasses.replace(preview, payload_json=extra_json, payload_sha256=extra_sha)
    with pytest.raises(AIProviderFirewallError, match="allowlist"):
        _call(forged_extra, extra_sha)

    # 3. Endpoint changed after approval.
    redirected = dataclasses.replace(preview, endpoint="https://evil.example.com/v1/messages")
    with pytest.raises(AIProviderApprovalError, match="endpoint"):
        _call(redirected, preview.payload_sha256)

    assert captured == []
    # The untouched preview still goes through.
    assert _call(preview, preview.payload_sha256).used_network is True
    assert len(captured) == 1


def test_firewall_blocks_bare_phone_numbers_and_street_addresses():
    cfg = AIProviderConfig(provider="openai", model="gpt-4.1-mini")
    for bad_text in (
        "Call 5555550142 after five",
        "Mobile +15555550142",
        "Desk (415)555-0123",
        "Desk (415) 555-0123",
        "123 Main St, Springfield, IL 62701",
        "100 Main St NW, Atlanta, GA 30303",
        "Desk (415)5550123",
        "42 Oak Avenue Apt 3",
        "9 Elm Rd 12345",
        "Mail to 1200 Example Ave, Springfield, IL",
        "Office: 55 North Maple St. Suite 200",
        "Visit 9 Cedar Lane Unit 4",
    ):
        leaked = dict(_approved_payload())
        leaked["approved_profile_summary"] = bad_text
        with pytest.raises(AIProviderFirewallError, match="contact detail"):
            build_outbound_preview(cfg, workflow="fit_assist", payload=leaked)

    # Years, long IDs, metrics, and ordinary prose stay allowed.
    for ok_text in (
        "Led migrations from 2019 to 2024 across 12 teams.",
        "Requisition R2025123456 and job id 123456789012.",
        "Cut p99 latency 40% while serving 5000000000 requests.",
        "Drove 3 Platform initiatives and built 10 services.",
        # Resume and posting phrases that look address-like but are not.
        "Achieved 2022 President's Circle for top sales",
        "Volunteer lead for 2019 United Way campaign",
        "Organized 2023 Blood Drive",
        "Migrated 500 Google Drive accounts",
        "Named 2023 Great Place to Work",
        "Argued 3 Supreme Court cases",
        "Finished 1 Hackathon First Place",
        "Req 45123 Fairview CT",
        "Volunteered with 3 United Way, Red Cross chapters",
        "Organized 2 Blood Drive, Food Drive events",
        "Supported 2,000 Google Drive, Gmail and Calendar users",
        "Argued 3 Supreme Court, Appeals Court cases",
        "Won 2 First Place, Best Design awards",
        "Designed 2 Electric Drive Unit prototypes",
        "Achieved 2 President's Circle #1 rankings",
        "Migrated 4 Google Drive 10000-user tenants",
        "Shipped 4 Features The Right Way",
        "Organized 2023 Blood Drive, Springfield chapter",
    ):
        fine = dict(_approved_payload())
        fine["approved_profile_summary"] = ok_text
        build_outbound_preview(cfg, workflow="fit_assist", payload=fine)


def test_load_config_rejects_bad_numbers_and_nested_secrets(tmp_path):
    cfg_path = tmp_path / "ai_config.yaml"
    for body in (
        "provider: none\nmax_input_tokens: abc\n",
        "provider: none\nmax_output_tokens: [1, 2]\n",
        "provider: none\ntimeout_seconds: 2.5\n",
        "provider: none\nmax_input_tokens: true\n",
        "provider: none\nmax_estimated_cost_usd: cheap\n",
        "provider: none\ncost_per_1k_input_usd: .nan\n",
    ):
        cfg_path.write_text(body, encoding="utf-8")
        with pytest.raises(AIProviderPolicyError):
            load_ai_provider_config(cfg_path)

    for body in (
        "provider: none\nextras:\n  openai_api_key: fake-value\n",
        "provider: none\nextras:\n  - deep:\n      client_secret: fake-value\n",
        "provider: none\nAccess_Token: fake-value\n",
        "provider: none\nnotes: 'sk-fakefakefakefakefakefake1234'\n",
    ):
        cfg_path.write_text(body, encoding="utf-8")
        with pytest.raises(AIProviderPolicyError, match="Refusing to load secret"):
            load_ai_provider_config(cfg_path)

    # Legit token-cap keys are not mistaken for secrets.
    cfg_path.write_text(
        "provider: ollama\nmodel: llama3.2\nmax_input_tokens: 800\nmax_output_tokens: 200\n",
        encoding="utf-8",
    )
    loaded = load_ai_provider_config(cfg_path)
    assert loaded.max_input_tokens == 800
    assert loaded.max_output_tokens == 200


def test_invoke_rechecks_output_tokens_and_cost_against_approved_preview():
    import dataclasses

    cfg = AIProviderConfig(
        provider="anthropic",
        model="claude-sonnet-4-5",
        max_output_tokens=600,
        max_estimated_cost_usd=0.10,
        cost_per_1k_input_usd=0.003,
        cost_per_1k_output_usd=0.015,
    )
    preview = build_outbound_preview(cfg, workflow="fit_assist", payload=_approved_payload())
    store = AIKeyStore()
    store.set_key("anthropic", "fake-session-key-devon-park-0002")
    sent: list[AIProviderRequest] = []

    def _call(active_cfg, p):
        return invoke_ai_request(
            active_cfg,
            p,
            key_store=store,
            preview_approved=True,
            approved_payload_sha256=p.payload_sha256,
            transport=lambda req: sent.append(req) or "ok",
        )

    # Config raised max_output_tokens after approval.
    bigger_out = dataclasses.replace(cfg, max_output_tokens=4000, max_estimated_cost_usd=5.0)
    with pytest.raises(AIProviderApprovalError, match="max_output_tokens"):
        _call(bigger_out, preview)

    # Config raised prices so the send now breaks the cost cap.
    pricier = dataclasses.replace(cfg, cost_per_1k_output_usd=1.0)
    with pytest.raises(AIProviderLimitError, match="max_estimated_cost_usd"):
        _call(pricier, preview)

    # Prices raised within the cap: still more than the user approved.
    dearer = dataclasses.replace(cfg, cost_per_1k_output_usd=0.05)
    with pytest.raises(AIProviderApprovalError, match="cost"):
        _call(dearer, preview)

    # Preview understating its own cost or token count is refused.
    understated = dataclasses.replace(preview, estimated_cost_usd=0.0)
    with pytest.raises(AIProviderApprovalError, match="cost"):
        _call(cfg, understated)
    fewer_tokens = dataclasses.replace(preview, estimated_input_tokens=1)
    with pytest.raises(AIProviderApprovalError, match="tokens"):
        _call(cfg, fewer_tokens)

    assert sent == []
    assert _call(cfg, preview).used_network is True


def test_failure_path_survives_exception_with_raising_str():
    import traceback

    cfg, preview, store = _approved_cloud_setup()
    secret_key = "fake-session-key-devon-park-0001"

    class _NastyError(Exception):
        def __str__(self) -> str:
            raise ValueError("cannot render")

    def _nasty_transport(req: AIProviderRequest) -> str:
        raise _NastyError(dict(req.headers))

    with pytest.raises(AIProviderError) as exc_info:
        invoke_ai_request(
            cfg,
            preview,
            key_store=store,
            preview_approved=True,
            approved_payload_sha256=preview.payload_sha256,
            transport=_nasty_transport,
        )
    err = exc_info.value
    assert type(err) is AIProviderError
    assert err.__cause__ is None
    assert err.__context__ is None
    assert "_NastyError" in str(err)
    rendered = "".join(traceback.format_exception(type(err), err, err.__traceback__))
    assert secret_key not in rendered
