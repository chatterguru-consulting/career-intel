"""Deterministic, zero-dependency DOCX exporter for reviewed Resume Studio drafts.

Exports strictly from an existing human-reviewed local Resume Studio Markdown
draft (``resumes/tailored/<slug>.md``) and its evidence manifest
(``resumes/tailored/<slug>.manifest.json``). Never regenerates resume content,
never invents claims, never contacts external services, and never modifies the
source draft, manifest, or committed master resume.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .resume_studio import (
    MAX_MANIFEST_BYTES,
    RESUME_STUDIO_SCHEMA_VERSION,
    ResumeStudioError,
    validate_safe_slug,
)

EXPORT_SCHEMA_VERSION = "1"
MAX_DRAFT_MARKDOWN_BYTES = 256 * 1024
_FIXED_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)

# US Letter geometry (twips: 1440 twips = 1 inch) tuned for a crisp 2-page executive resume.
PAGE_WIDTH_TWIPS = 12240
PAGE_HEIGHT_TWIPS = 15840
MARGIN_TOP_TWIPS = 792
MARGIN_BOTTOM_TWIPS = 792
MARGIN_LEFT_TWIPS = 864
MARGIN_RIGHT_TWIPS = 864
PRINTABLE_HEIGHT_TWIPS = PAGE_HEIGHT_TWIPS - MARGIN_TOP_TWIPS - MARGIN_BOTTOM_TWIPS
BODY_CHARS_PER_LINE = 104
BULLET_CHARS_PER_LINE = 96
_LINE_TWIPS_BODY = 215
_LINE_TWIPS_HEADING = 240
_LINE_TWIPS_NAME = 400

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DC_NS = "http://purl.org/dc/elements/1.1/"

_URL_RE = re.compile(r"(https?://[^\s<>()]+|www\.[^\s<>()]+|linkedin\.com/[^\s<>()]+)", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_EXCLUDED_EXPORT_SECTIONS = frozenset(
    {
        "human review & unsupported requirements checklist",
        "human review checklist",
        "unsupported requirements",
    }
)


class ResumeDocxExportError(RuntimeError):
    """Controlled local DOCX export failure suitable for user display."""


@dataclass(frozen=True)
class ContactItem:
    label: str
    text: str
    link_url: str = ""


@dataclass(frozen=True)
class ExperienceBlock:
    heading: str
    date_range: str
    bullets: tuple[str, ...]


@dataclass(frozen=True)
class ReviewedResumeDocument:
    slug: str
    candidate_id: str
    target_title: str
    target_company: str
    contact_profile: str
    candidate_name: str
    contact_items: tuple[ContactItem, ...]
    headline: str
    summary: str
    core_capabilities: tuple[str, ...]
    experience: tuple[ExperienceBlock, ...]
    technical_skills: tuple[str, ...]
    education: tuple[str, ...]
    source_markdown_path: Path
    source_manifest_path: Path
    source_markdown_sha256: str
    source_manifest_sha256: str
    master_resume_sha256: str
    evidence_count: int


@dataclass(frozen=True)
class DocxLayoutVerification:
    valid_ooxml: bool
    paragraph_count: int
    heading_count: int
    role_count: int
    bullet_count: int
    hyperlink_count: int
    word_count: int
    estimated_pages: int
    within_two_page_target: bool
    advisories: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResumeDocxExportPreview:
    document: ReviewedResumeDocument
    suggested_export_slug: str
    docx_bytes: bytes
    docx_sha256: str
    layout: DocxLayoutVerification
    will_replace_existing: bool


@dataclass(frozen=True)
class ResumeDocxExportResult:
    source_slug: str
    export_slug: str
    docx_path: Path
    export_manifest_path: Path
    docx_sha256: str
    source_markdown_sha256: str
    source_manifest_sha256: str
    replaced_existing: bool
    layout: DocxLayoutVerification


def load_reviewed_draft_source(
    root: Path,
    slug: str,
) -> ReviewedResumeDocument:
    """Load and validate an existing local Resume Studio draft + manifest pair."""
    root = Path(root).expanduser().resolve()
    safe_slug = _require_safe_slug(slug)
    tailored_dir = _require_existing_tailored_dir(root)

    md_path = tailored_dir / f"{safe_slug}.md"
    manifest_path = tailored_dir / f"{safe_slug}.manifest.json"
    _require_regular_source_file(md_path, tailored_dir, "Reviewed Markdown draft")
    _require_regular_source_file(manifest_path, tailored_dir, "Evidence manifest")

    md_bytes = _read_bounded_bytes(md_path, MAX_DRAFT_MARKDOWN_BYTES, "Reviewed Markdown draft")
    manifest_bytes = _read_bounded_bytes(manifest_path, MAX_MANIFEST_BYTES, "Evidence manifest")

    md_sha256 = hashlib.sha256(md_bytes).hexdigest()
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ResumeDocxExportError(
            f"Evidence manifest '{manifest_path.name}' is malformed JSON."
        ) from exc

    if not isinstance(manifest, Mapping):
        raise ResumeDocxExportError("Evidence manifest root must be a JSON object.")
    if str(manifest.get("schema_version", "")) != RESUME_STUDIO_SCHEMA_VERSION:
        raise ResumeDocxExportError("Unsupported Resume Studio manifest schema version.")
    if str(manifest.get("slug", "")) != safe_slug:
        raise ResumeDocxExportError("Manifest slug does not match the requested draft.")
    if str(manifest.get("draft_filename", "")) != f"{safe_slug}.md":
        raise ResumeDocxExportError("Manifest draft_filename does not match the reviewed draft.")
    evidence_map = manifest.get("evidence_map")
    if not isinstance(evidence_map, list) or not evidence_map:
        raise ResumeDocxExportError("Evidence manifest must contain a non-empty evidence_map.")

    try:
        markdown_text = md_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ResumeDocxExportError("Reviewed Markdown draft is not valid UTF-8.") from exc

    parsed = _parse_reviewed_markdown(markdown_text)
    if not (parsed["headline"] or parsed["summary"] or parsed["experience"] or parsed["core"]):
        raise ResumeDocxExportError(
            "Reviewed Markdown draft contains no exportable resume sections."
        )

    return ReviewedResumeDocument(
        slug=safe_slug,
        candidate_id=str(manifest.get("candidate_id", "")),
        target_title=str(manifest.get("target_title", "Tailored Resume")),
        target_company=str(manifest.get("target_company", "")),
        contact_profile=str(manifest.get("contact_profile", "")),
        candidate_name=parsed["candidate_name"],
        contact_items=parsed["contact_items"],
        headline=parsed["headline"],
        summary=parsed["summary"],
        core_capabilities=parsed["core"],
        experience=parsed["experience"],
        technical_skills=parsed["skills"],
        education=parsed["education"],
        source_markdown_path=md_path,
        source_manifest_path=manifest_path,
        source_markdown_sha256=md_sha256,
        source_manifest_sha256=manifest_sha256,
        master_resume_sha256=str(manifest.get("master_resume_sha256", "")),
        evidence_count=len(evidence_map),
    )


def preview_reviewed_draft_docx(
    root: Path,
    slug: str,
    *,
    export_slug: str | None = None,
) -> ResumeDocxExportPreview:
    """Build an in-memory DOCX preview and layout check without writing files."""
    root = Path(root).expanduser().resolve()
    document = load_reviewed_draft_source(root, slug)
    target_slug = _require_safe_slug(export_slug if export_slug is not None else document.slug)
    docx_bytes = build_docx_bytes(document)
    docx_sha256 = hashlib.sha256(docx_bytes).hexdigest()
    layout = inspect_docx_layout(docx_bytes, expected_document=document)
    tailored_dir = root / "resumes" / "tailored"
    will_replace = (tailored_dir / f"{target_slug}.docx").exists() or (
        tailored_dir / f"{target_slug}.export.json"
    ).exists()
    return ResumeDocxExportPreview(
        document=document,
        suggested_export_slug=target_slug,
        docx_bytes=docx_bytes,
        docx_sha256=docx_sha256,
        layout=layout,
        will_replace_existing=will_replace,
    )


def export_reviewed_draft_to_docx(
    root: Path,
    slug: str,
    *,
    confirmed: bool,
    export_slug: str | None = None,
) -> ResumeDocxExportResult:
    """Atomically write an ignored DOCX and export manifest under resumes/tailored/."""
    if confirmed is not True:
        raise ResumeDocxExportError(
            "Explicit confirmation is required before exporting or replacing a local DOCX."
        )
    root = Path(root).expanduser().resolve()
    preview = preview_reviewed_draft_docx(root, slug, export_slug=export_slug)
    tailored_dir = _require_existing_tailored_dir(root)
    target_slug = preview.suggested_export_slug

    docx_path = tailored_dir / f"{target_slug}.docx"
    export_manifest_path = tailored_dir / f"{target_slug}.export.json"
    _require_safe_output_path(docx_path, tailored_dir)
    _require_safe_output_path(export_manifest_path, tailored_dir)

    replaced_existing = docx_path.exists() or export_manifest_path.exists()
    manifest_json = render_export_manifest_json(
        preview.document,
        export_slug=target_slug,
        docx_sha256=preview.docx_sha256,
        layout=preview.layout,
    )

    previous_docx: bytes | None = docx_path.read_bytes() if docx_path.exists() else None
    _atomic_write_bytes(docx_path, preview.docx_bytes)
    try:
        _atomic_write_bytes(export_manifest_path, manifest_json.encode("utf-8"))
    except ResumeDocxExportError:
        try:
            if previous_docx is not None:
                _atomic_write_bytes(docx_path, previous_docx)
            elif docx_path.exists():
                docx_path.unlink()
        except OSError:
            pass
        raise

    return ResumeDocxExportResult(
        source_slug=preview.document.slug,
        export_slug=target_slug,
        docx_path=docx_path,
        export_manifest_path=export_manifest_path,
        docx_sha256=preview.docx_sha256,
        source_markdown_sha256=preview.document.source_markdown_sha256,
        source_manifest_sha256=preview.document.source_manifest_sha256,
        replaced_existing=replaced_existing,
        layout=preview.layout,
    )


MAX_EXPORTED_DOCX_BYTES = 8 * 1024 * 1024


def read_exported_docx(root: Path, export_slug: str) -> bytes | None:
    """Return a previously exported DOCX for download, or None.

    Only a file written by a confirmed export qualifies: it must be a regular,
    non-symlinked file under resumes/tailored/ whose SHA-256 still matches the
    ``docx_sha256`` recorded in its export manifest. Nothing is written.
    """
    try:
        safe_slug = _require_safe_slug(export_slug)
        tailored_dir = _require_existing_tailored_dir(Path(root).expanduser().resolve())
        docx_path = tailored_dir / f"{safe_slug}.docx"
        manifest_path = tailored_dir / f"{safe_slug}.export.json"
        for path, label in ((docx_path, "Exported DOCX"), (manifest_path, "Export manifest")):
            _require_regular_source_file(path, tailored_dir, label)
        manifest = json.loads(
            _read_bounded_bytes(manifest_path, MAX_MANIFEST_BYTES, "Export manifest").decode("utf-8")
        )
        payload = _read_bounded_bytes(docx_path, MAX_EXPORTED_DOCX_BYTES, "Exported DOCX")
    except (ResumeDocxExportError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(manifest, Mapping):
        return None
    if str(manifest.get("docx_sha256", "")) != hashlib.sha256(payload).hexdigest():
        return None
    return payload


def render_export_manifest_json(
    document: ReviewedResumeDocument,
    *,
    export_slug: str,
    docx_sha256: str,
    layout: DocxLayoutVerification,
) -> str:
    payload = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "source_slug": document.slug,
        "export_slug": export_slug,
        "docx_filename": f"{export_slug}.docx",
        "export_manifest_filename": f"{export_slug}.export.json",
        "source_markdown_filename": document.source_markdown_path.name,
        "source_manifest_filename": document.source_manifest_path.name,
        "candidate_id": document.candidate_id,
        "target_title": document.target_title,
        "target_company": document.target_company,
        "contact_profile": document.contact_profile,
        "source_markdown_sha256": document.source_markdown_sha256,
        "source_manifest_sha256": document.source_manifest_sha256,
        "master_resume_sha256": document.master_resume_sha256,
        "docx_sha256": docx_sha256,
        "evidence_count": document.evidence_count,
        "layout": {
            "valid_ooxml": layout.valid_ooxml,
            "paragraph_count": layout.paragraph_count,
            "heading_count": layout.heading_count,
            "role_count": layout.role_count,
            "bullet_count": layout.bullet_count,
            "hyperlink_count": layout.hyperlink_count,
            "word_count": layout.word_count,
            "estimated_pages": layout.estimated_pages,
            "within_two_page_target": layout.within_two_page_target,
            "advisories": list(layout.advisories),
        },
    }
    return json.dumps(payload, indent=2, sort_keys=False) + "\n"


def build_docx_bytes(document: ReviewedResumeDocument) -> bytes:
    """Deterministically build an ATS-friendly OOXML .docx byte archive."""
    relationships: list[tuple[str, str, str, str]] = [
        (
            "rId1",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles",
            "styles.xml",
            "",
        ),
        (
            "rId2",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering",
            "numbering.xml",
            "",
        ),
        (
            "rId3",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer",
            "footer1.xml",
            "",
        ),
    ]
    hyperlink_rel_by_url: dict[str, str] = {}

    def register_hyperlink(url: str) -> str:
        safe = _safe_hyperlink_url(url)
        if not safe:
            return ""
        if safe not in hyperlink_rel_by_url:
            rel_id = f"rId{len(relationships) + 1}"
            hyperlink_rel_by_url[safe] = rel_id
            relationships.append(
                (
                    rel_id,
                    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                    safe,
                    "External",
                )
            )
        return hyperlink_rel_by_url[safe]

    body_xml = _build_document_xml(document, register_hyperlink)
    rels_xml = _build_document_rels_xml(relationships)

    parts: tuple[tuple[str, bytes], ...] = (
        ("[Content_Types].xml", _content_types_xml()),
        ("_rels/.rels", _root_rels_xml()),
        ("docProps/core.xml", _core_props_xml(document)),
        ("word/styles.xml", _styles_xml()),
        ("word/numbering.xml", _numbering_xml()),
        ("word/footer1.xml", _footer_xml()),
        ("word/_rels/document.xml.rels", rels_xml),
        ("word/document.xml", body_xml),
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for arcname, payload in parts:
            info = zipfile.ZipInfo(filename=arcname, date_time=_FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, payload)
    return buffer.getvalue()


def inspect_docx_layout(
    docx_bytes: bytes,
    *,
    expected_document: ReviewedResumeDocument | None = None,
) -> DocxLayoutVerification:
    """Parse and verify OOXML structure, content fidelity, and 2-page layout budget."""
    required_parts = {
        "[Content_Types].xml",
        "_rels/.rels",
        "word/document.xml",
        "word/styles.xml",
        "word/numbering.xml",
        "word/_rels/document.xml.rels",
        "word/footer1.xml",
        "docProps/core.xml",
    }
    try:
        with zipfile.ZipFile(io.BytesIO(docx_bytes), mode="r") as archive:
            names = set(archive.namelist())
            missing = sorted(required_parts - names)
            if missing:
                raise ResumeDocxExportError(f"Generated DOCX missing required parts: {missing}")
            xml_blobs = {part: archive.read(part) for part in required_parts}
    except zipfile.BadZipFile as exc:
        raise ResumeDocxExportError("Generated DOCX is not a valid ZIP archive.") from exc

    try:
        parsed_parts = {part: ET.fromstring(blob) for part, blob in xml_blobs.items()}
    except ET.ParseError as exc:
        raise ResumeDocxExportError(f"Generated DOCX contains malformed XML: {exc}") from exc

    doc_root = parsed_parts["word/document.xml"]
    ns = {"w": _W_NS}
    paragraphs = doc_root.findall(".//w:body/w:p", ns)

    heading_count = 0
    role_count = 0
    bullet_count = 0
    total_words = 0
    estimated_height_twips = 0
    extracted_texts: list[str] = []

    for paragraph in paragraphs:
        ppr = paragraph.find("w:pPr", ns)
        style_el = ppr.find("w:pStyle", ns) if ppr is not None else None
        style_id = style_el.attrib.get(f"{{{_W_NS}}}val", "") if style_el is not None else ""
        is_bullet = ppr is not None and ppr.find("w:numPr", ns) is not None

        text = "".join(t.text or "" for t in paragraph.findall(".//w:t", ns)).strip()
        if text:
            extracted_texts.append(text)
            total_words += len(text.split())

        if style_id == "SectionHeading":
            heading_count += 1
            estimated_height_twips += 140 + 60 + _LINE_TWIPS_HEADING
        elif style_id == "RoleHeading":
            role_count += 1
            wrapped = max(1, math.ceil(len(text) / BODY_CHARS_PER_LINE))
            estimated_height_twips += 90 + 20 + (wrapped * _LINE_TWIPS_HEADING)
        elif style_id == "RoleDate":
            estimated_height_twips += 40 + _LINE_TWIPS_BODY
        elif style_id == "CandidateName":
            estimated_height_twips += 40 + _LINE_TWIPS_NAME
        elif style_id == "TargetHeadline":
            wrapped = max(1, math.ceil(len(text) / BODY_CHARS_PER_LINE))
            estimated_height_twips += 20 + 100 + (wrapped * _LINE_TWIPS_HEADING)
        elif style_id == "ContactLine":
            wrapped = max(1, math.ceil(len(text) / BODY_CHARS_PER_LINE))
            estimated_height_twips += 80 + (wrapped * _LINE_TWIPS_BODY)
        elif is_bullet:
            bullet_count += 1
            wrapped = max(1, math.ceil(len(text) / BULLET_CHARS_PER_LINE))
            estimated_height_twips += 30 + (wrapped * _LINE_TWIPS_BODY)
        else:
            wrapped = max(1, math.ceil(len(text) / BODY_CHARS_PER_LINE)) if text else 1
            estimated_height_twips += 50 + (wrapped * _LINE_TWIPS_BODY)

    hyperlinks = doc_root.findall(".//w:hyperlink", ns)
    estimated_pages = max(1, math.ceil(estimated_height_twips / PRINTABLE_HEIGHT_TWIPS))
    within_two_pages = estimated_pages <= 2

    advisories: list[str] = []
    if not within_two_pages:
        advisories.append(
            f"Estimated layout is {estimated_pages} pages (exceeds two-page target). "
            "All reviewed evidence bullets were preserved without silent deletion; "
            "trim the reviewed Markdown draft manually if a strict two-page fit is needed."
        )

    if expected_document is not None:
        combined_text = "\n".join(extracted_texts)
        expected_bullets = (
            list(expected_document.core_capabilities)
            + [b for block in expected_document.experience for b in block.bullets]
            + list(expected_document.technical_skills)
            + list(expected_document.education)
        )
        missing_bullets = [b for b in expected_bullets if b not in combined_text]
        if missing_bullets:
            raise ResumeDocxExportError(
                f"DOCX verification failed: {len(missing_bullets)} reviewed bullet(s) missing."
            )

    return DocxLayoutVerification(
        valid_ooxml=True,
        paragraph_count=len(paragraphs),
        heading_count=heading_count,
        role_count=role_count,
        bullet_count=bullet_count,
        hyperlink_count=len(hyperlinks),
        word_count=total_words,
        estimated_pages=estimated_pages,
        within_two_page_target=within_two_pages,
        advisories=tuple(advisories),
    )


def _parse_reviewed_markdown(text: str) -> dict[str, Any]:
    candidate_name = "Candidate"
    contact_items: list[ContactItem] = []
    headline_lines: list[str] = []
    summary_lines: list[str] = []
    core_bullets: list[str] = []
    experience: list[ExperienceBlock] = []
    skill_bullets: list[str] = []
    education_bullets: list[str] = []

    current_h2 = ""
    current_role = ""
    current_date = ""
    current_role_bullets: list[str] = []

    def flush_role() -> None:
        nonlocal current_role, current_date, current_role_bullets
        if current_role and current_role_bullets:
            experience.append(
                ExperienceBlock(
                    heading=current_role,
                    date_range=current_date,
                    bullets=tuple(current_role_bullets),
                )
            )
        current_role = ""
        current_date = ""
        current_role_bullets = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# "):
            continue
        if line.startswith(">"):
            continue
        if line.startswith("## "):
            flush_role()
            current_h2 = line[3:].strip()
            continue
        if line.startswith("### "):
            flush_role()
            current_role = line[4:].strip()
            continue

        section_key = current_h2.casefold()
        if not section_key or section_key in _EXCLUDED_EXPORT_SECTIONS:
            continue

        if section_key == "contact header":
            if line.startswith("- "):
                item_text = line[2:].strip()
                if item_text.casefold().startswith("name:"):
                    candidate_name = item_text.split(":", 1)[1].strip() or candidate_name
                else:
                    contact_items.append(_parse_contact_item(item_text))
        elif section_key == "target headline":
            headline_lines.append(line)
        elif section_key in {"executive summary", "professional summary"}:
            summary_lines.append(line)
        elif section_key == "core capabilities":
            if line.startswith("- "):
                core_bullets.append(line[2:].strip())
        elif section_key in {"selected professional experience", "professional experience"}:
            if line.startswith("*") and line.endswith("*") and len(line) > 2:
                current_date = line.strip("* ").strip()
            elif line.startswith("- "):
                current_role_bullets.append(line[2:].strip())
        elif section_key == "technical skills":
            if line.startswith("- "):
                skill_bullets.append(line[2:].strip())
        elif section_key == "education":
            if line.startswith("- "):
                education_bullets.append(line[2:].strip())

    flush_role()

    return {
        "candidate_name": candidate_name,
        "contact_items": tuple(contact_items),
        "headline": " ".join(headline_lines).strip(),
        "summary": " ".join(summary_lines).strip(),
        "core": tuple(core_bullets),
        "experience": tuple(experience),
        "skills": tuple(skill_bullets),
        "education": tuple(education_bullets),
    }


def _parse_contact_item(raw: str) -> ContactItem:
    if ":" in raw:
        label, value = raw.split(":", 1)
        label = label.strip()
        value = value.strip()
    else:
        label, value = "", raw.strip()

    link_url = ""
    email_match = _EMAIL_RE.search(value)
    url_match = _URL_RE.search(value)
    if email_match:
        link_url = f"mailto:{email_match.group(0)}"
    elif url_match:
        candidate_url = url_match.group(0)
        if not candidate_url.lower().startswith(("http://", "https://")):
            candidate_url = f"https://{candidate_url}"
        link_url = _safe_hyperlink_url(candidate_url)

    return ContactItem(label=label, text=value, link_url=link_url)


def _safe_hyperlink_url(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.lower().startswith("mailto:"):
        address = text[7:].strip()
        return f"mailto:{address}" if _EMAIL_RE.fullmatch(address) else ""
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    if parsed.username or parsed.password:
        return ""
    return text


def _build_document_xml(
    document: ReviewedResumeDocument,
    register_hyperlink,
) -> bytes:
    ET.register_namespace("w", _W_NS)
    ET.register_namespace("r", _R_NS)

    doc = ET.Element(f"{{{_W_NS}}}document")
    body = ET.SubElement(doc, f"{{{_W_NS}}}body")

    # Name header
    _add_paragraph(body, document.candidate_name, style="CandidateName")

    # Contact line with clickable hyperlinks where present
    if document.contact_items:
        _add_contact_paragraph(body, document.contact_items, register_hyperlink)

    # Target Headline
    if document.headline:
        _add_paragraph(body, document.headline, style="TargetHeadline")

    # Executive Summary
    if document.summary:
        _add_paragraph(body, "PROFESSIONAL SUMMARY", style="SectionHeading")
        _add_paragraph(body, document.summary, style="BodyTextCustom")

    # Core Capabilities
    if document.core_capabilities:
        _add_paragraph(body, "CORE CAPABILITIES", style="SectionHeading")
        for bullet in document.core_capabilities:
            _add_bullet_paragraph(body, bullet)

    # Professional Experience
    if document.experience:
        _add_paragraph(body, "PROFESSIONAL EXPERIENCE", style="SectionHeading")
        for block in document.experience:
            _add_paragraph(body, block.heading, style="RoleHeading")
            if block.date_range:
                _add_paragraph(body, block.date_range, style="RoleDate")
            for bullet in block.bullets:
                _add_bullet_paragraph(body, bullet)

    # Technical Skills
    if document.technical_skills:
        _add_paragraph(body, "TECHNICAL SKILLS", style="SectionHeading")
        for bullet in document.technical_skills:
            _add_bullet_paragraph(body, bullet)

    # Education
    if document.education:
        _add_paragraph(body, "EDUCATION", style="SectionHeading")
        for bullet in document.education:
            _add_bullet_paragraph(body, bullet)

    # Section properties (US Letter, clean executive margins, footer reference)
    sect_pr = ET.SubElement(body, f"{{{_W_NS}}}sectPr")
    ET.SubElement(
        sect_pr,
        f"{{{_W_NS}}}footerReference",
        {f"{{{_W_NS}}}type": "default", f"{{{_R_NS}}}id": "rId3"},
    )
    ET.SubElement(
        sect_pr,
        f"{{{_W_NS}}}pgSz",
        {
            f"{{{_W_NS}}}w": str(PAGE_WIDTH_TWIPS),
            f"{{{_W_NS}}}h": str(PAGE_HEIGHT_TWIPS),
        },
    )
    ET.SubElement(
        sect_pr,
        f"{{{_W_NS}}}pgMar",
        {
            f"{{{_W_NS}}}top": str(MARGIN_TOP_TWIPS),
            f"{{{_W_NS}}}right": str(MARGIN_RIGHT_TWIPS),
            f"{{{_W_NS}}}bottom": str(MARGIN_BOTTOM_TWIPS),
            f"{{{_W_NS}}}left": str(MARGIN_LEFT_TWIPS),
            f"{{{_W_NS}}}header": "450",
            f"{{{_W_NS}}}footer": "450",
            f"{{{_W_NS}}}gutter": "0",
        },
    )

    return ET.tostring(doc, encoding="utf-8", xml_declaration=True)


def _add_paragraph(parent: ET.Element, text: str, *, style: str) -> ET.Element:
    p = ET.SubElement(parent, f"{{{_W_NS}}}p")
    ppr = ET.SubElement(p, f"{{{_W_NS}}}pPr")
    ET.SubElement(ppr, f"{{{_W_NS}}}pStyle", {f"{{{_W_NS}}}val": style})
    _append_run(p, text)
    return p


def _add_bullet_paragraph(parent: ET.Element, text: str) -> ET.Element:
    p = ET.SubElement(parent, f"{{{_W_NS}}}p")
    ppr = ET.SubElement(p, f"{{{_W_NS}}}pPr")
    ET.SubElement(ppr, f"{{{_W_NS}}}pStyle", {f"{{{_W_NS}}}val": "ResumeBullet"})
    num_pr = ET.SubElement(ppr, f"{{{_W_NS}}}numPr")
    ET.SubElement(num_pr, f"{{{_W_NS}}}ilvl", {f"{{{_W_NS}}}val": "0"})
    ET.SubElement(num_pr, f"{{{_W_NS}}}numId", {f"{{{_W_NS}}}val": "1"})
    _append_run(p, text)
    return p


def _add_contact_paragraph(
    parent: ET.Element,
    items: Sequence[ContactItem],
    register_hyperlink,
) -> ET.Element:
    p = ET.SubElement(parent, f"{{{_W_NS}}}p")
    ppr = ET.SubElement(p, f"{{{_W_NS}}}pPr")
    ET.SubElement(ppr, f"{{{_W_NS}}}pStyle", {f"{{{_W_NS}}}val": "ContactLine"})

    for idx, item in enumerate(items):
        if idx > 0:
            _append_run(p, "  |  ")
        rel_id = register_hyperlink(item.link_url) if item.link_url else ""
        if rel_id:
            hl = ET.SubElement(p, f"{{{_W_NS}}}hyperlink", {f"{{{_R_NS}}}id": rel_id})
            _append_run(hl, item.text, style="Hyperlink")
        else:
            _append_run(p, item.text)
    return p


def _append_run(parent: ET.Element, text: str, *, style: str = "") -> None:
    run = ET.SubElement(parent, f"{{{_W_NS}}}r")
    if style:
        rpr = ET.SubElement(run, f"{{{_W_NS}}}rPr")
        ET.SubElement(rpr, f"{{{_W_NS}}}rStyle", {f"{{{_W_NS}}}val": style})
    t = ET.SubElement(run, f"{{{_W_NS}}}t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text


def _content_types_xml() -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{_CT_NS}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
        '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        "</Types>"
    ).encode("utf-8")


def _root_rels_xml() -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_NS}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        "</Relationships>"
    ).encode("utf-8")


def _build_document_rels_xml(
    relationships: Sequence[tuple[str, str, str, str]],
) -> bytes:
    ET.register_namespace("", _REL_NS)
    root = ET.Element(f"{{{_REL_NS}}}Relationships")
    for rel_id, rel_type, target, target_mode in relationships:
        attrs = {"Id": rel_id, "Type": rel_type, "Target": target}
        if target_mode:
            attrs["TargetMode"] = target_mode
        ET.SubElement(root, f"{{{_REL_NS}}}Relationship", attrs)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _core_props_xml(document: ReviewedResumeDocument) -> bytes:
    ET.register_namespace("cp", _CP_NS)
    ET.register_namespace("dc", _DC_NS)
    root = ET.Element(f"{{{_CP_NS}}}coreProperties")
    title = ET.SubElement(root, f"{{{_DC_NS}}}title")
    title.text = f"{document.candidate_name} - {document.target_title}"
    creator = ET.SubElement(root, f"{{{_DC_NS}}}creator")
    creator.text = document.candidate_name
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _styles_xml() -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{_W_NS}">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>
        <w:color w:val="1F2933"/>
        <w:sz w:val="19"/>
        <w:szCs w:val="19"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr>
        <w:spacing w:before="0" w:after="40" w:line="228" w:lineRule="auto"/>
      </w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="CandidateName">
    <w:name w:val="Candidate Name"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="0" w:after="40"/>
      <w:keepNext/>
    </w:pPr>
    <w:rPr>
      <w:b/>
      <w:color w:val="14202B"/>
      <w:sz w:val="36"/>
      <w:szCs w:val="36"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="ContactLine">
    <w:name w:val="Contact Line"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="0" w:after="80"/>
      <w:keepNext/>
    </w:pPr>
    <w:rPr>
      <w:color w:val="4B5B6B"/>
      <w:sz w:val="19"/>
      <w:szCs w:val="19"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TargetHeadline">
    <w:name w:val="Target Headline"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="20" w:after="100"/>
      <w:keepNext/>
    </w:pPr>
    <w:rPr>
      <w:b/>
      <w:color w:val="0F766E"/>
      <w:sz w:val="22"/>
      <w:szCs w:val="22"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="SectionHeading">
    <w:name w:val="Section Heading"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="140" w:after="60"/>
      <w:keepNext/>
      <w:keepLines/>
      <w:pBdr>
        <w:bottom w:val="single" w:sz="6" w:space="2" w:color="0F766E"/>
      </w:pBdr>
    </w:pPr>
    <w:rPr>
      <w:b/>
      <w:color w:val="14202B"/>
      <w:sz w:val="21"/>
      <w:szCs w:val="21"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="RoleHeading">
    <w:name w:val="Role Heading"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="90" w:after="20"/>
      <w:keepNext/>
      <w:keepLines/>
    </w:pPr>
    <w:rPr>
      <w:b/>
      <w:color w:val="14202B"/>
      <w:sz w:val="21"/>
      <w:szCs w:val="21"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="RoleDate">
    <w:name w:val="Role Date"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="0" w:after="40"/>
      <w:keepNext/>
    </w:pPr>
    <w:rPr>
      <w:i/>
      <w:color w:val="4B5B6B"/>
      <w:sz w:val="19"/>
      <w:szCs w:val="19"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="BodyTextCustom">
    <w:name w:val="Body Text"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="0" w:after="50" w:line="228" w:lineRule="auto"/>
    </w:pPr>
    <w:rPr>
      <w:sz w:val="19"/>
      <w:szCs w:val="19"/>
    </w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="ResumeBullet">
    <w:name w:val="Resume Bullet"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:spacing w:before="0" w:after="30" w:line="224" w:lineRule="auto"/>
    </w:pPr>
    <w:rPr>
      <w:sz w:val="19"/>
      <w:szCs w:val="19"/>
    </w:rPr>
  </w:style>
  <w:style w:type="character" w:styleId="Hyperlink">
    <w:name w:val="Hyperlink"/>
    <w:rPr>
      <w:color w:val="0F766E"/>
      <w:u w:val="single"/>
    </w:rPr>
  </w:style>
</w:styles>
""".encode("utf-8")


def _numbering_xml() -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="{_W_NS}">
  <w:abstractNum w:abstractNumId="0">
    <w:lvl w:ilvl="0">
      <w:start w:val="1"/>
      <w:numFmt w:val="bullet"/>
      <w:lvlText w:val="\u2022"/>
      <w:lvlJc w:val="left"/>
      <w:pPr>
        <w:ind w:left="360" w:hanging="180"/>
      </w:pPr>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>
      </w:rPr>
    </w:lvl>
  </w:abstractNum>
  <w:num w:numId="1">
    <w:abstractNumId w:val="0"/>
  </w:num>
</w:numbering>
""".encode("utf-8")


def _footer_xml() -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:ftr xmlns:w="{_W_NS}">
  <w:p>
    <w:pPr>
      <w:jc w:val="center"/>
    </w:pPr>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:t xml:space="preserve">Page </w:t>
    </w:r>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:fldChar w:fldCharType="begin"/>
    </w:r>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:instrText xml:space="preserve"> PAGE </w:instrText>
    </w:r>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:fldChar w:fldCharType="end"/>
    </w:r>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:t xml:space="preserve"> of </w:t>
    </w:r>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:fldChar w:fldCharType="begin"/>
    </w:r>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:instrText xml:space="preserve"> NUMPAGES </w:instrText>
    </w:r>
    <w:r>
      <w:rPr><w:color w:val="6B7280"/><w:sz w:val="17"/></w:rPr>
      <w:fldChar w:fldCharType="end"/>
    </w:r>
  </w:p>
</w:ftr>
""".encode("utf-8")


def _require_safe_slug(value: str) -> str:
    try:
        return validate_safe_slug(value)
    except ResumeStudioError as exc:
        raise ResumeDocxExportError(str(exc)) from exc


def _require_existing_tailored_dir(root: Path) -> Path:
    resumes_dir = root / "resumes"
    tailored_dir = resumes_dir / "tailored"
    for candidate_dir in (resumes_dir, tailored_dir):
        if candidate_dir.is_symlink():
            raise ResumeDocxExportError(
                "Refusing to access a symlinked resumes directory."
            )
    if not tailored_dir.is_dir():
        raise ResumeDocxExportError(
            "Local resumes/tailored/ directory does not exist yet."
        )
    resolved_root = root.resolve()
    resolved_tailored = tailored_dir.resolve()
    if resolved_root not in resolved_tailored.parents:
        raise ResumeDocxExportError("Tailored directory escaped workspace root.")
    return resolved_tailored


def _require_regular_source_file(
    path: Path, tailored_dir: Path, label: str
) -> None:
    if path.is_symlink():
        raise ResumeDocxExportError(f"{label} must not be a symlink.")
    if not path.is_file():
        raise ResumeDocxExportError(f"{label} not found: {path.name}")
    if path.parent.resolve() != tailored_dir.resolve():
        raise ResumeDocxExportError(f"{label} escaped resumes/tailored/.")


def _require_safe_output_path(path: Path, tailored_dir: Path) -> None:
    if path.is_symlink():
        raise ResumeDocxExportError(f"Refusing to overwrite symlink: {path.name}")
    if path.parent.resolve() != tailored_dir.resolve():
        raise ResumeDocxExportError("Export output path escaped resumes/tailored/.")


def _read_bounded_bytes(path: Path, limit: int, label: str) -> bytes:
    try:
        size = path.stat().st_size
        if size > limit:
            raise ResumeDocxExportError(f"{label} exceeds maximum supported size.")
        return path.read_bytes()
    except OSError as exc:
        raise ResumeDocxExportError(f"Could not read {label}: {path.name}") from exc


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except OSError as exc:
        raise ResumeDocxExportError(
            f"Export file '{path.name}' could not be written atomically."
        ) from exc
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


__all__ = [
    "ContactItem",
    "DocxLayoutVerification",
    "EXPORT_SCHEMA_VERSION",
    "ExperienceBlock",
    "ResumeDocxExportError",
    "ResumeDocxExportPreview",
    "ResumeDocxExportResult",
    "ReviewedResumeDocument",
    "build_docx_bytes",
    "export_reviewed_draft_to_docx",
    "inspect_docx_layout",
    "load_reviewed_draft_source",
    "preview_reviewed_draft_docx",
    "read_exported_docx",
    "render_export_manifest_json",
]
