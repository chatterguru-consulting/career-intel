"""Tests for deterministic Interview Prep & Copy-Only Referral Briefs (Slice E5.4)."""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

import career_intel.interview_prep as interview_prep_module
from career_intel.discovery import DiscoveryCandidate, save_candidate
from career_intel.interview_prep import (
    InterviewPrepError,
    build_interview_prep_brief,
    escape_markdown_inline,
    render_interview_prep_markdown,
    save_interview_prep_brief,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SOFTWARE_STARTER = REPO_ROOT / "examples" / "starter_packs" / "software_data"


def _seed_workspace(dest_root: Path, candidate: DiscoveryCandidate) -> None:
    for rel in (
        Path("resumes/source/MASTER_RESUME.md"),
        Path("config/resume_angles.yaml"),
        Path("config/qualification_evidence.yaml"),
        Path("config/scoring.yaml"),
    ):
        src = SOFTWARE_STARTER / rel
        if src.exists():
            dst = dest_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    (dest_root / "resumes" / "tailored").mkdir(parents=True, exist_ok=True)
    dest_dir = dest_root / "data" / "discovery" / "accepted"
    dest_dir.mkdir(parents=True, exist_ok=True)
    save_candidate(candidate, dest_dir / f"{candidate.candidate_id}.json")


def _sample_candidate(
    *,
    title="Staff Data Platform Engineer",
    company="Cedar Cloud",
    comp="",
    location="Remote (US)",
    work_model="Remote",
    content=None,
) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id="cand-prep-001",
        source_external_id="prep-ext-001",
        source_name="Cedar Cloud",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        canonical_source_url="https://boards.greenhouse.io/cedarcloud/jobs/1001",
        title=title,
        company=company,
        location=location,
        work_model=work_model,
        compensation_text=comp,
        opportunity_type="W-2 job",
        public_content=content
        or (
            "Required Qualifications:\n"
            "- Python distributed backend services and API design.\n"
            "- Kafka streaming data platforms and PostgreSQL schemas.\n"
            "- Mainframe COBOL banking ledger administration.\n"
        ),
        public_content_available=True,
        short_excerpt="Distributed Python and Kafka role.",
        discovery_status="accepted",
        conflict_review_status="clear",
    )


def test_deterministic_brief_grounds_strengths_gaps_pay_and_copy_only_referral(tmp_path):
    cand = _sample_candidate(comp="$210,000 - $245,000")
    _seed_workspace(tmp_path, cand)

    first = build_interview_prep_brief(tmp_path, cand.candidate_id)
    second = build_interview_prep_brief(tmp_path, cand.candidate_id)
    assert first == second
    assert render_interview_prep_markdown(first) == render_interview_prep_markdown(second)

    assert first.candidate_name == "Devon Park"
    assert len(first.matched_strengths) >= 2
    assert all(s.evidence_anchors for s in first.matched_strengths)

    # Unverified COBOL requirement appears ONLY in gaps_to_prepare, never in matched strengths or referral note.
    assert any("cobol" in g.casefold() for g in first.gaps_to_prepare)
    assert "cobol" not in first.referral_note.casefold()
    assert "Devon Park" in first.referral_note
    assert len(first.questions_to_ask) >= 1
    assert any("$210,000" in p for p in first.pay_talking_points)

    md = render_interview_prep_markdown(first)
    assert "COPY-ONLY LOCAL BRIEF" in md
    assert "Never Sent Automatically" in md
    assert first.to_dict()["copy_only"] is True


def test_markdown_escaping_neutralizes_untrusted_posting_injection_and_unposted_pay(tmp_path):
    malicious_title = "Engineer [click](https://evil.example) <script>alert(1)</script>\n## Injected"
    malicious_company = "Acme *Bold* `code` | Pipe"
    cand = _sample_candidate(title=malicious_title, company=malicious_company, comp="")
    _seed_workspace(tmp_path, cand)

    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    md = render_interview_prep_markdown(brief)

    # No raw HTML tag, raw Markdown link, or injected heading can appear in the rendered Markdown.
    assert "<script>" not in md
    assert "[click](https://evil.example)" not in md
    assert "\n## Injected" not in md
    assert escape_markdown_inline("<img src=x>") == "\\<img src=x\\>"

    # Unposted pay is never estimated.
    assert any("never estimated" in p.casefold() for p in brief.pay_talking_points)


def test_save_interview_prep_brief_requires_confirmation_and_rejects_reserved_slug(tmp_path):
    cand = _sample_candidate()
    _seed_workspace(tmp_path, cand)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    tailored_dir = tmp_path / "resumes" / "tailored"

    with pytest.raises(InterviewPrepError, match="Explicit confirmation"):
        save_interview_prep_brief(tmp_path, brief, confirmed=False)
    assert list(tailored_dir.iterdir()) == []

    with pytest.raises(InterviewPrepError):
        save_interview_prep_brief(tmp_path, brief, confirmed=True, slug="nul")
    assert list(tailored_dir.iterdir()) == []

    saved_path = save_interview_prep_brief(tmp_path, brief, confirmed=True)
    assert saved_path.is_file()
    assert "Interview Prep & Outreach Brief" in saved_path.read_text(encoding="utf-8")


def _section(md: str, heading: str) -> str:
    start = md.index(f"## {heading}")
    rest = md[start + 3 :]
    end = rest.find("\n## ")
    return rest if end < 0 else rest[:end]


def test_user_checks_are_not_presented_as_interviewer_questions(tmp_path):
    cand = _sample_candidate()
    _seed_workspace(tmp_path, cand)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    md = render_interview_prep_markdown(brief)

    assert brief.checks_before_interview
    assert not set(brief.checks_before_interview) & set(brief.questions_to_ask)
    asked = _section(md, "Questions to Ask the Interviewer")
    checks = _section(md, "Before the Interview, Verify")
    assert "cobol" not in asked.casefold()
    assert "clearance" not in asked.casefold()
    assert "Verify whether a clearance is required." in checks
    assert brief.likely_interviewer_questions
    assert "Questions the Interviewer May Ask" in md


def test_fallback_core_positioning_is_not_labelled_matched_and_note_is_neutral(tmp_path):
    cand = _sample_candidate(
        content="Required Qualifications:\n- Mainframe COBOL banking ledger administration.\n"
    )
    _seed_workspace(tmp_path, cand)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    md = render_interview_prep_markdown(brief)

    assert brief.matched_strengths == ()
    assert brief.core_positioning
    matched = _section(md, "Matched Verified Strengths")
    for text in brief.core_positioning:
        assert escape_markdown_inline(text) not in matched
    assert "Not Matched to This Posting" in md
    assert len(set(brief.core_positioning)) == len(brief.core_positioning)

    note = brief.referral_note.casefold()
    assert "verified" not in note
    assert "maps closely" not in note
    assert "whether a referral would be appropriate" in note
    assert "Short Outreach Note" in md


def test_strength_labels_are_not_repeated_and_cautions_sit_beside_strengths(tmp_path):
    cand = _sample_candidate()
    _seed_workspace(tmp_path, cand)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    md = render_interview_prep_markdown(brief)

    for strength in brief.matched_strengths:
        assert not strength.talking_point.startswith(strength.label)
        assert strength.cautions
    matched = _section(md, "Matched Verified Strengths")
    assert "*Caution:* Verify exact throughput scale" in matched


def test_cautions_from_duplicate_capability_requirements_are_merged(tmp_path, monkeypatch):
    cand = _sample_candidate()
    _seed_workspace(tmp_path, cand)
    real_build = interview_prep_module.build_resume_studio_draft

    def fake_build(root, candidate_id):
        draft = real_build(root, candidate_id)
        reqs = list(draft.assessment.requirements)
        first = next(r for r in reqs if r.evidence_state == "evidence_found")
        reqs.append(dataclasses.replace(first, statement="Second mention", cautions=("Extra caution.",)))
        assessment = dataclasses.replace(draft.assessment, requirements=tuple(reqs))
        return dataclasses.replace(draft, assessment=assessment)

    monkeypatch.setattr(interview_prep_module, "build_resume_studio_draft", fake_build)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    labels = [s.label for s in brief.matched_strengths]
    assert len(labels) == len(set(labels))
    assert any("Extra caution." in s.cautions for s in brief.matched_strengths)


def test_save_requires_prefix_and_refuses_files_owned_by_another_tool(tmp_path):
    cand = _sample_candidate()
    _seed_workspace(tmp_path, cand)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    tailored_dir = tmp_path / "resumes" / "tailored"
    assert brief.suggested_slug.startswith("interview-prep-")

    with pytest.raises(InterviewPrepError, match="interview-prep-"):
        save_interview_prep_brief(tmp_path, brief, confirmed=True, slug="staff-data-resume")
    assert list(tailored_dir.iterdir()) == []

    slug = "interview-prep-shared"
    resume_md = tailored_dir / f"{slug}.md"
    resume_md.write_text("resume draft", encoding="utf-8")
    (tailored_dir / f"{slug}.manifest.json").write_text(
        json.dumps({"artifact_type": "tailored_resume"}), encoding="utf-8"
    )
    with pytest.raises(InterviewPrepError, match="another tool"):
        save_interview_prep_brief(tmp_path, brief, confirmed=True, slug=slug)
    assert resume_md.read_text(encoding="utf-8") == "resume draft"

    (tailored_dir / f"{slug}.manifest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(InterviewPrepError, match="not readable"):
        save_interview_prep_brief(tmp_path, brief, confirmed=True, slug=slug)
    assert resume_md.read_text(encoding="utf-8") == "resume draft"


def test_remote_role_avoids_office_wording_and_pay_digits_do_not_drop_questions(tmp_path):
    cand = _sample_candidate(comp="$190,000 - $290,000")
    _seed_workspace(tmp_path, cand)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    joined = " ".join(brief.questions_to_ask).casefold()
    assert "in-office" not in joined
    assert "remote" in joined
    assert any("first 90 days" in q for q in brief.questions_to_ask)


def test_hybrid_role_asks_about_in_office_expectations(tmp_path):
    cand = _sample_candidate(location="Springfield, Example State", work_model="Hybrid")
    _seed_workspace(tmp_path, cand)
    brief = build_interview_prep_brief(tmp_path, cand.candidate_id)
    assert any("in-office expectations" in q for q in brief.questions_to_ask)
