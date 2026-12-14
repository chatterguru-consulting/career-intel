"""Streamlit AppTest coverage for Slice E8.2 (Full Career Document Studio UI)."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

from career_intel.discovery import DiscoveryCandidate, save_candidate
from career_intel.starter_packs import initialize_workspace_from_pack


def _seed_workspace_with_accepted_job(tmp_path: Path) -> tuple[Path, str]:
    ws = tmp_path / "ws_e82"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    cid = "cand_doc_studio"
    cand = DiscoveryCandidate(
        candidate_id=cid,
        company="Cedar Cloud",
        title="Principal Platform Engineer",
        location="Remote (US)",
        work_model="remote",
        compensation_text="$200,000 - $240,000",
        canonical_source_url="https://boards.greenhouse.io/cedarcloud/jobs/500",
        source_name="greenhouse",
        opportunity_type="W-2 job",
        discovery_status="accepted",
        public_content=(
            "Lead distributed Python and Kubernetes platform architecture. "
            "Required: 8+ years software engineering, cloud reliability, API design. "
            "Compensation: $200,000 - $240,000."
        ),
        public_content_available=True,
    )
    save_candidate(cand, ws / "data" / "discovery" / "inbox" / f"{cid}.json")
    return ws, cid


def _render_studio(root_text: str):
    from pathlib import Path as _Path

    from career_intel.ui.pages.resume_studio import _render_resume_studio

    _render_resume_studio(_Path(root_text))


def test_document_studio_all_four_tabs_save_and_export(tmp_path):
    ws, _ = _seed_workspace_with_accepted_job(tmp_path)
    app = AppTest.from_function(_render_studio, args=(str(ws),)).run(timeout=25)
    assert not app.exception
    # No download buttons before explicit confirmation/export!
    assert len(app.get("download_button")) == 0
    cid = str(app.selectbox(key="resume_studio_candidate").value)

    # 1. Save Tailored Resume draft, then export Styled DOCX + PDF package (preset).
    app.checkbox(key=f"resume_studio_confirm_{cid}").check().run(timeout=25)
    app.button(key=f"resume_studio_save_{cid}").click().run(timeout=25)
    assert not app.exception

    # Reload workspace so saved_drafts picks up the new draft and unlocks styled PDF export.
    app = AppTest.from_function(_render_studio, args=(str(ws),)).run(timeout=25)
    assert not app.exception
    export_confirm = next(c for c in app.checkbox if "styled DOCX + PDF" in c.label)
    export_confirm.check().run(timeout=25)
    export_btn = next(b for b in app.button if b.label == "Export styled DOCX + PDF")
    export_btn.click().run(timeout=25)
    assert not app.exception
    assert any("DOCX/PDF text parity=verified" in s.value for s in app.success)

    # 2. Save Cover Letter package (Markdown + manifest + DOCX).
    app.checkbox(key=f"cover_letter_confirm_{cid}").check().run(timeout=25)
    app.button(key=f"cover_letter_save_{cid}").click().run(timeout=25)
    assert not app.exception
    assert any(
        s.value.startswith("Saved resumes/tailored/") and "cover" in s.value and ".docx" in s.value
        for s in app.success
    )
    downloads = [b.label for b in app.get("download_button")]
    assert any("cover" in label and label.endswith(".docx") for label in downloads)
    tailored_files = [p.name for p in (ws / "resumes" / "tailored").iterdir()]
    assert any(name.endswith(".pdf") for name in tailored_files)
    assert any("cover" in name and name.endswith(".docx") for name in tailored_files)

    # 3. Save Full Multi-Page CV package.
    app.checkbox(key="cv_builder_confirm").check().run(timeout=25)
    app.button(key="cv_builder_save").click().run(timeout=25)
    assert not app.exception
    tailored_files = [p.name for p in (ws / "resumes" / "tailored").iterdir()]
    assert any("cv" in name and name.endswith(".docx") for name in tailored_files)
    assert any(s.value.startswith("Saved resumes/tailored/") and "roles)." in s.value for s in app.success)
    downloads = [b.label for b in app.get("download_button")]
    assert any("cv" in label and label.endswith(".docx") for label in downloads)

    # 4. Save Interview Prep & Referral Brief.
    app.checkbox(key=f"interview_prep_confirm_{cid}").check().run(timeout=25)
    app.button(key=f"interview_prep_save_{cid}").click().run(timeout=25)
    assert not app.exception
    assert any(s.value.startswith("Saved resumes/tailored/interview-prep-") for s in app.success)
    tailored_files = [p.name for p in (ws / "resumes" / "tailored").iterdir()]
    assert any(name.startswith("interview-prep-") and name.endswith(".md") for name in tailored_files)


def test_full_cv_tab_works_even_without_accepted_opportunities(tmp_path):
    ws = tmp_path / "ws_e82_cv_only"
    initialize_workspace_from_pack("aerospace_rf_hardware", ws, confirmed=True)
    app = AppTest.from_function(_render_studio, args=(str(ws),)).run(timeout=25)
    assert not app.exception
    assert any("Full Multi-Page CV Builder" in s.value for s in app.subheader)
    app.checkbox(key="cv_builder_confirm").check().run(timeout=25)
    app.button(key="cv_builder_save").click().run(timeout=25)
    assert not app.exception
    assert any(p.name.endswith(".docx") for p in (ws / "resumes" / "tailored").iterdir())


def test_no_accepted_opportunity_shows_info_messages(tmp_path):
    ws = tmp_path / "ws_e82_none"
    initialize_workspace_from_pack("aerospace_rf_hardware", ws, confirmed=True)
    for accepted in (ws / "data" / "discovery" / "accepted").glob("*.json"):
        accepted.unlink()
    app = AppTest.from_function(_render_studio, args=(str(ws),)).run(timeout=25)
    assert not app.exception
    assert not any(s.label == "Accepted opportunity" for s in app.selectbox)
    infos = [i.value for i in app.info]
    assert any("unlock tailored resume drafts" in text for text in infos)
    assert any("draft a targeted cover letter" in text for text in infos)
    assert any("generate an interview prep brief" in text for text in infos)


def test_accepted_opportunity_selector_renders_above_tabs(tmp_path):
    ws, _ = _seed_workspace_with_accepted_job(tmp_path)
    app = AppTest.from_function(_render_studio, args=(str(ws),)).run(timeout=25)
    assert not app.exception
    main = list(app.main.children.values())
    select_index = next(
        i for i, node in enumerate(main)
        if getattr(node, "label", None) == "Accepted opportunity"
    )
    tabs_index = next(
        i for i, node in enumerate(main) if getattr(node, "type", None) == "tab_container"
    )
    assert select_index < tabs_index


def test_empty_cv_section_choice_warns_instead_of_building_all(tmp_path):
    ws = tmp_path / "ws_e82_empty_cv"
    initialize_workspace_from_pack("aerospace_rf_hardware", ws, confirmed=True)
    app = AppTest.from_function(_render_studio, args=(str(ws),)).run(timeout=25)
    app.multiselect(key="cv_builder_sections").set_value([]).run(timeout=25)
    assert not app.exception
    assert any("Choose at least one CV section" in w.value for w in app.warning)
    assert not any(b.key == "cv_builder_save" for b in app.button)


def test_download_refuses_stored_path_outside_tailored_dir(tmp_path):
    ws = tmp_path / "ws_e82_outside"
    initialize_workspace_from_pack("aerospace_rf_hardware", ws, confirmed=True)
    outside = tmp_path / "outside.docx"
    outside.write_bytes(b"synthetic")
    app = AppTest.from_function(_render_studio, args=(str(ws),))
    app.session_state["cv_builder_saved_docx"] = str(outside)
    app.run(timeout=25)
    assert not app.exception
    assert len(app.get("download_button")) == 0

