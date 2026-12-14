"""Tests for 3 ATS style presets and pure-Python PDF export with DOCX parity (Slice E5.3)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from career_intel.discovery import DiscoveryCandidate, save_candidate
from career_intel.document_export import (
    STYLE_PRESETS,
    DocumentExportError,
    build_preset_docx_bytes,
    build_preset_pdf_bytes,
    export_document_package,
    extract_docx_text,
    extract_pdf_text,
    verify_docx_pdf_text_parity,
)
from career_intel.resume_docx_export import load_reviewed_draft_source
from career_intel.resume_studio import build_resume_studio_draft, save_resume_studio_draft

REPO_ROOT = Path(__file__).resolve().parents[1]
SOFTWARE_STARTER = REPO_ROOT / "examples" / "starter_packs" / "software_data"


def _seed_saved_resume_draft(tmp_path: Path) -> str:
    for rel in (
        Path("resumes/source/MASTER_RESUME.md"),
        Path("config/resume_angles.yaml"),
        Path("config/qualification_evidence.yaml"),
        Path("config/scoring.yaml"),
    ):
        src = SOFTWARE_STARTER / rel
        if src.exists():
            dst = tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    (tmp_path / "resumes" / "tailored").mkdir(parents=True, exist_ok=True)

    cand = DiscoveryCandidate(
        candidate_id="cand-export-001",
        source_external_id="exp-001",
        source_name="Cedar Cloud",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        canonical_source_url="https://boards.greenhouse.io/cedarcloud/jobs/1",
        title="Staff Data Platform Engineer (Python & Kafka)",
        company="Cedar Cloud",
        location="Remote (US)",
        work_model="Remote",
        compensation_text="$215,000 - $245,000",
        opportunity_type="W-2 job",
        public_content=(
            "Required Qualifications:\n"
            "- Python distributed backend services and API design.\n"
            "- Kafka streaming data platforms and PostgreSQL schemas.\n"
        ),
        public_content_available=True,
        short_excerpt="Python & Kafka data platform.",
        discovery_status="accepted",
        conflict_review_status="clear",
    )
    acc_dir = tmp_path / "data" / "discovery" / "accepted"
    acc_dir.mkdir(parents=True, exist_ok=True)
    save_candidate(cand, acc_dir / f"{cand.candidate_id}.json")

    draft = build_resume_studio_draft(tmp_path, cand.candidate_id)
    saved = save_resume_studio_draft(tmp_path, draft, confirmed=True)
    return saved.slug


@pytest.mark.parametrize("preset_id", ["classic", "modern", "executive"])
def test_each_style_preset_produces_deterministic_docx_and_matching_pdf(tmp_path, preset_id):
    slug = _seed_saved_resume_draft(tmp_path)
    document = load_reviewed_draft_source(tmp_path, slug)

    docx_a = build_preset_docx_bytes(document, preset_id=preset_id)
    docx_b = build_preset_docx_bytes(document, preset_id=preset_id)
    assert docx_a == docx_b

    pdf_a = build_preset_pdf_bytes(document, preset_id=preset_id)
    pdf_b = build_preset_pdf_bytes(document, preset_id=preset_id)
    assert pdf_a == pdf_b
    assert pdf_a.startswith(b"%PDF-1.4")
    assert b"%%EOF" in pdf_a

    # DOCX and PDF text content MUST match identically.
    page_count = verify_docx_pdf_text_parity(docx_a, pdf_a)
    assert page_count >= 1
    docx_text = extract_docx_text(docx_a)
    pdf_text, _ = extract_pdf_text(pdf_a)
    assert docx_text == pdf_text
    assert "Devon Park" in pdf_text
    assert "HUMAN REVIEW" not in pdf_text


def test_presets_differ_stylistically_and_export_requires_confirmation(tmp_path):
    slug = _seed_saved_resume_draft(tmp_path)
    document = load_reviewed_draft_source(tmp_path, slug)

    classic_pdf = build_preset_pdf_bytes(document, preset_id="classic")
    modern_pdf = build_preset_pdf_bytes(document, preset_id="modern")
    executive_pdf = build_preset_pdf_bytes(document, preset_id="executive")
    assert len({classic_pdf, modern_pdf, executive_pdf}) == 3
    assert b"/BaseFont /Times-Roman" in classic_pdf
    assert b"/BaseFont /Helvetica" in modern_pdf
    assert set(STYLE_PRESETS.keys()) == {"classic", "modern", "executive"}

    # Unconfirmed export writes zero new files.
    with pytest.raises(DocumentExportError, match="Explicit confirmation"):
        export_document_package(tmp_path, slug, preset_id="modern", confirmed=False)
    assert not (tmp_path / "resumes" / "tailored" / f"{slug}-modern.pdf").exists()

    # Unknown preset fails cleanly.
    with pytest.raises(DocumentExportError, match="Unsupported style preset"):
        export_document_package(tmp_path, slug, preset_id="neon_comic", confirmed=True)

    # Confirmed export writes verified DOCX and PDF atomically.
    res = export_document_package(
        tmp_path, slug, preset_id="modern", confirmed=True, include_docx=True, include_pdf=True
    )
    assert res.parity_verified is True
    assert res.docx_path is not None and res.docx_path.is_file()
    assert res.pdf_path is not None and res.pdf_path.is_file()
    verify_docx_pdf_text_parity(res.docx_path.read_bytes(), res.pdf_path.read_bytes())


# --- Review fixes -----------------------------------------------------------

import dataclasses
import hashlib
import json
import re
import zipfile

from career_intel import document_export
from career_intel.document_export import (
    EXPORT_MANIFEST_SUFFIX,
    _text_width,
    document_blocks_from_reviewed_resume,
)

_LINE_RE = re.compile(
    rb"/F(\d) ([\d.]+) Tf 1 0 0 1 ([\d.]+) ([\d.]+) Tm \(((?:\\.|[^\\()])*)\) Tj"
)


def _pdf_lines(pdf_bytes):
    """(font_ref, size, x, y, text) for every rendered line."""
    lines = []
    for m in _LINE_RE.finditer(pdf_bytes):
        raw = re.sub(rb"\\(.)", rb"\1", m.group(5)).decode("cp1252")
        lines.append((int(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4)), raw))
    return lines


def _document(tmp_path, **changes):
    slug = _seed_saved_resume_draft(tmp_path)
    return slug, dataclasses.replace(load_reviewed_draft_source(tmp_path, slug), **changes)


def _tailored(tmp_path):
    return tmp_path / "resumes" / "tailored"


def test_text_beyond_latin1_is_kept_in_docx_and_mapped_to_winansi_in_pdf(tmp_path):
    _, document = _document(
        tmp_path, candidate_name="Zo\u00eb \u00c5ngstr\u00f6m", headline="Caf\u00e9 data \u20ac pipelines\u2122"
    )
    docx = build_preset_docx_bytes(document, preset_id="modern")
    pdf = build_preset_pdf_bytes(document, preset_id="modern")
    assert "Zo\u00eb \u00c5ngstr\u00f6m" in extract_docx_text(docx)
    # WinAnsi codes, not Latin-1 or UTF-8: the Euro sign and trademark live at 0x80/0x99.
    assert b"(Zo\xeb \xc5ngstr\xf6m) Tj" in pdf
    assert b"\x80 pipelines\x99" in pdf
    assert pdf.count(b"/Encoding /WinAnsiEncoding") == 3
    assert "Caf\u00e9 data \u20ac pipelines\u2122" in extract_pdf_text(pdf)[0]
    verify_docx_pdf_text_parity(docx, pdf)


def test_characters_winansi_cannot_show_refuse_the_pdf_but_stay_in_the_docx(tmp_path):
    slug, document = _document(tmp_path, headline="Data platform \u4e2d\u6587 lead \u0141")
    docx = build_preset_docx_bytes(document, preset_id="classic")
    assert "Data platform \u4e2d\u6587 lead \u0141" in extract_docx_text(docx)
    with pytest.raises(DocumentExportError, match=r"U\+4E2D.*U\+6587") as info:
        build_preset_pdf_bytes(document, preset_id="classic")
    assert "U+0141" in str(info.value)


def test_export_refuses_pdf_with_unshowable_text_and_writes_docx_only_on_request(tmp_path, monkeypatch):
    slug = _seed_saved_resume_draft(tmp_path)
    real_load = document_export.load_reviewed_draft_source

    def load_with_cjk(root, source_slug):
        return dataclasses.replace(real_load(root, source_slug), headline="Platform \u4e2d lead")

    monkeypatch.setattr(document_export, "load_reviewed_draft_source", load_with_cjk)
    before = sorted(p.name for p in _tailored(tmp_path).iterdir())
    with pytest.raises(DocumentExportError, match=r"U\+4E2D"):
        export_document_package(tmp_path, slug, preset_id="modern", confirmed=True)
    assert sorted(p.name for p in _tailored(tmp_path).iterdir()) == before

    res = export_document_package(
        tmp_path, slug, preset_id="modern", confirmed=True, include_pdf=False
    )
    assert res.pdf_path is None and res.parity_verified is False
    assert "Platform \u4e2d lead" in extract_docx_text(res.docx_path.read_bytes())


def test_control_characters_are_stripped_instead_of_breaking_the_docx(tmp_path):
    _, document = _document(tmp_path, candidate_name="Devon\x0b Park\x01", headline="Lead\x00 \x85engineer\x7f")
    docx = build_preset_docx_bytes(document, preset_id="classic")
    text = extract_docx_text(docx)
    assert text.startswith("Devon Park")
    assert "Lead engineer" in text
    verify_docx_pdf_text_parity(docx, build_preset_pdf_bytes(document, preset_id="classic"))


@pytest.mark.parametrize("preset_id", ["classic", "modern", "executive"])
def test_block_taller_than_a_page_breaks_per_line_inside_the_margins(tmp_path, preset_id):
    summary = " ".join(f"Delivered measurable platform outcome {i}." for i in range(900))
    _, document = _document(tmp_path, summary=summary)
    pdf = build_preset_pdf_bytes(document, preset_id=preset_id)
    margin = STYLE_PRESETS[preset_id].margin_pt
    lines = _pdf_lines(pdf)
    _, pages = extract_pdf_text(pdf)
    assert pages >= 3
    assert all(margin <= y <= 792 - margin for _, _, _, y, _ in lines)
    verify_docx_pdf_text_parity(build_preset_docx_bytes(document, preset_id=preset_id), pdf)


@pytest.mark.parametrize("preset_id", ["classic", "modern", "executive"])
def test_long_url_wraps_without_failing_parity(tmp_path, preset_id):
    url = "https://example.com/" + "/".join(f"segment{i:03d}" for i in range(40)) + "?ref=" + "x" * 150
    _, document = _document(tmp_path, technical_skills=(f"Portfolio {url}",))
    docx = build_preset_docx_bytes(document, preset_id=preset_id)
    pdf = build_preset_pdf_bytes(document, preset_id=preset_id)
    assert pdf.count(b"%soft-wrap") >= 2
    verify_docx_pdf_text_parity(docx, pdf)
    assert url in extract_pdf_text(pdf)[0]


@pytest.mark.parametrize("preset_id", ["classic", "modern", "executive"])
def test_lines_wrap_by_glyph_width_and_stay_inside_the_right_margin(tmp_path, preset_id):
    wide = " ".join(["WWWWWWW"] * 60)
    narrow = " ".join(["iiiiiii"] * 60)
    _, document = _document(tmp_path, core_capabilities=(wide, narrow))
    style = STYLE_PRESETS[preset_id]
    fonts = {1: style.pdf_font_regular, 2: style.pdf_font_bold, 3: style.pdf_font_italic}
    pdf = build_preset_pdf_bytes(document, preset_id=preset_id)
    lines = _pdf_lines(pdf)
    for font_ref, size, x, _, text in lines:
        assert x + _text_width(text, fonts[font_ref], size) <= 612 - style.margin_pt + 0.01
    wide_lines = [t for *_, t in lines if "WWW" in t]
    narrow_lines = [t for *_, t in lines if "iii" in t]
    # Same character count, very different widths: narrow glyphs need far fewer lines.
    assert len(narrow_lines) * 2 < len(wide_lines)


def test_export_writes_a_manifest_and_uses_a_preset_suffixed_name(tmp_path):
    slug = _seed_saved_resume_draft(tmp_path)
    res = export_document_package(tmp_path, slug, preset_id="executive", confirmed=True)
    assert res.export_slug.endswith("-executive")
    manifest = json.loads(res.export_manifest_path.read_text(encoding="utf-8"))
    assert res.export_manifest_path.name == f"{res.export_slug}{EXPORT_MANIFEST_SUFFIX}"
    assert manifest["artifact_type"] == "styled_document_export"
    assert manifest["source_slug"] == slug
    assert manifest["docx_sha256"] == hashlib.sha256(res.docx_path.read_bytes()).hexdigest()
    assert manifest["pdf_sha256"] == hashlib.sha256(res.pdf_path.read_bytes()).hexdigest()

    # Re-exporting replaces its own files; dropping a format removes its stale file.
    again = export_document_package(
        tmp_path, slug, preset_id="executive", confirmed=True, include_pdf=False
    )
    assert again.docx_path.is_file() and not res.pdf_path.exists()
    assert json.loads(again.export_manifest_path.read_text(encoding="utf-8"))["pdf_sha256"] is None


@pytest.mark.parametrize(
    "export_slug, message",
    [
        ("acme-resume", "must end with '-modern'"),
        ("cover-letter-acme-modern", "must not start with 'cover-letter-'"),
        ("full-cv-acme-modern", "must not start with 'full-cv-'"),
        ("interview-prep-acme-modern", "must not start with 'interview-prep-'"),
    ],
)
def test_export_slug_must_be_distinct_from_other_tools(tmp_path, export_slug, message):
    slug = _seed_saved_resume_draft(tmp_path)
    before = sorted(p.name for p in _tailored(tmp_path).iterdir())
    with pytest.raises(DocumentExportError, match=message):
        export_document_package(
            tmp_path, slug, preset_id="modern", confirmed=True, export_slug=export_slug
        )
    assert sorted(p.name for p in _tailored(tmp_path).iterdir()) == before


@pytest.mark.parametrize(
    "existing",
    [
        {"x-modern.docx": b"resume docx", "x-modern.export.json": b"{}"},  # resume DOCX export
        {"x-modern.md": b"# draft", "x-modern.manifest.json": b"{}"},  # a draft named like it
        {"x-modern.docx": b"someone else's file"},  # no manifest at all
        {"x-modern.pdf": b"%PDF someone else's"},
    ],
)
def test_export_refuses_targets_other_tools_own(tmp_path, existing):
    slug = _seed_saved_resume_draft(tmp_path)
    for name, data in existing.items():
        (_tailored(tmp_path) / name).write_bytes(data)
    with pytest.raises(DocumentExportError, match="Refusing"):
        export_document_package(
            tmp_path, slug, preset_id="modern", confirmed=True, export_slug="x-modern"
        )
    for name, data in existing.items():
        assert (_tailored(tmp_path) / name).read_bytes() == data
    assert not (_tailored(tmp_path) / f"x-modern{EXPORT_MANIFEST_SUFFIX}").exists()


def test_export_refuses_a_target_whose_manifest_belongs_to_another_draft(tmp_path):
    slug = _seed_saved_resume_draft(tmp_path)
    res = export_document_package(tmp_path, slug, preset_id="modern", confirmed=True)
    manifest = json.loads(res.export_manifest_path.read_text(encoding="utf-8"))
    manifest["source_slug"] = "another-role-draft"
    res.export_manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    docx_before = res.docx_path.read_bytes()
    with pytest.raises(DocumentExportError, match="different draft"):
        export_document_package(tmp_path, slug, preset_id="modern", confirmed=True)
    assert res.docx_path.read_bytes() == docx_before

    res.export_manifest_path.write_text(json.dumps({"artifact_type": "cover_letter"}), encoding="utf-8")
    with pytest.raises(DocumentExportError, match="not a styled export manifest"):
        export_document_package(tmp_path, slug, preset_id="modern", confirmed=True)


def test_failed_write_restores_the_previous_export(tmp_path, monkeypatch):
    slug = _seed_saved_resume_draft(tmp_path)
    first = export_document_package(tmp_path, slug, preset_id="classic", confirmed=True)
    before = {
        p: p.read_bytes() for p in (first.docx_path, first.pdf_path, first.export_manifest_path)
    }

    real_load = document_export.load_reviewed_draft_source

    def load_changed(root, source_slug):
        return dataclasses.replace(real_load(root, source_slug), headline="A changed headline")

    real_write = document_export._atomic_write_bytes
    state = {"failed": False}

    def flaky_write(path, data):
        if path.suffix == ".pdf" and not state["failed"]:
            state["failed"] = True
            raise OSError("disk full")
        real_write(path, data)

    monkeypatch.setattr(document_export, "load_reviewed_draft_source", load_changed)
    monkeypatch.setattr(document_export, "_atomic_write_bytes", flaky_write)
    with pytest.raises(DocumentExportError, match="could not be written"):
        export_document_package(tmp_path, slug, preset_id="classic", confirmed=True)
    for path, data in before.items():
        assert path.read_bytes() == data
    assert zipfile.is_zipfile(first.docx_path)


def test_export_rechecks_that_the_role_is_still_accepted(tmp_path):
    slug = _seed_saved_resume_draft(tmp_path)
    document = load_reviewed_draft_source(tmp_path, slug)
    accepted = tmp_path / "data" / "discovery" / "accepted" / f"{document.candidate_id}.json"
    payload = json.loads(accepted.read_text(encoding="utf-8"))
    accepted.unlink()
    payload["discovery_status"] = "rejected"
    rejected_dir = tmp_path / "data" / "discovery" / "rejected"
    rejected_dir.mkdir(parents=True, exist_ok=True)
    (rejected_dir / accepted.name).write_text(json.dumps(payload), encoding="utf-8")

    before = sorted(p.name for p in _tailored(tmp_path).iterdir())
    with pytest.raises(DocumentExportError, match="(?i)accepted"):
        export_document_package(tmp_path, slug, preset_id="modern", confirmed=True)
    assert sorted(p.name for p in _tailored(tmp_path).iterdir()) == before


def test_blocks_keep_full_unicode(tmp_path):
    _, document = _document(tmp_path, candidate_name="Ren\u00e9e \u4e2d")
    assert document_blocks_from_reviewed_resume(document)[0].text == "Ren\u00e9e \u4e2d"


def test_decomposed_accents_are_composed_and_zero_width_spaces_stripped(tmp_path):
    # "Rene" + combining acute, and a zero-width space inside "Data\u200bOps".
    _, document = _document(
        tmp_path, candidate_name="Rene\u0301e Park", headline="Data\u200bOps lead"
    )
    blocks = document_blocks_from_reviewed_resume(document)
    assert blocks[0].text == "Ren\u00e9e Park"
    docx = build_preset_docx_bytes(document, preset_id="modern")
    pdf = build_preset_pdf_bytes(document, preset_id="modern")  # not refused
    assert b"(Ren\xe9e Park) Tj" in pdf
    assert "DataOps lead" in extract_pdf_text(pdf)[0]
    assert "\u200b" not in extract_docx_text(docx)
    verify_docx_pdf_text_parity(docx, pdf)


def test_default_export_slug_keeps_long_similar_sources_apart():
    from career_intel.document_export import default_export_slug

    base = "staff-data-platform-engineer-python-and-kafka-cedar-cloud-remote-us-"
    first = default_export_slug(base + "role-one", "executive")
    second = default_export_slug(base + "role-two", "executive")
    assert first != second
    assert len(first) <= 80 and len(second) <= 80
    assert first.endswith("-executive") and second.endswith("-executive")
    # Short slugs are unchanged.
    assert default_export_slug("devon-park-resume", "modern") == "devon-park-resume-modern"
