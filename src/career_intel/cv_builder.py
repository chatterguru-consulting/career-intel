"""Deterministic, full-chronology Curriculum Vitae (CV) builder (Slice E5.2).

Builds a comprehensive multi-page CV strictly from approved workspace sources
(``resumes/source/MASTER_RESUME.md`` and optional ``resumes/source/CV_SECTIONS.yaml``)
without 2-page truncation or silent bullet omission. Produces reviewable
Markdown, a traceability JSON manifest, and a clean multi-page pure-Python
OOXML DOCX after explicit confirmation.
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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .cover_letter_studio import _XML_INVALID_RE, _ensure_sentence, _xml_safe
from .resume_studio import _EXCLUDED_MASTER_SECTIONS, ResumeStudioError, validate_safe_slug
from .workspace_profile import WorkspaceProfileError, load_workspace_profile

CV_BUILDER_SCHEMA_VERSION = "1"
MAX_SOURCE_BYTES = 512 * 1024
_FIXED_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)
_DEFAULT_CANDIDATE_NAME = "Candidate Name"
# Resume Studio and Cover Letter Studio write into the same tailored folder;
# the prefix keeps a CV from replacing one of their drafts.
_CV_SLUG_PREFIX = "full-cv-"
_MASTER_SOURCE_FILE = "resumes/source/MASTER_RESUME.md"
_CV_SECTIONS_SOURCE_FILE = "resumes/source/CV_SECTIONS.yaml"

DEFAULT_CV_SECTION_ORDER: tuple[str, ...] = (
    "summary",
    "education",
    "experience",
    "publications",
    "presentations",
    "patents",
    "grants",
    "teaching",
    "advisory",
    "skills",
    "honors",
)
VALID_CV_SECTIONS = frozenset(DEFAULT_CV_SECTION_ORDER)

SECTION_DISPLAY_TITLES: Mapping[str, str] = {
    "summary": "Professional Summary",
    "education": "Education",
    "experience": "Professional Experience",
    "publications": "Publications",
    "presentations": "Presentations & Talks",
    "patents": "Patents & Inventions",
    "grants": "Grants & Funded Research",
    "teaching": "Teaching & Mentoring",
    "advisory": "Advisory Boards & Professional Service",
    "skills": "Technical Skills & Domains",
    "honors": "Honors & Awards",
}

_LIST_SECTION_KEYS: tuple[str, ...] = (
    "education",
    "publications",
    "presentations",
    "patents",
    "grants",
    "teaching",
    "advisory",
    "skills",
    "honors",
)
_YAML_SECTION_KEYS = frozenset(
    {"publications", "presentations", "patents", "grants", "teaching", "advisory", "honors", "education", "skills"}
)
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
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"


class CVBuilderError(RuntimeError):
    """Controlled local CV builder error suitable for user display."""


@dataclass(frozen=True)
class CVRoleEntry:
    """One full chronological role entry with all verified bullets preserved."""

    heading: str
    date_range: str
    bullets: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "heading": self.heading,
            "date_range": self.date_range,
            "bullets": list(self.bullets),
        }


@dataclass(frozen=True)
class CVSourceRecord:
    """Where one CV entry (summary fragment, role, bullet or list item) came from."""

    entry_id: str  # e.g. "master:experience:007" or "cv_sections:publications:001"
    section: str  # CV section key
    kind: str  # "summary" | "role" | "bullet" | "item"
    text: str
    source_file: str
    source_section: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.entry_id,
            "section": self.section,
            "kind": self.kind,
            "text": self.text,
            "source_file": self.source_file,
            "source_section": self.source_section,
        }


@dataclass(frozen=True)
class FullCVDraft:
    """In-memory full-chronology CV draft with zero silent truncation."""

    suggested_slug: str
    candidate_name: str
    contact_line: str
    summary: str
    education: tuple[str, ...]
    experience: tuple[CVRoleEntry, ...]
    publications: tuple[str, ...]
    presentations: tuple[str, ...]
    patents: tuple[str, ...]
    grants: tuple[str, ...]
    teaching: tuple[str, ...]
    advisory: tuple[str, ...]
    skills: tuple[str, ...]
    honors: tuple[str, ...]
    section_order: tuple[str, ...]
    master_resume_sha256: str
    cv_sections_sha256: str = ""
    warnings: tuple[str, ...] = ()
    sources: tuple[CVSourceRecord, ...] = ()

    def section_items(self, section_key: str) -> tuple[str, ...]:
        mapping: dict[str, tuple[str, ...]] = {
            "education": self.education,
            "publications": self.publications,
            "presentations": self.presentations,
            "patents": self.patents,
            "grants": self.grants,
            "teaching": self.teaching,
            "advisory": self.advisory,
            "skills": self.skills,
            "honors": self.honors,
        }
        return mapping.get(section_key, ())

    def active_sections(self) -> tuple[str, ...]:
        active: list[str] = []
        for key in self.section_order:
            if key == "summary" and self.summary:
                active.append(key)
            elif key == "experience" and self.experience:
                active.append(key)
            elif self.section_items(key):
                active.append(key)
        return tuple(active)


@dataclass(frozen=True)
class SavedCVPackage:
    """Confirmed write result for CV Markdown + manifest + optional DOCX."""

    slug: str
    markdown_path: Path
    manifest_path: Path
    docx_path: Path | None
    docx_sha256: str
    replaced_existing: bool
    active_sections: tuple[str, ...]
    role_count: int


def _clean_line(text: object) -> str:
    # Drop characters XML 1.0 cannot carry so Markdown, manifest and DOCX agree.
    return _xml_safe(str(text or ""))


def _dedupe_records(records: Sequence[CVSourceRecord]) -> tuple[CVSourceRecord, ...]:
    seen: set[str] = set()
    out: list[CVSourceRecord] = []
    for record in records:
        if not record.text:
            continue
        key = record.text.casefold()
        if key not in seen:
            seen.add(key)
            out.append(record)
    return tuple(out)


def _is_human_review_label(lower_line: str) -> bool:
    return "human-review" in lower_line or "human review" in lower_line


def _classify_h2(heading: str) -> str:
    lower = heading.casefold().strip()
    if lower in _EXCLUDED_MASTER_SECTIONS:
        # Same exclusions as Resume Studio: the master's "Publications /
        # Presentations" list needs human review, so those entries come only
        # from CV_SECTIONS.yaml.
        return ""
    if "contact" in lower:
        return "contact"
    if "summary" in lower:
        return "summary"
    if "education" in lower:
        return "education"
    if "experience" in lower or "employment" in lower or "career history" in lower:
        return "experience"
    if "publication" in lower:
        return "publications"
    if "presentation" in lower or "talk" in lower or "speaking" in lower:
        return "presentations"
    if "patent" in lower or "invention" in lower:
        return "patents"
    if "grant" in lower or "funded" in lower:
        return "grants"
    if "teaching" in lower or "course" in lower or "mentoring" in lower:
        return "teaching"
    if "advisory" in lower or "service" in lower or "committee" in lower:
        return "advisory"
    if "skill" in lower or "core positioning" in lower:
        return "skills"
    if "honor" in lower or "award" in lower:
        return "honors"
    return ""


def _parse_master_resume_full(text: str) -> dict[str, Any]:
    name = ""
    contact_parts: list[str] = []
    summary_records: list[CVSourceRecord] = []
    experience: list[CVRoleEntry] = []
    role_records: list[CVSourceRecord] = []
    warnings: list[str] = []
    lists: dict[str, list[CVSourceRecord]] = {key: [] for key in _LIST_SECTION_KEYS}

    current_section = ""
    current_h2 = ""
    in_default_contact = True
    in_review_notes = False
    order = 0
    current_role_heading = ""
    current_role_date = ""
    current_role_bullets: list[str] = []
    current_role_records: list[CVSourceRecord] = []

    def next_id(section: str) -> str:
        nonlocal order
        order += 1
        return f"master:{section}:{order:03d}"

    def flush_role() -> None:
        nonlocal current_role_heading, current_role_date, current_role_bullets, current_role_records
        if current_role_heading:
            # Keep a role even when it has no approved bullets: dropping it
            # would silently remove a position from the chronology.
            experience.append(
                CVRoleEntry(
                    heading=current_role_heading,
                    date_range=current_role_date,
                    bullets=tuple(current_role_bullets),
                )
            )
            role_records.extend(current_role_records)
            if not current_role_bullets:
                warnings.append(
                    f"Role '{current_role_heading}' has no approved bullets; "
                    "add source-supported scope or review before external use."
                )
        current_role_heading = ""
        current_role_date = ""
        current_role_bullets = []
        current_role_records = []

    # Split on real line breaks only: str.splitlines() also breaks on control
    # characters such as \x0b, which would cut an entry in two.
    for raw in re.split(r"\r\n|\r|\n", text):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("# "):
            continue
        if line.startswith("## "):
            flush_role()
            current_h2 = _clean_line(line[3:])
            current_section = _classify_h2(current_h2)
            in_default_contact = True
            in_review_notes = False
            continue
        if line.startswith("### "):
            sub = line[4:].strip()
            in_review_notes = False
            if current_section == "contact":
                sub_cf = sub.casefold()
                in_default_contact = "personal" in sub_cf or "default" in sub_cf
            elif current_section == "experience":
                flush_role()
                current_role_heading = _clean_line(sub)
                if current_role_heading:
                    current_role_records.append(
                        CVSourceRecord(
                            entry_id=next_id("experience"),
                            section="experience",
                            kind="role",
                            text=current_role_heading,
                            source_file=_MASTER_SOURCE_FILE,
                            source_section=current_h2,
                        )
                    )
            continue

        lower = line.casefold()
        if current_section == "experience" and lower.startswith("source date range:"):
            current_role_date = _clean_line(line.split(":", 1)[1])
            continue
        # Resume Studio's rule, applied to every section: "Human-review notes:"
        # opens a skip block, and any other label line ("...:") opens a new
        # block that is skipped only when it is itself a human-review label.
        if lower.startswith("human-review notes:") or lower.startswith("human review notes:"):
            in_review_notes = True
            continue
        if line.endswith(":") and not line.startswith("- "):
            in_review_notes = _is_human_review_label(lower)
            continue
        if in_review_notes:
            continue

        if current_section == "contact":
            if not in_default_contact or not line.startswith("- "):
                continue
            item = line[2:].strip()
            if item.casefold().startswith("name:"):
                name = _clean_line(item.split(":", 1)[1]) or name
            elif ":" in item:
                label, val = item.split(":", 1)
                if label.strip().casefold() in {"email", "phone", "location", "linkedin", "website"}:
                    cleaned_val = _clean_line(val)
                    if cleaned_val:
                        contact_parts.append(cleaned_val)
            continue

        if current_section == "summary":
            if line.startswith(">"):
                continue
            fragment = line[2:] if line.startswith(("- ", "* ")) else line
            fragment = _ensure_sentence(_clean_line(fragment))
            if fragment:
                summary_records.append(
                    CVSourceRecord(
                        entry_id=next_id("summary"),
                        section="summary",
                        kind="summary",
                        text=fragment,
                        source_file=_MASTER_SOURCE_FILE,
                        source_section=current_h2,
                    )
                )
            continue

        if current_section == "experience":
            if current_role_heading and line.startswith("- "):
                bullet = _clean_line(line[2:])
                if bullet:
                    current_role_bullets.append(bullet)
                    current_role_records.append(
                        CVSourceRecord(
                            entry_id=next_id("experience"),
                            section="experience",
                            kind="bullet",
                            text=bullet,
                            source_file=_MASTER_SOURCE_FILE,
                            source_section=f"{current_h2} / {current_role_heading}",
                        )
                    )
            continue

        if current_section in lists and line.startswith("- "):
            item = _clean_line(line[2:])
            if item:
                lists[current_section].append(
                    CVSourceRecord(
                        entry_id=next_id(current_section),
                        section=current_section,
                        kind="item",
                        text=item,
                        source_file=_MASTER_SOURCE_FILE,
                        source_section=current_h2,
                    )
                )

    flush_role()
    return {
        "name": name,
        "contact_line": " | ".join(dict.fromkeys(contact_parts)),
        "summary": " ".join(record.text for record in summary_records).strip(),
        "summary_records": tuple(summary_records),
        "experience": tuple(experience),
        "role_records": tuple(role_records),
        "lists": lists,
        "warnings": tuple(warnings),
    }


def _load_optional_cv_sections_yaml(path: Path) -> tuple[dict[str, list[str]], str]:
    if not path.exists():
        return {}, ""
    if path.is_symlink():
        raise CVBuilderError(f"Refusing to read symlinked CV sections file: {path}")
    raw_bytes = path.read_bytes()
    if len(raw_bytes) > MAX_SOURCE_BYTES:
        raise CVBuilderError("CV_SECTIONS.yaml exceeds maximum allowed size.")
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        parsed = yaml.safe_load(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise CVBuilderError(f"Malformed CV_SECTIONS.yaml: {exc}") from exc
    if parsed is None:
        return {}, sha256
    if not isinstance(parsed, Mapping):
        raise CVBuilderError("CV_SECTIONS.yaml root must be a mapping.")

    out: dict[str, list[str]] = {}
    for key, val in parsed.items():
        k = str(key).strip().lower()
        if k == "schema_version":
            continue
        if k not in _YAML_SECTION_KEYS:
            raise CVBuilderError(
                f"Unsupported section '{key}' in CV_SECTIONS.yaml. Allowed: {sorted(_YAML_SECTION_KEYS)}."
            )
        if not isinstance(val, list) or any(not isinstance(item, str) for item in val):
            raise CVBuilderError(f"Section '{key}' in CV_SECTIONS.yaml must be a list of strings.")
        out[k] = [_clean_line(item) for item in val if _clean_line(item)]
    return out, sha256


def _validate_section_order(section_order: Sequence[str] | None) -> tuple[str, ...]:
    if section_order is None:
        return DEFAULT_CV_SECTION_ORDER
    order: list[str] = []
    for raw in section_order:
        key = str(raw or "").strip().lower()
        if key not in VALID_CV_SECTIONS:
            raise CVBuilderError(
                f"Unsupported CV section {raw!r}. Allowed: {sorted(VALID_CV_SECTIONS)}."
            )
        if key not in order:
            order.append(key)
    for key in DEFAULT_CV_SECTION_ORDER:
        if key not in order:
            order.append(key)
    return tuple(order)


def build_full_cv_draft(
    root: Path,
    *,
    section_order: Sequence[str] | None = None,
) -> FullCVDraft:
    """Build an in-memory full-chronology CV without 2-page caps or truncation."""
    resolved_root = Path(root).expanduser().resolve()
    master_path = resolved_root / "resumes" / "source" / "MASTER_RESUME.md"
    if master_path.is_symlink():
        raise CVBuilderError(f"Refusing to read symlinked master resume: {master_path}")
    if not master_path.is_file():
        raise CVBuilderError("Master resume source not found at resumes/source/MASTER_RESUME.md.")

    master_bytes = master_path.read_bytes()
    if len(master_bytes) > MAX_SOURCE_BYTES:
        raise CVBuilderError("MASTER_RESUME.md exceeds maximum allowed size.")
    master_sha256 = hashlib.sha256(master_bytes).hexdigest()
    parsed = _parse_master_resume_full(master_bytes.decode("utf-8"))

    yaml_sections, cv_sections_sha256 = _load_optional_cv_sections_yaml(
        resolved_root / "resumes" / "source" / "CV_SECTIONS.yaml"
    )

    candidate_name = parsed["name"]
    if not candidate_name:
        try:
            profile = load_workspace_profile(resolved_root)
            if profile.display_name and profile.display_name.strip():
                candidate_name = _clean_line(profile.display_name)
        except WorkspaceProfileError:
            pass
    if not candidate_name:
        candidate_name = _DEFAULT_CANDIDATE_NAME

    merged_lists: dict[str, tuple[str, ...]] = {}
    list_records: list[CVSourceRecord] = []
    for key in _LIST_SECTION_KEYS:
        yaml_records = [
            CVSourceRecord(
                entry_id=f"cv_sections:{key}:{index:03d}",
                section=key,
                kind="item",
                text=item,
                source_file=_CV_SECTIONS_SOURCE_FILE,
                source_section=key,
            )
            for index, item in enumerate(yaml_sections.get(key, ()), start=1)
        ]
        kept = _dedupe_records(list(parsed["lists"].get(key, ())) + yaml_records)
        merged_lists[key] = tuple(record.text for record in kept)
        list_records.extend(kept)

    order = _validate_section_order(section_order)
    slug_base = re.sub(r"[^a-z0-9]+", "-", candidate_name.lower()).strip("-") or "candidate"
    suggested_slug = validate_safe_slug(f"{_CV_SLUG_PREFIX}{slug_base}"[:80].rstrip("-"))

    return FullCVDraft(
        suggested_slug=suggested_slug,
        candidate_name=candidate_name,
        contact_line=parsed["contact_line"],
        summary=parsed["summary"],
        education=merged_lists["education"],
        experience=parsed["experience"],
        publications=merged_lists["publications"],
        presentations=merged_lists["presentations"],
        patents=merged_lists["patents"],
        grants=merged_lists["grants"],
        teaching=merged_lists["teaching"],
        advisory=merged_lists["advisory"],
        skills=merged_lists["skills"],
        honors=merged_lists["honors"],
        section_order=order,
        master_resume_sha256=master_sha256,
        cv_sections_sha256=cv_sections_sha256,
        warnings=parsed["warnings"],
        sources=parsed["summary_records"] + parsed["role_records"] + tuple(list_records),
    )


def render_cv_markdown(draft: FullCVDraft) -> str:
    """Deterministically render the full multi-page CV to reviewable Markdown."""
    lines: list[str] = [
        f"# Curriculum Vitae — {draft.candidate_name}",
        "",
        "> **HUMAN REVIEW REQUIRED:** Full multi-page CV generated locally from verified",
        "> workspace sources with zero 2-page truncation. Review dates, citations, and",
        "> publication details before external use.",
    ]
    for warning in draft.warnings:
        lines.append(f"> - {warning}")
    lines.append("")
    if draft.contact_line:
        lines.extend([draft.contact_line, ""])

    for key in draft.active_sections():
        title = SECTION_DISPLAY_TITLES[key]
        lines.extend([f"## {title}", ""])
        if key == "summary":
            lines.extend([draft.summary, ""])
        elif key == "experience":
            for role in draft.experience:
                lines.append(f"### {role.heading}")
                if role.date_range:
                    lines.append(f"*{role.date_range}*")
                lines.append("")
                for bullet in role.bullets:
                    lines.append(f"- {bullet}")
                lines.append("")
        else:
            for item in draft.section_items(key):
                lines.append(f"- {item}")
            lines.append("")

    return "\n".join(lines)


def build_cv_manifest(draft: FullCVDraft, *, slug: str = "") -> dict[str, Any]:
    """Build deterministic traceability manifest for the full CV."""
    safe_slug = validate_safe_slug(slug) if slug else draft.suggested_slug
    section_counts: dict[str, int] = {}
    for key in draft.active_sections():
        if key == "summary":
            section_counts[key] = 1
        elif key == "experience":
            section_counts[key] = len(draft.experience)
        else:
            section_counts[key] = len(draft.section_items(key))
    # One source record per emitted entry, in the order the CV shows them.
    entries = [
        record.to_dict()
        for key in draft.active_sections()
        for record in draft.sources
        if record.section == key
    ]
    return {
        "schema_version": CV_BUILDER_SCHEMA_VERSION,
        "artifact_type": "full_cv",
        "slug": safe_slug,
        "candidate_name": draft.candidate_name,
        "two_page_limit_applied": False,
        "section_order": list(draft.active_sections()),
        "section_counts": section_counts,
        "total_experience_bullets": sum(len(role.bullets) for role in draft.experience),
        "master_resume_sha256": draft.master_resume_sha256,
        "cv_sections_sha256": draft.cv_sections_sha256,
        "warnings": list(draft.warnings),
        "entries": entries,
    }


def _xml_paragraph(
    text: str,
    *,
    style_id: str | None = None,
    bold: bool = False,
    italic: bool = False,
    keep_next: bool = False,
    space_before_twips: int = 0,
    space_after_twips: int = 100,
    font_size_half_pt: int = 21,
    color_hex: str | None = None,
    left_indent_twips: int = 0,
) -> ET.Element:
    p = ET.Element(f"{{{_W_NS}}}p")
    ppr = ET.SubElement(p, f"{{{_W_NS}}}pPr")
    if style_id:
        ps = ET.SubElement(ppr, f"{{{_W_NS}}}pStyle")
        ps.set(f"{{{_W_NS}}}val", style_id)
    if keep_next:
        ET.SubElement(ppr, f"{{{_W_NS}}}keepNext")
    if left_indent_twips:
        ind = ET.SubElement(ppr, f"{{{_W_NS}}}ind")
        ind.set(f"{{{_W_NS}}}left", str(left_indent_twips))
    spacing = ET.SubElement(ppr, f"{{{_W_NS}}}spacing")
    spacing.set(f"{{{_W_NS}}}before", str(space_before_twips))
    spacing.set(f"{{{_W_NS}}}after", str(space_after_twips))

    r = ET.SubElement(p, f"{{{_W_NS}}}r")
    rpr = ET.SubElement(r, f"{{{_W_NS}}}rPr")
    fonts = ET.SubElement(rpr, f"{{{_W_NS}}}rFonts")
    fonts.set(f"{{{_W_NS}}}ascii", "Calibri")
    fonts.set(f"{{{_W_NS}}}hAnsi", "Calibri")
    if bold:
        ET.SubElement(rpr, f"{{{_W_NS}}}b")
    if italic:
        ET.SubElement(rpr, f"{{{_W_NS}}}i")
    sz = ET.SubElement(rpr, f"{{{_W_NS}}}sz")
    sz.set(f"{{{_W_NS}}}val", str(font_size_half_pt))
    sz_cs = ET.SubElement(rpr, f"{{{_W_NS}}}szCs")
    sz_cs.set(f"{{{_W_NS}}}val", str(font_size_half_pt))
    if color_hex:
        col = ET.SubElement(rpr, f"{{{_W_NS}}}color")
        col.set(f"{{{_W_NS}}}val", color_hex)

    t = ET.SubElement(r, f"{{{_W_NS}}}t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = _XML_INVALID_RE.sub("", text)
    return p


def build_cv_docx_bytes(draft: FullCVDraft) -> bytes:
    """Build deterministic multi-page pure-Python OOXML DOCX bytes for the full CV."""
    ET.register_namespace("w", _W_NS)
    doc = ET.Element(f"{{{_W_NS}}}document")
    body = ET.SubElement(doc, f"{{{_W_NS}}}body")

    body.append(
        _xml_paragraph(
            draft.candidate_name,
            style_id="CandidateName",
            bold=True,
            space_after_twips=40,
            font_size_half_pt=34,
            color_hex="111827",
        )
    )
    if draft.contact_line:
        body.append(
            _xml_paragraph(
                draft.contact_line,
                style_id="ContactLine",
                space_after_twips=180,
                font_size_half_pt=19,
                color_hex="4B5563",
            )
        )

    for key in draft.active_sections():
        body.append(
            _xml_paragraph(
                SECTION_DISPLAY_TITLES[key].upper(),
                style_id="SectionHeading",
                bold=True,
                keep_next=True,
                space_before_twips=180,
                space_after_twips=80,
                font_size_half_pt=23,
                color_hex="1D4ED8",
            )
        )
        if key == "summary":
            body.append(_xml_paragraph(draft.summary, space_after_twips=120))
        elif key == "experience":
            for role in draft.experience:
                body.append(
                    _xml_paragraph(
                        role.heading,
                        style_id="RoleHeading",
                        bold=True,
                        keep_next=True,
                        space_before_twips=100,
                        space_after_twips=30,
                        font_size_half_pt=22,
                    )
                )
                if role.date_range:
                    body.append(
                        _xml_paragraph(
                            role.date_range,
                            style_id="RoleDate",
                            italic=True,
                            keep_next=True,
                            space_after_twips=50,
                            font_size_half_pt=19,
                            color_hex="4B5563",
                        )
                    )
                for bullet in role.bullets:
                    body.append(
                        _xml_paragraph(
                            f"• {bullet}",
                            left_indent_twips=360,
                            space_after_twips=60,
                        )
                    )
        else:
            for item in draft.section_items(key):
                body.append(
                    _xml_paragraph(
                        f"• {item}",
                        left_indent_twips=360,
                        space_after_twips=60,
                    )
                )

    sect_pr = ET.SubElement(body, f"{{{_W_NS}}}sectPr")
    pg_sz = ET.SubElement(sect_pr, f"{{{_W_NS}}}pgSz")
    pg_sz.set(f"{{{_W_NS}}}w", "12240")
    pg_sz.set(f"{{{_W_NS}}}h", "15840")
    pg_mar = ET.SubElement(sect_pr, f"{{{_W_NS}}}pgMar")
    for edge in ("top", "right", "bottom", "left"):
        pg_mar.set(f"{{{_W_NS}}}{edge}", "1080")
    pg_mar.set(f"{{{_W_NS}}}header", "720")
    pg_mar.set(f"{{{_W_NS}}}footer", "720")

    document_xml = ET.tostring(doc, encoding="utf-8", xml_declaration=True)
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{_W_NS}">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="CandidateName"><w:name w:val="Candidate Name"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="ContactLine"><w:name w:val="Contact Line"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="SectionHeading"><w:name w:val="Section Heading"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="RoleHeading"><w:name w:val="Role Heading"/><w:basedOn w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="RoleDate"><w:name w:val="Role Date"/><w:basedOn w:val="Normal"/></w:style>'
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


def inspect_cv_docx(
    docx_bytes: bytes,
    *,
    expected_draft: FullCVDraft | None = None,
) -> dict[str, Any]:
    """Verify valid multi-page OOXML and 100% preservation of every CV entry (no 2-page warnings)."""
    required_parts = {
        "[Content_Types].xml",
        "_rels/.rels",
        "word/document.xml",
        "word/styles.xml",
        "word/_rels/document.xml.rels",
    }
    try:
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            missing = sorted(required_parts - set(zf.namelist()))
            if missing:
                raise CVBuilderError(f"Invalid CV DOCX; missing parts: {', '.join(missing)}.")
            for part in required_parts:
                ET.fromstring(zf.read(part))
            doc_root = ET.fromstring(zf.read("word/document.xml"))
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise CVBuilderError(f"Malformed CV DOCX: {exc}") from exc

    ns = {"w": _W_NS}
    paragraphs = [
        "".join(t.text or "" for t in p.findall(".//w:t", ns))
        for p in doc_root.findall(".//w:body/w:p", ns)
    ]
    joined = "\n".join(paragraphs)
    if "HUMAN REVIEW REQUIRED" in joined:
        raise CVBuilderError("CV DOCX must not contain internal human-review banner text.")

    section_headings = [
        "".join(t.text or "" for t in p.findall(".//w:t", ns))
        for p in doc_root.findall(".//w:body/w:p", ns)
        if p.find("./w:pPr/w:pStyle[@w:val='SectionHeading']", ns) is not None
    ]

    if expected_draft is not None:
        expected_headings = [
            SECTION_DISPLAY_TITLES[k].upper() for k in expected_draft.active_sections()
        ]
        if section_headings != expected_headings:
            raise CVBuilderError(
                f"CV section ordering mismatch: got {section_headings}, expected {expected_headings}."
            )
        for role in expected_draft.experience:
            if role.heading not in joined:
                raise CVBuilderError(f"Missing role heading in CV DOCX: {role.heading}")
            for bullet in role.bullets:
                if bullet not in joined:
                    raise CVBuilderError(f"Missing experience bullet in CV DOCX: {bullet}")
        for key in ("education", "publications", "presentations", "patents", "grants", "teaching", "advisory", "skills", "honors"):
            for item in expected_draft.section_items(key):
                if item not in joined:
                    raise CVBuilderError(f"Missing {key} entry in CV DOCX: {item}")

    return {
        "valid_ooxml": True,
        "two_page_warnings": [],
        "paragraph_count": len(paragraphs),
        "section_headings": section_headings,
        "word_count": len(joined.split()),
    }


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cv_", suffix=".tmp", dir=str(path.parent))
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


def save_cv_package(
    root: Path,
    draft: FullCVDraft,
    *,
    confirmed: bool = False,
    slug: str = "",
    include_docx: bool = True,
) -> SavedCVPackage:
    """Atomically save CV Markdown, manifest, and optional multi-page DOCX after confirmation."""
    if confirmed is not True:
        raise CVBuilderError(
            "Explicit confirmation (confirmed=True) is required before writing CV files."
        )
    resolved_root = Path(root).expanduser().resolve()
    try:
        safe_slug = validate_safe_slug(slug) if slug else validate_safe_slug(draft.suggested_slug)
    except ResumeStudioError as exc:
        raise CVBuilderError(str(exc)) from exc
    if not safe_slug.startswith(_CV_SLUG_PREFIX):
        # Resume Studio and Cover Letter Studio write <slug>.md and
        # <slug>.manifest.json in the same folder; the prefix keeps a CV from
        # replacing one of their drafts.
        raise CVBuilderError(
            f"CV slugs must start with '{_CV_SLUG_PREFIX}' so they cannot replace a "
            "tailored resume or cover letter draft."
        )

    stem_upper = safe_slug.split(".")[0].upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES:
        raise CVBuilderError(f"Refusing to write Windows reserved filename: {safe_slug}")

    resumes_dir = resolved_root / "resumes"
    tailored_dir = resumes_dir / "tailored"
    for ancestor in (resumes_dir, tailored_dir):
        if ancestor.exists() and ancestor.is_symlink():
            raise CVBuilderError(f"Refusing to write beneath symlinked directory: {ancestor}")
    tailored_dir.mkdir(parents=True, exist_ok=True)

    md_path = tailored_dir / f"{safe_slug}.md"
    manifest_path = tailored_dir / f"{safe_slug}.manifest.json"
    stale_docx = tailored_dir / f"{safe_slug}.docx"
    docx_path = stale_docx if include_docx else None
    for target in (md_path, manifest_path, stale_docx):
        if target.is_symlink():
            raise CVBuilderError(f"Refusing to overwrite symlink: {target}")

    replaced = md_path.exists() or manifest_path.exists() or stale_docx.exists()

    if manifest_path.exists():
        # Never let a CV silently replace another tool's draft.
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CVBuilderError(
                f"Refusing to replace {manifest_path.name}: it is not a readable CV manifest."
            ) from exc
        if not isinstance(existing, dict) or existing.get("artifact_type") != "full_cv":
            raise CVBuilderError(
                f"Refusing to replace {manifest_path.name}: it is not a full CV manifest."
            )

    md_bytes = render_cv_markdown(draft).encode("utf-8")
    manifest_bytes = (json.dumps(build_cv_manifest(draft, slug=safe_slug), indent=2) + "\n").encode("utf-8")
    docx_bytes = build_cv_docx_bytes(draft) if include_docx else b""
    docx_sha256 = ""
    if include_docx:
        inspect_cv_docx(docx_bytes, expected_draft=draft)
        docx_sha256 = hashlib.sha256(docx_bytes).hexdigest()

    # None as data means "remove": a package saved without a DOCX must not keep
    # an older DOCX from a previous version beside the new CV.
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
        # Never leave a Markdown CV beside a manifest or DOCX from another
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

    return SavedCVPackage(
        slug=safe_slug,
        markdown_path=md_path,
        manifest_path=manifest_path,
        docx_path=docx_path,
        docx_sha256=docx_sha256,
        replaced_existing=replaced,
        active_sections=draft.active_sections(),
        role_count=len(draft.experience),
    )
