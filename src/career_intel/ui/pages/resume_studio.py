"""Focused Streamlit page for the local evidence-grounded Career Document Studio."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from career_intel.cover_letter_studio import (
    CoverLetterStudioError,
    build_cover_letter_draft,
    render_cover_letter_markdown,
    save_cover_letter_package,
)
from career_intel.cv_builder import (
    DEFAULT_CV_SECTION_ORDER,
    SECTION_DISPLAY_TITLES,
    CVBuilderError,
    build_full_cv_draft,
    render_cv_markdown,
    save_cv_package,
)
from career_intel.document_export import (
    STYLE_PRESETS,
    DocumentExportError,
    default_export_slug,
    export_document_package,
)
from career_intel.interview_prep import (
    InterviewPrepError,
    build_interview_prep_brief,
    render_interview_prep_markdown,
    save_interview_prep_brief,
)
from career_intel.resume_docx_export import (
    ResumeDocxExportError,
    export_reviewed_draft_to_docx,
    preview_reviewed_draft_docx,
    read_exported_docx,
)
from career_intel.resume_studio import (
    ResumeStudioDraft,
    ResumeStudioError,
    build_resume_studio_draft,
    load_resume_studio_workspace,
    render_draft_markdown,
    save_resume_studio_draft,
)
from career_intel.ui import shared


def _escape_text(value: str) -> str:
    return shared._escape_markdown(value).replace("$", r"\$")


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _tailored_output_file(root: Path, stored: object) -> Path | None:
    """Return a stored output path only if it re-resolves inside resumes/tailored/."""
    if not isinstance(stored, str) or not stored:
        return None
    try:
        tailored_dir = (Path(root) / "resumes" / "tailored").resolve()
        candidate = Path(stored).resolve()
    except (OSError, RuntimeError):
        return None
    if not candidate.is_relative_to(tailored_dir) or not candidate.is_file():
        return None
    return candidate


def _render_resume_studio(root: Path) -> None:
    """Render the multi-artifact Career Document Studio with confirmed save boundaries."""
    st.title("Resume Studio")
    st.caption(
        "Build evidence-grounded tailored resumes, cover letters, full multi-page CVs, "
        "styled DOCX/PDF exports, and copy-only interview prep & referral briefs."
    )

    workspace = load_resume_studio_workspace(root)
    for warning in workspace.warnings:
        st.warning(f"{warning.source}: {warning.message}")

    if not workspace.master_resume_available:
        st.error(
            "resumes/source/MASTER_RESUME.md is required before generating drafts."
        )
        return

    selected_id: str | None = None
    if workspace.accepted_opportunities:
        by_id = {
            choice.candidate_id: choice for choice in workspace.accepted_opportunities
        }
        selected_id = st.selectbox(
            "Accepted opportunity",
            list(by_id),
            format_func=lambda value: by_id[value].display_label,
            key="resume_studio_candidate",
        )

    tab_resume, tab_cover, tab_cv, tab_prep = st.tabs(
        [
            "Tailored Resume",
            "Cover Letter Studio",
            "Full Multi-Page CV",
            "Interview Prep & Referral",
        ]
    )

    with tab_resume:
        _render_tailored_resume_tab(root, workspace, selected_id)
    with tab_cover:
        _render_cover_letter_tab(root, selected_id)
    with tab_cv:
        _render_full_cv_tab(root)
    with tab_prep:
        _render_interview_prep_tab(root, selected_id)


def _render_tailored_resume_tab(root: Path, workspace, selected_id: str | None) -> None:
    if selected_id is None:
        st.info(
            "No accepted opportunities are available yet. Accept and promote an "
            "opportunity in Review Inbox first to unlock tailored resume drafts."
        )
        _render_saved_drafts(workspace.saved_drafts)
        _render_docx_export_panel(root, workspace.saved_drafts)
        _render_styled_pdf_export_panel(root, workspace.saved_drafts)
        return

    try:
        draft = build_resume_studio_draft(root, selected_id)
    except ResumeStudioError as exc:
        st.error(str(exc))
        return

    _render_draft_preview(draft)
    _render_save_controls(root, draft)
    _render_saved_drafts(workspace.saved_drafts)
    _render_docx_export_panel(root, workspace.saved_drafts)
    _render_styled_pdf_export_panel(root, workspace.saved_drafts)


def _render_cover_letter_tab(root: Path, selected_id: str | None) -> None:
    st.subheader("Cover Letter Studio")
    st.caption(
        "Drafts a posting-specific cover letter grounded strictly in verified evidence "
        "matches. Never fabricates metrics or experience."
    )
    if selected_id is None:
        st.info(
            "Accept and promote an opportunity in Review Inbox first to draft a targeted cover letter."
        )
        return
    try:
        draft = build_cover_letter_draft(root, selected_id)
    except CoverLetterStudioError as exc:
        st.error(str(exc))
        return

    with st.container(horizontal=True):
        st.metric("Primary angle", draft.primary_angle or "General", border=True)
        st.metric("Paragraphs", len(draft.paragraphs), border=True)
        st.metric("Verified evidence links", len(draft.verified_capability_ids), border=True)
        st.metric("Unresolved requirements", len(draft.unresolved_required_items), border=True)

    for warning in draft.warnings:
        st.warning(warning)

    st.markdown("#### Cover letter preview")
    st.code(render_cover_letter_markdown(draft), language="markdown")

    with st.container(border=True):
        st.subheader("Save cover letter package")
        slug = st.text_input(
            "Cover letter filename slug",
            value=draft.suggested_slug,
            key=f"cover_letter_slug_{selected_id}",
        )
        include_docx = st.checkbox(
            "Also generate ATS-friendly DOCX file",
            value=True,
            key=f"cover_letter_include_docx_{selected_id}",
        )
        confirmed = st.checkbox(
            "I have reviewed this cover letter draft and confirm saving it under resumes/tailored/.",
            key=f"cover_letter_confirm_{selected_id}",
        )
        if st.button(
            "Save cover letter",
            type="primary",
            disabled=not confirmed,
            key=f"cover_letter_save_{selected_id}",
        ):
            try:
                saved = save_cover_letter_package(
                    root,
                    draft,
                    confirmed=True,
                    slug=slug,
                    include_docx=include_docx,
                )
            except CoverLetterStudioError as exc:
                st.error(str(exc))
            else:
                st.session_state[f"cover_letter_saved_docx_{selected_id}"] = (
                    str(saved.docx_path) if saved.docx_path is not None else ""
                )
                st.success(
                    f"Saved resumes/tailored/{saved.markdown_path.name} and {saved.manifest_path.name}"
                    + (f" + {saved.docx_path.name}" if saved.docx_path else "")
                    + "."
                )

        docx_path = _tailored_output_file(
            root, st.session_state.get(f"cover_letter_saved_docx_{selected_id}", "")
        )
        if docx_path is not None:
            st.download_button(
                f"Download {docx_path.name}",
                data=docx_path.read_bytes(),
                file_name=docx_path.name,
                mime=DOCX_MIME,
                key=f"cover_letter_download_{selected_id}_{docx_path.name}",
            )


def _render_full_cv_tab(root: Path) -> None:
    st.subheader("Full Multi-Page CV Builder")
    st.caption(
        "Builds a full academic/executive CV from MASTER_RESUME.md and optional CV sections "
        "(publications, presentations, patents, grants, teaching, advisory, honors) without 2-page limits."
    )
    selected_sections = st.multiselect(
        "CV sections (in order)",
        list(DEFAULT_CV_SECTION_ORDER),
        default=list(DEFAULT_CV_SECTION_ORDER),
        format_func=lambda key: SECTION_DISPLAY_TITLES.get(key, key.title()),
        key="cv_builder_sections",
    )
    if not selected_sections:
        # An empty choice must not fall back to the default (every section).
        st.warning("Choose at least one CV section to build the full CV.")
        return
    try:
        draft = build_full_cv_draft(root, section_order=tuple(selected_sections))
    except CVBuilderError as exc:
        st.error(str(exc))
        return

    with st.container(horizontal=True):
        st.metric("Roles preserved", len(draft.experience), border=True)
        st.metric("Education entries", len(draft.education), border=True)
        st.metric("Publications / Patents", len(draft.publications) + len(draft.patents), border=True)
        st.metric("Source files", len(draft.sources), border=True)

    for warning in draft.warnings:
        st.warning(warning)

    st.markdown("#### Full CV Markdown preview")
    st.code(render_cv_markdown(draft), language="markdown")

    with st.container(border=True):
        st.subheader("Save full CV package")
        slug = st.text_input(
            "CV filename slug",
            value=draft.suggested_slug,
            key="cv_builder_slug",
        )
        include_docx = st.checkbox(
            "Also generate multi-page DOCX file",
            value=True,
            key="cv_builder_include_docx",
        )
        confirmed = st.checkbox(
            "I have reviewed this full CV draft and confirm saving it under resumes/tailored/.",
            key="cv_builder_confirm",
        )
        if st.button(
            "Save full CV",
            type="primary",
            disabled=not confirmed,
            key="cv_builder_save",
        ):
            try:
                saved = save_cv_package(
                    root,
                    draft,
                    confirmed=True,
                    slug=slug,
                    include_docx=include_docx,
                )
            except CVBuilderError as exc:
                st.error(str(exc))
            else:
                st.session_state["cv_builder_saved_docx"] = (
                    str(saved.docx_path) if saved.docx_path is not None else ""
                )
                st.success(
                    f"Saved resumes/tailored/{saved.markdown_path.name} and {saved.manifest_path.name}"
                    + (f" + {saved.docx_path.name}" if saved.docx_path else "")
                    + f" ({saved.role_count} roles)."
                )

        docx_path = _tailored_output_file(
            root, st.session_state.get("cv_builder_saved_docx", "")
        )
        if docx_path is not None:
            st.download_button(
                f"Download {docx_path.name}",
                data=docx_path.read_bytes(),
                file_name=docx_path.name,
                mime=DOCX_MIME,
                key=f"cv_builder_download_{docx_path.name}",
            )


def _render_interview_prep_tab(root: Path, selected_id: str | None) -> None:
    st.subheader("Interview Prep & Copy-Only Referral Brief")
    st.caption(
        "Generates deterministic interview talking points, gaps to prepare for, questions to ask, "
        "pay talking points, and a copy-only referral note. Never emails or contacts anyone."
    )
    if selected_id is None:
        st.info(
            "Accept and promote an opportunity in Review Inbox first to generate an interview prep brief."
        )
        return
    try:
        brief = build_interview_prep_brief(root, selected_id)
    except InterviewPrepError as exc:
        st.error(str(exc))
        return

    with st.container(horizontal=True):
        st.metric("Matched strengths", len(brief.matched_strengths), border=True)
        st.metric("Gaps to prepare", len(brief.gaps_to_prepare), border=True)
        st.metric("Questions to ask", len(brief.questions_to_ask), border=True)
        st.metric("Pay talking points", len(brief.pay_talking_points), border=True)

    for warning in brief.warnings:
        st.warning(warning)

    st.markdown("#### Copy-only referral note (never auto-sent)")
    st.code(brief.referral_note, language="markdown")

    with st.expander("Full interview prep Markdown preview", expanded=True):
        st.code(render_interview_prep_markdown(brief), language="markdown")

    with st.container(border=True):
        st.subheader("Save interview prep brief")
        slug = st.text_input(
            "Brief filename slug",
            value=brief.suggested_slug,
            key=f"interview_prep_slug_{selected_id}",
        )
        confirmed = st.checkbox(
            "I confirm saving this local interview prep brief under resumes/tailored/.",
            key=f"interview_prep_confirm_{selected_id}",
        )
        if st.button(
            "Save interview prep brief",
            type="primary",
            disabled=not confirmed,
            key=f"interview_prep_save_{selected_id}",
        ):
            try:
                saved_path = save_interview_prep_brief(
                    root,
                    brief,
                    confirmed=True,
                    slug=slug,
                )
            except InterviewPrepError as exc:
                st.error(str(exc))
            else:
                st.success(f"Saved resumes/tailored/{saved_path.name}.")


def _render_draft_preview(draft: ResumeStudioDraft) -> None:
    req = draft.assessment.required_coverage
    pref = draft.assessment.preferred_coverage
    with st.container(horizontal=True):
        st.metric("Primary angle", draft.primary_angle, border=True)
        st.metric("Evidence strength", draft.evidence_strength.title(), border=True)
        st.metric(
            "Required direct / verify",
            f"{req.direct} / {req.verify + req.adjacent}",
            border=True,
        )
        st.metric("Traced claims", len(draft.evidence_map), border=True)

    with st.container(border=True):
        st.subheader("Target positioning")
        st.markdown(f"**Headline:** {_escape_text(draft.suggested_headline)}")
        st.markdown(f"**Opening summary:** {_escape_text(draft.opening_summary)}")
        st.caption(
            _escape_text(
                f"Contact profile: {draft.contact_profile}"
                + (
                    f" | Secondary angle: {draft.secondary_angle}"
                    if draft.secondary_angle
                    else ""
                )
            )
        )

    if draft.warnings or draft.unsupported_requirements:
        with st.container(border=True):
            st.subheader("Warnings & unsupported requirements")
            if draft.unsupported_requirements:
                st.warning(
                    "Requirements below remain Verify or Adjacent evidence and are "
                    "never filled with invented experience."
                )
                for item in draft.unsupported_requirements:
                    st.markdown(f"- {_escape_text(item)}")
            for note in draft.warnings:
                st.markdown(f"- {_escape_text(note)}")

    with st.container(border=True):
        st.subheader("Requirement coverage")
        st.caption(
            f"Required ({req.total}): {req.direct} direct, {req.adjacent} adjacent, "
            f"{req.verify} verify | Preferred ({pref.total}): {pref.direct} direct, "
            f"{pref.adjacent} adjacent, {pref.verify} verify"
        )
        if draft.assessment.requirements:
            st.dataframe(
                [
                    {
                        "Type": item.requirement_type.title(),
                        "Status": item.evidence_label,
                        "Requirement": item.statement,
                        "Anchors": " | ".join(item.evidence_anchors),
                    }
                    for item in draft.assessment.requirements
                ],
                hide_index=True,
                width="stretch",
            )
        else:
            st.caption("No explicit requirements were extracted from public text.")

    with st.container(border=True):
        st.subheader("Evidence traceability")
        st.dataframe(
            [
                {
                    "Draft section": entry.draft_section,
                    "Source ID": entry.source_id,
                    "Source": f"{entry.source_file} ({entry.source_section})",
                    "Matched terms": ", ".join(entry.matched_terms),
                    "Approved text": entry.text,
                }
                for entry in draft.evidence_map
            ],
            hide_index=True,
            width="stretch",
        )

    with st.container(border=True):
        st.subheader("Markdown draft preview")
        st.code(render_draft_markdown(draft), language="markdown")


def _render_save_controls(root: Path, draft: ResumeStudioDraft) -> None:
    with st.container(border=True):
        st.subheader("Save local tailored draft")
        st.caption(
            "Writes only ignored local Markdown (.md) and evidence manifest "
            "(.manifest.json) files under resumes/tailored/. The committed master "
            "resume is never modified."
        )
        slug = st.text_input(
            "Draft filename slug",
            value=draft.suggested_slug,
            key=f"resume_studio_slug_{draft.candidate_id}",
            help="Lowercase letters, numbers, hyphens, and underscores only.",
        )
        confirmed = st.checkbox(
            "I confirm writing or replacing this local tailored draft and manifest under resumes/tailored/.",
            key=f"resume_studio_confirm_{draft.candidate_id}",
        )
        submitted = st.button(
            "Save tailored draft",
            type="primary",
            disabled=not confirmed,
            key=f"resume_studio_save_{draft.candidate_id}",
        )
        if not submitted:
            return
        try:
            result = save_resume_studio_draft(
                root, draft, confirmed=confirmed, slug=slug
            )
        except ResumeStudioError as exc:
            st.error(str(exc))
            return
        action = "Replaced" if result.replaced_existing else "Saved"
        st.success(
            f"{action} resumes/tailored/{result.markdown_path.name} and "
            f"{result.manifest_path.name} ({result.evidence_count} traced claims)."
        )


def _render_saved_drafts(saved_drafts) -> None:
    if not saved_drafts:
        return
    with st.container(border=True):
        st.subheader("Saved local drafts")
        st.dataframe(
            [
                {
                    "Slug": item.slug,
                    "Title": item.target_title,
                    "Company": item.target_company,
                    "Angle": item.primary_angle,
                    "Traced claims": item.evidence_count,
                }
                for item in saved_drafts
            ],
            hide_index=True,
            width="stretch",
        )


def _render_docx_export_panel(root: Path, saved_drafts) -> None:
    if not saved_drafts:
        return
    with st.container(border=True):
        st.subheader("Export reviewed draft to DOCX")
        st.caption(
            "Exports strictly from an existing reviewed local draft and evidence "
            "manifest without regenerating content or modifying source files. "
            "Outputs stay ignored under resumes/tailored/."
        )
        by_slug = {item.slug: item for item in saved_drafts}
        source_slug = st.selectbox(
            "Reviewed local draft",
            list(by_slug),
            format_func=lambda value: (
                f"{by_slug[value].target_title} | {by_slug[value].target_company} ({value})"
            ),
            key="resume_studio_export_source",
        )
        export_slug = st.text_input(
            "Export DOCX filename slug",
            value=source_slug,
            key=f"resume_studio_export_slug_{source_slug}",
            help="Lowercase letters, numbers, hyphens, and underscores only.",
        )

        try:
            preview = preview_reviewed_draft_docx(
                root, source_slug, export_slug=export_slug
            )
        except ResumeDocxExportError as exc:
            st.error(str(exc))
            return

        layout = preview.layout
        with st.container(horizontal=True):
            st.metric("Estimated pages", layout.estimated_pages, border=True)
            st.metric("Section headings", layout.heading_count, border=True)
            st.metric("Bullets preserved", layout.bullet_count, border=True)
            st.metric("Clickable links", layout.hyperlink_count, border=True)

        st.caption(
            f"Source draft SHA-256: `{preview.document.source_markdown_sha256[:12]}` | "
            f"DOCX SHA-256 preview: `{preview.docx_sha256[:12]}`"
        )
        for advisory in layout.advisories:
            st.warning(advisory)

        verb = "replacing" if preview.will_replace_existing else "writing"
        confirmed = st.checkbox(
            f"I have reviewed this draft and confirm {verb} "
            f"resumes/tailored/{preview.suggested_export_slug}.docx and its export manifest.",
            key=f"resume_studio_export_confirm_{source_slug}",
        )
        submitted = st.button(
            "Export to DOCX",
            type="primary",
            disabled=not confirmed,
            key=f"resume_studio_export_submit_{source_slug}",
        )
        if submitted:
            try:
                result = export_reviewed_draft_to_docx(
                    root,
                    source_slug,
                    confirmed=confirmed,
                    export_slug=export_slug,
                )
            except ResumeDocxExportError as exc:
                st.error(str(exc))
            else:
                action = "Replaced" if result.replaced_existing else "Exported"
                st.success(
                    f"{action} resumes/tailored/{result.docx_path.name} and "
                    f"{result.export_manifest_path.name} "
                    f"(SHA-256 {result.docx_sha256[:12]}, ~{result.layout.estimated_pages} page(s))."
                )
        _render_docx_download(root, preview.suggested_export_slug)


def _render_styled_pdf_export_panel(root: Path, saved_drafts) -> None:
    if not saved_drafts:
        return
    with st.container(border=True):
        st.subheader("Styled ATS Presets & PDF Export")
        st.caption(
            "Export a reviewed draft in one of 3 ATS-friendly style presets with "
            "pure-Python PDF + DOCX content parity verification."
        )
        by_slug = {item.slug: item for item in saved_drafts}
        source_slug = st.selectbox(
            "Reviewed draft for styled export",
            list(by_slug),
            format_func=lambda value: (
                f"{by_slug[value].target_title} | {by_slug[value].target_company} ({value})"
            ),
            key="doc_export_source",
        )
        preset_ids = list(STYLE_PRESETS.keys())
        preset_id = st.selectbox(
            "ATS style preset",
            preset_ids,
            format_func=lambda pid: (
                f"{STYLE_PRESETS[pid].display_name} — {STYLE_PRESETS[pid].description}"
            ),
            key="doc_export_preset",
        )
        suggested_slug = default_export_slug(source_slug, preset_id)
        export_slug = st.text_input(
            "Styled export filename slug",
            value=suggested_slug,
            key=f"doc_export_slug_{source_slug}_{preset_id}",
        )
        confirmed = st.checkbox(
            f"I confirm exporting styled DOCX + PDF ({preset_id}) under resumes/tailored/.",
            key=f"doc_export_confirm_{source_slug}_{preset_id}",
        )
        if st.button(
            "Export styled DOCX + PDF",
            type="primary",
            disabled=not confirmed,
            key=f"doc_export_submit_{source_slug}_{preset_id}",
        ):
            try:
                result = export_document_package(
                    root,
                    source_slug,
                    preset_id=preset_id,
                    confirmed=True,
                    export_slug=export_slug,
                    include_docx=True,
                    include_pdf=True,
                )
            except DocumentExportError as exc:
                st.error(str(exc))
            else:
                st.session_state[f"doc_export_last_{source_slug}_{preset_id}"] = {
                    "docx": str(result.docx_path) if result.docx_path else "",
                    "pdf": str(result.pdf_path) if result.pdf_path else "",
                }
                st.success(
                    f"Exported {result.export_slug} ({result.preset_id}, {result.page_count_pdf} PDF page(s), "
                    f"DOCX/PDF text parity={'verified' if result.parity_verified else 'unchecked'})."
                )

        last_paths = st.session_state.get(f"doc_export_last_{source_slug}_{preset_id}")
        if isinstance(last_paths, dict):
            col_a, col_b = st.columns(2)
            dp = _tailored_output_file(root, last_paths.get("docx", ""))
            pp = _tailored_output_file(root, last_paths.get("pdf", ""))
            if dp is not None:
                with col_a:
                    st.download_button(
                        f"Download {dp.name}",
                        data=dp.read_bytes(),
                        file_name=dp.name,
                        mime=DOCX_MIME,
                        key=f"doc_export_dl_docx_{dp.name}",
                    )
            if pp is not None:
                with col_b:
                    st.download_button(
                        f"Download {pp.name}",
                        data=pp.read_bytes(),
                        file_name=pp.name,
                        mime="application/pdf",
                        key=f"doc_export_dl_pdf_{pp.name}",
                    )


def _render_docx_download(root: Path, export_slug: str) -> None:
    """Offer the confirmed, already-exported DOCX; never the unconfirmed preview."""
    payload = read_exported_docx(root, export_slug)
    if payload is None:
        return
    st.download_button(
        f"Download {export_slug}.docx",
        data=payload,
        file_name=f"{export_slug}.docx",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        key=f"resume_studio_docx_download_{export_slug}",
        help="Downloads the exported file whose hash matches its export manifest.",
    )
