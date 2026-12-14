"""Deterministic, evidence-grounded Cover Letter Studio (Slice E5.1).

Generates reviewable local Markdown drafts, claim-traceability JSON manifests,
and clean pure-Python OOXML DOCX files strictly from approved workspace sources
(``resumes/source/MASTER_RESUME.md``, ``config/resume_angles.yaml``,
``config/qualification_evidence.yaml``, and ``profile.yaml``).

Zero network requests, zero LLM calls, zero fabricated metrics or unverified
claims, and explicit confirmation gating before writing any files to disk.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

from .resume_studio import (
    ResumeStudioDraft,
    ResumeStudioError,
    _load_accepted_candidate,
    _require_safe_candidate_id,
    build_resume_studio_draft,
    validate_safe_slug,
)
from .qualification_evidence import (
    QualificationEvidenceCatalog,
    QualificationEvidenceError,
    _term_in_text,
    default_qualification_evidence_catalog,
    load_qualification_evidence_catalog,
)
from .workspace_profile import WorkspaceProfileError, load_workspace_profile

COVER_LETTER_SCHEMA_VERSION = "1"
_FIXED_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)
_DEFAULT_CANDIDATE_NAME = "Candidate Name"
# Characters XML 1.0 cannot carry; a resume pasted from elsewhere can hold them.
_XML_INVALID_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class CoverLetterStudioError(RuntimeError):
    """Controlled local Cover Letter Studio error suitable for user display."""


@dataclass(frozen=True)
class CoverLetterParagraph:
    """One cover letter body paragraph mapped to explicit verified evidence anchors."""

    section: str  # opening | verified_alignment | experience_highlight | closing
    text: str
    capability_ids: tuple[str, ...]
    evidence_anchors: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.section, str) or not self.section.strip():
            raise CoverLetterStudioError("CoverLetterParagraph.section must be non-empty.")
        if not isinstance(self.text, str) or not self.text.strip():
            raise CoverLetterStudioError("CoverLetterParagraph.text must be non-empty.")
        if (
            not isinstance(self.evidence_anchors, tuple)
            or not self.evidence_anchors
            or any(not isinstance(a, str) or not a.strip() for a in self.evidence_anchors)
        ):
            raise CoverLetterStudioError(
                "Every cover letter paragraph must record at least one verified evidence anchor."
            )

    def to_manifest_entry(self, index: int) -> dict[str, Any]:
        return {
            "index": index,
            "section": self.section,
            "text_sha256": hashlib.sha256(self.text.encode("utf-8")).hexdigest(),
            "capability_ids": list(self.capability_ids),
            "evidence_anchors": list(self.evidence_anchors),
        }


@dataclass(frozen=True)
class CoverLetterDraft:
    """In-memory deterministic, evidence-grounded cover letter draft."""

    candidate_id: str
    suggested_slug: str
    candidate_name: str
    contact_line: str
    company: str
    role_title: str
    location: str
    date_label: str
    salutation: str
    paragraphs: tuple[CoverLetterParagraph, ...]
    closing_signoff: str
    primary_angle: str
    verified_capability_ids: tuple[str, ...]
    unresolved_required_items: tuple[str, ...]
    warnings: tuple[str, ...]
    master_resume_sha256: str


@dataclass(frozen=True)
class SavedCoverLetterPackage:
    """Confirmed write result for Markdown + manifest + optional DOCX package."""

    slug: str
    markdown_path: Path
    manifest_path: Path
    docx_path: Path | None
    docx_sha256: str
    replaced_existing: bool
    paragraph_count: int
    verified_capability_count: int


def _extract_candidate_identity(
    root: Path,
    resume_draft: ResumeStudioDraft,
) -> tuple[str, str]:
    name = ""
    contact_parts: list[str] = []
    for raw_line in resume_draft.contact_lines:
        line = str(raw_line or "").strip()
        if not line:
            continue
        if line.casefold().startswith("name:"):
            candidate_val = line.split(":", 1)[1].strip()
            if candidate_val:
                name = candidate_val
            continue
        if ":" in line:
            label, value = line.split(":", 1)
            cleaned_value = value.strip()
            if cleaned_value and label.strip().casefold() in {
                "email",
                "phone",
                "location",
                "linkedin",
                "website",
                "company",
            }:
                contact_parts.append(cleaned_value)
        else:
            contact_parts.append(line)

    if not name:
        try:
            profile = load_workspace_profile(root)
            if profile.display_name and profile.display_name.strip():
                name = profile.display_name.strip()
        except WorkspaceProfileError:
            pass

    if not name:
        name = _DEFAULT_CANDIDATE_NAME

    return name, " | ".join(dict.fromkeys(contact_parts))


def _join_phrases(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return f"{', '.join(items[:-1])}, and {items[-1]}"


def _ensure_sentence(text: str) -> str:
    cleaned = " ".join(str(text or "").split()).strip()
    if not cleaned:
        return ""
    if cleaned[-1] not in ".!?":
        return f"{cleaned}."
    return cleaned


_COVER_SLUG_PREFIX = "cover-letter-"


def _build_cover_letter_slug(resume_slug: str, candidate_id: str) -> str:
    # Truncation can drop the candidate-id part of the resume slug, so two roles
    # with long, similar titles would share a file; a short id hash keeps them apart.
    suffix = hashlib.sha256(candidate_id.encode("utf-8")).hexdigest()[:8]
    head = f"{_COVER_SLUG_PREFIX}{resume_slug}"[: 80 - len(suffix) - 1].rstrip("-_")
    return validate_safe_slug(f"{head}-{suffix}")


def _load_capability_catalog(root: Path) -> QualificationEvidenceCatalog | None:
    path = root / "config" / "qualification_evidence.yaml"
    try:
        return (
            load_qualification_evidence_catalog(path)
            if path.exists()
            else default_qualification_evidence_catalog()
        )
    except QualificationEvidenceError:
        return None


def _xml_safe(text: str) -> str:
    # Also collapse whitespace: an XML parser turns a bare carriage return into
    # a newline, so text holding one would no longer match its own DOCX.
    return " ".join(_XML_INVALID_RE.sub("", str(text or "")).split())


def build_cover_letter_draft(
    root: Path,
    candidate_id: str,
    *,
    generated_date: date | None = None,
) -> CoverLetterDraft:
    """Build an in-memory, evidence-grounded cover letter draft for an accepted role.

    Performs zero disk writes and zero network calls. Only verified
    ``evidence_found`` capabilities and approved master-resume entries are cited
    in the letter body; unresolved required qualifications stay strictly in the
    human-review checklist.
    """
    resolved_root = Path(root).expanduser().resolve()
    try:
        resume_draft = build_resume_studio_draft(resolved_root, candidate_id)
    except ResumeStudioError as exc:
        raise CoverLetterStudioError(str(exc)) from exc

    candidate_name, contact_line = _extract_candidate_identity(resolved_root, resume_draft)
    # Strip characters XML 1.0 cannot carry up front, so the Markdown, manifest
    # and DOCX all hold the same text.
    candidate_name, contact_line = _xml_safe(candidate_name), _xml_safe(contact_line)
    letter_date = generated_date or date.today()
    date_label = f"{letter_date.strftime('%B')} {letter_date.day}, {letter_date.year}"
    company = _xml_safe(resume_draft.target_company).strip() or "Hiring Team"
    role_title = _xml_safe(resume_draft.target_title).strip() or "Open Position"

    # Collect strictly verified (evidence_found) capabilities in deterministic order.
    verified_cap_ids: list[str] = []
    for req in resume_draft.assessment.requirements:
        if req.evidence_state != "evidence_found" or not req.evidence_anchors:
            continue
        for cap_id in req.capability_ids:
            if cap_id and cap_id not in verified_cap_ids:
                verified_cap_ids.append(cap_id)

    # The letter quotes real master-resume bullets only. Catalog anchors are
    # curated summaries ("... demo anchors", "public-safe ..."), not lines the
    # candidate wrote, so they stay in the manifest's world and never in the
    # letter. A bullet is cited for a capability only when it contains one of
    # that capability's own match terms, so the claim map is exact.
    catalog = _load_capability_catalog(resolved_root)
    selected_core: list[Any] = []
    cited_ids: list[str] = []
    if catalog is not None:
        for cap_id in verified_cap_ids:
            if len(selected_core) >= 2:
                break
            capability = catalog.capability(cap_id)
            if capability is None:
                continue
            for entry in resume_draft.core_bullets:
                if entry in selected_core:
                    continue
                if any(_term_in_text(term, entry.text) for term in capability.match_terms):
                    selected_core.append(entry)
                    break
        for cap_id in verified_cap_ids:
            capability = catalog.capability(cap_id)
            if capability is not None and any(
                _term_in_text(term, entry.text)
                for entry in selected_core
                for term in capability.match_terms
            ):
                cited_ids.append(cap_id)

    warnings: list[str] = list(resume_draft.warnings)
    if not verified_cap_ids:
        warnings.append(
            "No extracted posting requirements mapped directly to evidence_found capabilities; "
            "body relies on approved master-resume core positioning and requires careful review."
        )
    elif not selected_core:
        warnings.append(
            "No master-resume core bullet mentions a verified capability; the letter cites "
            "general core positioning instead and needs careful review."
        )

    paragraphs: list[CoverLetterParagraph] = []

    # 1. Opening paragraph grounded in approved resume angle summary.
    opening_summary = _ensure_sentence(resume_draft.opening_summary)
    opening_text = (
        f"I am writing to express my interest in the {role_title} position at {company}. "
        f"{opening_summary}"
    ).strip()
    opening_anchor = (
        f"resume_angles: {resume_draft.primary_angle} — {resume_draft.opening_summary}"
    )
    paragraphs.append(
        CoverLetterParagraph(
            section="opening",
            text=opening_text,
            capability_ids=(),
            evidence_anchors=(opening_anchor,),
        )
    )

    # 2. Verified capability alignment paragraph: master-resume bullets that
    # mention a verified capability, else general core positioning.
    if selected_core:
        labels = [
            catalog.capability(cap_id).display_name  # type: ignore[union-attr]
            for cap_id in cited_ids[:3]
        ]
        lead = f"My verified background aligns with the role's emphasis on {_join_phrases(labels)}."
        core_sentences = " ".join(_ensure_sentence(entry.text) for entry in selected_core)
        paragraphs.append(
            CoverLetterParagraph(
                section="verified_alignment",
                text=f"{lead} {core_sentences}",
                capability_ids=tuple(cited_ids),
                evidence_anchors=tuple(
                    f"MASTER_RESUME: {entry.source_section} — {entry.text}"
                    for entry in selected_core
                ),
            )
        )
    elif resume_draft.core_bullets:
        general_core = resume_draft.core_bullets[:2]
        core_sentences = " ".join(_ensure_sentence(entry.text) for entry in general_core)
        paragraphs.append(
            CoverLetterParagraph(
                section="verified_alignment",
                text=f"My documented background centers on relevant technical delivery. {core_sentences}".strip(),
                capability_ids=(),
                evidence_anchors=tuple(
                    f"MASTER_RESUME: {entry.source_section} — {entry.text}"
                    for entry in general_core
                ),
            )
        )

    # 3. Experience highlight paragraph grounded strictly in selected MASTER_RESUME experience bullets.
    exp_bullets = [
        (role_heading, entry)
        for role_heading, _, entries in resume_draft.experience_sections
        for entry in entries
    ]
    if exp_bullets:
        top_role, first_entry = exp_bullets[0]
        exp_entries = [first_entry]
        same_role_second = next(
            (entry for heading, entry in exp_bullets[1:] if heading == top_role),
            None,
        )
        if same_role_second is not None:
            exp_entries.append(same_role_second)
        exp_sentences = " ".join(_ensure_sentence(entry.text) for entry in exp_entries)
        exp_text = f"In my recent work ({top_role}), key documented contributions include: {exp_sentences}"
        paragraphs.append(
            CoverLetterParagraph(
                section="experience_highlight",
                text=exp_text,
                capability_ids=(),
                evidence_anchors=tuple(
                    f"MASTER_RESUME: {entry.source_section} — {entry.text}"
                    for entry in exp_entries
                ),
            )
        )

    # 4. Closing paragraph grounded in contact & verified focus.
    # The closing makes no claim; its anchor names the sign-off source only and
    # keeps contact details out of the manifest.
    closing_anchor = f"MASTER_RESUME: Contact Information — {candidate_name}"
    closing_text = (
        f"Thank you for your time and consideration. I would welcome the opportunity to discuss "
        f"how my background can contribute to the {role_title} team at {company}."
    )
    paragraphs.append(
        CoverLetterParagraph(
            section="closing",
            text=closing_text,
            capability_ids=(),
            evidence_anchors=(closing_anchor,),
        )
    )

    return CoverLetterDraft(
        candidate_id=resume_draft.candidate_id,
        suggested_slug=_build_cover_letter_slug(resume_draft.suggested_slug, resume_draft.candidate_id),
        candidate_name=candidate_name,
        contact_line=contact_line,
        company=company,
        role_title=role_title,
        location=_xml_safe(resume_draft.target_location),
        date_label=date_label,
        salutation=f"Dear {company} Hiring Team,",
        paragraphs=tuple(
            replace(paragraph, text=_xml_safe(paragraph.text)) for paragraph in paragraphs
        ),
        closing_signoff="Sincerely,",
        primary_angle=resume_draft.primary_angle,
        verified_capability_ids=tuple(verified_cap_ids),
        unresolved_required_items=resume_draft.unsupported_requirements,
        warnings=tuple(dict.fromkeys(warnings)),
        master_resume_sha256=resume_draft.master_resume_sha256,
    )


def _cited_capability_ids(draft: CoverLetterDraft) -> list[str]:
    return list(dict.fromkeys(cap for p in draft.paragraphs for cap in p.capability_ids))


def render_cover_letter_markdown(draft: CoverLetterDraft) -> str:
    """Deterministically serialize a CoverLetterDraft to reviewable Markdown."""
    cited = _cited_capability_ids(draft)
    uncited = [cap for cap in draft.verified_capability_ids if cap not in cited]
    lines: list[str] = [
        f"# Tailored Cover Letter Draft — {draft.role_title} ({draft.company})",
        "",
        "> **HUMAN REVIEW REQUIRED:** Local evidence-grounded draft built strictly from",
        "> verified workspace sources. Confirm company details, dates, and every claim",
        "> before external use. Unverified requirements are listed below and intentionally",
        "> omitted from the letter body.",
        "",
        f"- **Candidate ID:** `{draft.candidate_id}`",
        f"- **Primary Angle:** {draft.primary_angle}",
        f"- **Verified Capabilities Cited:** {', '.join(cited) or 'None (master resume positioning only)'}",
        f"- **Other Verified Capabilities (not cited in the letter):** {', '.join(uncited) or 'None'}",
        "",
        "## Letter Draft",
        "",
        f"**{draft.candidate_name}**",
    ]
    if draft.contact_line:
        lines.append(draft.contact_line)
    lines.extend(["", draft.date_label, "", draft.salutation, ""])
    for paragraph in draft.paragraphs:
        lines.append(paragraph.text)
        lines.append("")
    lines.extend([draft.closing_signoff, draft.candidate_name, ""])

    lines.extend(["## Human Review & Unverified Requirements Checklist", ""])
    if draft.unresolved_required_items:
        for item in draft.unresolved_required_items:
            lines.append(f"- [ ] Unverified requirement (omitted from letter): {item}")
    else:
        lines.append(
            "- [ ] No unresolved required qualifications extracted; verify full posting manually."
        )
    for warning in draft.warnings:
        lines.append(f"- [ ] {warning}")
    lines.append("")
    return "\n".join(lines)


def build_cover_letter_manifest(
    draft: CoverLetterDraft,
    *,
    slug: str = "",
) -> dict[str, Any]:
    """Build the deterministic claim-traceability JSON manifest for a cover letter."""
    safe_slug = validate_safe_slug(slug) if slug else draft.suggested_slug
    return {
        "schema_version": COVER_LETTER_SCHEMA_VERSION,
        "artifact_type": "cover_letter",
        "candidate_id": draft.candidate_id,
        "slug": safe_slug,
        "draft_filename": f"{safe_slug}.md",
        "company": draft.company,
        "role_title": draft.role_title,
        "candidate_name": draft.candidate_name,
        "date_label": draft.date_label,
        "primary_angle": draft.primary_angle,
        "master_resume_sha256": draft.master_resume_sha256,
        "verified_capability_ids": list(draft.verified_capability_ids),
        "cited_capability_ids": _cited_capability_ids(draft),
        "unresolved_required_items": list(draft.unresolved_required_items),
        "warnings": list(draft.warnings),
        "paragraphs": [
            paragraph.to_manifest_entry(index)
            for index, paragraph in enumerate(draft.paragraphs, start=1)
        ],
    }


def render_cover_letter_manifest_json(
    draft: CoverLetterDraft,
    *,
    slug: str = "",
) -> str:
    """Serialize the claim-traceability manifest to deterministic UTF-8 JSON."""
    payload = build_cover_letter_manifest(draft, slug=slug)
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _xml_paragraph(
    text: str,
    *,
    style_id: str | None = None,
    bold: bool = False,
    space_after_twips: int = 160,
    font_size_half_pt: int = 22,
    color_hex: str | None = None,
) -> ET.Element:
    p = ET.Element(f"{{{_W_NS}}}p")
    ppr = ET.SubElement(p, f"{{{_W_NS}}}pPr")
    if style_id:
        pstyle = ET.SubElement(ppr, f"{{{_W_NS}}}pStyle")
        pstyle.set(f"{{{_W_NS}}}val", style_id)
    spacing = ET.SubElement(ppr, f"{{{_W_NS}}}spacing")
    spacing.set(f"{{{_W_NS}}}before", "0")
    spacing.set(f"{{{_W_NS}}}after", str(space_after_twips))
    spacing.set(f"{{{_W_NS}}}line", "276")
    spacing.set(f"{{{_W_NS}}}lineRule", "auto")

    r = ET.SubElement(p, f"{{{_W_NS}}}r")
    rpr = ET.SubElement(r, f"{{{_W_NS}}}rPr")
    fonts = ET.SubElement(rpr, f"{{{_W_NS}}}rFonts")
    fonts.set(f"{{{_W_NS}}}ascii", "Calibri")
    fonts.set(f"{{{_W_NS}}}hAnsi", "Calibri")
    if bold:
        ET.SubElement(rpr, f"{{{_W_NS}}}b")
    sz = ET.SubElement(rpr, f"{{{_W_NS}}}sz")
    sz.set(f"{{{_W_NS}}}val", str(font_size_half_pt))
    sz_cs = ET.SubElement(rpr, f"{{{_W_NS}}}szCs")
    sz_cs.set(f"{{{_W_NS}}}val", str(font_size_half_pt))
    if color_hex:
        color = ET.SubElement(rpr, f"{{{_W_NS}}}color")
        color.set(f"{{{_W_NS}}}val", color_hex)

    t = ET.SubElement(r, f"{{{_W_NS}}}t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = _XML_INVALID_RE.sub("", text)
    return p


def _build_document_xml(draft: CoverLetterDraft) -> bytes:
    ET.register_namespace("w", _W_NS)
    doc = ET.Element(f"{{{_W_NS}}}document")
    body = ET.SubElement(doc, f"{{{_W_NS}}}body")

    body.append(
        _xml_paragraph(
            draft.candidate_name,
            style_id="CandidateName",
            bold=True,
            space_after_twips=40,
            font_size_half_pt=32,
            color_hex="1F2937",
        )
    )
    if draft.contact_line:
        body.append(
            _xml_paragraph(
                draft.contact_line,
                style_id="ContactLine",
                space_after_twips=240,
                font_size_half_pt=19,
                color_hex="4B5563",
            )
        )
    body.append(_xml_paragraph(draft.date_label, space_after_twips=200))
    body.append(_xml_paragraph(draft.salutation, space_after_twips=180))

    for paragraph in draft.paragraphs:
        body.append(_xml_paragraph(paragraph.text, space_after_twips=180))

    body.append(_xml_paragraph(draft.closing_signoff, space_after_twips=120))
    body.append(_xml_paragraph(draft.candidate_name, bold=True, space_after_twips=0))

    sect_pr = ET.SubElement(body, f"{{{_W_NS}}}sectPr")
    pg_sz = ET.SubElement(sect_pr, f"{{{_W_NS}}}pgSz")
    pg_sz.set(f"{{{_W_NS}}}w", "12240")
    pg_sz.set(f"{{{_W_NS}}}h", "15840")
    pg_mar = ET.SubElement(sect_pr, f"{{{_W_NS}}}pgMar")
    for edge in ("top", "right", "bottom", "left"):
        pg_mar.set(f"{{{_W_NS}}}{edge}", "1440")
    pg_mar.set(f"{{{_W_NS}}}header", "720")
    pg_mar.set(f"{{{_W_NS}}}footer", "720")

    return ET.tostring(doc, encoding="utf-8", xml_declaration=True)


def _build_styles_xml() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{_W_NS}">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="CandidateName">'
        '<w:name w:val="Candidate Name"/>'
        '<w:basedOn w:val="Normal"/>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="ContactLine">'
        '<w:name w:val="Contact Line"/>'
        '<w:basedOn w:val="Normal"/>'
        "</w:style>"
        "</w:styles>"
    )
    return xml.encode("utf-8")


def _build_content_types_xml() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{_CT_NS}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    return xml.encode("utf-8")


def _build_root_rels_xml() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_NS}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    return xml.encode("utf-8")


def _build_doc_rels_xml() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_REL_NS}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    return xml.encode("utf-8")


def build_cover_letter_docx_bytes(draft: CoverLetterDraft) -> bytes:
    """Build deterministic pure-Python OOXML DOCX bytes for the letter body only."""
    parts = (
        ("[Content_Types].xml", _build_content_types_xml()),
        ("_rels/.rels", _build_root_rels_xml()),
        ("word/_rels/document.xml.rels", _build_doc_rels_xml()),
        ("word/styles.xml", _build_styles_xml()),
        ("word/document.xml", _build_document_xml(draft)),
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in parts:
            info = zipfile.ZipInfo(filename=arcname, date_time=_FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, content)
    return buffer.getvalue()


def inspect_cover_letter_docx(
    docx_bytes: bytes,
    *,
    expected_draft: CoverLetterDraft | None = None,
) -> dict[str, Any]:
    """Verify OOXML ZIP integrity, XML well-formedness, and letter body completeness."""
    required_parts = {
        "[Content_Types].xml",
        "_rels/.rels",
        "word/document.xml",
        "word/styles.xml",
        "word/_rels/document.xml.rels",
    }
    try:
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            names = set(zf.namelist())
            missing = sorted(required_parts - names)
            if missing:
                raise CoverLetterStudioError(
                    f"Invalid cover letter DOCX; missing parts: {', '.join(missing)}."
                )
            for part in required_parts:
                ET.fromstring(zf.read(part))
            doc_root = ET.fromstring(zf.read("word/document.xml"))
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise CoverLetterStudioError(f"Malformed cover letter DOCX: {exc}") from exc

    ns = {"w": _W_NS}
    paragraphs = [
        "".join(t.text or "" for t in p.findall(".//w:t", ns))
        for p in doc_root.findall(".//w:body/w:p", ns)
    ]
    joined = "\n".join(paragraphs)
    if "HUMAN REVIEW" in joined or "Unverified Requirements Checklist" in joined:
        raise CoverLetterStudioError(
            "Cover letter DOCX must never contain internal human-review checklist text."
        )

    if expected_draft is not None:
        for paragraph in expected_draft.paragraphs:
            if paragraph.text not in joined:
                raise CoverLetterStudioError(
                    f"Cover letter DOCX verification failed: missing section '{paragraph.section}'."
                )

    return {
        "valid_ooxml": True,
        "paragraph_count": len(paragraphs),
        "word_count": len(joined.split()),
    }


def _check_safe_target_path(path: Path, allowed_dir: Path) -> None:
    stem_upper = path.stem.split(".")[0].upper()
    name_upper = path.name.upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES or name_upper in _WINDOWS_RESERVED_NAMES:
        raise CoverLetterStudioError(
            f"Refusing to write Windows reserved filename: {path.name}"
        )
    if path.is_symlink():
        raise CoverLetterStudioError(f"Refusing to overwrite symlink: {path}")
    for ancestor in (allowed_dir.parent, allowed_dir):
        if ancestor.exists() and ancestor.is_symlink():
            raise CoverLetterStudioError(
                f"Refusing to write beneath symlinked directory: {ancestor}"
            )
    resolved_dir = allowed_dir.resolve()
    resolved_parent = path.parent.resolve()
    if resolved_parent != resolved_dir:
        raise CoverLetterStudioError(
            f"Refusing to write outside tailored drafts directory: {path}"
        )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".cover_letter_", suffix=".tmp", dir=str(path.parent)
    )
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


def save_cover_letter_package(
    root: Path,
    draft: CoverLetterDraft,
    *,
    confirmed: bool = False,
    slug: str = "",
    include_docx: bool = True,
) -> SavedCoverLetterPackage:
    """Atomically save Markdown, claim-traceability manifest, and optional DOCX.

    Requires ``confirmed=True``. Writes nothing when ``confirmed`` is False.
    """
    if confirmed is not True:
        raise CoverLetterStudioError(
            "Explicit confirmation (confirmed=True) is required before writing cover letter files."
        )

    resolved_root = Path(root).expanduser().resolve()
    try:
        safe_slug = validate_safe_slug(slug) if slug else validate_safe_slug(draft.suggested_slug)
        if not safe_slug.startswith(_COVER_SLUG_PREFIX):
            # Resume Studio writes <slug>.md and <slug>.manifest.json in the same
            # folder; the prefix keeps a cover letter from replacing a resume.
            raise CoverLetterStudioError(
                f"Cover letter slugs must start with '{_COVER_SLUG_PREFIX}' so they cannot "
                "replace a tailored resume draft."
            )
        # Re-check at write time, as Resume Studio does: the role may have been
        # rejected or archived since the draft was built.
        _require_safe_candidate_id(draft.candidate_id)
        _load_accepted_candidate(resolved_root, draft.candidate_id)
    except ResumeStudioError as exc:
        raise CoverLetterStudioError(str(exc)) from exc

    resumes_dir = resolved_root / "resumes"
    tailored_dir = resumes_dir / "tailored"
    for ancestor in (resumes_dir, tailored_dir):
        if ancestor.exists() and ancestor.is_symlink():
            raise CoverLetterStudioError(
                f"Refusing to write beneath symlinked directory: {ancestor}"
            )
    tailored_dir.mkdir(parents=True, exist_ok=True)

    md_path = tailored_dir / f"{safe_slug}.md"
    manifest_path = tailored_dir / f"{safe_slug}.manifest.json"
    docx_path = (tailored_dir / f"{safe_slug}.docx") if include_docx else None

    _check_safe_target_path(md_path, tailored_dir)
    _check_safe_target_path(manifest_path, tailored_dir)
    if docx_path is not None:
        _check_safe_target_path(docx_path, tailored_dir)

    stale_docx = tailored_dir / f"{safe_slug}.docx"
    _check_safe_target_path(stale_docx, tailored_dir)
    replaced_existing = md_path.exists() or manifest_path.exists() or stale_docx.exists()

    if manifest_path.exists():
        # Never let one role's letter silently replace another's.
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CoverLetterStudioError(
                f"Refusing to replace {manifest_path.name}: it is not a readable cover letter manifest."
            ) from exc
        if not isinstance(existing, dict) or existing.get("artifact_type") != "cover_letter":
            raise CoverLetterStudioError(
                f"Refusing to replace {manifest_path.name}: it is not a cover letter manifest."
            )
        if existing.get("candidate_id") != draft.candidate_id:
            raise CoverLetterStudioError(
                f"Refusing to replace {manifest_path.name}: it belongs to a different role "
                f"({existing.get('candidate_id')!r}). Choose another slug."
            )

    md_bytes = render_cover_letter_markdown(draft).encode("utf-8")
    manifest_bytes = render_cover_letter_manifest_json(draft, slug=safe_slug).encode("utf-8")
    docx_bytes = build_cover_letter_docx_bytes(draft) if include_docx else b""
    docx_sha256 = ""
    if include_docx:
        inspect_cover_letter_docx(docx_bytes, expected_draft=draft)
        docx_sha256 = hashlib.sha256(docx_bytes).hexdigest()

    # None as data means "remove": a package saved without a DOCX must not keep
    # an older DOCX from a previous version beside the new letter.
    writes: list[tuple[Path, bytes | None]] = [(md_path, md_bytes), (manifest_path, manifest_bytes)]
    if docx_path is not None:
        writes.append((docx_path, docx_bytes))
    elif stale_docx.exists():
        writes.append((stale_docx, None))
    previous = {path: (path.read_bytes() if path.exists() else None) for path, _ in writes}
    written: list[Path] = []
    try:
        for path, data in writes:
            if data is None:
                path.unlink()
            else:
                _atomic_write_bytes(path, data)
            written.append(path)
    except Exception:
        # Never leave a Markdown letter beside a manifest or DOCX from another
        # version: put back what was there before.
        for path in written:
            try:
                prior = previous[path]
                if prior is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic_write_bytes(path, prior)
            except OSError:
                pass
        raise

    return SavedCoverLetterPackage(
        slug=safe_slug,
        markdown_path=md_path,
        manifest_path=manifest_path,
        docx_path=docx_path,
        docx_sha256=docx_sha256,
        replaced_existing=replaced_existing,
        paragraph_count=len(draft.paragraphs),
        verified_capability_count=len(draft.verified_capability_ids),
    )
