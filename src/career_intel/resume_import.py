"""Offline rule-based resume import to reviewable evidence catalog drafts (Slice E2.3)."""

from __future__ import annotations

import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from .qualification_evidence import (
    _UNSAFE_ANCHOR_RE,
    QUALIFICATION_EVIDENCE_SCHEMA_VERSION,
    QualificationEvidenceError,
    load_qualification_evidence_catalog,
)

MAX_RESUME_IMPORT_BYTES = 5 * 1024 * 1024  # 5 MiB input file cap
MAX_DOCX_XML_BYTES = 10 * 1024 * 1024  # 10 MiB decompressed XML cap
SUPPORTED_RESUME_EXTENSIONS = frozenset({".md", ".txt", ".docx", ".pdf"})

_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# A heading is the whole line: "Professional Experience", "SKILLS:", "## Education",
# "Executive / Professional Summary". Qualifiers may be joined by spaces, "/", "&" or "and".
_Q = r"(?:\s*(?:/|&|\band\b)\s*|\s+)"


def _heading(qualifiers: str, nouns: str) -> re.Pattern[str]:
    return re.compile(rf"^(?:(?:{qualifiers}){_Q})*(?:{nouns})$", re.I)


_SECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("contact", _heading("contact|personal", r"contact|contact\s+(?:information|info|details)|personal\s+(?:information|details)")),
    ("summary", _heading("executive|professional|career", "summary|profile|objective")),
    ("skills", _heading("technical|key|core|skills", r"skills|competencies|tools(?:\s+and\s+technologies)?|core\s+positioning")),
    ("experience", _heading("professional|work|relevant", r"experience|employment(?:\s+history)?|(?:career|work)\s+history")),
    ("projects", _heading("selected|key|technical|personal", r"projects?")),
    ("education", _heading("education", r"education|academic\s+background|degrees?")),
    ("certifications", _heading("certifications?|licenses?", r"certifications?|licenses?|credentials?")),
    (
        "other",
        _heading(
            "selected|honors?|awards?|volunteer|community|additional",
            r"publications?|awards?|honors?|patents?|volunteer(?:ing)?|leadership|research|interests|activities|information",
        ),
    ),
)
# Lines under these are never kept or used as evidence. "header" is everything before the first
# recognised heading: the name, address, phone and profile links of most resumes.
_PRIVATE_SECTIONS = frozenset({"header", "contact"})
_HEADER_WARNING_LINES = 8
_CONTACT_WARNING_LINES = 5

# Contact details are removed from anchors; the remaining text is kept as written.
_CONTACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:https?://|www\.)\S+", re.I),
    re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
    re.compile(
        r"\b(?:[\w-]+\.)*(?:linkedin|github|gitlab|twitter|x|facebook|instagram|medium|behance|dribbble)\.com(?:/\S*)?",
        re.I,
    ),
    # Lower-case web addresses with a path ("janedoe.dev/work"); "Node.js/React" and
    # "ASP.NET/C#" are technology names, not links, and stay.
    re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|me|co|us|uk|ai|app|edu|gov|info|site|page)/[\w./%~-]+"),
    re.compile(r"\+\d[\d\s().-]{7,}\d"),
    re.compile(r"(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}"),
)
# A line with a street address or a state-and-ZIP pair is personal, so it is withheld entirely.
_ADDRESS_RE = re.compile(
    r"\b\d{1,6}\s+(?:[A-Z][\w.'-]*\s+){0,3}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Place|Pl|Terrace|Parkway|Pkwy)\b"
    r"|\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b"
)
# A line that mentions controlled, classified or proprietary information is never used as evidence.
_CONTROLLED_RE = re.compile(
    r"\b(?:classified|cui|itar|ear|private note|non-public|secret|ts/sci|sci|fouo|for official use only"
    r"|noforn|export[\s-]+controlled|controlled unclassified|special access program|proprietary|confidential"
    r"|clearance|polygraph)\b",
    re.I,
)


@dataclass(frozen=True)
class _RuleTemplate:
    capability_id: str
    display_name: str
    evidence_state: str  # evidence_found | partial_evidence | verification_required
    match_terms: tuple[str, ...]
    caution: str


_CAPABILITY_RULES: tuple[_RuleTemplate, ...] = (
    _RuleTemplate(
        capability_id="higher_education",
        display_name="University degree / higher education",
        evidence_state="evidence_found",
        match_terms=(
            "bachelor of science",
            "bachelor of arts",
            "bachelor's degree",
            "master of science",
            "master of business administration",
            "master of health administration",
            "master's degree",
            "ph.d.",
            "phd",
            "mba",
        ),
        caution="Verify exact degree discipline, institution, and accreditation rules.",
    ),
    _RuleTemplate(
        capability_id="python",
        display_name="Python programming and automation",
        evidence_state="evidence_found",
        match_terms=("python",),
        caution="Verify production-service depth vs. analysis/scripting scope.",
    ),
    _RuleTemplate(
        capability_id="golang",
        display_name="Go backend services",
        evidence_state="evidence_found",
        match_terms=("golang", "go backend", "python and go", "go services"),
        caution="Verify production service ownership and concurrency scale.",
    ),
    _RuleTemplate(
        capability_id="sql_data_platforms",
        display_name="SQL, PostgreSQL, and data platforms",
        evidence_state="evidence_found",
        match_terms=("postgresql", "sql", "kafka", "data platform", "etl", "dbt", "data warehouse", "streaming"),
        caution="Verify exact warehouse stack and production throughput scale.",
    ),
    _RuleTemplate(
        capability_id="cloud_kubernetes",
        display_name="Cloud infrastructure, Kubernetes, and IaC",
        evidence_state="evidence_found",
        match_terms=("kubernetes", "terraform", "aws", "azure", "gcp", "opentelemetry", "cloud architecture"),
        caution="Confirm exact cloud provider and infrastructure ownership scope.",
    ),
    _RuleTemplate(
        capability_id="distributed_backend_systems",
        display_name="Distributed systems and API architecture",
        evidence_state="evidence_found",
        match_terms=("distributed systems", "microservices", "api design", "backend services", "reliability", "slo"),
        caution="Confirm system scale, latency targets, and ownership boundaries.",
    ),
    _RuleTemplate(
        capability_id="radar_rf_systems",
        display_name="Radar, RF, AESA, and signal processing",
        evidence_state="evidence_found",
        match_terms=("radar", "aesa", "phased array", "rf systems", "sdr", "software-defined radio", "hfss", "satcom"),
        caution="Keep all external RF/radar descriptions generic and verified.",
    ),
    _RuleTemplate(
        capability_id="systems_engineering_mbse",
        display_name="Systems engineering, architecture, and MBSE",
        evidence_state="evidence_found",
        match_terms=(
            "systems engineering",
            "system architecture",
            "mbse",
            "sysml",
            "ibm doors",
            "doors ng",
            "verification and validation",
        ),
        caution="Verify required modeling tools and formal authority level.",
    ),
    _RuleTemplate(
        capability_id="matlab_simulation",
        display_name="MATLAB modeling and engineering simulation",
        evidence_state="evidence_found",
        match_terms=("matlab", "modeling and simulation", "digital twin", "signal processing"),
        caution="Confirm required toolboxes and production-code expectations.",
    ),
    _RuleTemplate(
        capability_id="cpp_software",
        display_name="C++ technical and embedded software",
        evidence_state="partial_evidence",
        match_terms=("c++", "modern c++", "embedded c++"),
        caution="Verify modern C++ version, codebase scale, and recency.",
    ),
    _RuleTemplate(
        capability_id="clinical_operations",
        display_name="Clinical operations and care delivery",
        evidence_state="evidence_found",
        match_terms=("clinical operations", "ambulatory", "care coordination", "patient safety", "clinic operations"),
        caution="Verify specific care settings and facility scope.",
    ),
    _RuleTemplate(
        capability_id="clinical_informatics_ehr",
        display_name="Clinical informatics, EHR, and HL7/FHIR",
        evidence_state="evidence_found",
        match_terms=("clinical informatics", "ehr", "hl7", "fhir", "interoperability", "hipaa", "accreditation"),
        caution="Verify specific EHR vendor certifications and compliance roles.",
    ),
    _RuleTemplate(
        capability_id="business_operations_strategy",
        display_name="Business operations, annual planning, and KPIs",
        evidence_state="evidence_found",
        match_terms=("business operations", "bizops", "operating plan", "kpi", "revops", "vendor management", "supply chain"),
        caution="Confirm budget/headcount scope and executive reporting ownership.",
    ),
    _RuleTemplate(
        capability_id="technical_leadership",
        display_name="Technical leadership and cross-functional mentoring",
        evidence_state="evidence_found",
        match_terms=("technical leadership", "mentored", "mentoring", "architecture reviews", "cross-functional", "led "),
        caution="Distinguish technical leadership from formal direct-report management.",
    ),
)


class ResumeImportError(ValueError):
    """Controlled failure raised when importing or saving resume evidence drafts."""


@dataclass(frozen=True)
class DraftEvidenceCapability:
    """One rule-extracted capability candidate awaiting explicit human approval."""

    capability_id: str
    display_name: str
    evidence_state: str
    match_terms: tuple[str, ...]
    evidence_anchors: tuple[str, ...]
    cautions: tuple[str, ...]
    source_section: str
    approved: bool = False


@dataclass(frozen=True)
class ResumeImportDraft:
    """Offline rule-extracted sections and unapproved capability drafts from a resume."""

    source_format: str
    raw_char_count: int
    sections: dict[str, tuple[str, ...]]
    capabilities: tuple[DraftEvidenceCapability, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceSaveResult:
    """Result of saving approved draft capabilities to qualification_evidence.yaml."""

    output_path: Path
    approved_count: int
    total_saved_capabilities: int


def _extract_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                raise ResumeImportError(
                    "Invalid .docx file: missing word/document.xml."
                )
            info = zf.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise ResumeImportError(
                    f"DOCX XML payload exceeds maximum safe size ({MAX_DOCX_XML_BYTES} bytes)."
                )
            xml_bytes = zf.read(info)
            if len(xml_bytes) > MAX_DOCX_XML_BYTES:
                raise ResumeImportError(
                    f"DOCX XML payload exceeds maximum safe size ({MAX_DOCX_XML_BYTES} bytes)."
                )
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
        # RuntimeError: encrypted entry; NotImplementedError: unsupported compression.
        raise ResumeImportError(f"Could not read .docx archive: {exc}") from exc

    # Word never writes a DTD; refusing one rules out entity-expansion tricks.
    if b"<!DOCTYPE" in xml_bytes[:4096].upper() or b"<!ENTITY" in xml_bytes.upper():
        raise ResumeImportError("Refusing .docx XML that declares a DTD or entities.")

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ResumeImportError(f"Malformed XML inside .docx file: {exc}") from exc

    paragraphs: list[str] = []
    for p_elem in root.iter(f"{_WORD_NS}p"):
        parts: list[str] = []
        for node in p_elem.iter():
            if node.tag == f"{_WORD_NS}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{_WORD_NS}tab":
                parts.append(" ")
            elif node.tag in (f"{_WORD_NS}br", f"{_WORD_NS}cr"):
                parts.append("\n")
        for line in "".join(parts).split("\n"):
            if line.strip():
                paragraphs.append(line.strip())
    return "\n".join(paragraphs)


def _extract_pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ResumeImportError(
            "PDF text extraction requires the optional 'pypdf' package, "
            "or paste your resume text / upload .md, .txt, or .docx directly."
        ) from exc
    try:
        reader = PdfReader(str(path))
        chunks = [(page.extract_text() or "").strip() for page in reader.pages]
    except Exception as exc:
        raise ResumeImportError(f"Could not extract text from PDF: {exc}") from exc
    text = "\n".join(chunk for chunk in chunks if chunk)
    if not text.strip():
        raise ResumeImportError(
            "No selectable text was found in this PDF (it may be scanned images). "
            "Paste the text or upload a .docx/.md/.txt resume."
        )
    return text


def extract_resume_text_from_file(path: Path) -> tuple[str, str]:
    """Read plain text from a local .md, .txt, .docx, or text .pdf resume offline."""
    file_path = Path(path)
    if file_path.is_symlink():
        raise ResumeImportError(f"Refusing to import symlinked resume file: {file_path}")
    if not file_path.is_file():
        raise ResumeImportError(f"Resume file not found: {file_path}")

    size = file_path.stat().st_size
    if size == 0:
        raise ResumeImportError("Resume file is empty.")
    if size > MAX_RESUME_IMPORT_BYTES:
        raise ResumeImportError(
            f"Resume file exceeds maximum size limit ({MAX_RESUME_IMPORT_BYTES} bytes)."
        )

    suffix = file_path.suffix.lower()
    if suffix not in SUPPORTED_RESUME_EXTENSIONS:
        raise ResumeImportError(
            f"Unsupported resume file type {suffix!r}. Supported: .md, .txt, .docx, .pdf."
        )

    if suffix in {".md", ".txt"}:
        try:
            text = file_path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = file_path.read_text(encoding="utf-8-sig", errors="replace")
        return text, suffix.lstrip(".")
    if suffix == ".docx":
        return _extract_docx_text(file_path), "docx"
    return _extract_pdf_text(file_path), "pdf"


def _sanitize_anchor_snippet(line: str) -> str:
    """Quote a resume line for an anchor: contact details removed, otherwise as written.

    Returns '' when the line mentions controlled or non-public information, or when what is
    left would still fail the evidence catalog's own unsafe-anchor check.
    """
    cleaned = line.strip().lstrip("-*•#").strip()
    if _CONTROLLED_RE.search(cleaned) or _ADDRESS_RE.search(cleaned):
        return ""
    for pattern in _CONTACT_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" ,;:()[]|-")
    if len(cleaned) > 180:
        cleaned = cleaned[:177].rstrip() + "..."
    if not cleaned or _UNSAFE_ANCHOR_RE.search(cleaned):
        return ""
    return cleaned


def _split_resume_sections(text: str) -> dict[str, tuple[str, ...]]:
    buckets: dict[str, list[str]] = {
        "summary": [],
        "skills": [],
        "experience": [],
        "education": [],
        "certifications": [],
        "projects": [],
        "other": [],
        "header": [],
        "contact": [],
    }
    current = "header"
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading_candidate = line.lstrip("#").strip().rstrip(":").strip()
        matched_section = None
        # Patterns match the whole line, so a plain "Experience" line (Word heading style) counts too.
        if len(heading_candidate) <= 60:
            for section_name, pattern in _SECTION_PATTERNS:
                if pattern.search(heading_candidate):
                    matched_section = section_name
                    break
        if matched_section:
            current = matched_section
            continue
        # An unrecognised heading-like line ("SELECTED WORK", "## Awards") starts an "other" section,
        # so a Contact section never swallows the rest of the resume. Before the first recognised
        # heading everything stays in the private header (a "# Jane Doe" title is heading-like too).
        if current != "header" and _looks_like_heading(line):
            current = "other"
            continue
        buckets[current].append(line)
    return {k: tuple(v) for k, v in buckets.items() if v and k not in _PRIVATE_SECTIONS}


def _looks_like_heading(line: str) -> bool:
    bare = line.lstrip("#").strip().rstrip(":").strip()
    if not bare or len(bare) > 40:
        return False
    if line.startswith("#") or (bare.isupper() and any(c.isalpha() for c in bare)):
        return True
    # "Awards:" or "Selected Work:" is a heading; "Developed internal tools:" is a lead-in sentence.
    words = [w for w in re.split(r"[\s/&]+", bare) if w and w.lower() not in {"and", "of", "the"}]
    return line.endswith(":") and len(words) <= 4 and all(w[0].isupper() for w in words)


def _contact_section_line_count(text: str) -> int:
    """Lines kept out of the draft because they sat under a Contact heading."""
    count = 0
    in_contact = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        candidate = line.lstrip("#").strip().rstrip(":").strip()
        matched = next(
            (name for name, p in _SECTION_PATTERNS if len(candidate) <= 60 and p.search(candidate)), None
        )
        if matched:
            in_contact = matched == "contact"
        elif in_contact and _looks_like_heading(line):
            in_contact = False
        elif in_contact:
            count += 1
    return count


def _private_line_counts(text: str) -> tuple[int, bool]:
    """(lines before the first recognised heading, whether any heading was recognised)."""
    header = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        candidate = line.lstrip("#").strip().rstrip(":").strip()
        if len(candidate) <= 60 and any(p.search(candidate) for _, p in _SECTION_PATTERNS):
            return header, True
        header += 1
    return header, False


def _term_matches_line(term: str, folded_line: str) -> bool:
    needle = term.strip().casefold()
    if not needle:
        return False
    if needle in {"c++", "c#", "ph.d."}:
        return needle in folded_line
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", folded_line) is not None


def extract_resume_draft(
    text: str,
    *,
    source_format: str = "text",
) -> ResumeImportDraft:
    """Run offline, deterministic rule-based extraction from resume text."""
    cleaned_text = str(text or "").strip()
    if not cleaned_text:
        raise ResumeImportError("Resume text is empty.")
    if len(cleaned_text.encode("utf-8")) > MAX_RESUME_IMPORT_BYTES:
        raise ResumeImportError(
            f"Resume text exceeds maximum size limit ({MAX_RESUME_IMPORT_BYTES} bytes)."
        )

    sections = _split_resume_sections(cleaned_text)
    drafts: list[DraftEvidenceCapability] = []
    withheld_lines = 0
    address_lines = 0

    for rule in _CAPABILITY_RULES:
        matched_anchors: list[str] = []
        matched_terms: list[str] = []
        primary_section = ""

        for section_name, lines in sections.items():
            for line in lines:
                folded = line.casefold()
                hits = [t for t in rule.match_terms if _term_matches_line(t, folded)]
                if hits:
                    for h in hits:
                        if h not in matched_terms:
                            matched_terms.append(h)
                    snippet = _sanitize_anchor_snippet(line)
                    if not snippet and _CONTROLLED_RE.search(line):
                        withheld_lines += 1
                    elif not snippet and _ADDRESS_RE.search(line):
                        address_lines += 1
                    if snippet:
                        anchor = f"MASTER_RESUME: {section_name.title()} — {snippet}"
                        if anchor not in matched_anchors and len(matched_anchors) < 3:
                            matched_anchors.append(anchor)
                            if not primary_section:
                                primary_section = section_name

        if matched_anchors:
            drafts.append(
                DraftEvidenceCapability(
                    capability_id=rule.capability_id,
                    display_name=rule.display_name,
                    evidence_state=rule.evidence_state,
                    match_terms=tuple(dict.fromkeys([*matched_terms, *rule.match_terms[:5]])),
                    evidence_anchors=tuple(matched_anchors),
                    cautions=(rule.caution,),
                    source_section=primary_section or "other",
                    approved=False,
                )
            )

    warnings: list[str] = []
    header_lines, has_heading = _private_line_counts(cleaned_text)
    if not has_heading:
        warnings.append(
            "No section headings such as Summary, Skills or Experience were recognised, so nothing "
            "was used as evidence (the top of a resume usually holds contact details). Add headings "
            "and import again."
        )
    elif header_lines > _HEADER_WARNING_LINES:
        warnings.append(
            f"{header_lines} lines before the first recognised heading were skipped as the contact "
            "block. If they describe your work, put them under a heading such as Summary."
        )
    contact_lines = _contact_section_line_count(cleaned_text)
    if contact_lines > _CONTACT_WARNING_LINES:
        warnings.append(
            f"{contact_lines} lines under the Contact heading were skipped. If some describe your work, "
            "put them under a heading such as Experience or Skills."
        )
    if address_lines:
        warnings.append(
            f"{address_lines} matching line(s) looked like a street address and were not used as evidence."
        )
    if withheld_lines:
        warnings.append(
            f"{withheld_lines} matching line(s) mention controlled, classified or proprietary information "
            "and were not used as evidence. Describe that work in public-safe terms if it matters."
        )
    if not drafts:
        warnings.append(
            "No structured skills matched the built-in offline rules. "
            "You can add capabilities manually or edit config/qualification_evidence.yaml."
        )

    return ResumeImportDraft(
        source_format=source_format,
        raw_char_count=len(cleaned_text),
        sections=sections,
        capabilities=tuple(drafts),
        warnings=tuple(warnings),
    )


def import_resume_file_to_draft(path: Path) -> ResumeImportDraft:
    """Read a local resume file offline and return unapproved evidence drafts."""
    text, fmt = extract_resume_text_from_file(path)
    return extract_resume_draft(text, source_format=fmt)


def save_approved_evidence_catalog(
    workspace_root: Path,
    draft: ResumeImportDraft,
    *,
    approved_ids: Iterable[str],
    confirmed: bool = False,
    replace_existing: bool = False,
) -> EvidenceSaveResult:
    """Save ONLY user-approved draft capabilities atomically after explicit confirmation.

    An existing ``config/qualification_evidence.yaml`` may hold hand-written entries, so it is
    replaced only when ``replace_existing=True``.
    """
    if confirmed is not True:
        raise ResumeImportError(
            "Explicit confirmation (confirmed=True) is required before saving qualification_evidence.yaml."
        )

    approved_set = {str(cid).strip() for cid in approved_ids if str(cid).strip()}
    if not approved_set:
        raise ResumeImportError(
            "Approve at least one extracted capability before saving the evidence catalog."
        )

    by_id = {cap.capability_id: cap for cap in draft.capabilities}
    unknown = sorted(approved_set - set(by_id))
    if unknown:
        raise ResumeImportError(
            f"Unknown approved capability ID(s): {', '.join(unknown)}"
        )

    ws_root = Path(workspace_root)
    config_dir = ws_root / "config"
    output_path = config_dir / "qualification_evidence.yaml"
    if ws_root.is_symlink() or config_dir.is_symlink() or output_path.is_symlink():
        raise ResumeImportError(
            "Refusing to write qualification_evidence.yaml through a symlink."
        )
    if output_path.exists() and replace_existing is not True:
        raise ResumeImportError(
            f"{output_path} already exists. Review it first; pass replace_existing=True to replace it."
        )

    selected_entries: list[dict[str, object]] = []
    for cap in draft.capabilities:
        if cap.capability_id not in approved_set:
            continue
        selected_entries.append(
            {
                "id": cap.capability_id,
                "display_name": cap.display_name,
                "evidence_state": cap.evidence_state,
                "match_terms": list(cap.match_terms),
                "evidence_anchors": list(cap.evidence_anchors),
                "cautions": list(cap.cautions),
            }
        )

    # Always append the mandatory quantified_experience verification safeguard.
    selected_entries.append(
        {
            "id": "quantified_experience",
            "display_name": "Quantified years in the requested scope",
            "evidence_state": "verification_required",
            "match_terms": ["years of experience", "years' experience"],
            "evidence_anchors": [
                "MASTER_RESUME: Confirm exact years of experience per tool or domain manually."
            ],
            "cautions": [
                "Overall career duration does not prove the requested years in one specific skill."
            ],
        }
    )

    payload = {
        "schema_version": QUALIFICATION_EVIDENCE_SCHEMA_VERSION,
        "capabilities": selected_entries,
    }
    rendered = yaml.safe_dump(
        payload,
        sort_keys=False,
        allow_unicode=False,
        default_flow_style=False,
    )

    config_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".evidence_", suffix=".yaml.tmp", dir=str(config_dir)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())

        # Strictly validate via the production catalog loader before atomic replace.
        try:
            load_qualification_evidence_catalog(tmp_path)
        except QualificationEvidenceError as exc:
            raise ResumeImportError(
                f"Generated evidence catalog failed validation: {exc}"
            ) from exc

        os.replace(tmp_path, output_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return EvidenceSaveResult(
        output_path=output_path,
        approved_count=len(approved_set),
        total_saved_capabilities=len(selected_entries),
    )
