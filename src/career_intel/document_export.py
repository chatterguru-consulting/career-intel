"""ATS-friendly style presets and pure-Python PDF/DOCX export from one model (Slice E5.3).

Drives both deterministic OOXML ``.docx`` and zero-dependency PDF 1.4 ``.pdf``
exports from the exact same ``ReviewedResumeDocument`` block sequence so the
two formats never disagree on text content.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .cover_letter_studio import _COVER_SLUG_PREFIX, _xml_safe
from .resume_docx_export import (
    ResumeDocxExportError,
    ReviewedResumeDocument,
    load_reviewed_draft_source,
)
from .resume_studio import (
    MAX_SLUG_LENGTH,
    ResumeStudioError,
    _load_accepted_candidate,
    _require_safe_candidate_id,
    validate_safe_slug,
)

DOCUMENT_EXPORT_SCHEMA_VERSION = "1"
_FIXED_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

# Every styled export carries its own manifest; files without one, or with
# another tool's manifest, are never replaced.
EXPORT_MANIFEST_SUFFIX = ".document-export.json"
_EXPORT_ARTIFACT_TYPE = "styled_document_export"
# Files other tools keep under resumes/tailored/<slug>.*: Resume Studio and
# Cover Letter Studio drafts (.md + .manifest.json) and the resume DOCX
# export (.docx + .export.json).
_FOREIGN_SIDECARS = (
    (".md", "a Resume Studio or Cover Letter Studio draft"),
    (".manifest.json", "a Resume Studio or Cover Letter Studio draft"),
    (".export.json", "the resume DOCX export"),
)

_PAGE_W = 612.0
_PAGE_H = 792.0
# A PDF comment after a line that ends mid-word: the parity check joins the
# next line to it without a space. Readers ignore content-stream comments.
_SOFT_WRAP_MARK = "%soft-wrap"
_URL_BREAK_CHARS = "/-_.?&=#,"
# Stripped up front: DEL and the C1 controls (invisible, and the standard PDF
# fonts have no glyph for them) and U+200B zero-width spaces.
_INVISIBLE_RE = re.compile("[\x7f-\x9f\u200b]")
_ATS_PUNCTUATION = {
    "\u2014": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2022": "-",
    "\u00a0": " ",
}
# Other tools write <prefix>...<.docx|.md|...> into resumes/tailored/ and may
# replace or delete files with those names; a styled export never uses them.
_RESERVED_SLUG_PREFIXES = (
    (_COVER_SLUG_PREFIX, "Cover Letter Studio"),
    ("full-cv-", "the full CV builder"),
    ("interview-prep-", "Interview Prep"),
)

# Advance widths (1/1000 em) for WinAnsiEncoding codes 32-255; 0 marks codes
# WinAnsi leaves undefined. Oblique shares Helvetica's widths.
# Source: Adobe's core-14 AFM files (1997, version 002.000) as bundled with
# matplotlib in mpl-data/fonts/pdfcorefonts/. Adobe's AFM terms allow them to
# be used, copied and distributed for any purpose. Each WinAnsi code was
# mapped to its glyph name and that glyph's WX width taken; the Euro (0x80)
# width comes from the same files, which list Euro as an unencoded glyph.
_WINANSI_FIRST_CODE = 32
_WINANSI_WIDTHS: dict[str, tuple[int, ...]] = {
    "Helvetica": (
        278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
        1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
        667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
        333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
        556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584, 0,
        556, 0, 222, 556, 333, 1000, 556, 556, 333, 1000, 667, 333, 1000, 0, 611, 0,
        0, 222, 222, 333, 333, 350, 556, 1000, 333, 1000, 500, 333, 944, 0, 500, 667,
        278, 333, 556, 556, 556, 556, 260, 556, 333, 737, 370, 556, 584, 333, 737, 333,
        400, 584, 333, 333, 333, 556, 537, 278, 333, 333, 365, 556, 834, 834, 834, 611,
        667, 667, 667, 667, 667, 667, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278,
        722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611,
        556, 556, 556, 556, 556, 556, 889, 500, 556, 556, 556, 556, 278, 278, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 584, 611, 556, 556, 556, 556, 500, 556, 500,
    ),
    "Helvetica-Bold": (
        278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611,
        975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778,
        667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556,
        333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611,
        611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584, 0,
        556, 0, 278, 556, 500, 1000, 556, 556, 333, 1000, 667, 333, 1000, 0, 611, 0,
        0, 278, 278, 500, 500, 350, 556, 1000, 333, 1000, 556, 333, 944, 0, 500, 667,
        278, 333, 556, 556, 556, 556, 280, 556, 333, 737, 370, 556, 584, 333, 737, 333,
        400, 584, 333, 333, 333, 611, 556, 278, 333, 333, 365, 556, 834, 834, 834, 611,
        722, 722, 722, 722, 722, 722, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278,
        722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611,
        556, 556, 556, 556, 556, 556, 889, 556, 556, 556, 556, 556, 278, 278, 278, 278,
        611, 611, 611, 611, 611, 611, 611, 584, 611, 611, 611, 611, 611, 556, 611, 556,
    ),
    "Times-Roman": (
        250, 333, 408, 500, 500, 833, 778, 180, 333, 333, 500, 564, 250, 333, 250, 278,
        500, 500, 500, 500, 500, 500, 500, 500, 500, 500, 278, 278, 564, 564, 564, 444,
        921, 722, 667, 667, 722, 611, 556, 722, 722, 333, 389, 722, 611, 889, 722, 722,
        556, 722, 667, 556, 611, 722, 722, 944, 722, 722, 611, 333, 278, 333, 469, 500,
        333, 444, 500, 444, 500, 444, 333, 500, 500, 278, 278, 500, 278, 778, 500, 500,
        500, 500, 333, 389, 278, 500, 500, 722, 500, 500, 444, 480, 200, 480, 541, 0,
        500, 0, 333, 500, 444, 1000, 500, 500, 333, 1000, 556, 333, 889, 0, 611, 0,
        0, 333, 333, 444, 444, 350, 500, 1000, 333, 980, 389, 333, 722, 0, 444, 722,
        250, 333, 500, 500, 500, 500, 200, 500, 333, 760, 276, 500, 564, 333, 760, 333,
        400, 564, 300, 300, 333, 500, 453, 250, 333, 300, 310, 500, 750, 750, 750, 444,
        722, 722, 722, 722, 722, 722, 889, 667, 611, 611, 611, 611, 333, 333, 333, 333,
        722, 722, 722, 722, 722, 722, 722, 564, 722, 722, 722, 722, 722, 722, 556, 500,
        444, 444, 444, 444, 444, 444, 667, 444, 444, 444, 444, 444, 278, 278, 278, 278,
        500, 500, 500, 500, 500, 500, 500, 564, 500, 500, 500, 500, 500, 500, 500, 500,
    ),
    "Times-Bold": (
        250, 333, 555, 500, 500, 1000, 833, 278, 333, 333, 500, 570, 250, 333, 250, 278,
        500, 500, 500, 500, 500, 500, 500, 500, 500, 500, 333, 333, 570, 570, 570, 500,
        930, 722, 667, 722, 722, 667, 611, 778, 778, 389, 500, 778, 667, 944, 722, 778,
        611, 778, 722, 556, 667, 722, 722, 1000, 722, 722, 667, 333, 278, 333, 581, 500,
        333, 500, 556, 444, 556, 444, 333, 500, 556, 278, 333, 556, 278, 833, 556, 500,
        556, 556, 444, 389, 333, 556, 500, 722, 500, 500, 444, 394, 220, 394, 520, 0,
        500, 0, 333, 500, 500, 1000, 500, 500, 333, 1000, 556, 333, 1000, 0, 667, 0,
        0, 333, 333, 500, 500, 350, 500, 1000, 333, 1000, 389, 333, 722, 0, 444, 722,
        250, 333, 500, 500, 500, 500, 220, 500, 333, 747, 300, 500, 570, 333, 747, 333,
        400, 570, 300, 300, 333, 556, 540, 250, 333, 300, 330, 500, 750, 750, 750, 500,
        722, 722, 722, 722, 722, 722, 1000, 722, 667, 667, 667, 667, 389, 389, 389, 389,
        722, 722, 778, 778, 778, 778, 778, 570, 778, 722, 722, 722, 722, 722, 611, 556,
        500, 500, 500, 500, 500, 500, 722, 444, 444, 444, 444, 444, 278, 278, 278, 278,
        500, 556, 500, 500, 500, 500, 500, 570, 500, 556, 556, 556, 556, 500, 556, 500,
    ),
    "Times-Italic": (
        250, 333, 420, 500, 500, 833, 778, 214, 333, 333, 500, 675, 250, 333, 250, 278,
        500, 500, 500, 500, 500, 500, 500, 500, 500, 500, 333, 333, 675, 675, 675, 500,
        920, 611, 611, 667, 722, 611, 611, 722, 722, 333, 444, 667, 556, 833, 667, 722,
        611, 722, 611, 500, 556, 722, 611, 833, 611, 556, 556, 389, 278, 389, 422, 500,
        333, 500, 500, 444, 500, 444, 278, 500, 500, 278, 278, 444, 278, 722, 500, 500,
        500, 500, 389, 389, 278, 500, 444, 667, 444, 444, 389, 400, 275, 400, 541, 0,
        500, 0, 333, 500, 556, 889, 500, 500, 333, 1000, 500, 333, 944, 0, 556, 0,
        0, 333, 333, 556, 556, 350, 500, 889, 333, 980, 389, 333, 667, 0, 389, 556,
        250, 389, 500, 500, 500, 500, 275, 500, 333, 760, 276, 500, 675, 333, 760, 333,
        400, 675, 300, 300, 333, 500, 523, 250, 333, 300, 310, 500, 750, 750, 750, 500,
        611, 611, 611, 611, 611, 611, 889, 667, 611, 611, 611, 611, 333, 333, 333, 333,
        722, 667, 722, 722, 722, 722, 722, 675, 722, 722, 722, 722, 722, 556, 611, 500,
        500, 500, 500, 500, 500, 500, 667, 444, 444, 444, 444, 444, 278, 278, 278, 278,
        500, 500, 500, 500, 500, 500, 500, 675, 500, 500, 500, 500, 500, 444, 500, 444,
    ),
}
_WINANSI_WIDTHS["Helvetica-Oblique"] = _WINANSI_WIDTHS["Helvetica"]


class DocumentExportError(RuntimeError):
    """Controlled document preset or PDF/DOCX export error."""


@dataclass(frozen=True)
class DocumentStylePreset:
    """Visual and layout configuration shared across DOCX and PDF renderers."""

    preset_id: str
    display_name: str
    description: str
    docx_font: str
    pdf_font_regular: str
    pdf_font_bold: str
    pdf_font_italic: str
    accent_hex: str
    margin_pt: int
    body_size_pt: float
    heading_size_pt: float
    name_size_pt: float

    @property
    def margin_twips(self) -> int:
        return self.margin_pt * 20

    @property
    def accent_rgb(self) -> tuple[float, float, float]:
        hx = self.accent_hex.lstrip("#")
        return (
            round(int(hx[0:2], 16) / 255.0, 4),
            round(int(hx[2:4], 16) / 255.0, 4),
            round(int(hx[4:6], 16) / 255.0, 4),
        )


STYLE_PRESETS: Mapping[str, DocumentStylePreset] = {
    "classic": DocumentStylePreset(
        preset_id="classic",
        display_name="Classic ATS",
        description="Traditional serif layout with crisp section headers and generous margins.",
        docx_font="Georgia",
        pdf_font_regular="Times-Roman",
        pdf_font_bold="Times-Bold",
        pdf_font_italic="Times-Italic",
        accent_hex="1F2937",
        margin_pt=54,  # 0.75 in
        body_size_pt=10.5,
        heading_size_pt=11.5,
        name_size_pt=17.0,
    ),
    "modern": DocumentStylePreset(
        preset_id="modern",
        display_name="Modern Clean",
        description="Clean sans-serif hierarchy with deep cobalt accents and tight scannability.",
        docx_font="Calibri",
        pdf_font_regular="Helvetica",
        pdf_font_bold="Helvetica-Bold",
        pdf_font_italic="Helvetica-Oblique",
        accent_hex="1D4ED8",
        margin_pt=48,  # 0.67 in
        body_size_pt=10.0,
        heading_size_pt=11.0,
        name_size_pt=16.5,
    ),
    "executive": DocumentStylePreset(
        preset_id="executive",
        display_name="Executive Brief",
        description="Prominent leadership header with navy accents and balanced whitespace.",
        docx_font="Arial",
        pdf_font_regular="Helvetica",
        pdf_font_bold="Helvetica-Bold",
        pdf_font_italic="Helvetica-Oblique",
        accent_hex="0F172A",
        margin_pt=58,  # 0.80 in
        body_size_pt=10.5,
        heading_size_pt=12.0,
        name_size_pt=18.0,
    ),
}
VALID_PRESET_IDS = frozenset(STYLE_PRESETS.keys())


@dataclass(frozen=True)
class DocumentBlock:
    """One semantic block shared between DOCX and PDF renderers."""

    kind: str  # name | contact | headline | heading | role | date | body | bullet
    text: str


@dataclass(frozen=True)
class DocumentExportResult:
    """Confirmed export result with SHA-256 hashes and verified text parity."""

    source_slug: str
    export_slug: str
    preset_id: str
    docx_path: Path | None
    pdf_path: Path | None
    docx_sha256: str
    pdf_sha256: str
    parity_verified: bool
    page_count_pdf: int
    export_manifest_path: Path


def get_style_preset(preset_id: str) -> DocumentStylePreset:
    key = str(preset_id or "").strip().lower()
    if key not in STYLE_PRESETS:
        raise DocumentExportError(
            f"Unsupported style preset {preset_id!r}. Allowed: {sorted(VALID_PRESET_IDS)}."
        )
    return STYLE_PRESETS[key]


def _clean_text(text: str) -> str:
    """Normalise block text once, so DOCX and PDF carry the same full-Unicode text.

    Characters XML 1.0 cannot carry, DEL/C1 controls and zero-width spaces are
    stripped up front;
    every other character is kept. The PDF renderer refuses, by name, any
    character its fonts cannot show rather than dropping it.
    """
    # NFC first: a decomposed accent (e + U+0301) becomes the single WinAnsi
    # character the PDF fonts can show, instead of being refused.
    out = unicodedata.normalize("NFC", str(text or ""))
    for src, dst in _ATS_PUNCTUATION.items():
        out = out.replace(src, dst)
    return _xml_safe(_INVISIBLE_RE.sub("", out))


def document_blocks_from_reviewed_resume(
    document: ReviewedResumeDocument,
) -> tuple[DocumentBlock, ...]:
    """Flatten a ReviewedResumeDocument into one canonical ordered block sequence."""
    blocks: list[DocumentBlock] = [
        DocumentBlock("name", _clean_text(document.candidate_name or "Candidate Name"))
    ]
    contact_line = " | ".join(
        text for text in (_clean_text(item.text) for item in document.contact_items) if text
    )
    if contact_line:
        blocks.append(DocumentBlock("contact", contact_line))
    if document.headline:
        blocks.append(DocumentBlock("headline", _clean_text(document.headline)))
    if document.summary:
        blocks.append(DocumentBlock("heading", "EXECUTIVE SUMMARY"))
        blocks.append(DocumentBlock("body", _clean_text(document.summary)))
    if document.core_capabilities:
        blocks.append(DocumentBlock("heading", "CORE CAPABILITIES"))
        for item in document.core_capabilities:
            blocks.append(DocumentBlock("bullet", _clean_text(item)))
    if document.experience:
        blocks.append(DocumentBlock("heading", "PROFESSIONAL EXPERIENCE"))
        for role in document.experience:
            blocks.append(DocumentBlock("role", _clean_text(role.heading)))
            if role.date_range:
                blocks.append(DocumentBlock("date", _clean_text(role.date_range)))
            for bullet in role.bullets:
                blocks.append(DocumentBlock("bullet", _clean_text(bullet)))
    if document.technical_skills:
        blocks.append(DocumentBlock("heading", "TECHNICAL SKILLS"))
        for item in document.technical_skills:
            blocks.append(DocumentBlock("bullet", _clean_text(item)))
    if document.education:
        blocks.append(DocumentBlock("heading", "EDUCATION"))
        for item in document.education:
            blocks.append(DocumentBlock("bullet", _clean_text(item)))
    return tuple(blocks)


def _docx_paragraph(block: DocumentBlock, style: DocumentStylePreset) -> ET.Element:
    p = ET.Element(f"{{{_W_NS}}}p")
    ppr = ET.SubElement(p, f"{{{_W_NS}}}pPr")
    spacing = ET.SubElement(ppr, f"{{{_W_NS}}}spacing")

    bold = False
    italic = False
    color_hex: str | None = None
    size_pt = style.body_size_pt
    before = 0
    after = 80
    text = block.text

    if block.kind == "name":
        bold = True
        color_hex = style.accent_hex
        size_pt = style.name_size_pt
        after = 40
    elif block.kind == "contact":
        color_hex = "4B5563"
        size_pt = max(9.0, style.body_size_pt - 1.0)
        after = 140
    elif block.kind == "headline":
        bold = True
        size_pt = style.body_size_pt + 0.5
        after = 120
    elif block.kind == "heading":
        bold = True
        color_hex = style.accent_hex
        size_pt = style.heading_size_pt
        before = 160
        after = 60
        ET.SubElement(ppr, f"{{{_W_NS}}}keepNext")
    elif block.kind == "role":
        bold = True
        size_pt = style.body_size_pt + 0.5
        before = 100
        after = 20
        ET.SubElement(ppr, f"{{{_W_NS}}}keepNext")
    elif block.kind == "date":
        italic = True
        color_hex = "4B5563"
        size_pt = max(9.0, style.body_size_pt - 0.5)
        after = 40
        ET.SubElement(ppr, f"{{{_W_NS}}}keepNext")
    elif block.kind == "bullet":
        ind = ET.SubElement(ppr, f"{{{_W_NS}}}ind")
        ind.set(f"{{{_W_NS}}}left", "300")
        after = 50
        text = f"- {block.text}"

    spacing.set(f"{{{_W_NS}}}before", str(before))
    spacing.set(f"{{{_W_NS}}}after", str(after))

    r = ET.SubElement(p, f"{{{_W_NS}}}r")
    rpr = ET.SubElement(r, f"{{{_W_NS}}}rPr")
    fonts = ET.SubElement(rpr, f"{{{_W_NS}}}rFonts")
    fonts.set(f"{{{_W_NS}}}ascii", style.docx_font)
    fonts.set(f"{{{_W_NS}}}hAnsi", style.docx_font)
    if bold:
        ET.SubElement(rpr, f"{{{_W_NS}}}b")
    if italic:
        ET.SubElement(rpr, f"{{{_W_NS}}}i")
    half_pt = str(int(round(size_pt * 2)))
    sz = ET.SubElement(rpr, f"{{{_W_NS}}}sz")
    sz.set(f"{{{_W_NS}}}val", half_pt)
    sz_cs = ET.SubElement(rpr, f"{{{_W_NS}}}szCs")
    sz_cs.set(f"{{{_W_NS}}}val", half_pt)
    if color_hex:
        col = ET.SubElement(rpr, f"{{{_W_NS}}}color")
        col.set(f"{{{_W_NS}}}val", color_hex)

    t = ET.SubElement(r, f"{{{_W_NS}}}t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text
    return p


def build_preset_docx_bytes(
    document: ReviewedResumeDocument,
    *,
    preset_id: str = "classic",
) -> bytes:
    """Render ReviewedResumeDocument to deterministic OOXML DOCX using a style preset."""
    style = get_style_preset(preset_id)
    blocks = document_blocks_from_reviewed_resume(document)

    ET.register_namespace("w", _W_NS)
    doc = ET.Element(f"{{{_W_NS}}}document")
    body = ET.SubElement(doc, f"{{{_W_NS}}}body")
    for block in blocks:
        body.append(_docx_paragraph(block, style))

    sect_pr = ET.SubElement(body, f"{{{_W_NS}}}sectPr")
    pg_sz = ET.SubElement(sect_pr, f"{{{_W_NS}}}pgSz")
    pg_sz.set(f"{{{_W_NS}}}w", "12240")
    pg_sz.set(f"{{{_W_NS}}}h", "15840")
    pg_mar = ET.SubElement(sect_pr, f"{{{_W_NS}}}pgMar")
    margin = str(style.margin_twips)
    for edge in ("top", "right", "bottom", "left"):
        pg_mar.set(f"{{{_W_NS}}}{edge}", margin)
    pg_mar.set(f"{{{_W_NS}}}header", "720")
    pg_mar.set(f"{{{_W_NS}}}footer", "720")

    document_xml = ET.tostring(doc, encoding="utf-8", xml_declaration=True)
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{_W_NS}">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        "</w:styles>"
    ).encode("utf-8")
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{_CT_NS}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    ).encode("utf-8")
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_NS}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    ).encode("utf-8")
    doc_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_NS}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    ).encode("utf-8")

    parts = (
        ("[Content_Types].xml", content_types_xml),
        ("_rels/.rels", root_rels_xml),
        ("word/_rels/document.xml.rels", doc_rels_xml),
        ("word/styles.xml", styles_xml),
        ("word/document.xml", document_xml),
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in parts:
            info = zipfile.ZipInfo(filename=arcname, date_time=_FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, content)
    return buffer.getvalue()


def pdf_unencodable_characters(blocks: tuple[DocumentBlock, ...]) -> tuple[str, ...]:
    """Return the distinct characters the standard PDF fonts (WinAnsi) cannot show."""
    bad: set[str] = set()
    for block in blocks:
        for ch in block.text:
            try:
                ch.encode("cp1252")
            except UnicodeEncodeError:
                bad.add(ch)
    return tuple(sorted(bad))


def _require_pdf_encodable(blocks: tuple[DocumentBlock, ...]) -> None:
    bad = pdf_unencodable_characters(blocks)
    if not bad:
        return
    listed = ", ".join(f"{ch!r} (U+{ord(ch):04X})" for ch in bad[:20])
    more = f" and {len(bad) - 20} more" if len(bad) > 20 else ""
    raise DocumentExportError(
        "PDF export cannot show these characters with the standard PDF fonts "
        f"(WinAnsiEncoding): {listed}{more}. The DOCX keeps them; export DOCX only, "
        "or replace them in the reviewed draft."
    )


def _text_width(text: str, font: str, size: float) -> float:
    """Advance width in points of ``text`` set in a standard-14 font (WinAnsi)."""
    table = _WINANSI_WIDTHS[font]
    units = sum(
        table[code - _WINANSI_FIRST_CODE] if code >= _WINANSI_FIRST_CODE else 0
        for code in text.encode("cp1252")
    )
    return units * size / 1000.0


def _split_long_word(word: str, font: str, size: float, max_width: float) -> int:
    """Return how many leading characters of ``word`` to keep on this line."""
    fit = 1
    while fit < len(word) and _text_width(word[: fit + 1], font, size) <= max_width:
        fit += 1
    # Prefer to break a URL or path just after a separator.
    natural = max(word.rfind(sep, 0, fit) for sep in _URL_BREAK_CHARS)
    return natural + 1 if natural > 0 else fit


def _wrap_to_width(
    text: str, font: str, size: float, max_width: float
) -> list[tuple[str, bool]]:
    """Greedy wrap by glyph width; returns (line, ends_mid_word) pairs."""
    lines: list[tuple[str, bool]] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}" if current else word
        if _text_width(candidate, font, size) <= max_width:
            current = candidate
            continue
        if current:
            lines.append((current, False))
        while _text_width(word, font, size) > max_width and len(word) > 1:
            cut = _split_long_word(word, font, size, max_width)
            lines.append((word[:cut], True))
            word = word[cut:]
        current = word
    lines.append((current, False))
    return lines


def _pdf_literal(text: str) -> str:
    """WinAnsi-encode and escape text for a PDF literal string (latin-1 carrier)."""
    raw = text.encode("cp1252")
    raw = raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return raw.decode("latin-1")


def build_preset_pdf_bytes(
    document: ReviewedResumeDocument,
    *,
    preset_id: str = "classic",
) -> bytes:
    """Render ReviewedResumeDocument to deterministic pure-Python PDF 1.4 bytes.

    Raises DocumentExportError naming any character the standard PDF fonts
    cannot show; nothing is silently dropped.
    """
    style = get_style_preset(preset_id)
    blocks = document_blocks_from_reviewed_resume(document)
    _require_pdf_encodable(blocks)

    margin = float(style.margin_pt)
    top = _PAGE_H - margin
    usable_height = _PAGE_H - 2 * margin
    accent_r, accent_g, accent_b = style.accent_rgb
    font_names = {
        "/F1": style.pdf_font_regular,
        "/F2": style.pdf_font_bold,
        "/F3": style.pdf_font_italic,
    }

    pages_streams: list[list[str]] = [[]]
    y = top

    def new_page() -> None:
        nonlocal y
        pages_streams.append([])
        y = top

    for block in blocks:
        font_ref = "/F1"  # regular
        size = style.body_size_pt
        rgb = (0.06, 0.09, 0.16)
        x = margin
        space_before = 0.0
        space_after = 5.0
        raw_text = block.text

        if block.kind == "name":
            font_ref = "/F2"
            size = style.name_size_pt
            rgb = (accent_r, accent_g, accent_b)
            space_after = 6.0
        elif block.kind == "contact":
            size = max(9.0, style.body_size_pt - 1.0)
            rgb = (0.3, 0.34, 0.39)
            space_after = 10.0
        elif block.kind == "headline":
            font_ref = "/F2"
            size = style.body_size_pt + 0.5
            space_after = 8.0
        elif block.kind == "heading":
            font_ref = "/F2"
            size = style.heading_size_pt
            rgb = (accent_r, accent_g, accent_b)
            space_before = 10.0
            space_after = 5.0
        elif block.kind == "role":
            font_ref = "/F2"
            size = style.body_size_pt + 0.5
            space_before = 7.0
            space_after = 2.0
        elif block.kind == "date":
            font_ref = "/F3"
            size = max(9.0, style.body_size_pt - 0.5)
            rgb = (0.3, 0.34, 0.39)
            space_after = 4.0
        elif block.kind == "bullet":
            x = margin + 12.0
            raw_text = f"- {block.text}"
            space_after = 3.5

        max_width = _PAGE_W - margin - x
        wrapped = _wrap_to_width(raw_text, font_names[font_ref], size, max_width)
        leading = round(size * 1.32, 2)
        block_height = space_before + len(wrapped) * leading
        # Keep a block that fits on one page together; a taller one breaks
        # line by line below.
        if block_height <= usable_height and y - block_height < margin:
            new_page()

        if y < top:
            y -= space_before
        for line, ends_mid_word in wrapped:
            if y - leading < margin:
                new_page()
            y -= leading
            cmd = (
                f"BT {rgb[0]} {rgb[1]} {rgb[2]} rg {font_ref} {size:.1f} Tf "
                f"1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_literal(line)}) Tj ET"
            )
            if ends_mid_word:
                cmd += f" {_SOFT_WRAP_MARK}"
            pages_streams[-1].append(cmd)
        y -= space_after

    # Assemble valid PDF 1.4 objects deterministically.
    # Objects:
    # 1: Catalog
    # 2: Pages
    # 3: Font F1 (regular)
    # 4: Font F2 (bold)
    # 5: Font F3 (italic)
    # Then per page: content stream obj, page obj
    objects: list[bytes] = []
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")

    page_obj_ids: list[int] = []
    page_objects: list[bytes] = []
    next_id = 6
    for stream_lines in pages_streams:
        content_id = next_id
        page_id = next_id + 1
        next_id += 2
        page_obj_ids.append(page_id)

        stream_bytes = ("\n".join(stream_lines) + "\n").encode("latin-1")
        content_obj = (
            f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
            + stream_bytes
            + b"endstream\nendobj\n"
        )
        page_obj = (
            f"{page_id} 0 obj\n"
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {int(_PAGE_W)} {int(_PAGE_H)}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> "
            f"/Contents {content_id} 0 R >>\n"
            f"endobj\n"
        ).encode("latin-1")
        page_objects.extend([content_obj, page_obj])

    kids = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Count {len(page_obj_ids)} /Kids [ {kids} ] >>\nendobj\n".encode(
            "latin-1"
        )
    )
    for obj_id, base_font in (
        (3, style.pdf_font_regular),
        (4, style.pdf_font_bold),
        (5, style.pdf_font_italic),
    ):
        # Without /Encoding a reader uses the font's StandardEncoding, where
        # bytes above 0x7F are different glyphs (0xE9 is not e-acute).
        objects.append(
            (
                f"{obj_id} 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /{base_font} "
                "/Encoding /WinAnsiEncoding >>\nendobj\n"
            ).encode("latin-1")
        )
    objects.extend(page_objects)

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(out.tell())
        out.write(obj)

    xref_pos = out.tell()
    out.write(f"xref\n0 {len(offsets)}\n".encode("latin-1"))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.write(f"{offset:010d} 00000 n \n".encode("latin-1"))
    out.write(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("latin-1")
    )
    return out.getvalue()


def extract_docx_text(docx_bytes: bytes) -> str:
    """Extract normalized whitespace-collapsed text from an OOXML DOCX archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            doc_root = ET.fromstring(zf.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        raise DocumentExportError(f"Malformed DOCX bytes: {exc}") from exc

    ns = {"w": _W_NS}
    paragraphs = [
        "".join(t.text or "" for t in p.findall(".//w:t", ns))
        for p in doc_root.findall(".//w:body/w:p", ns)
    ]
    return " ".join(" ".join(paragraphs).split())


_TJ_RE = re.compile(r"\(((?:\\.|[^\\()])*)\)\s*Tj\s+ET( " + re.escape(_SOFT_WRAP_MARK) + r")?")
_PDF_ESCAPE_RE = re.compile(r"\\(.)", re.DOTALL)


def extract_pdf_text(pdf_bytes: bytes) -> tuple[str, int]:
    """Extract normalized text and page count from generated pure-Python PDF bytes.

    Lines marked as ending mid-word are joined to the next line without a space.
    """
    if not pdf_bytes.startswith(b"%PDF-1.4") or b"%%EOF" not in pdf_bytes:
        raise DocumentExportError("Invalid PDF bytes: missing %PDF-1.4 header or %%EOF trailer.")
    raw = pdf_bytes.decode("latin-1")
    page_count = len(re.findall(r"/Type\s+/Page\b", raw))
    if page_count < 1:
        raise DocumentExportError("PDF contains zero pages.")

    parts: list[str] = []
    for match in _TJ_RE.finditer(raw):
        literal = _PDF_ESCAPE_RE.sub(r"\1", match.group(1)).encode("latin-1")
        try:
            parts.append(literal.decode("cp1252"))
        except UnicodeDecodeError as exc:
            raise DocumentExportError(f"PDF text is not valid WinAnsi: {exc}") from exc
        parts.append("" if match.group(2) else " ")
    return " ".join("".join(parts).split()), page_count


def verify_docx_pdf_text_parity(docx_bytes: bytes, pdf_bytes: bytes) -> int:
    """Assert that DOCX and PDF text content match identically; return PDF page count."""
    docx_text = extract_docx_text(docx_bytes)
    pdf_text, page_count = extract_pdf_text(pdf_bytes)
    if docx_text != pdf_text:
        raise DocumentExportError(
            "DOCX and PDF text content mismatch; refusing to emit inconsistent outputs."
        )
    return page_count


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".docexp_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def default_export_slug(source_slug: str, preset_id: str) -> str:
    """``<source>-<preset>``, trimmed so the preset suffix always survives.

    When the source slug must be cut, a short hash of the full source slug is
    kept, as Cover Letter Studio does, so two long, similar drafts never share
    an export name.
    """
    suffix = f"-{preset_id}"
    if len(source_slug) + len(suffix) <= MAX_SLUG_LENGTH:
        return validate_safe_slug(f"{source_slug}{suffix}")
    digest = hashlib.sha256(source_slug.encode("utf-8")).hexdigest()[:8]
    head = source_slug[: MAX_SLUG_LENGTH - len(suffix) - len(digest) - 1].rstrip("-_")
    return validate_safe_slug(f"{head}-{digest}{suffix}")


def _resolve_export_slug(source_slug: str, preset_id: str, export_slug: str) -> str:
    target = (
        validate_safe_slug(export_slug)
        if export_slug
        else default_export_slug(source_slug, preset_id)
    )
    # The suffix keeps a styled export apart from the resume DOCX export
    # (<source>.docx) and from Resume Studio drafts of the same name.
    if not target.endswith(f"-{preset_id}"):
        raise DocumentExportError(
            f"Styled export slugs must end with '-{preset_id}' so they cannot replace "
            "a draft, a cover letter or a resume DOCX export."
        )
    for prefix, owner in _RESERVED_SLUG_PREFIXES:
        if target.startswith(prefix):
            raise DocumentExportError(
                f"Styled export slugs must not start with '{prefix}': "
                f"that name belongs to {owner}."
            )
    return target


def _refuse_foreign_target(
    tailored_dir: Path,
    target_slug: str,
    document: ReviewedResumeDocument,
    manifest_path: Path,
    outputs: tuple[Path, ...],
) -> None:
    """Refuse a target that another tool, or another source draft, owns."""
    for suffix, owner in _FOREIGN_SIDECARS:
        sidecar = tailored_dir / f"{target_slug}{suffix}"
        if sidecar.exists() or sidecar.is_symlink():
            raise DocumentExportError(
                f"Refusing to export to '{target_slug}': {sidecar.name} belongs to {owner}. "
                "Choose another export slug."
            )
    if not manifest_path.exists():
        for path in outputs:
            if path.exists():
                raise DocumentExportError(
                    f"Refusing to replace {path.name}: it has no styled export manifest, "
                    "so another tool wrote it. Choose another export slug."
                )
        return
    try:
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DocumentExportError(
            f"Refusing to replace {manifest_path.name}: it is not a readable styled export manifest."
        ) from exc
    if not isinstance(existing, dict) or existing.get("artifact_type") != _EXPORT_ARTIFACT_TYPE:
        raise DocumentExportError(
            f"Refusing to replace {manifest_path.name}: it is not a styled export manifest."
        )
    if (
        existing.get("source_slug") != document.slug
        or existing.get("candidate_id") != document.candidate_id
    ):
        raise DocumentExportError(
            f"Refusing to replace {manifest_path.name}: it belongs to a different draft "
            f"({existing.get('source_slug')!r}). Choose another export slug."
        )


def _render_export_manifest_json(
    document: ReviewedResumeDocument,
    *,
    export_slug: str,
    preset_id: str,
    docx_path: Path | None,
    docx_sha256: str,
    pdf_path: Path | None,
    pdf_sha256: str,
    page_count: int,
) -> str:
    payload = {
        "schema_version": DOCUMENT_EXPORT_SCHEMA_VERSION,
        "artifact_type": _EXPORT_ARTIFACT_TYPE,
        "source_slug": document.slug,
        "export_slug": export_slug,
        "candidate_id": document.candidate_id,
        "preset_id": preset_id,
        "source_markdown_sha256": document.source_markdown_sha256,
        "source_manifest_sha256": document.source_manifest_sha256,
        "docx_filename": docx_path.name if docx_path is not None else None,
        "docx_sha256": docx_sha256 or None,
        "pdf_filename": pdf_path.name if pdf_path is not None else None,
        "pdf_sha256": pdf_sha256 or None,
        "pdf_page_count": page_count if pdf_path is not None else None,
        "parity_verified": pdf_path is not None,
    }
    return json.dumps(payload, indent=2) + "\n"


def export_document_package(
    root: Path,
    slug: str,
    *,
    preset_id: str = "classic",
    confirmed: bool = False,
    export_slug: str = "",
    include_docx: bool = True,
    include_pdf: bool = True,
) -> DocumentExportResult:
    """Export a reviewed Resume Studio draft to preset DOCX and/or PDF after confirmation.

    Writes ``<export_slug>.docx`` / ``.pdf`` plus ``<export_slug>.document-export.json``
    under resumes/tailored/. Export slugs end with ``-<preset>``; a target owned
    by another tool or another draft is refused, and a failed write restores
    the files that were there before.
    """
    if confirmed is not True:
        raise DocumentExportError(
            "Explicit confirmation (confirmed=True) is required before writing exported files."
        )
    if not include_docx and not include_pdf:
        raise DocumentExportError("Select at least one export format (DOCX or PDF).")

    style = get_style_preset(preset_id)
    resolved_root = Path(root).expanduser().resolve()
    try:
        document = load_reviewed_draft_source(resolved_root, slug)
        # Re-check at write time, as Cover Letter Studio does: the role may have
        # been rejected or archived since the draft was saved.
        _require_safe_candidate_id(document.candidate_id)
        _load_accepted_candidate(resolved_root, document.candidate_id)
        target_slug = _resolve_export_slug(document.slug, style.preset_id, export_slug)
    except (ResumeDocxExportError, ResumeStudioError) as exc:
        raise DocumentExportError(str(exc)) from exc

    resumes_dir = resolved_root / "resumes"
    tailored_dir = resumes_dir / "tailored"
    for ancestor in (resumes_dir, tailored_dir):
        if ancestor.exists() and ancestor.is_symlink():
            raise DocumentExportError(f"Refusing to write beneath symlinked directory: {ancestor}")
    tailored_dir.mkdir(parents=True, exist_ok=True)

    docx_target = tailored_dir / f"{target_slug}.docx"
    pdf_target = tailored_dir / f"{target_slug}.pdf"
    manifest_path = tailored_dir / f"{target_slug}{EXPORT_MANIFEST_SUFFIX}"
    for target in (docx_target, pdf_target, manifest_path):
        if target.is_symlink():
            raise DocumentExportError(f"Refusing to overwrite symlink: {target}")
    _refuse_foreign_target(
        tailored_dir, target_slug, document, manifest_path, (docx_target, pdf_target)
    )

    docx_bytes = build_preset_docx_bytes(document, preset_id=style.preset_id)
    pdf_bytes = b""
    page_count = 0
    if include_pdf:
        pdf_bytes = build_preset_pdf_bytes(document, preset_id=style.preset_id)
        page_count = verify_docx_pdf_text_parity(docx_bytes, pdf_bytes)

    docx_path = docx_target if include_docx else None
    pdf_path = pdf_target if include_pdf else None
    docx_sha256 = hashlib.sha256(docx_bytes).hexdigest() if include_docx else ""
    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest() if include_pdf else ""
    manifest_bytes = _render_export_manifest_json(
        document,
        export_slug=target_slug,
        preset_id=style.preset_id,
        docx_path=docx_path,
        docx_sha256=docx_sha256,
        pdf_path=pdf_path,
        pdf_sha256=pdf_sha256,
        page_count=page_count,
    ).encode("utf-8")

    # None as data means "remove": a format left out of this export must not
    # keep an older file from a previous export beside the new manifest.
    writes: list[tuple[Path, bytes | None]] = []
    for target, wanted, data in (
        (docx_target, include_docx, docx_bytes),
        (pdf_target, include_pdf, pdf_bytes),
    ):
        if wanted:
            writes.append((target, data))
        elif target.exists():
            writes.append((target, None))
    writes.append((manifest_path, manifest_bytes))

    previous = {path: (path.read_bytes() if path.exists() else None) for path, _ in writes}
    written: list[Path] = []
    try:
        for path, data in writes:
            if data is None:
                path.unlink()
            else:
                _atomic_write_bytes(path, data)
            written.append(path)
    except Exception as exc:
        # Put back what was there before, so a DOCX never sits beside a PDF or
        # manifest from another export.
        for path in written:
            try:
                prior = previous[path]
                if prior is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic_write_bytes(path, prior)
            except OSError:
                pass
        if isinstance(exc, OSError):
            raise DocumentExportError(f"Export could not be written: {exc}") from exc
        raise

    return DocumentExportResult(
        source_slug=document.slug,
        export_slug=target_slug,
        preset_id=style.preset_id,
        docx_path=docx_path,
        pdf_path=pdf_path,
        docx_sha256=docx_sha256,
        pdf_sha256=pdf_sha256,
        parity_verified=include_pdf,
        page_count_pdf=page_count,
        export_manifest_path=manifest_path,
    )
