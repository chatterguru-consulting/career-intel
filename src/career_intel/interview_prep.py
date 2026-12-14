"""Deterministic, evidence-grounded Interview Prep & Copy-Only Referral Briefs (Slice E5.4).

Generates copy-only Markdown briefs per accepted opportunity strictly from
approved workspace sources (``resumes/source/MASTER_RESUME.md``,
``config/qualification_evidence.yaml``, ``config/resume_angles.yaml``, and
``profile.yaml``). Performs zero network requests, never sends email or
outreach automatically, escapes untrusted posting text safely, and requires
explicit confirmation before writing any file to disk.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .resume_studio import (
    ResumeStudioDraft,
    ResumeStudioError,
    build_resume_studio_draft,
    validate_safe_slug,
)
from .workspace_profile import WorkspaceProfileError, load_workspace_profile

INTERVIEW_PREP_SCHEMA_VERSION = "1"
INTERVIEW_PREP_ARTIFACT_TYPE = "interview_prep_brief"
INTERVIEW_PREP_SLUG_PREFIX = "interview-prep-"
_DEFAULT_CANDIDATE_NAME = "Candidate Name"
_REMOTE_RE = re.compile(r"\bremote\b", re.IGNORECASE)
_HYBRID_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)
_ANCHOR_PREFIX_RE = re.compile(r"^(?:MASTER_RESUME|PROFILE|resume_angles):\s*[^—–-]+[—–-]\s*")
_MD_ESCAPE_RE = re.compile(r"([\\`*_\[\]()<>#|])")
_CONTROL_WS_RE = re.compile(r"[\x00-\x1f\x7f]+")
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


class InterviewPrepError(RuntimeError):
    """Controlled local Interview Prep brief error suitable for user display."""


@dataclass(frozen=True)
class PrepStrength:
    """One verified strength backed by explicit evidence anchors."""

    capability_id: str
    label: str
    evidence_anchors: tuple[str, ...]
    talking_point: str
    cautions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "label": self.label,
            "evidence_anchors": list(self.evidence_anchors),
            "talking_point": self.talking_point,
            "cautions": list(self.cautions),
        }


@dataclass(frozen=True)
class InterviewPrepBrief:
    """Deterministic, copy-only interview prep & outreach brief."""

    candidate_id: str
    suggested_slug: str
    candidate_name: str
    company: str
    role_title: str
    location: str
    primary_angle: str
    matched_strengths: tuple[PrepStrength, ...]
    core_positioning: tuple[str, ...]
    gaps_to_prepare: tuple[str, ...]
    likely_interviewer_questions: tuple[str, ...]
    questions_to_ask: tuple[str, ...]
    checks_before_interview: tuple[str, ...]
    pay_talking_points: tuple[str, ...]
    referral_note: str
    warnings: tuple[str, ...]
    master_resume_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": INTERVIEW_PREP_SCHEMA_VERSION,
            "artifact_type": INTERVIEW_PREP_ARTIFACT_TYPE,
            "copy_only": True,
            "candidate_id": self.candidate_id,
            "suggested_slug": self.suggested_slug,
            "candidate_name": self.candidate_name,
            "company": self.company,
            "role_title": self.role_title,
            "location": self.location,
            "primary_angle": self.primary_angle,
            "matched_strengths": [s.to_dict() for s in self.matched_strengths],
            "core_positioning": list(self.core_positioning),
            "gaps_to_prepare": list(self.gaps_to_prepare),
            "likely_interviewer_questions": list(self.likely_interviewer_questions),
            "questions_to_ask": list(self.questions_to_ask),
            "checks_before_interview": list(self.checks_before_interview),
            "pay_talking_points": list(self.pay_talking_points),
            "referral_note": self.referral_note,
            "warnings": list(self.warnings),
            "master_resume_sha256": self.master_resume_sha256,
        }


def escape_markdown_inline(text: object) -> str:
    """Safely neutralize control chars, newlines, and Markdown injection tokens."""
    collapsed = _CONTROL_WS_RE.sub(" ", str(text or "")).strip()
    collapsed = " ".join(collapsed.split())
    return _MD_ESCAPE_RE.sub(r"\\\1", collapsed)


def _clean_plain(text: object) -> str:
    collapsed = _CONTROL_WS_RE.sub(" ", str(text or "")).strip()
    return " ".join(collapsed.split())


def _sanitize_referral_field(text: object) -> str:
    """Strip HTML tags, backticks, and Markdown link syntax from untrusted fields in referral text."""
    cleaned = _clean_plain(text)
    cleaned = re.sub(r"<[^>]*>", "", cleaned)
    cleaned = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cleaned)
    cleaned = cleaned.replace("`", "").replace("<", "").replace(">", "")
    return " ".join(cleaned.split()).strip()


def _clean_anchor_summary(anchor: str) -> str:
    return _ANCHOR_PREFIX_RE.sub("", _clean_plain(anchor)).strip().rstrip(".")


def _extract_candidate_name(root: Path, draft: ResumeStudioDraft) -> str:
    for line in draft.contact_lines:
        cleaned = _clean_plain(line)
        if cleaned.casefold().startswith("name:"):
            val = cleaned.split(":", 1)[1].strip()
            if val:
                return val
    try:
        profile = load_workspace_profile(root)
        if profile.display_name and profile.display_name.strip():
            return _clean_plain(profile.display_name)
    except WorkspaceProfileError:
        pass
    return _DEFAULT_CANDIDATE_NAME


def _build_prep_slug(resume_slug: str) -> str:
    raw = f"interview-prep-{resume_slug}"
    return validate_safe_slug(raw[:80].rstrip("-_"))


def _build_pay_talking_points(root: Path, draft: ResumeStudioDraft) -> tuple[str, ...]:
    points: list[str] = []
    comp_display = _clean_plain(draft.assessment.compensation)
    comp_pos = _clean_plain(draft.assessment.compensation_position)
    unposted = not comp_display or "unknown" in comp_display.casefold()

    if unposted:
        points.append(
            "Posted compensation: Not disclosed in the public listing (never estimated). "
            "Ask early for the budgeted base range, bonus/equity structure, and leveling band."
        )
    else:
        points.append(f"Posted compensation (as written): {comp_display}.")
        if comp_pos:
            points.append(f"Deterministic alignment note: {comp_pos}.")

    try:
        profile = load_workspace_profile(root)
        c = profile.compensation
        if c.w2_min is not None or c.w2_target is not None:
            parts: list[str] = []
            if c.w2_min is not None:
                parts.append(f"floor ${c.w2_min:,}")
            if c.w2_target is not None:
                parts.append(f"target ${c.w2_target:,}")
            points.append(
                f"Your configured annual W-2 guardrails: {', '.join(parts)} (keep annual and hourly units separate)."
            )
        if c.consulting_hourly_min is not None or c.consulting_hourly_target is not None:
            hparts: list[str] = []
            if c.consulting_hourly_min is not None:
                hparts.append(f"floor ${c.consulting_hourly_min:,}/hr")
            if c.consulting_hourly_target is not None:
                hparts.append(f"target ${c.consulting_hourly_target:,}/hr")
            points.append(f"Your configured consulting hourly guardrails: {', '.join(hparts)}.")
    except WorkspaceProfileError:
        pass

    return tuple(points)


def build_interview_prep_brief(
    root: Path,
    candidate_id: str,
) -> InterviewPrepBrief:
    """Build an in-memory deterministic interview prep & copy-only referral brief."""
    resolved_root = Path(root).expanduser().resolve()
    try:
        draft = build_resume_studio_draft(resolved_root, candidate_id)
    except ResumeStudioError as exc:
        raise InterviewPrepError(str(exc)) from exc

    candidate_name = _extract_candidate_name(resolved_root, draft)
    company = _clean_plain(draft.target_company) or "Target Employer"
    role_title = _clean_plain(draft.target_title) or "Target Role"
    location = _clean_plain(draft.target_location) or "Unspecified"

    # 1. Verified strengths strictly from evidence_found requirements, with the
    #    qualification cautions kept beside each one.
    strength_order: list[str] = []
    strength_parts: dict[str, dict[str, Any]] = {}
    for req in draft.assessment.requirements:
        if req.evidence_state != "evidence_found" or not req.evidence_anchors:
            continue
        cap_id = req.capability_ids[0] if req.capability_ids else ""
        label = _clean_plain(
            req.capability_labels[0] if req.capability_labels else req.statement
        )
        dedupe_key = cap_id or label.casefold()
        cautions = [_clean_plain(c) for c in req.cautions if _clean_plain(c)]
        if dedupe_key in strength_parts:
            strength_parts[dedupe_key]["cautions"].extend(cautions)
            continue
        strength_order.append(dedupe_key)
        strength_parts[dedupe_key] = {
            "capability_id": cap_id,
            "label": label,
            "anchors": req.evidence_anchors,
            "cautions": cautions,
        }
    strengths: list[PrepStrength] = []
    for key in strength_order:
        part = strength_parts[key]
        anchor_text = _clean_anchor_summary(part["anchors"][0])
        strengths.append(
            PrepStrength(
                capability_id=part["capability_id"],
                label=part["label"],
                evidence_anchors=part["anchors"],
                talking_point=f"Grounded in: {anchor_text}.",
                cautions=tuple(dict.fromkeys(part["cautions"])),
            )
        )

    # Fallback: master-resume core positioning, kept apart from matched strengths
    # because it was not mapped to any requirement in this posting.
    warnings = list(draft.warnings)
    core_positioning: list[str] = []
    if not strengths and draft.core_bullets:
        warnings.append(
            "No extracted posting requirements mapped directly to evidence_found capabilities; "
            "showing approved master-resume core positioning instead (not matched to this posting)."
        )
        for entry in draft.core_bullets[:2]:
            text = _clean_plain(entry.text)
            if text and text not in core_positioning:
                core_positioning.append(text)

    # 2. Gaps / unverified requirements to prepare for honestly (never claim!).
    gaps: list[str] = []
    gap_statements: list[str] = []
    for item in draft.unsupported_requirements:
        cleaned_item = _clean_plain(item)
        if cleaned_item:
            gap_statements.append(cleaned_item)
            gaps.append(
                f"Prepare an honest scope/ramp-up answer (do not overclaim): {cleaned_item}"
            )

    # 3a. Questions the interviewer is likely to ask, from the posting's matched
    #     and unmatched requirements.
    likely: list[str] = [f"Why are you interested in the {role_title} role at {company}?"]
    for strength in strengths[:4]:
        likely.append(f"Walk me through a time you used {strength.label}. What was the outcome?")
    for statement in gap_statements[:3]:
        likely.append(f"The role lists: {statement} How would you approach this?")

    # 3b. Questions for the candidate to ask the interviewer.
    questions: list[str] = [
        f"What are the top technical outcomes expected in the first 90 days for the {role_title} role?",
        "How will success in this role be measured after the first year?",
        _work_model_question(location, draft.assessment.location_work_model),
    ]

    # 3c. The candidate's own pre-interview checks (from the opportunity assessment).
    checks: list[str] = []
    for q in draft.assessment.questions:
        cleaned_q = _clean_plain(q)
        if cleaned_q and cleaned_q not in checks:
            checks.append(cleaned_q)

    # 4. Pay talking points.
    pay_points = _build_pay_talking_points(resolved_root, draft)

    # 5. Short copy-only outreach note. It asks; it never implies a referral exists.
    shown_labels = list(dict.fromkeys(s.label for s in strengths[:3] if s.label))
    if shown_labels:
        background_line = f"My resume includes experience with {', '.join(shown_labels)}."
    else:
        background_line = ""
    safe_ref_role = _sanitize_referral_field(role_title) or "Target Role"
    safe_ref_company = _sanitize_referral_field(company) or "Target Employer"
    referral_note = " ".join(
        part
        for part in (
            f"Hi [Name], I am interested in the {safe_ref_role} opening at {safe_ref_company} "
            "and would value any context you can share about the team.",
            background_line,
            "If you think I could be a fit, I would be grateful to know whether a referral "
            "would be appropriate. I am happy to share my resume.",
            f"Thanks, {candidate_name}.",
        )
        if part
    )

    return InterviewPrepBrief(
        candidate_id=draft.candidate_id,
        suggested_slug=_build_prep_slug(draft.suggested_slug),
        candidate_name=candidate_name,
        company=company,
        role_title=role_title,
        location=location,
        primary_angle=_clean_plain(draft.primary_angle),
        matched_strengths=tuple(strengths),
        core_positioning=tuple(core_positioning),
        gaps_to_prepare=tuple(gaps),
        likely_interviewer_questions=tuple(dict.fromkeys(likely)),
        questions_to_ask=tuple(questions),
        checks_before_interview=tuple(checks),
        pay_talking_points=pay_points,
        referral_note=referral_note,
        warnings=tuple(dict.fromkeys(warnings)),
        master_resume_sha256=draft.master_resume_sha256,
    )


def _work_model_question(location: str, location_work_model: str) -> str:
    """Ask about the work model without assuming an office for remote roles."""
    combined = f"{location} {location_work_model}"
    if _REMOTE_RE.search(location) or (
        _REMOTE_RE.search(combined) and not _HYBRID_RE.search(combined)
    ):
        return (
            "How does the team collaborate remotely, and are there any travel, time-zone, "
            "or occasional on-site expectations?"
        )
    if _HYBRID_RE.search(combined):
        return f"How does the team handle collaboration and in-office expectations for {location}?"
    return f"What are the on-site, hybrid, or remote expectations for this role in {location}?"


def render_interview_prep_markdown(brief: InterviewPrepBrief) -> str:
    """Deterministically serialize an InterviewPrepBrief into copy-only Markdown."""
    safe_title = escape_markdown_inline(brief.role_title)
    safe_company = escape_markdown_inline(brief.company)
    safe_location = escape_markdown_inline(brief.location)
    safe_angle = escape_markdown_inline(brief.primary_angle)

    lines: list[str] = [
        f"# Interview Prep & Outreach Brief — {safe_title} ({safe_company})",
        "",
        "> **COPY-ONLY LOCAL BRIEF:** Generated offline from verified workspace evidence.",
        "> Nothing is ever emailed or sent automatically. Review every detail before use.",
        "",
        f"- **Candidate ID:** `{escape_markdown_inline(brief.candidate_id)}`",
        f"- **Location:** {safe_location}",
        f"- **Primary Angle:** {safe_angle}",
        "",
        "## Matched Verified Strengths",
        "",
    ]
    if brief.matched_strengths:
        for strength in brief.matched_strengths:
            lines.append(f"- **{escape_markdown_inline(strength.label)}:** {escape_markdown_inline(strength.talking_point)}")
            for anchor in strength.evidence_anchors[:2]:
                lines.append(f"  - *Source anchor:* {escape_markdown_inline(anchor)}")
            for caution in strength.cautions:
                lines.append(f"  - *Caution:* {escape_markdown_inline(caution)}")
    else:
        lines.append("- None of this posting's extracted requirements matched verified evidence.")

    if brief.core_positioning:
        lines.extend(["", "## Core Positioning from Master Resume (Not Matched to This Posting)", ""])
        for text in brief.core_positioning:
            lines.append(f"- {escape_markdown_inline(text)}")

    lines.extend(["", "## Gaps & Unverified Requirements to Prepare For", ""])
    if brief.gaps_to_prepare:
        for gap in brief.gaps_to_prepare:
            lines.append(f"- {escape_markdown_inline(gap)}")
    else:
        lines.append("- No unresolved required gaps were extracted; verify full posting details manually.")

    lines.extend(["", "## Questions the Interviewer May Ask", ""])
    for question in brief.likely_interviewer_questions:
        lines.append(f"- {escape_markdown_inline(question)}")

    lines.extend(["", "## Questions to Ask the Interviewer", ""])
    for question in brief.questions_to_ask:
        lines.append(f"- {escape_markdown_inline(question)}")

    if brief.checks_before_interview:
        lines.extend(["", "## Before the Interview, Verify", ""])
        for check in brief.checks_before_interview:
            lines.append(f"- {escape_markdown_inline(check)}")

    lines.extend(["", "## Pay Talking Points", ""])
    for point in brief.pay_talking_points:
        lines.append(f"- {escape_markdown_inline(point)}")

    backtick_runs = [len(m.group(0)) for m in re.finditer(r"`+", brief.referral_note)]
    fence = "`" * max(3, (max(backtick_runs) + 1) if backtick_runs else 3)
    lines.extend(
        [
            "",
            "## Short Outreach Note (Copy-Only — Never Sent Automatically)",
            "",
            f"{fence}text",
            brief.referral_note,
            fence,
            "",
        ]
    )
    if brief.warnings:
        lines.extend(["## Review Notes", ""])
        for warning in brief.warnings:
            lines.append(f"- {escape_markdown_inline(warning)}")
        lines.append("")
    return "\n".join(lines)


def save_interview_prep_brief(
    root: Path,
    brief: InterviewPrepBrief,
    *,
    confirmed: bool = False,
    slug: str = "",
) -> Path:
    """Atomically write the copy-only Markdown brief after explicit confirmation."""
    if confirmed is not True:
        raise InterviewPrepError(
            "Explicit confirmation (confirmed=True) is required before writing an interview prep brief."
        )
    resolved_root = Path(root).expanduser().resolve()
    try:
        safe_slug = validate_safe_slug(slug) if slug else validate_safe_slug(brief.suggested_slug)
    except ResumeStudioError as exc:
        raise InterviewPrepError(str(exc)) from exc
    if not safe_slug.startswith(INTERVIEW_PREP_SLUG_PREFIX):
        # Resume Studio and Cover Letter Studio write <slug>.md in the same
        # folder; the prefix keeps a brief from replacing their drafts.
        raise InterviewPrepError(
            f"Interview prep slugs must start with '{INTERVIEW_PREP_SLUG_PREFIX}' so they cannot "
            "replace a tailored resume or cover letter draft."
        )

    stem_upper = safe_slug.split(".")[0].upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES:
        raise InterviewPrepError(f"Refusing to write Windows reserved filename: {safe_slug}")

    resumes_dir = resolved_root / "resumes"
    tailored_dir = resumes_dir / "tailored"
    for ancestor in (resumes_dir, tailored_dir):
        if ancestor.exists() and ancestor.is_symlink():
            raise InterviewPrepError(f"Refusing to write beneath symlinked directory: {ancestor}")
    tailored_dir.mkdir(parents=True, exist_ok=True)

    target = tailored_dir / f"{safe_slug}.md"
    if target.is_symlink():
        raise InterviewPrepError(f"Refusing to overwrite symlink: {target}")
    manifest_path = tailored_dir / f"{safe_slug}.manifest.json"
    if manifest_path.exists() or manifest_path.is_symlink():
        # This tool writes no manifest, so a manifest beside the target means the
        # Markdown belongs to another tool (for example Resume Studio).
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InterviewPrepError(
                f"Refusing to replace {target.name}: {manifest_path.name} is not readable."
            ) from exc
        if not isinstance(existing, dict) or existing.get("artifact_type") != INTERVIEW_PREP_ARTIFACT_TYPE:
            raise InterviewPrepError(
                f"Refusing to replace {target.name}: {manifest_path.name} shows it belongs to "
                "another tool. Choose another slug."
            )

    rendered = render_interview_prep_markdown(brief).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".prep_brief_", suffix=".tmp", dir=str(tailored_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return target
