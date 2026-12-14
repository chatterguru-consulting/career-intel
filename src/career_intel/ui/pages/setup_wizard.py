"""Streamlit 5-minute interactive criteria & lifestyle setup wizard (Slice E2.2)."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import streamlit as st

from career_intel.bundle import (
    CareerBundleError,
    export_workspace_bundle,
    import_workspace_bundle,
    inspect_workspace_bundle,
)
from career_intel.hosted_session import MAX_SESSION_STORAGE_BYTES, session_storage_bytes
from career_intel.resume_import import (
    ResumeImportError,
    extract_resume_draft,
    import_resume_file_to_draft,
    save_approved_evidence_catalog,
)
from career_intel.setup_wizard import (
    COMMON_DEALBREAKERS,
    RELOCATION_POLICY_OPTIONS,
    REMOTE_PREFERENCE_OPTIONS,
    SENIORITY_LEVELS,
    WIZARD_REGION_PRESETS,
    SetupWizardError,
    SetupWizardInput,
    apply_setup_wizard,
    build_wizard_preview,
    parse_comma_or_line_list,
)
from career_intel.starter_packs import list_starter_packs


def _render_setup_wizard(root: Path, *, include_starter_files: bool = True) -> None:
    """Render the guided 5-step Criteria & Lifestyle Setup Wizard."""
    st.title("Setup & Criteria Wizard")
    st.caption(
        "Configure your personal job-search criteria in under 5 minutes. "
        "Nothing is written to disk until you review the preview and confirm."
    )

    packs = list_starter_packs()
    pack_ids = [pack.pack_id for pack in packs] or ["blank_custom"]
    pack_labels = {
        pack.pack_id: f"{pack.display_name} — {pack.summary}" for pack in packs
    }

    # Step 1: Goals & Seniority
    with st.container(border=True):
        st.subheader("1. Goals, Starter Pack & Seniority")
        col1, col2 = st.columns(2)
        with col1:
            display_name = st.text_input(
                "Your name or workspace label",
                value="",
                placeholder="e.g., Alex Rivera",
                key="wizard_display_name",
            )
            starter_pack_id = st.selectbox(
                "Starter domain pack",
                options=pack_ids,
                format_func=lambda pid: pack_labels.get(pid, pid),
                key="wizard_starter_pack",
            )
        with col2:
            seniority_keys = [item[0] for item in SENIORITY_LEVELS]
            seniority_map = dict(SENIORITY_LEVELS)
            seniority_level = st.selectbox(
                "Target seniority & scope",
                options=seniority_keys,
                index=1,
                format_func=lambda key: seniority_map.get(key, str(key)),
                key="wizard_seniority",
            )
            roles_raw = st.text_input(
                "Target role titles (comma-separated)",
                value="",
                placeholder="e.g., Staff Platform Engineer, Principal Data Architect",
                key="wizard_roles",
            )
        domains_raw = st.text_input(
            "Core skills & domains (comma-separated)",
            value="",
            placeholder="e.g., Python, PostgreSQL, Kubernetes, Distributed Systems",
            key="wizard_domains",
        )

    # Step 2: Location, Commute & Travel
    with st.container(border=True):
        st.subheader("2. Location, Commute & Travel")
        preset_keys = list(WIZARD_REGION_PRESETS.keys())
        col1, col2 = st.columns(2)
        with col1:
            region_preset_id = st.selectbox(
                "Home region preset",
                options=preset_keys,
                format_func=lambda key: (
                    str(WIZARD_REGION_PRESETS[key]["display_name"])
                    if key in WIZARD_REGION_PRESETS
                    else str(key)
                ),
                key="wizard_region_preset",
            )
            remote_keys = [item[0] for item in REMOTE_PREFERENCE_OPTIONS]
            remote_map = dict(REMOTE_PREFERENCE_OPTIONS)
            remote_preference = st.selectbox(
                "Remote & hybrid preference",
                options=remote_keys,
                format_func=lambda key: remote_map.get(key, str(key)),
                key="wizard_remote_pref",
            )
        with col2:
            reloc_keys = [item[0] for item in RELOCATION_POLICY_OPTIONS]
            reloc_map = dict(RELOCATION_POLICY_OPTIONS)
            relocation_policy = st.selectbox(
                "Relocation stance",
                options=reloc_keys,
                format_func=lambda key: reloc_map.get(key, str(key)),
                key="wizard_relocation_policy",
            )
            max_travel_percent = int(
                st.slider(
                    "Maximum comfortable travel (%)",
                    min_value=0,
                    max_value=100,
                    value=15,
                    step=5,
                    key="wizard_max_travel",
                )
            )
        custom_home_raw = st.text_input(
            "Optional custom home cities / suburbs (comma-separated, overrides preset home zone)",
            value="",
            placeholder="Leave blank to use the selected preset",
            key="wizard_home_zones",
        )

    # Step 3: Compensation Floor & Target
    with st.container(border=True):
        st.subheader("3. Compensation Floor & Target (USD)")
        st.caption(
            "Leave any value at 0 if you prefer not to set a threshold yet. "
            "Your targets stay local on your machine."
        )
        c1, c2, c3 = st.columns(3)
        with c1:
            w2_baseline_raw = int(
                st.number_input(
                    "Current W-2 baseline ($/yr)",
                    min_value=0,
                    max_value=2_000_000,
                    value=0,
                    step=5_000,
                    key="wizard_w2_baseline",
                )
            )
        with c2:
            w2_min_raw = int(
                st.number_input(
                    "Worthwhile W-2 floor ($/yr)",
                    min_value=0,
                    max_value=2_000_000,
                    value=0,
                    step=5_000,
                    key="wizard_w2_min",
                )
            )
        with c3:
            w2_target_raw = int(
                st.number_input(
                    "Target W-2 pay ($/yr)",
                    min_value=0,
                    max_value=2_000_000,
                    value=0,
                    step=5_000,
                    key="wizard_w2_target",
                )
            )

    # Step 4: Dealbreakers
    with st.container(border=True):
        st.subheader("4. Dealbreakers")
        selected_dealbreakers = st.multiselect(
            "Select common dealbreakers",
            options=list(COMMON_DEALBREAKERS),
            default=[],
            key="wizard_dealbreakers_multi",
        )
        custom_dealbreakers_raw = st.text_input(
            "Other dealbreakers (comma-separated)",
            value="",
            placeholder="e.g., No equity-only roles, No early-morning standups",
            key="wizard_dealbreakers_custom",
        )

    # Step 5: Optional Consulting Lane
    with st.container(border=True):
        st.subheader("5. Optional Consulting / Advisory Lane")
        consulting_enabled = st.checkbox(
            "Track consulting, contract, or advisory leads in a separate lane",
            value=False,
            key="wizard_consulting_enabled",
        )
        business_name = ""
        c_base_raw = 0
        c_min_raw = 0
        c_target_raw = 0
        if consulting_enabled:
            business_name = st.text_input(
                "Practice or business name (optional)",
                value="",
                placeholder="e.g., Rivera Advisory LLC",
                key="wizard_business_name",
            )
            hc1, hc2, hc3 = st.columns(3)
            with hc1:
                c_base_raw = int(
                    st.number_input(
                        "Current hourly baseline ($/hr)",
                        min_value=0,
                        max_value=5_000,
                        value=0,
                        step=10,
                        key="wizard_consulting_baseline",
                    )
                )
            with hc2:
                c_min_raw = int(
                    st.number_input(
                        "Minimum hourly floor ($/hr)",
                        min_value=0,
                        max_value=5_000,
                        value=0,
                        step=10,
                        key="wizard_consulting_min",
                    )
                )
            with hc3:
                c_target_raw = int(
                    st.number_input(
                        "Target hourly rate ($/hr)",
                        min_value=0,
                        max_value=5_000,
                        value=0,
                        step=10,
                        key="wizard_consulting_target",
                    )
                )

    all_dealbreakers = tuple(
        dict.fromkeys(
            [*selected_dealbreakers, *parse_comma_or_line_list(custom_dealbreakers_raw)]
        )
    )
    wizard_input = SetupWizardInput(
        display_name=display_name,
        starter_pack_id=starter_pack_id,
        seniority_level=seniority_level,
        target_role_families=parse_comma_or_line_list(roles_raw),
        domains=parse_comma_or_line_list(domains_raw),
        region_preset_id=region_preset_id,
        home_zones=parse_comma_or_line_list(custom_home_raw),
        remote_preference=remote_preference,
        relocation_policy=relocation_policy,
        max_travel_percent=max_travel_percent,
        w2_baseline=w2_baseline_raw or None,
        w2_min=w2_min_raw or None,
        w2_target=w2_target_raw or None,
        consulting_hourly_baseline=c_base_raw or None,
        consulting_hourly_min=c_min_raw or None,
        consulting_hourly_target=c_target_raw or None,
        dealbreakers=all_dealbreakers,
        consulting_enabled=consulting_enabled,
        business_name=business_name,
        consulting_display_name=business_name,
    )

    # Preview & Explicit Confirmation
    with st.container(border=True):
        st.subheader("Preview & Save Workspace")
        st.caption(f"Target folder: `{root}`")
        preview = None
        try:
            preview = build_wizard_preview(wizard_input)
        except SetupWizardError as exc:
            st.warning(str(exc))

        if preview is not None:
            with st.expander("Preview generated profile.yaml", expanded=False):
                st.code(preview.profile_yaml, language="yaml")
            st.caption(
                "Files updated atomically on confirm: "
                + ", ".join(f"`{f}`" for f in preview.files_to_write)
            )
            confirmed = st.checkbox(
                "I reviewed the preview and confirm writing these workspace files",
                value=False,
                key="wizard_confirm_save",
            )
            if st.button(
                "Save workspace",
                type="primary",
                key="wizard_save_button",
            ):
                try:
                    result = apply_setup_wizard(
                        root,
                        wizard_input,
                        confirmed=confirmed,
                        include_starter_files=include_starter_files,
                    )
                except SetupWizardError as exc:
                    st.error(str(exc))
                else:
                    st.success(
                        f"Saved workspace for {result.profile.display_name} "
                        f"({len(result.files_written)} files ready)."
                    )


_WORKSPACE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def render_setup_wizard_page(
    workspaces_base: Path,
    *,
    active_root: Path | None = None,
) -> None:
    """Render Setup Wizard, Offline Resume Import, and Portable Bundle Export/Import."""
    resolved_active: Path | None = active_root
    if resolved_active is None:
        raw_active = st.session_state.get("career_intel_active_workspace")
        if isinstance(raw_active, str) and raw_active.strip():
            candidate = Path(raw_active)
            if candidate.is_dir():
                resolved_active = candidate

    tab_new, tab_import, tab_bundle = st.tabs(
        [
            "Create New Workspace",
            "Import Resume to Evidence",
            "Export / Import Bundle",
        ]
    )

    with tab_new:
        st.caption(f"New workspaces are created in `{workspaces_base}`.")
        name = st.text_input(
            "New workspace folder name",
            value="my-job-search",
            key="wizard_workspace_name",
            help="Letters, numbers, hyphens and underscores only.",
        ).strip()
        if not _WORKSPACE_NAME_RE.match(name):
            st.warning("Use letters, numbers, hyphens or underscores (up to 64 characters).")
        else:
            destination = Path(workspaces_base) / name
            if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
                st.warning(
                    f"`{destination.name}` already exists and holds files. Choose a new name; "
                    "the wizard never overwrites an existing workspace."
                )
            else:
                _render_setup_wizard(destination)
                st.caption("After saving, pick the new workspace in the sidebar's Workspace list.")

    with tab_import:
        _render_resume_import_tab(resolved_active)

    with tab_bundle:
        _render_bundle_tab(workspaces_base, resolved_active)


def _render_resume_import_tab(active_root: Path | None) -> None:
    st.subheader("Offline Resume Import → Evidence Catalog")
    st.caption(
        "Upload a `.md`, `.txt`, `.docx`, or `.pdf` resume or paste resume text below. "
        "Extraction runs 100% offline with deterministic rules and saves ONLY items you approve."
    )
    if active_root is None:
        st.info("Create or select an active workspace first to import resume evidence into it.")
        return

    uploaded = st.file_uploader(
        "Upload local resume (.md, .txt, .docx, .pdf)",
        type=["md", "txt", "docx", "pdf"],
        key="resume_import_uploader",
    )
    pasted = st.text_area(
        "Or paste resume text",
        height=180,
        placeholder="Paste resume sections, skills, and role highlights...",
        key="resume_import_pasted_text",
    )

    if st.button("Extract draft evidence (offline)", key="resume_import_extract_btn"):
        draft = None
        try:
            if uploaded is not None:
                suffix = Path(uploaded.name).suffix.lower() or ".txt"
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                    tmp.write(uploaded.getvalue())
                    tmp_path = Path(tmp.name)
                try:
                    draft = import_resume_file_to_draft(tmp_path)
                finally:
                    tmp_path.unlink(missing_ok=True)
            elif pasted.strip():
                draft = extract_resume_draft(pasted, source_format="text")
            else:
                st.warning("Upload a resume file or paste resume text first.")
        except ResumeImportError as exc:
            st.error(str(exc))
        else:
            if draft is not None:
                st.session_state["resume_import_draft"] = draft

    draft = st.session_state.get("resume_import_draft")
    if draft is None:
        return

    with st.container(horizontal=True):
        st.metric("Source format", draft.source_format, border=True)
        st.metric("Extracted capabilities", len(draft.capabilities), border=True)
        st.metric("Detected sections", len(draft.sections), border=True)

    for warning in draft.warnings:
        st.warning(warning)

    if not draft.capabilities:
        st.info("No candidate evidence items were detected from this text.")
        return

    st.markdown("#### Review & approve extracted evidence items")
    st.caption("Nothing is approved by default: tick each item the resume really supports.")
    approved_ids: list[str] = []
    for cap in draft.capabilities:
        with st.container(border=True):
            checked = st.checkbox(
                f"**{cap.display_name}** (`{cap.evidence_state}`) — terms: {', '.join(cap.match_terms[:6])}",
                value=False,
                key=f"resume_import_cap_{cap.capability_id}",
            )
            if cap.evidence_anchors:
                st.markdown(
                    "Evidence from your resume:\n"
                    + "\n".join(f"- {anchor}" for anchor in cap.evidence_anchors)
                )
            else:
                st.caption("No resume line was anchored to this item.")
            for caution in cap.cautions:
                if caution:
                    st.caption(f"Caution: {caution}")
        if checked:
            approved_ids.append(cap.capability_id)

    replace_existing = st.checkbox(
        "Replace existing config/qualification_evidence.yaml (required if workspace already has an evidence catalog)",
        value=False,
        key="resume_import_replace_existing",
    )
    confirm_save = st.checkbox(
        f"I reviewed these items and confirm saving {len(approved_ids)} approved capability entries to `{active_root.name}`.",
        value=False,
        key="resume_import_confirm_save",
    )
    if st.button(
        "Save approved evidence catalog",
        type="primary",
        disabled=not confirm_save or not approved_ids,
        key="resume_import_save_btn",
    ):
        try:
            saved = save_approved_evidence_catalog(
                active_root,
                draft,
                approved_ids=approved_ids,
                confirmed=True,
                replace_existing=replace_existing,
            )
        except ResumeImportError as exc:
            st.error(str(exc))
        else:
            st.success(
                f"Saved {saved.approved_count} approved capability entries "
                f"({saved.total_saved_capabilities} total in `{saved.output_path.name}`)."
            )


def _hosted_bundle_quota_error(workspaces_base: Path, incoming_bytes: int) -> str:
    """In hosted mode, explain why a bundle of ``incoming_bytes`` would exceed the session quota.

    Returns "" when the import fits, or when running locally (no quota applies).
    """
    if not st.session_state.get("career_intel_hosted_mode"):
        return ""
    # Hosted workspaces live in <session>/workspaces; the quota covers the whole session.
    session_root = Path(workspaces_base).parent
    used = session_storage_bytes(session_root)
    limit = MAX_SESSION_STORAGE_BYTES
    if used + int(incoming_bytes) <= limit:
        return ""
    return (
        f"This bundle needs {int(incoming_bytes):,} bytes, but the hosted demo session has "
        f"{max(0, limit - used):,} of {limit:,} bytes left. Nothing was imported. Click "
        "Reset Demo Session to free space, or import it in the local Desktop App."
    )


def _render_bundle_tab(workspaces_base: Path, active_root: Path | None) -> None:
    st.subheader("Portable Workspace Bundle (.careerbundle.zip)")
    st.caption(
        "Move your profile, evidence catalog, watchlists, drafts, and pursuits between "
        "devices in a deterministic archive. Secrets and API keys are never exported."
    )

    with st.container(border=True):
        st.markdown("#### Export active workspace")
        if active_root is None:
            st.info("Select an active workspace first to export a portable bundle.")
        else:
            confirm_export = st.checkbox(
                f"I confirm packaging `{active_root.name}` into a portable `.careerbundle.zip` archive.",
                key="bundle_export_confirm",
            )
            if st.button(
                "Prepare portable bundle",
                type="primary",
                disabled=not confirm_export,
                key="bundle_export_prepare_btn",
            ):
                try:
                    exported = export_workspace_bundle(active_root)
                except CareerBundleError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["bundle_export_result"] = exported
                    st.session_state["bundle_export_filename"] = f"{active_root.name}.careerbundle.zip"
                    st.success(
                        f"Prepared {len(exported.files)} files ({exported.total_bytes:,} bytes, "
                        f"SHA-256 `{exported.sha256[:12]}`)."
                    )

            exported = st.session_state.get("bundle_export_result")
            filename = st.session_state.get("bundle_export_filename", "workspace.careerbundle.zip")
            if exported is not None:
                st.download_button(
                    f"Download {filename}",
                    data=exported.bundle_bytes,
                    file_name=filename,
                    mime="application/zip",
                    key=f"bundle_export_download_{exported.sha256[:12]}",
                )

    with st.container(border=True):
        st.markdown("#### Import portable bundle into a new workspace")
        uploaded_bundle = st.file_uploader(
            "Upload .careerbundle.zip archive",
            type=["zip"],
            key="bundle_import_uploader",
        )
        if uploaded_bundle is None:
            return
        raw_bytes = uploaded_bundle.getvalue()
        try:
            inspection = inspect_workspace_bundle(raw_bytes)
        except CareerBundleError as exc:
            st.error(str(exc))
            return

        st.caption(
            f"Verified archive: {len(inspection.files)} safe files "
            f"({inspection.total_bytes:,} bytes, manifest={'yes' if inspection.has_manifest else 'no'})."
        )
        quota_error = _hosted_bundle_quota_error(workspaces_base, inspection.total_bytes)
        if quota_error:
            st.error(quota_error)
            return
        target_name = st.text_input(
            "Destination workspace folder name",
            value="imported-workspace",
            key="bundle_import_target_name",
        ).strip()
        if not _WORKSPACE_NAME_RE.match(target_name):
            st.warning("Use letters, numbers, hyphens or underscores (up to 64 characters).")
            return
        dest = Path(workspaces_base) / target_name
        confirm_import = st.checkbox(
            f"I reviewed this bundle and confirm importing into `{dest.name}`.",
            key="bundle_import_confirm",
        )
        if st.button(
            "Import bundle",
            type="primary",
            disabled=not confirm_import,
            key="bundle_import_submit_btn",
        ):
            try:
                imported = import_workspace_bundle(raw_bytes, dest, confirmed=True)
            except CareerBundleError as exc:
                st.error(str(exc))
            else:
                st.success(
                    f"Imported {len(imported.files_written)} files into `{imported.destination.name}`. "
                    "Select it from the sidebar Workspace switcher."
                )

