"""Unit tests for offline rule-based resume import to evidence catalog (Slice E2.3)."""

from __future__ import annotations

import socket
import urllib.request
import zipfile
from pathlib import Path

import pytest

from career_intel.qualification_evidence import load_qualification_evidence_catalog
from career_intel.resume_import import (
    MAX_RESUME_IMPORT_BYTES,
    ResumeImportError,
    extract_resume_draft,
    import_resume_file_to_draft,
    save_approved_evidence_catalog,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SW_STARTER_RESUME = (
    REPO_ROOT / "examples" / "starter_packs" / "software_data" / "resumes" / "source" / "MASTER_RESUME.md"
)


def _write_fake_docx(path: Path, paragraphs: list[str]) -> Path:
    body = "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)
    return path


def test_offline_markdown_resume_extraction_and_approval_gate(tmp_path, monkeypatch):
    def _forbid_network(*args, **kwargs):
        raise AssertionError("Rule-based resume import must never access the network.")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    draft = import_resume_file_to_draft(SW_STARTER_RESUME)
    assert draft.source_format == "md"
    assert "experience" in draft.sections
    assert "education" in draft.sections

    cap_ids = {c.capability_id for c in draft.capabilities}
    assert {"python", "sql_data_platforms", "cloud_kubernetes", "distributed_backend_systems", "higher_education"} <= cap_ids
    # Every draft starts unapproved!
    assert all(c.approved is False for c in draft.capabilities)
    assert all(
        anchor.startswith("MASTER_RESUME:")
        for cap in draft.capabilities
        for anchor in cap.evidence_anchors
    )

    ws = tmp_path / "user_ws"
    ws.mkdir()

    # Refuses without confirmation
    with pytest.raises(ResumeImportError, match="Explicit confirmation"):
        save_approved_evidence_catalog(
            ws, draft, approved_ids=["python"], confirmed=False
        )
    assert not (ws / "config" / "qualification_evidence.yaml").exists()

    # Refuses with zero approved items
    with pytest.raises(ResumeImportError, match="Approve at least one"):
        save_approved_evidence_catalog(ws, draft, approved_ids=[], confirmed=True)

    # Saves ONLY explicitly approved capabilities + quantified_experience safeguard
    saved = save_approved_evidence_catalog(
        ws,
        draft,
        approved_ids=["python", "cloud_kubernetes"],
        confirmed=True,
    )
    assert saved.approved_count == 2
    assert saved.total_saved_capabilities == 3

    catalog = load_qualification_evidence_catalog(saved.output_path)
    saved_ids = {c.capability_id for c in catalog.capabilities}
    assert saved_ids == {"python", "cloud_kubernetes", "quantified_experience"}


def test_docx_import_extracts_capabilities_and_scrubs_contact_details(tmp_path):
    docx_path = _write_fake_docx(
        tmp_path / "candidate.docx",
        [
            "SUMMARY:",
            "Clinical informatics leader specializing in EHR, HL7, FHIR, and patient safety (contact: jane@example.com, (555) 555-0199).",
            "EXPERIENCE:",
            "Directed ambulatory clinical operations and led cross-functional accreditation readiness.",
            "EDUCATION:",
            "Master of Health Administration, Pacific State University.",
        ],
    )
    draft = import_resume_file_to_draft(docx_path)
    assert draft.source_format == "docx"
    cap_ids = {c.capability_id for c in draft.capabilities}
    assert {"clinical_informatics_ehr", "clinical_operations", "higher_education"} <= cap_ids

    # Emails and phone numbers must be scrubbed from evidence anchors.
    all_anchors = "\n".join(a for c in draft.capabilities for a in c.evidence_anchors)
    assert "jane@example.com" not in all_anchors
    assert "555-0199" not in all_anchors

    ws = tmp_path / "hc_ws"
    ws.mkdir()
    result = save_approved_evidence_catalog(
        ws, draft, approved_ids=cap_ids, confirmed=True
    )
    catalog = load_qualification_evidence_catalog(result.output_path)
    assert catalog.capability("clinical_informatics_ehr") is not None


def test_rejects_malformed_oversized_unsupported_and_symlinked_files(tmp_path, monkeypatch):
    bad_docx = tmp_path / "corrupt.docx"
    bad_docx.write_bytes(b"not a zip file")
    with pytest.raises(ResumeImportError, match="Could not read .docx"):
        import_resume_file_to_draft(bad_docx)

    bad_ext = tmp_path / "resume.exe"
    bad_ext.write_text("binary", encoding="utf-8")
    with pytest.raises(ResumeImportError, match="Unsupported resume file type"):
        import_resume_file_to_draft(bad_ext)

    oversized = tmp_path / "huge.txt"
    oversized.write_bytes(b"A" * (MAX_RESUME_IMPORT_BYTES + 1))
    with pytest.raises(ResumeImportError, match="exceeds maximum size"):
        import_resume_file_to_draft(oversized)

    empty_text_err = tmp_path / "empty.md"
    empty_text_err.write_text("", encoding="utf-8")
    with pytest.raises(ResumeImportError, match="empty"):
        import_resume_file_to_draft(empty_text_err)

    symlink_file = tmp_path / "link.md"
    symlink_file.write_text("Python engineer", encoding="utf-8")
    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == symlink_file:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    with pytest.raises(ResumeImportError, match="symlinked"):
        import_resume_file_to_draft(symlink_file)

    # Pasted text with zero matching skills yields a clear warning and empty draft.
    blank_draft = extract_resume_draft("Pottery studio assistant and ceramic glaze mixer.")
    assert blank_draft.capabilities == ()
    assert blank_draft.warnings


# --- Review additions: headings, contact and controlled lines, overwrite guard, DOCX details. ---


def test_headings_match_whole_lines_only():
    text = "\n".join(
        [
            "Executive / Professional Summary",
            "Python platform engineer.",
            "Developed internal tools:",
            "Built Kubernetes deploy tooling.",
            "Experience",
            "Led SQL migration to PostgreSQL.",
            "Licenses and Certifications",
            "AWS Certified Solutions Architect.",
        ]
    )
    draft = extract_resume_draft(text)
    assert draft.sections["summary"] == (
        "Python platform engineer.",
        "Developed internal tools:",
        "Built Kubernetes deploy tooling.",
    )
    assert draft.sections["experience"] == ("Led SQL migration to PostgreSQL.",)
    assert draft.sections["certifications"] == ("AWS Certified Solutions Architect.",)


def test_contact_section_is_dropped_and_contact_details_never_reach_anchors(tmp_path):
    text = "\n".join(
        [
            "## Contact Information",
            "Python developer portfolio: www.example.org/me",
            "## Professional Experience",
            "Python services on Kubernetes; see www.example.org/work or https://example.org/x.",
        ]
    )
    draft = extract_resume_draft(text)
    assert "contact" not in draft.sections
    anchors = [a for c in draft.capabilities for a in c.evidence_anchors]
    assert anchors and all("example.org" not in a for a in anchors)
    assert all("portfolio" not in a for a in anchors)

    ws = tmp_path / "ws"
    ws.mkdir()
    ids = [c.capability_id for c in draft.capabilities]
    result = save_approved_evidence_catalog(ws, draft, approved_ids=ids, confirmed=True)
    load_qualification_evidence_catalog(result.output_path)


def test_controlled_lines_are_withheld_not_edited():
    text = "## Experience\nRadar signal processing on an ITAR program.\nRadar test automation in Python."
    draft = extract_resume_draft(text)
    radar = next(c for c in draft.capabilities if c.capability_id == "radar_rf_systems")
    assert radar.evidence_anchors == ("MASTER_RESUME: Experience — Radar test automation in Python.",)
    assert any("controlled, classified or proprietary" in w for w in draft.warnings)


def test_existing_catalog_is_kept_unless_replacement_is_asked_for(tmp_path):
    draft = extract_resume_draft("## Skills\nPython and SQL.")
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    existing = ws / "config" / "qualification_evidence.yaml"
    existing.write_text("hand-written: true\n", encoding="utf-8")
    with pytest.raises(ResumeImportError, match="already exists"):
        save_approved_evidence_catalog(ws, draft, approved_ids=["python"], confirmed=True)
    assert existing.read_text(encoding="utf-8") == "hand-written: true\n"
    save_approved_evidence_catalog(
        ws, draft, approved_ids=["python"], confirmed=True, replace_existing=True
    )
    assert "python" in {c.capability_id for c in load_qualification_evidence_catalog(existing).capabilities}


def test_docx_tabs_and_breaks_separate_words_and_dtds_are_refused(tmp_path):
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xml = (
        f'<w:document xmlns:w="{ns}"><w:body>'
        "<w:p><w:r><w:t>Skills</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Python</w:t><w:tab/><w:t>Kubernetes</w:t><w:br/><w:t>Terraform</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    good = tmp_path / "tabs.docx"
    with zipfile.ZipFile(good, "w") as zf:
        zf.writestr("word/document.xml", xml)
    draft = import_resume_file_to_draft(good)
    assert draft.sections["skills"] == ("Python Kubernetes", "Terraform")

    bomb = tmp_path / "dtd.docx"
    with zipfile.ZipFile(bomb, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaa">]>' + xml,
        )
    with pytest.raises(ResumeImportError, match="DTD"):
        import_resume_file_to_draft(bomb)


def test_utf8_bom_text_files_parse_cleanly(tmp_path):
    path = tmp_path / "resume.txt"
    path.write_bytes("\ufeffSKILLS\nPython and SQL.\n".encode("utf-8"))
    draft = import_resume_file_to_draft(path)
    assert draft.sections["skills"] == ("Python and SQL.",)


# --- Second review round: unheaded contact blocks, markings, contact sections, rule terms. ---


def test_unheaded_contact_block_never_reaches_anchors(tmp_path):
    text = "\n".join(
        [
            "Jane Q. Doe | Python Engineer | 42 Elm Street, Springfield IL 62704 | "
            "linkedin.com/in/janeqdoe | +44 7911 123456",
            "Python and Kubernetes engineer",
            "## Experience",
            "Built Python services on Kubernetes.",
        ]
    )
    draft = extract_resume_draft(text)
    anchors = "\n".join(a for c in draft.capabilities for a in c.evidence_anchors)
    for private in ("Jane", "Elm", "62704", "linkedin", "7911", "Python and Kubernetes engineer"):
        assert private not in anchors
    assert "Built Python services on Kubernetes." in anchors

    ws = tmp_path / "ws"
    ws.mkdir()
    ids = [c.capability_id for c in draft.capabilities]
    result = save_approved_evidence_catalog(ws, draft, approved_ids=ids, confirmed=True)
    saved = result.output_path.read_text(encoding="utf-8")
    assert "Jane" not in saved and "linkedin" not in saved


def test_resume_without_headings_yields_nothing_and_says_why():
    draft = extract_resume_draft("Jane Doe, 555 Main Street\nPython developer with SQL.")
    assert draft.capabilities == ()
    assert any("No section headings" in w for w in draft.warnings)


@pytest.mark.parametrize(
    "line",
    [
        "Developed SECRET-level AESA radar models.",
        "Radar analysis under TS/SCI on a program.",
        "FOUO Python tooling for radar data.",
        "Python tooling for NOFORN radar data.",
        "Export-controlled radar firmware in Python.",
        "Proprietary radar algorithms in MATLAB.",
        "Confidential radar test results in Python.",
    ],
)
def test_controlled_markings_are_withheld(line):
    draft = extract_resume_draft(f"## Experience\n{line}")
    assert all(line[:20] not in a for c in draft.capabilities for a in c.evidence_anchors)
    assert any("controlled, classified or proprietary" in w for w in draft.warnings)


def test_contact_section_ends_at_the_next_heading_like_line():
    text = "\n".join(
        [
            "Contact",
            "jane@example.com",
            "Work History",
            "Python data pipelines on Kubernetes.",
            "SELECTED WORK",
            "Radar simulation in MATLAB.",
            "Projects",
            "Open-source SQL tooling.",
        ]
    )
    draft = extract_resume_draft(text)
    assert draft.sections["experience"] == ("Python data pipelines on Kubernetes.",)
    assert draft.sections["projects"] == ("Open-source SQL tooling.",)
    ids = {c.capability_id for c in draft.capabilities}
    assert {"python", "cloud_kubernetes", "radar_rf_systems", "sql_data_platforms"} <= ids

    text2 = "Contact\njane@example.com\nSELECTED WORK\nRadar simulation in MATLAB."
    draft2 = extract_resume_draft(text2)
    assert draft2.sections == {"other": ("Radar simulation in MATLAB.",)}


def test_street_addresses_are_withheld_and_generic_words_do_not_match():
    text = "## Experience\nRadar lab at 1200 Harbor Blvd in Python.\nRan the warehouse floor and led doors upgrades."
    draft = extract_resume_draft(text)
    anchors = "\n".join(a for c in draft.capabilities for a in c.evidence_anchors)
    assert "Harbor" not in anchors
    assert any("street address" in w for w in draft.warnings)
    ids = {c.capability_id for c in draft.capabilities}
    assert "sql_data_platforms" not in ids
    assert "systems_engineering_mbse" not in ids


def test_starter_resumes_still_import():
    for path in sorted((REPO_ROOT / "examples" / "starter_packs").glob("*/resumes/source/MASTER_RESUME.md")):
        draft = import_resume_file_to_draft(path)
        if path.parts[-4] == "blank_custom":
            continue
        assert draft.capabilities, path
        anchors = "\n".join(a for c in draft.capabilities for a in c.evidence_anchors)
        assert "@" not in anchors



def test_technology_names_survive_link_scrubbing_and_clearances_are_withheld():
    draft = extract_resume_draft(
        "## Experience\n"
        "Built Python services with Node.js/React and ASP.NET/C# front ends.\n"
        "Portfolio of Python tools at janedoe.dev/work for review.\n"
        "Held active TS clearance; built Kubernetes platform."
    )
    anchors = "\n".join(a for c in draft.capabilities for a in c.evidence_anchors)
    assert "Node.js/React and ASP.NET/C# front ends" in anchors
    assert "janedoe.dev" not in anchors
    assert "clearance" not in anchors


def test_a_long_contact_section_is_flagged():
    lines = ["Contact"] + [f"Line {i} about Python work" for i in range(7)] + ["## Skills", "Python."]
    draft = extract_resume_draft("\n".join(lines))
    assert any("7 lines under the Contact heading" in w for w in draft.warnings)
