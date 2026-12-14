"""Optional, privacy-first AI Workbench UI (Slice E8.4 / Epic 4)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import streamlit as st
import yaml

from career_intel.ai_fit_assist import (
    AIFitAssistError,
    build_ai_company_suggestions,
)
from career_intel.ai_provider import (
    AIProviderConfig,
    AIProviderError,
    build_outbound_preview,
    load_ai_provider_config,
    save_ai_provider_config,
)
from career_intel.claim_verifier import (
    ClaimVerifierError,
    DraftSentence,
    EvidenceSource,
    verify_grounded_draft,
)
from career_intel.criteria_coach import (
    CriteriaCoachError,
    apply_criteria_coach_diff,
    build_coach_prompt_payload,
    propose_criteria_coach_diff,
)
from career_intel.hosted_session import HostedSessionError, enforce_hosted_storage_quota
from career_intel.workspace_profile import (
    WorkspaceProfile,
    WorkspaceProfileError,
    load_workspace_profile,
)

AI_CONFIG_REL = Path("config") / "ai_provider.yaml"
PROVIDER_OPTIONS = ("none", "ollama", "openai", "anthropic", "gemini")
PROVIDER_LABELS = {
    "none": "Off (100% offline rule-based engine — default)",
    "ollama": "Ollama (local on-device model)",
    "openai": "OpenAI (Desktop App BYOK only)",
    "anthropic": "Anthropic (Desktop App BYOK only)",
    "gemini": "Google Gemini (Desktop App BYOK only)",
}


def _check_hosted_write_quota(root: Path) -> bool:
    if not st.session_state.get("career_intel_hosted_mode"):
        return True
    ws_dir = st.session_state.get("career_intel_hosted_workspaces_dir")
    session_root = Path(str(ws_dir)).parent if ws_dir else root.parent
    try:
        enforce_hosted_storage_quota(session_root)
    except HostedSessionError as exc:
        st.warning(str(exc))
        return False
    return True


def _load_profile(root: Path) -> WorkspaceProfile | None:
    try:
        return load_workspace_profile(root)
    except (OSError, ValueError, WorkspaceProfileError):
        return None


def _load_config(root: Path) -> tuple[AIProviderConfig, str | None]:
    """Return the saved config, or the offline default plus a load-error message.

    An invalid file is never rewritten here; it is only replaced if the user
    explicitly saves provider settings.
    """
    path = root / AI_CONFIG_REL
    if path.is_file():
        try:
            return load_ai_provider_config(path), None
        except (AIProviderError, yaml.YAMLError, OSError, ValueError) as exc:
            return AIProviderConfig(provider="none", model=""), str(exc)
    return AIProviderConfig(provider="none", model=""), None


def _load_workspace_evidence_sources(root: Path) -> tuple[EvidenceSource, ...]:
    sources: list[EvidenceSource] = []
    master = root / "resumes" / "source" / "MASTER_RESUME.md"
    if master.is_file():
        for idx, raw_line in enumerate(
            master.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1
        ):
            line = raw_line.strip().lstrip("-*# ").strip()
            if len(line) >= 8:
                sources.append(EvidenceSource(source_id=f"master-L{idx}", text=line))
    return tuple(sources)


def render_ai_workbench_page(root: Path, *, hosted_mode: bool = False) -> None:
    """Render Provider Settings, Criteria Coach, Fit Assist, and Deterministic Claim Verifier."""
    st.title("AI Workbench")
    st.caption(
        "Optional, privacy-first AI tools. Offline rule-based fallbacks and the deterministic "
        "Claim Verifier work with AI turned off (`provider: none`)."
    )
    if hosted_mode:
        st.info(
            "Hosted Demo Mode disables cloud BYOK API key entry so visitor keys never touch the demo server. "
            "Offline Criteria Coach, Fit & Company Assist previews, and the deterministic Claim Verifier work here; "
            "run the local Desktop App for Ollama or your own API key."
        )

    config, config_error = _load_config(root)
    profile = _load_profile(root)
    if config_error is not None:
        st.warning(
            f"`{AI_CONFIG_REL.as_posix()}` could not be loaded ({config_error}). Using the offline "
            "default (`provider: none`) for this session. The file has not been changed; saving "
            "provider settings will replace the invalid file."
        )

    tab_provider, tab_coach, tab_fit, tab_verifier = st.tabs(
        [
            "Provider & Privacy",
            "Criteria Coach",
            "Fit & Company Assist",
            "Claim Verifier",
        ]
    )

    with tab_provider:
        _render_provider_tab(root, config, hosted_mode=hosted_mode)
    with tab_coach:
        _render_criteria_coach_tab(root, profile, config, hosted_mode=hosted_mode)
    with tab_fit:
        _render_fit_assist_tab(profile)
    with tab_verifier:
        _render_claim_verifier_tab(root)


def _render_provider_tab(
    root: Path,
    config: AIProviderConfig,
    *,
    hosted_mode: bool,
) -> None:
    st.subheader("AI Provider & Outbound Privacy Controls")
    st.caption(
        "Model choices live in `config/ai_provider.yaml`. API keys are NEVER written to YAML, "
        "logs, or portable bundles — they stay strictly in session memory or OS keyring on desktop."
    )
    allowed_providers = ("none",) if hosted_mode else PROVIDER_OPTIONS
    default_idx = (
        allowed_providers.index(config.provider)
        if config.provider in allowed_providers
        else 0
    )
    provider = st.selectbox(
        "AI provider",
        allowed_providers,
        index=default_idx,
        format_func=lambda key: PROVIDER_LABELS.get(key, key),
        key="ai_wb_provider",
    )
    model = st.text_input(
        "Model name (optional when provider is none)",
        value=config.model,
        placeholder="e.g., llama3.1:8b or gpt-4.1-mini",
        disabled=provider == "none",
        key="ai_wb_model",
    ).strip()
    endpoint = st.text_input(
        "Custom endpoint URL (optional, e.g. Ollama localhost)",
        value=config.endpoint_url,
        placeholder="http://127.0.0.1:11434/api/chat",
        disabled=provider == "none",
        key="ai_wb_endpoint",
    ).strip()
    if provider == "none":
        # Disabled inputs keep stale values; provider 'none' must never carry an endpoint.
        model = ""
        endpoint = ""

    st.info(
        "Live provider calls are not wired in this slice: every workflow below runs the offline "
        "engine and nothing is sent. Outbound previews show what *would* be sent once live "
        "provider wiring lands in a later slice, so no API key is collected yet."
    )

    # Bounds mirror AIProviderConfig validation (positive token cap, non-negative cost,
    # no upper limit) so any valid saved config renders without a widget range error.
    c1, c2 = st.columns(2)
    with c1:
        max_input_tokens = int(
            st.number_input(
                "Max input tokens per request",
                min_value=1,
                value=max(1, int(config.max_input_tokens)),
                step=256,
                key="ai_wb_max_input_tokens",
            )
        )
    with c2:
        max_cost = float(
            st.number_input(
                "Max estimated cost per request (USD)",
                min_value=0.0,
                value=max(0.0, float(config.max_estimated_cost_usd)),
                step=0.05,
                key="ai_wb_max_cost",
            )
        )

    confirm_cfg = st.checkbox(
        "I confirm saving non-secret AI provider settings to config/ai_provider.yaml.",
        key="ai_wb_confirm_save_cfg",
    )
    if st.button(
        "Save provider settings",
        type="primary",
        disabled=not confirm_cfg,
        key="ai_wb_save_cfg_btn",
    ):
        if _check_hosted_write_quota(root):
            try:
                # replace() keeps fields this form does not edit (output tokens,
                # per-1k pricing, timeout) so saving never silently resets them.
                new_cfg = dataclasses.replace(
                    config,
                    provider=provider,
                    model=model,
                    endpoint_url=endpoint,
                    max_input_tokens=max_input_tokens,
                    max_estimated_cost_usd=max_cost,
                )
                saved_path = save_ai_provider_config(new_cfg, root / AI_CONFIG_REL)
            except AIProviderError as exc:
                st.error(str(exc))
            else:
                st.success(f"Saved non-secret provider config to `{saved_path.name}`.")


def _render_criteria_coach_tab(
    root: Path,
    profile: WorkspaceProfile | None,
    config: AIProviderConfig,
    *,
    hosted_mode: bool,
) -> None:
    st.subheader("Interactive Criteria Discovery Coach")
    st.caption(
        "Describe what you want in plain language (e.g., remote leadership, domains, travel "
        "limits, or pay floor). Produces an exact reviewable `profile.yaml` diff — nothing "
        "changes until you explicitly confirm."
    )
    if profile is None:
        st.info("Configure a workspace profile first to use the Criteria Coach.")
        return

    goals = st.text_area(
        "Describe your ideal next role and dealbreakers",
        height=130,
        placeholder=(
            "Example: I want remote staff or principal platform roles in climate or fintech, "
            "at least $195,000 minimum and $230,000 target, with no heavy travel or 24/7 on-call."
        ),
        key="ai_coach_goals",
    )

    if goals.strip():
        try:
            prompt_payload = build_coach_prompt_payload(profile, goals)
            preview = build_outbound_preview(
                config,
                workflow="criteria_coach",
                payload=prompt_payload,
                runtime_tier="hosted" if hosted_mode else "desktop",
            )
        except AIProviderError as exc:
            st.warning(f"Outbound payload guard: {exc}")
        else:
            with st.expander("Exact outbound payload preview (what would be sent)"):
                st.caption(
                    "Preview only: live provider calls are not wired in this slice, so nothing is sent."
                )
                st.caption(
                    f"Provider: `{preview.provider}` | Would call network: `{preview.will_send_network}` | "
                    "Sent: `False` | "
                    f"Est. tokens: `{preview.estimated_input_tokens}` | SHA-256: `{preview.payload_sha256[:12]}`"
                )
                st.code(preview.payload_json, language="json")

    if st.button(
        "Generate criteria diff (offline rule-based coach)",
        type="primary",
        disabled=not goals.strip(),
        key="ai_coach_generate_btn",
    ):
        try:
            diff = propose_criteria_coach_diff(profile, goals, model_fn=None)
        except CriteriaCoachError as exc:
            st.error(str(exc))
        else:
            st.session_state["ai_coach_last_diff"] = diff

    diff = st.session_state.get("ai_coach_last_diff")
    if diff is None:
        return

    st.markdown(f"**Mode:** `{diff.source_mode}` | **Proposed changes:** {len(diff.field_diffs)}")
    if diff.rationale:
        st.caption(diff.rationale)
    for warning in diff.warnings:
        st.warning(warning)

    if not diff.field_diffs:
        st.info("No profile changes were proposed for that description. Add specific goals, pay, or dealbreakers.")
        return

    st.dataframe(
        [
            {
                "Field": item.field_path,
                "Before": str(item.before_value),
                "After": str(item.after_value),
            }
            for item in diff.field_diffs
        ],
        hide_index=True,
        width="stretch",
    )
    with st.expander("Unified profile.yaml diff"):
        st.code(diff.unified_yaml_diff, language="diff")

    confirm_apply = st.checkbox(
        "I reviewed this profile.yaml diff and confirm applying it to my workspace.",
        key="ai_coach_confirm_apply",
    )
    if st.button(
        "Apply criteria diff",
        type="primary",
        disabled=not confirm_apply,
        key="ai_coach_apply_btn",
    ):
        if _check_hosted_write_quota(root):
            try:
                apply_criteria_coach_diff(root, diff, confirmed=True)
            except (CriteriaCoachError, WorkspaceProfileError) as exc:
                st.error(str(exc))
            else:
                st.session_state.pop("ai_coach_last_diff", None)
                st.success("Applied confirmed criteria updates to profile.yaml.")


def _render_fit_assist_tab(profile: WorkspaceProfile | None) -> None:
    st.subheader("Fit & Company Discovery Assist")
    st.caption(
        "Generates adjacent-title and company suggestions strictly separated from deterministic "
        "scores and clearly badged for human verification before scanning."
    )
    if profile is None:
        st.info("Configure a workspace profile first to preview company & title suggestions.")
        return

    if st.button("Preview adjacent titles & company ideas", key="ai_fit_preview_btn"):
        try:
            suggestions = build_ai_company_suggestions(profile, model_fn=None)
        except AIFitAssistError as exc:
            st.error(str(exc))
        else:
            st.session_state["ai_fit_last_suggestions"] = suggestions

    suggestions = st.session_state.get("ai_fit_last_suggestions")
    if suggestions is None:
        return

    st.info(f"Badge: **{suggestions.badge}** | AI enabled: `{suggestions.ai_enabled}`")
    for warning in suggestions.warnings:
        st.warning(warning)

    if suggestions.adjacent_titles:
        st.markdown("#### Adjacent role titles to explore")
        st.dataframe(
            [
                {
                    "Suggested title": item.title,
                    "Badge": item.badge,
                    "Status": item.verification_status,
                }
                for item in suggestions.adjacent_titles
            ],
            hide_index=True,
            width="stretch",
        )
    if suggestions.companies:
        st.markdown("#### Suggested companies (verify official URL in Discover Companies first)")
        st.dataframe(
            [
                {
                    "Company": item.company_name,
                    "Rationale": item.rationale,
                    "Badge": item.badge,
                    "Status": item.verification_status,
                }
                for item in suggestions.companies
            ],
            hide_index=True,
            width="stretch",
        )
    if not suggestions.adjacent_titles and not suggestions.companies:
        st.info(
            "No suggestions offline — live provider wiring is a later slice. The offline engine "
            "does not generate adjacent titles or companies; nothing was sent to any provider."
        )


def _render_claim_verifier_tab(root: Path) -> None:
    st.subheader("Deterministic Claim Verifier (100% Offline)")
    st.caption(
        "Checks draft sentences against your workspace `MASTER_RESUME.md` evidence lines and "
        "flags any untraced numbers, percentages, dollar amounts, dates, degrees, certifications, "
        "clearances, titles, or employer names. A line's status means whether its claims are "
        "traced to the master resume."
    )
    evidence_sources = _load_workspace_evidence_sources(root)
    if not evidence_sources:
        st.warning("No lines found in `resumes/source/MASTER_RESUME.md` to verify against.")
        return

    st.caption(f"Loaded {len(evidence_sources)} verified source lines from `resumes/source/MASTER_RESUME.md`.")
    draft_text = st.text_area(
        "Paste draft resume or cover-letter lines (one sentence or bullet per line)",
        height=160,
        placeholder="Paste lines from a tailored resume or cover letter to verify against your master resume...",
        key="claim_verifier_input",
    )
    if st.button(
        "Verify claims against workspace evidence",
        type="primary",
        disabled=not draft_text.strip(),
        key="claim_verifier_run_btn",
    ):
        all_source_ids = tuple(src.source_id for src in evidence_sources)
        sentences = tuple(
            DraftSentence(text=line.strip().lstrip("-* ").strip(), cited_source_ids=all_source_ids)
            for line in draft_text.splitlines()
            if line.strip()
        )
        try:
            report = verify_grounded_draft(sentences, evidence_sources)
        except ClaimVerifierError as exc:
            st.error(str(exc))
        else:
            st.session_state["claim_verifier_last_report"] = report

    report = st.session_state.get("claim_verifier_last_report")
    if report is None:
        return

    with st.container(horizontal=True):
        st.metric("Strict check", "Passed" if report.passed_strict else "Flagged", border=True)
        st.metric("Verbatim lines", report.verbatim_count, border=True)
        st.metric("Human review lines", report.human_review_count, border=True)
        st.metric("Flagged violations", len(report.violations), border=True)

    st.dataframe(
        [
            {
                "Line": item.sentence_index + 1,
                "Status": item.status,
                "Human review": "Yes" if item.requires_human_review else "No",
                "Sentence": item.text,
                "Note": item.review_note,
            }
            for item in report.sentences
        ],
        hide_index=True,
        width="stretch",
    )
    if report.violations:
        st.warning(f"Found {len(report.violations)} untraced claim token(s) that must be removed or verified:")
        st.dataframe(
            [
                {
                    "Line": v.sentence_index + 1,
                    "Claim type": v.claim_type,
                    "Untraced token": v.token,
                    "Reason": v.reason,
                }
                for v in report.violations
            ],
            hide_index=True,
            width="stretch",
        )
