"""Deterministic, evidence-grounded local Resume Studio.

Generates reviewable local Markdown drafts and compact evidence manifests under
ignored ``resumes/tailored/`` strictly from approved public-safe sources:
``resumes/source/MASTER_RESUME.md``, ``config/resume_angles.yaml``,
``config/qualification_evidence.yaml``, and ``config/scoring.yaml``.

This module performs no network requests, makes no LLM or external API calls,
never imports private raw resumes, never modifies the master resume, and never
invents unsupported claims or metrics.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .discovery import (
    CANDIDATE_ID_RE,
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    validate_candidate,
)
from .models import Opportunity
from .opportunity_assessment import (
    OpportunityAssessment,
    RequirementCoverageSummary,
    build_opportunity_assessment,
)
from .qualification_evidence import (
    QualificationEvidenceAnalysis,
    QualificationEvidenceError,
    analyze_candidate_qualifications,
    default_qualification_evidence_catalog,
    load_qualification_evidence_catalog,
)
from .resume_tailoring import (
    CONTACT_PROFILE_CHATTERGURU,
    CONTACT_PROFILE_PERSONAL,
    load_resume_angle_config,
    tailor_opportunity,
)
from .workspace_config import workspace_scoring_config

RESUME_STUDIO_SCHEMA_VERSION = "1"
MAX_SLUG_LENGTH = 80
MAX_EXPERIENCE_ROLES = 5
MAX_BULLETS_PER_ROLE = 4
MAX_CORE_BULLETS = 5
MAX_SKILL_BULLETS = 6
MAX_EDUCATION_BULLETS = 4
MAX_MANIFEST_BYTES = 256 * 1024

_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+/.-]{1,}")
_STOP_WORDS = frozenset(
    {
        "about",
        "across",
        "and",
        "any",
        "are",
        "based",
        "been",
        "before",
        "for",
        "from",
        "have",
        "into",
        "level",
        "more",
        "must",
        "not",
        "only",
        "our",
        "public",
        "role",
        "safe",
        "support",
        "that",
        "the",
        "their",
        "this",
        "using",
        "with",
        "work",
        "years",
    }
)
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }
)
_EXCLUDED_MASTER_SECTIONS = frozenset(
    {
        "gaps / questions for human review",
        "resume tailoring modules",
        "publications / presentations",
    }
)


class ResumeStudioError(RuntimeError):
    """Controlled local Resume Studio error suitable for user display."""


@dataclass(frozen=True)
class MasterBullet:
    source_id: str
    category: str  # "core" | "skills" | "experience" | "education"
    section: str
    role_heading: str
    date_range: str
    text: str
    order_index: int


@dataclass(frozen=True)
class ParsedMasterResume:
    source_path: str
    sha256: str
    contact_profiles: Mapping[str, tuple[str, ...]]
    bullets: tuple[MasterBullet, ...]


@dataclass(frozen=True)
class EvidenceTraceEntry:
    draft_section: str
    text: str
    source_file: str
    source_section: str
    source_id: str
    matched_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class AcceptedOpportunityChoice:
    candidate_id: str
    title: str
    company: str
    location: str
    work_model: str
    opportunity_type: str
    canonical_source_url: str
    promoted_capture_path: str
    has_saved_draft: bool = False

    @property
    def display_label(self) -> str:
        suffix = " [draft saved]" if self.has_saved_draft else ""
        return f"{self.title} | {self.company}{suffix}"


@dataclass(frozen=True)
class SavedDraftSummary:
    slug: str
    candidate_id: str
    target_title: str
    target_company: str
    primary_angle: str
    markdown_path: str
    manifest_path: str
    evidence_count: int


@dataclass(frozen=True)
class ResumeStudioWarning:
    source: str
    message: str


@dataclass(frozen=True)
class ResumeStudioWorkspace:
    accepted_opportunities: tuple[AcceptedOpportunityChoice, ...]
    saved_drafts: tuple[SavedDraftSummary, ...]
    warnings: tuple[ResumeStudioWarning, ...]
    master_resume_available: bool


@dataclass(frozen=True)
class ResumeStudioDraft:
    candidate_id: str
    suggested_slug: str
    target_title: str
    target_company: str
    target_location: str
    opportunity_type: str
    primary_angle: str
    primary_angle_id: str
    secondary_angle: str
    secondary_angle_id: str
    evidence_strength: str
    contact_profile: str
    contact_lines: tuple[str, ...]
    suggested_headline: str
    opening_summary: str
    capability_themes: tuple[str, ...]
    core_bullets: tuple[EvidenceTraceEntry, ...]
    experience_sections: tuple[tuple[str, str, tuple[EvidenceTraceEntry, ...]], ...]
    skill_bullets: tuple[EvidenceTraceEntry, ...]
    education_bullets: tuple[EvidenceTraceEntry, ...]
    evidence_map: tuple[EvidenceTraceEntry, ...]
    assessment: OpportunityAssessment
    unsupported_requirements: tuple[str, ...]
    warnings: tuple[str, ...]
    master_resume_path: str
    master_resume_sha256: str


@dataclass(frozen=True)
class ResumeStudioSaveResult:
    slug: str
    markdown_path: Path
    manifest_path: Path
    replaced_existing: bool
    evidence_count: int


def load_resume_studio_workspace(root: Path) -> ResumeStudioWorkspace:
    """Load accepted opportunities and existing saved tailored drafts read-only."""
    root = Path(root).expanduser().resolve()
    warnings: list[ResumeStudioWarning] = []
    master_path = root / "resumes" / "source" / "MASTER_RESUME.md"
    master_available = master_path.is_file()
    if not master_available:
        warnings.append(
            ResumeStudioWarning(
                "resumes/source/MASTER_RESUME.md",
                "Committed public-safe master resume mirror was not found.",
            )
        )

    saved_drafts = _load_saved_drafts(root, warnings)
    saved_candidate_ids = {draft.candidate_id for draft in saved_drafts}
    accepted = _load_accepted_opportunities(root, saved_candidate_ids, warnings)
    return ResumeStudioWorkspace(
        accepted_opportunities=accepted,
        saved_drafts=saved_drafts,
        warnings=tuple(warnings),
        master_resume_available=master_available,
    )


def build_resume_studio_draft(
    root: Path,
    candidate_id: str,
) -> ResumeStudioDraft:
    """Deterministically build an evidence-grounded tailored draft in memory.

    Requires an existing accepted discovery candidate and makes no disk writes
    or network calls.
    """
    root = Path(root).expanduser().resolve()
    _require_safe_candidate_id(candidate_id)

    candidate = _load_accepted_candidate(root, candidate_id)
    master = _load_and_parse_master_resume(root)
    angle_config = _load_angle_config(root)
    qualification = _analyze_qualifications(root, candidate)
    scoring_targets = _load_scoring_targets(root)
    assessment = build_opportunity_assessment(
        candidate,
        qualification,
        config_path=root / "config" / "scoring.yaml",
        scoring_targets=scoring_targets,
    )

    opportunity = _candidate_to_opportunity(candidate)
    master_text = (root / "resumes" / "source" / "MASTER_RESUME.md").read_text(
        encoding="utf-8"
    )
    tailoring = tailor_opportunity(
        opportunity,
        angle_config=angle_config,
        evidence_text=master_text,
    )

    target_terms = _extract_target_terms(candidate, tailoring, assessment)

    contact_lines = master.contact_profiles.get(
        tailoring.contact_profile,
        master.contact_profiles.get(CONTACT_PROFILE_PERSONAL, ()),
    )

    headline_entry = EvidenceTraceEntry(
        draft_section="headline",
        text=tailoring.suggested_headline,
        source_file="config/resume_angles.yaml",
        source_section=f"angles.{tailoring.primary_angle_id}.suggested_headline",
        source_id=f"angle:{tailoring.primary_angle_id}:headline",
        matched_terms=(),
    )
    summary_entry = EvidenceTraceEntry(
        draft_section="summary",
        text=tailoring.opening_summary,
        source_file="config/resume_angles.yaml",
        source_section=f"angles.{tailoring.primary_angle_id}.opening_summary",
        source_id=f"angle:{tailoring.primary_angle_id}:summary",
        matched_terms=(),
    )

    core_bullets = _select_ranked_bullets(
        [b for b in master.bullets if b.category == "core"],
        target_terms=target_terms,
        draft_section="core_positioning",
        limit=MAX_CORE_BULLETS,
    )
    experience_sections = _select_experience_sections(
        [b for b in master.bullets if b.category == "experience"],
        target_terms=target_terms,
    )
    skill_bullets = _select_ranked_bullets(
        [b for b in master.bullets if b.category == "skills"],
        target_terms=target_terms,
        draft_section="technical_skills",
        limit=MAX_SKILL_BULLETS,
    )
    education_bullets = tuple(
        EvidenceTraceEntry(
            draft_section="education",
            text=bullet.text,
            source_file=master.source_path,
            source_section=bullet.section,
            source_id=bullet.source_id,
            matched_terms=(),
        )
        for bullet in [b for b in master.bullets if b.category == "education"][
            :MAX_EDUCATION_BULLETS
        ]
    )

    evidence_map_list: list[EvidenceTraceEntry] = [headline_entry, summary_entry]
    evidence_map_list.extend(core_bullets)
    for _, _, role_entries in experience_sections:
        evidence_map_list.extend(role_entries)
    evidence_map_list.extend(skill_bullets)
    evidence_map_list.extend(education_bullets)

    unsupported = _unsupported_requirements(assessment)
    warnings = _build_warnings(tailoring, assessment, unsupported)
    suggested_slug = build_safe_draft_slug(
        candidate.company, candidate.title, candidate.candidate_id
    )

    return ResumeStudioDraft(
        candidate_id=candidate.candidate_id,
        suggested_slug=suggested_slug,
        target_title=candidate.title or "Unknown Title",
        target_company=candidate.company or "Unknown Company",
        target_location=candidate.location or "Unknown",
        opportunity_type=candidate.opportunity_type or "W-2 job",
        primary_angle=tailoring.primary_angle,
        primary_angle_id=tailoring.primary_angle_id,
        secondary_angle=tailoring.secondary_angle,
        secondary_angle_id=tailoring.secondary_angle_id,
        evidence_strength=tailoring.evidence_strength,
        contact_profile=tailoring.contact_profile,
        contact_lines=contact_lines,
        suggested_headline=tailoring.suggested_headline,
        opening_summary=tailoring.opening_summary,
        capability_themes=tuple(tailoring.capability_themes_to_emphasize),
        core_bullets=core_bullets,
        experience_sections=experience_sections,
        skill_bullets=skill_bullets,
        education_bullets=education_bullets,
        evidence_map=tuple(evidence_map_list),
        assessment=assessment,
        unsupported_requirements=unsupported,
        warnings=warnings,
        master_resume_path=master.source_path,
        master_resume_sha256=master.sha256,
    )


def render_draft_markdown(draft: ResumeStudioDraft) -> str:
    """Deterministically serialize a tailored draft into reviewable Markdown."""
    lines: list[str] = [
        f"# Tailored Resume Draft — {draft.target_title} ({draft.target_company})",
        "",
        "> **HUMAN REVIEW REQUIRED:** Local evidence-grounded draft generated from",
        "> committed public-safe sources. Verify titles, dates, clearance wording,",
        "> metrics, and employer/IP boundaries before external use. Never submit",
        "> without review.",
        "",
        f"- **Candidate ID:** `{draft.candidate_id}`",
        f"- **Primary Angle:** {draft.primary_angle}",
    ]
    if draft.secondary_angle:
        lines.append(f"- **Secondary Angle:** {draft.secondary_angle}")
    lines.extend(
        [
            f"- **Contact Profile:** `{draft.contact_profile}`",
            f"- **Evidence Strength:** {draft.evidence_strength}",
            "",
            "## Contact Header",
            "",
        ]
    )
    if draft.contact_lines:
        for item in draft.contact_lines:
            lines.append(f"- {item}")
    else:
        lines.append("- Contact header requires manual insertion from master resume.")

    lines.extend(
        [
            "",
            "## Target Headline",
            "",
            draft.suggested_headline,
            "",
            "## Executive Summary",
            "",
            draft.opening_summary,
            "",
            "## Core Capabilities",
            "",
        ]
    )
    for theme in draft.capability_themes:
        lines.append(f"- {theme}")
    for entry in draft.core_bullets:
        lines.append(f"- {entry.text}")

    lines.extend(["", "## Selected Professional Experience", ""])
    for role_heading, date_range, entries in draft.experience_sections:
        lines.append(f"### {role_heading}")
        if date_range:
            lines.append(f"*{date_range}*")
        lines.append("")
        for entry in entries:
            lines.append(f"- {entry.text}")
        lines.append("")

    if draft.skill_bullets:
        lines.extend(["## Technical Skills", ""])
        for entry in draft.skill_bullets:
            lines.append(f"- {entry.text}")
        lines.append("")

    if draft.education_bullets:
        lines.extend(["## Education", ""])
        for entry in draft.education_bullets:
            lines.append(f"- {entry.text}")
        lines.append("")

    lines.extend(["## Human Review & Unsupported Requirements Checklist", ""])
    if draft.unsupported_requirements:
        for item in draft.unsupported_requirements:
            lines.append(f"- [ ] {item}")
    else:
        lines.append("- [ ] No unresolved requirements extracted; verify full posting manually.")
    for warning in draft.warnings:
        lines.append(f"- [ ] {warning}")
    lines.append("")
    return "\n".join(lines)


def render_manifest_dict(draft: ResumeStudioDraft, *, slug: str) -> dict[str, Any]:
    """Deterministically serialize the compact evidence manifest."""
    req = draft.assessment.required_coverage
    pref = draft.assessment.preferred_coverage
    return {
        "schema_version": RESUME_STUDIO_SCHEMA_VERSION,
        "candidate_id": draft.candidate_id,
        "slug": slug,
        "draft_filename": f"{slug}.md",
        "manifest_filename": f"{slug}.manifest.json",
        "master_resume_path": draft.master_resume_path,
        "master_resume_sha256": draft.master_resume_sha256,
        "target_title": draft.target_title,
        "target_company": draft.target_company,
        "target_location": draft.target_location,
        "opportunity_type": draft.opportunity_type,
        "primary_angle_id": draft.primary_angle_id,
        "primary_angle": draft.primary_angle,
        "secondary_angle_id": draft.secondary_angle_id,
        "secondary_angle": draft.secondary_angle,
        "contact_profile": draft.contact_profile,
        "evidence_strength": draft.evidence_strength,
        "requirement_coverage": {
            "required": _coverage_dict(req),
            "preferred": _coverage_dict(pref),
        },
        "unsupported_requirements": list(draft.unsupported_requirements),
        "warnings": list(draft.warnings),
        "evidence_map": [
            {
                "draft_section": entry.draft_section,
                "source_id": entry.source_id,
                "source_file": entry.source_file,
                "source_section": entry.source_section,
                "matched_terms": list(entry.matched_terms),
                "text": entry.text,
            }
            for entry in draft.evidence_map
        ],
    }


def render_manifest_json(draft: ResumeStudioDraft, *, slug: str) -> str:
    return json.dumps(render_manifest_dict(draft, slug=slug), indent=2, sort_keys=False) + "\n"


def save_resume_studio_draft(
    root: Path,
    draft: ResumeStudioDraft,
    *,
    confirmed: bool,
    slug: str | None = None,
) -> ResumeStudioSaveResult:
    """Atomically write the tailored Markdown draft and evidence manifest.

    Writes strictly inside ignored ``resumes/tailored/`` after re-checking that
    confirmation is explicit and the candidate remains accepted.
    """
    if confirmed is not True:
        raise ResumeStudioError(
            "Explicit confirmation is required before writing a local tailored draft."
        )
    root = Path(root).expanduser().resolve()
    _require_safe_candidate_id(draft.candidate_id)
    _load_accepted_candidate(root, draft.candidate_id)

    safe_slug = validate_safe_slug(slug if slug is not None else draft.suggested_slug)
    tailored_dir = _ensure_safe_tailored_dir(root)
    md_path = tailored_dir / f"{safe_slug}.md"
    manifest_path = tailored_dir / f"{safe_slug}.manifest.json"
    _require_safe_target_file(md_path, tailored_dir)
    _require_safe_target_file(manifest_path, tailored_dir)

    replaced_existing = md_path.exists() or manifest_path.exists()
    markdown_text = render_draft_markdown(draft)
    manifest_text = render_manifest_json(draft, slug=safe_slug)

    previous_md: bytes | None = md_path.read_bytes() if md_path.exists() else None
    _atomic_write_text(md_path, markdown_text)
    try:
        _atomic_write_text(manifest_path, manifest_text)
    except ResumeStudioError:
        # Roll back Markdown if manifest atomic replacement fails.
        try:
            if previous_md is not None:
                _atomic_write_bytes(md_path, previous_md)
            elif md_path.exists():
                md_path.unlink()
        except OSError:
            pass
        raise

    return ResumeStudioSaveResult(
        slug=safe_slug,
        markdown_path=md_path,
        manifest_path=manifest_path,
        replaced_existing=replaced_existing,
        evidence_count=len(draft.evidence_map),
    )


def build_safe_draft_slug(company: str, title: str, candidate_id: str) -> str:
    raw = f"{company}_{title}_{candidate_id[:12]}".casefold()
    cleaned = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    cleaned = cleaned[:MAX_SLUG_LENGTH].rstrip("_")
    if not cleaned or cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"draft_{hashlib.sha256(candidate_id.encode('utf-8')).hexdigest()[:12]}"
    return validate_safe_slug(cleaned)


def validate_safe_slug(value: str) -> str:
    slug = str(value or "").strip().lower()
    if (
        not slug
        or len(slug) > MAX_SLUG_LENGTH
        or "/" in slug
        or "\\" in slug
        or ".." in slug
        or not _SAFE_SLUG_RE.fullmatch(slug)
        or slug.upper() in _WINDOWS_RESERVED_NAMES
    ):
        raise ResumeStudioError(
            "Draft filename slug must use 1-80 lowercase letters, numbers, "
            "hyphens, or underscores and must not be a reserved name."
        )
    return slug


def _require_safe_candidate_id(candidate_id: str) -> None:
    text = str(candidate_id or "").strip()
    if (
        not text
        or not CANDIDATE_ID_RE.fullmatch(text)
        or text.upper() in _WINDOWS_RESERVED_NAMES
    ):
        raise ResumeStudioError("Candidate ID is missing or unsafe.")


def _load_accepted_opportunities(
    root: Path,
    saved_candidate_ids: set[str],
    warnings: list[ResumeStudioWarning],
) -> tuple[AcceptedOpportunityChoice, ...]:
    queue = DiscoveryQueue(root)
    try:
        candidates = queue.list_candidates(status="accepted")
    except DiscoveryQueueError as exc:
        warnings.append(
            ResumeStudioWarning("data/discovery/accepted", str(exc))
        )
        return ()

    choices: list[AcceptedOpportunityChoice] = []
    for candidate in candidates:
        if candidate.discovery_status != "accepted":
            continue
        validation = validate_candidate(candidate)
        if validation.error_count:
            first_error = next(
                (issue.message for issue in validation.issues if issue.severity == "error"),
                "Validation failed.",
            )
            warnings.append(
                ResumeStudioWarning(
                    candidate.candidate_id,
                    f"Accepted candidate skipped due to validation issues: {first_error}",
                )
            )
            continue
        choices.append(
            AcceptedOpportunityChoice(
                candidate_id=candidate.candidate_id,
                title=candidate.title or "Unknown Title",
                company=candidate.company or "Unknown Company",
                location=candidate.location or "Unknown",
                work_model=candidate.work_model or "Unknown",
                opportunity_type=candidate.opportunity_type or "W-2 job",
                canonical_source_url=candidate.canonical_source_url or "",
                promoted_capture_path=getattr(candidate, "promoted_path", "") or "",
                has_saved_draft=candidate.candidate_id in saved_candidate_ids,
            )
        )
    choices.sort(
        key=lambda item: (
            item.company.casefold(),
            item.title.casefold(),
            item.candidate_id.casefold(),
        )
    )
    return tuple(choices)


def _load_accepted_candidate(root: Path, candidate_id: str) -> DiscoveryCandidate:
    queue = DiscoveryQueue(root)
    try:
        candidate = queue.get_candidate(candidate_id)
    except DiscoveryQueueError as exc:
        raise ResumeStudioError(
            f"Accepted opportunity could not be loaded: {exc}"
        ) from exc
    if candidate.discovery_status != "accepted":
        raise ResumeStudioError(
            "Resume Studio requires an accepted/promoted opportunity. "
            f"Current status is '{candidate.discovery_status}'."
        )
    validation = validate_candidate(candidate)
    if validation.error_count:
        first_error = next(
            (issue.message for issue in validation.issues if issue.severity == "error"),
            "Validation failed.",
        )
        raise ResumeStudioError(
            f"Accepted opportunity failed validation: {first_error}"
        )
    return candidate


def _load_saved_drafts(
    root: Path, warnings: list[ResumeStudioWarning]
) -> tuple[SavedDraftSummary, ...]:
    tailored_dir = root / "resumes" / "tailored"
    if not tailored_dir.exists():
        return ()
    if tailored_dir.is_symlink() or not tailored_dir.is_dir():
        warnings.append(
            ResumeStudioWarning(
                "resumes/tailored",
                "resumes/tailored must be a regular local directory.",
            )
        )
        return ()

    drafts: list[SavedDraftSummary] = []
    for path in sorted(tailored_dir.glob("*.manifest.json")):
        if path.is_symlink() or not path.is_file():
            warnings.append(
                ResumeStudioWarning(path.name, "Ignored non-regular manifest file.")
            )
            continue
        try:
            if path.stat().st_size > MAX_MANIFEST_BYTES:
                raise ValueError("Manifest exceeds size limit.")
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                raise ValueError("Manifest root must be a JSON object.")
            if str(raw.get("schema_version", "")) != RESUME_STUDIO_SCHEMA_VERSION:
                raise ValueError("Unsupported manifest schema version.")
            slug = validate_safe_slug(str(raw.get("slug", "")))
            cid = str(raw.get("candidate_id", "")).strip()
            _require_safe_candidate_id(cid)
            evidence_map = raw.get("evidence_map")
            if not isinstance(evidence_map, list):
                raise ValueError("Manifest evidence_map must be a list.")
            drafts.append(
                SavedDraftSummary(
                    slug=slug,
                    candidate_id=cid,
                    target_title=str(raw.get("target_title", "Unknown")),
                    target_company=str(raw.get("target_company", "Unknown")),
                    primary_angle=str(raw.get("primary_angle", "")),
                    markdown_path=str(tailored_dir / f"{slug}.md"),
                    manifest_path=str(path),
                    evidence_count=len(evidence_map),
                )
            )
        except (OSError, ValueError, ResumeStudioError, json.JSONDecodeError) as exc:
            warnings.append(
                ResumeStudioWarning(path.name, f"Malformed draft manifest ignored: {exc}")
            )
    drafts.sort(key=lambda item: (item.target_company.casefold(), item.slug))
    return tuple(drafts)


def _load_and_parse_master_resume(root: Path) -> ParsedMasterResume:
    path = root / "resumes" / "source" / "MASTER_RESUME.md"
    if not path.is_file() or path.is_symlink():
        raise ResumeStudioError(
            "Committed public-safe master resume (resumes/source/MASTER_RESUME.md) "
            "is missing or invalid."
        )
    raw_bytes = path.read_bytes()
    text = raw_bytes.decode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()

    contact_profiles: dict[str, list[str]] = {
        CONTACT_PROFILE_PERSONAL: [],
        CONTACT_PROFILE_CHATTERGURU: [],
    }
    bullets: list[MasterBullet] = []

    current_h2 = ""
    current_h3 = ""
    current_date_range = ""
    skip_subblock = False
    order = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            current_h2 = line[3:].strip()
            current_h3 = ""
            current_date_range = ""
            skip_subblock = False
            continue
        if line.startswith("### "):
            current_h3 = line[4:].strip()
            current_date_range = ""
            skip_subblock = False
            continue
        if not line:
            continue

        h2_lower = current_h2.casefold()
        h3_lower = current_h3.casefold()
        if h2_lower in _EXCLUDED_MASTER_SECTIONS:
            continue

        if line.casefold().startswith("human-review notes:"):
            skip_subblock = True
            continue
        if line.casefold().startswith("source date range:"):
            current_date_range = line.split(":", 1)[1].strip()
            continue
        if line.endswith(":") and not line.startswith("- "):
            skip_subblock = "human-review" in line.casefold()
            continue
        if skip_subblock or not line.startswith("- "):
            continue

        bullet_text = line[2:].strip()
        if not bullet_text:
            continue

        if h2_lower == "contact information":
            if "personal career" in h3_lower:
                contact_profiles[CONTACT_PROFILE_PERSONAL].append(bullet_text)
            elif "chatterguru business" in h3_lower:
                contact_profiles[CONTACT_PROFILE_CHATTERGURU].append(bullet_text)
            continue

        category = _bullet_category(h2_lower)
        if not category:
            continue

        order += 1
        section_label = f"{current_h2} / {current_h3}" if current_h3 else current_h2
        role_heading = current_h3 if category == "experience" else ""
        source_id = f"master:{category}:{order:03d}"
        bullets.append(
            MasterBullet(
                source_id=source_id,
                category=category,
                section=section_label,
                role_heading=role_heading,
                date_range=current_date_range if category == "experience" else "",
                text=bullet_text,
                order_index=order,
            )
        )

    if not bullets:
        raise ResumeStudioError(
            "No approved public-safe bullets could be parsed from resumes/source/MASTER_RESUME.md."
        )

    return ParsedMasterResume(
        source_path="resumes/source/MASTER_RESUME.md",
        sha256=digest,
        contact_profiles={k: tuple(v) for k, v in contact_profiles.items()},
        bullets=tuple(bullets),
    )


def _bullet_category(h2_lower: str) -> str:
    if h2_lower in {"core positioning", "executive / professional summary"}:
        return "core"
    if h2_lower == "professional experience":
        return "experience"
    if h2_lower == "technical skills":
        return "skills"
    if h2_lower == "education":
        return "education"
    return ""


def _load_angle_config(root: Path) -> Mapping[str, Any]:
    path = root / "config" / "resume_angles.yaml"
    return load_resume_angle_config(path)


def _analyze_qualifications(
    root: Path, candidate: DiscoveryCandidate
) -> QualificationEvidenceAnalysis | None:
    path = root / "config" / "qualification_evidence.yaml"
    try:
        catalog = (
            load_qualification_evidence_catalog(path)
            if path.exists()
            else default_qualification_evidence_catalog()
        )
    except QualificationEvidenceError:
        return None
    return analyze_candidate_qualifications(candidate, catalog)


def _load_scoring_targets(root: Path) -> Mapping[str, Any]:
    try:
        targets = workspace_scoring_config(root).get("targets", {})
    except (OSError, ValueError, TypeError):
        return {}
    return targets if isinstance(targets, Mapping) else {}


def _candidate_to_opportunity(candidate: DiscoveryCandidate) -> Opportunity:
    return Opportunity(
        source_path=Path(f"discovery/{candidate.candidate_id}.md"),
        title=candidate.title or "Unknown",
        company=candidate.company or "Unknown",
        location=candidate.location or "Unknown",
        remote_status=candidate.work_model or "unknown",
        salary_range=candidate.compensation_text or "Unknown",
        clearance=candidate.clearance_text or "Not stated",
        opportunity_type=candidate.opportunity_type or "W-2 job",
        text="\n".join(
            part
            for part in (
                candidate.title,
                candidate.company,
                candidate.location,
                candidate.public_content,
                candidate.short_excerpt,
            )
            if part
        ),
        fields={
            "source_url": candidate.canonical_source_url,
            "opportunity_type": candidate.opportunity_type,
        },
    )


def _extract_target_terms(
    candidate: DiscoveryCandidate,
    tailoring: Any,
    assessment: OpportunityAssessment,
) -> tuple[str, ...]:
    blob = " ".join(
        (
            candidate.title,
            candidate.public_content,
            candidate.short_excerpt,
            " ".join(tailoring.capability_themes_to_emphasize),
            " ".join(assessment.strongest_capabilities),
            " ".join(item.statement for item in assessment.requirements),
        )
    ).casefold()
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _WORD_RE.findall(blob):
        token = match.strip(".-/")
        if len(token) < 2 or token in _STOP_WORDS or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return tuple(tokens)


def _match_terms_for_bullet(
    bullet_text: str, target_terms: Sequence[str]
) -> tuple[str, ...]:
    lowered = bullet_text.casefold()
    bullet_tokens = set(_WORD_RE.findall(lowered))
    hits: list[str] = []
    for term in target_terms:
        if term in bullet_tokens or (len(term) >= 4 and term in lowered):
            hits.append(term)
    return tuple(sorted(dict.fromkeys(hits)))


def _select_ranked_bullets(
    bullets: Sequence[MasterBullet],
    *,
    target_terms: Sequence[str],
    draft_section: str,
    limit: int,
) -> tuple[EvidenceTraceEntry, ...]:
    scored: list[tuple[int, int, MasterBullet, tuple[str, ...]]] = []
    for bullet in bullets:
        hits = _match_terms_for_bullet(bullet.text, target_terms)
        scored.append((-len(hits), bullet.order_index, bullet, hits))
    scored.sort(key=lambda item: (item[0], item[1]))
    selected = scored[:limit]
    return tuple(
        EvidenceTraceEntry(
            draft_section=draft_section,
            text=bullet.text,
            source_file="resumes/source/MASTER_RESUME.md",
            source_section=bullet.section,
            source_id=bullet.source_id,
            matched_terms=hits[:8],
        )
        for _, _, bullet, hits in selected
    )


def _select_experience_sections(
    bullets: Sequence[MasterBullet],
    *,
    target_terms: Sequence[str],
) -> tuple[tuple[str, str, tuple[EvidenceTraceEntry, ...]], ...]:
    grouped: dict[str, list[MasterBullet]] = {}
    role_dates: dict[str, str] = {}
    role_order: list[str] = []
    for bullet in bullets:
        role = bullet.role_heading or bullet.section
        if role not in grouped:
            grouped[role] = []
            role_dates[role] = bullet.date_range
            role_order.append(role)
        grouped[role].append(bullet)

    sections: list[tuple[str, str, tuple[EvidenceTraceEntry, ...]]] = []
    for role in role_order[:MAX_EXPERIENCE_ROLES]:
        role_bullets = grouped[role]
        ranked = _select_ranked_bullets(
            role_bullets,
            target_terms=target_terms,
            draft_section=f"experience:{role}",
            limit=MAX_BULLETS_PER_ROLE,
        )
        if ranked:
            sections.append((role, role_dates[role], ranked))
    return tuple(sections)


def _unsupported_requirements(
    assessment: OpportunityAssessment,
) -> tuple[str, ...]:
    items: list[str] = []
    for req in assessment.requirements:
        if req.evidence_state != "evidence_found":
            items.append(
                f"{req.requirement_type.title()} ({req.evidence_label}): {req.statement}"
            )
    return tuple(dict.fromkeys(items))


def _build_warnings(
    tailoring: Any,
    assessment: OpportunityAssessment,
    unsupported: Sequence[str],
) -> tuple[str, ...]:
    notes: list[str] = []
    if tailoring.evidence_strength != "strong":
        notes.append(
            f"Resume angle evidence strength is '{tailoring.evidence_strength}'; verify framing carefully."
        )
    if unsupported:
        notes.append(
            f"{len(unsupported)} requirement(s) remain Verify or Adjacent evidence and were NOT filled with invented claims."
        )
    notes.append(assessment.clearance_leverage)
    for note in tailoring.human_review_notes:
        notes.append(note)
    return tuple(dict.fromkeys(notes))


def _coverage_dict(summary: RequirementCoverageSummary) -> dict[str, int]:
    return {
        "total": summary.total,
        "direct": summary.direct,
        "adjacent": summary.adjacent,
        "verify": summary.verify,
    }


def _ensure_safe_tailored_dir(root: Path) -> Path:
    resumes_dir = root / "resumes"
    tailored_dir = resumes_dir / "tailored"
    for candidate_dir in (resumes_dir, tailored_dir):
        if candidate_dir.is_symlink():
            raise ResumeStudioError(
                "Refusing to write through a symlinked resumes directory."
            )
    tailored_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = root.resolve()
    resolved_tailored = tailored_dir.resolve()
    if resolved_root not in resolved_tailored.parents:
        raise ResumeStudioError("Tailored output directory escaped workspace root.")
    return resolved_tailored


def _require_safe_target_file(path: Path, tailored_dir: Path) -> None:
    if path.is_symlink():
        raise ResumeStudioError(f"Refusing to overwrite symlink: {path.name}")
    if path.parent.resolve() != tailored_dir.resolve():
        raise ResumeStudioError("Tailored draft path escaped resumes/tailored/.")


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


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
        raise ResumeStudioError(
            f"Tailored draft file '{path.name}' could not be written atomically."
        ) from exc
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


__all__ = [
    "AcceptedOpportunityChoice",
    "EvidenceTraceEntry",
    "MasterBullet",
    "ParsedMasterResume",
    "RESUME_STUDIO_SCHEMA_VERSION",
    "ResumeStudioDraft",
    "ResumeStudioError",
    "ResumeStudioSaveResult",
    "ResumeStudioWarning",
    "ResumeStudioWorkspace",
    "SavedDraftSummary",
    "build_resume_studio_draft",
    "build_safe_draft_slug",
    "load_resume_studio_workspace",
    "render_draft_markdown",
    "render_manifest_dict",
    "render_manifest_json",
    "save_resume_studio_draft",
    "validate_safe_slug",
]
