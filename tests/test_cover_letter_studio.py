"""Tests for evidence-grounded Cover Letter Studio (Slice E5.1)."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from career_intel.cover_letter_studio import (
    CoverLetterParagraph,
    CoverLetterStudioError,
    build_cover_letter_docx_bytes,
    build_cover_letter_draft,
    build_cover_letter_manifest,
    inspect_cover_letter_docx,
    render_cover_letter_markdown,
    save_cover_letter_package,
)
from career_intel.discovery import DiscoveryCandidate, save_candidate

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"
SOFTWARE_STARTER = REPO_ROOT / "examples" / "starter_packs" / "software_data"


def _seed_workspace_from(source_root: Path, dest_root: Path, candidate: DiscoveryCandidate) -> None:
    for rel in (
        Path("resumes/source/MASTER_RESUME.md"),
        Path("config/resume_angles.yaml"),
        Path("config/qualification_evidence.yaml"),
        Path("config/scoring.yaml"),
    ):
        src = source_root / rel
        if src.exists():
            dst = dest_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    if (source_root / "profile.yaml").exists():
        shutil.copy2(source_root / "profile.yaml", dest_root / "profile.yaml")
    (dest_root / "resumes" / "tailored").mkdir(parents=True, exist_ok=True)

    folder = "inbox" if candidate.discovery_status in {"new", "needs_review"} else candidate.discovery_status
    dest_dir = dest_root / "data" / "discovery" / folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    save_candidate(candidate, dest_dir / f"{candidate.candidate_id}.json")


def _radar_candidate() -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id="cand-demo-cover-001",
        source_external_id="demo-ext-001",
        source_name="Example Aerospace",
        source_type="public_career_page",
        source_policy="approved_public_page",
        canonical_source_url="https://careers.example.com/jobs/demo-cover-001",
        title="Principal AESA Radar Systems Engineer",
        company="Apex Sensor Systems",
        location="Oakridge, Stateville",
        work_model="Hybrid",
        compensation_text="$230,000 - $260,000",
        opportunity_type="W-2 job",
        public_content=(
            "Required Qualifications:\n"
            "- Radar algorithms, AESA phased-array beam steering, and G/T performance analysis.\n"
            "- MATLAB and Python simulation tooling.\n"
            "- Quantum cryogenics fabrication facility management.\n"
            "Preferred Qualifications:\n"
            "- HFSS electromagnetic simulation output analysis.\n"
        ),
        public_content_available=True,
        short_excerpt="Radar and AESA phased-array role.",
        discovery_status="accepted",
        conflict_review_status="clear",
    )


def _software_candidate() -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id="cand-sw-cover-001",
        source_external_id="sw-ext-001",
        source_name="Cedar Cloud",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        canonical_source_url="https://boards.greenhouse.io/cedarcloud/jobs/1001",
        title="Staff Data Platform Engineer",
        company="Cedar Cloud",
        location="Remote (US)",
        work_model="Remote",
        compensation_text="$210,000 - $240,000",
        opportunity_type="W-2 job",
        public_content=(
            "Required Qualifications:\n"
            "- Python distributed backend services and API design.\n"
            "- Kafka streaming data platforms and PostgreSQL schemas.\n"
            "- Mainframe COBOL banking ledger administration.\n"
        ),
        public_content_available=True,
        short_excerpt="Distributed Python and Kafka data platform role.",
        discovery_status="accepted",
        conflict_review_status="clear",
    )


def test_cover_letter_grounds_every_paragraph_and_excludes_unverified_requirements(tmp_path):
    cand = _radar_candidate()
    _seed_workspace_from(DEMO_WORKSPACE, tmp_path, cand)
    master_path = tmp_path / "resumes" / "source" / "MASTER_RESUME.md"
    master_before = master_path.read_bytes()

    fixed_date = date(2026, 6, 15)
    first = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=fixed_date)
    second = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=fixed_date)
    assert first == second
    assert first.candidate_name == "Jordan Alvarez"
    assert first.date_label == "June 15, 2026"
    assert len(first.paragraphs) >= 3
    assert first.verified_capability_ids

    # Every body paragraph must have explicit non-empty evidence anchors.
    manifest = build_cover_letter_manifest(first)
    assert manifest["artifact_type"] == "cover_letter"
    assert len(manifest["paragraphs"]) == len(first.paragraphs)
    for para_entry in manifest["paragraphs"]:
        assert para_entry["evidence_anchors"]

    # Unverified required qualification ("Quantum cryogenics...") must NEVER appear in letter body,
    # and MUST appear in unresolved_required_items / human review checklist.
    letter_body = "\n".join(p.text for p in first.paragraphs)
    assert "cryogenics" not in letter_body.casefold()
    assert any("cryogenics" in item.casefold() for item in first.unresolved_required_items)

    md = render_cover_letter_markdown(first)
    assert "HUMAN REVIEW REQUIRED" in md
    assert "Jordan Alvarez" in md
    assert "cryogenics" in md.split("## Human Review & Unverified Requirements Checklist", 1)[1].casefold()

    # Master resume untouched.
    assert master_path.read_bytes() == master_before


def test_cover_letter_works_with_software_starter_pack_and_deterministic_docx(tmp_path):
    cand = _software_candidate()
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)

    fixed_date = date(2026, 6, 15)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=fixed_date)
    assert draft.candidate_name == "Devon Park"
    assert "backend_distributed_systems" in draft.verified_capability_ids
    assert "data_platforms_sql" in draft.verified_capability_ids

    # Unverified COBOL requirement must stay out of letter body and DOCX.
    body_text = "\n".join(p.text for p in draft.paragraphs)
    assert "cobol" not in body_text.casefold()
    assert any("cobol" in item.casefold() for item in draft.unresolved_required_items)

    docx_a = build_cover_letter_docx_bytes(draft)
    docx_b = build_cover_letter_docx_bytes(draft)
    assert docx_a == docx_b
    inspection = inspect_cover_letter_docx(docx_a, expected_draft=draft)
    assert inspection["valid_ooxml"] is True
    assert inspection["paragraph_count"] >= len(draft.paragraphs) + 3


def test_save_requires_confirmation_and_rejects_reserved_slugs(tmp_path):
    cand = _software_candidate()
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    tailored_dir = tmp_path / "resumes" / "tailored"

    # Unconfirmed save writes ZERO files.
    with pytest.raises(CoverLetterStudioError, match="Explicit confirmation"):
        save_cover_letter_package(tmp_path, draft, confirmed=False)
    assert list(tailored_dir.iterdir()) == []

    # Windows reserved slug fails safely.
    with pytest.raises(CoverLetterStudioError):
        save_cover_letter_package(tmp_path, draft, confirmed=True, slug="con")
    assert list(tailored_dir.iterdir()) == []

    # Confirmed save writes Markdown + manifest + valid DOCX atomically.
    saved = save_cover_letter_package(tmp_path, draft, confirmed=True, include_docx=True)
    assert saved.markdown_path.is_file()
    assert saved.manifest_path.is_file()
    assert saved.docx_path is not None and saved.docx_path.is_file()
    assert saved.replaced_existing is False

    parsed_manifest = json.loads(saved.manifest_path.read_text(encoding="utf-8"))
    assert parsed_manifest["slug"] == saved.slug
    assert parsed_manifest["verified_capability_ids"] == list(draft.verified_capability_ids)

    inspection = inspect_cover_letter_docx(saved.docx_path.read_bytes(), expected_draft=draft)
    assert inspection["valid_ooxml"] is True


def test_cover_letter_paragraph_enforces_evidence_anchor_invariant():
    with pytest.raises(CoverLetterStudioError, match="evidence anchor"):
        CoverLetterParagraph(
            section="opening",
            text="Unsupported paragraph.",
            capability_ids=(),
            evidence_anchors=(),
        )


def test_xml_escaping_overwrite_and_unaccepted_candidate_rejection(tmp_path):
    cand = _software_candidate()
    cand.company = "Harbor & Pine <Cloud> Systems"
    cand.title = "Staff R&D Platform Engineer"
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)

    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    docx_bytes = build_cover_letter_docx_bytes(draft)
    inspection = inspect_cover_letter_docx(docx_bytes, expected_draft=draft)
    assert inspection["valid_ooxml"] is True

    first_save = save_cover_letter_package(
        tmp_path, draft, confirmed=True, include_docx=False
    )
    assert first_save.docx_path is None
    assert first_save.replaced_existing is False

    second_save = save_cover_letter_package(
        tmp_path, draft, confirmed=True, include_docx=True
    )
    assert second_save.replaced_existing is True
    assert second_save.docx_path is not None and second_save.docx_path.is_file()

    # Non-accepted (inbox) candidate must be rejected with CoverLetterStudioError.
    inbox_cand = _software_candidate()
    inbox_cand.candidate_id = "cand-inbox-only-001"
    inbox_cand.discovery_status = "new"
    inbox_dir = tmp_path / "data" / "discovery" / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    save_candidate(inbox_cand, inbox_dir / f"{inbox_cand.candidate_id}.json")
    with pytest.raises(CoverLetterStudioError):
        build_cover_letter_draft(tmp_path, inbox_cand.candidate_id)


def test_letter_cites_only_master_resume_lines_and_manifest_maps_claims_exactly(tmp_path):
    cand = _radar_candidate()
    _seed_workspace_from(DEMO_WORKSPACE, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    body = "\n".join(p.text for p in draft.paragraphs)

    # Catalog anchors are curated summaries ("... demo anchors"); only real
    # master-resume bullets may become letter sentences.
    assert "demo anchors" not in body
    assert "demo evidence" not in body
    assert "public-safe" not in body
    master = (tmp_path / "resumes" / "source" / "MASTER_RESUME.md").read_text(encoding="utf-8")

    by_section = {p.section: p for p in draft.paragraphs}
    alignment = by_section["verified_alignment"]
    assert alignment.capability_ids
    assert set(alignment.capability_ids) <= set(draft.verified_capability_ids)
    assert all(anchor.startswith("MASTER_RESUME:") for anchor in alignment.evidence_anchors)
    for anchor in alignment.evidence_anchors:
        assert anchor.split(" — ", 1)[1] in master
    # Every capability the paragraph claims is mentioned by a bullet it cites.
    from career_intel.qualification_evidence import _term_in_text, load_qualification_evidence_catalog

    catalog = load_qualification_evidence_catalog(tmp_path / "config" / "qualification_evidence.yaml")
    cited_text = " ".join(anchor.split(" — ", 1)[1] for anchor in alignment.evidence_anchors)
    for cap_id in alignment.capability_ids:
        assert any(_term_in_text(t, cited_text) for t in catalog.capability(cap_id).match_terms), cap_id
        assert catalog.capability(cap_id).display_name in alignment.text
    # Only the paragraph that makes capability claims records capability ids.
    for section in ("opening", "experience_highlight", "closing"):
        assert by_section[section].capability_ids == ()
    # The closing anchor names the sign-off source without contact details.
    assert "@" not in by_section["closing"].evidence_anchors[0]


def test_save_rechecks_that_the_role_is_still_accepted(tmp_path):
    cand = _software_candidate()
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))

    (tmp_path / "data" / "discovery" / "accepted" / f"{cand.candidate_id}.json").unlink()
    cand.discovery_status = "rejected"
    rejected_dir = tmp_path / "data" / "discovery" / "rejected"
    rejected_dir.mkdir(parents=True, exist_ok=True)
    save_candidate(cand, rejected_dir / f"{cand.candidate_id}.json")

    with pytest.raises(CoverLetterStudioError):
        save_cover_letter_package(tmp_path, draft, confirmed=True)
    assert list((tmp_path / "resumes" / "tailored").iterdir()) == []


def test_docx_drops_characters_xml_cannot_carry(tmp_path):
    cand = _software_candidate()
    cand.company = "Harbor\x0bPine\x00 Systems"
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    inspection = inspect_cover_letter_docx(build_cover_letter_docx_bytes(draft))
    assert inspection["valid_ooxml"] is True


def test_failed_write_restores_the_previous_package(tmp_path, monkeypatch):
    import career_intel.cover_letter_studio as studio

    cand = _software_candidate()
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    saved = save_cover_letter_package(tmp_path, draft, confirmed=True, include_docx=True)
    before = {p: p.read_bytes() for p in (saved.markdown_path, saved.manifest_path, saved.docx_path)}

    newer = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 7, 1))
    real_write = studio._atomic_write_bytes

    def failing_write(path, data):
        if path.suffix == ".docx" and data != before[saved.docx_path]:
            raise OSError("disk full")
        real_write(path, data)

    monkeypatch.setattr(studio, "_atomic_write_bytes", failing_write)
    with pytest.raises(OSError, match="disk full"):
        save_cover_letter_package(tmp_path, newer, confirmed=True, include_docx=True)
    for path, data in before.items():
        assert path.read_bytes() == data


def _second_role(cand: DiscoveryCandidate, candidate_id: str, title: str) -> DiscoveryCandidate:
    other = DiscoveryCandidate(**{**cand.__dict__})
    other.candidate_id = candidate_id
    other.source_external_id = candidate_id
    other.canonical_source_url = f"https://careers.example.com/jobs/{candidate_id}"
    other.title = title
    return other


def test_two_roles_with_long_similar_titles_never_share_files(tmp_path):
    long_title = "Senior Principal Staff Software Engineer Distributed Data Platform Reliability"
    first = _second_role(_software_candidate(), "cand-aaaa-0001", long_title + " I")
    second = _second_role(_software_candidate(), "cand-bbbb-0002", long_title + " II")
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, first)
    save_candidate(second, tmp_path / "data" / "discovery" / "accepted" / f"{second.candidate_id}.json")

    draft_a = build_cover_letter_draft(tmp_path, first.candidate_id, generated_date=date(2026, 6, 15))
    draft_b = build_cover_letter_draft(tmp_path, second.candidate_id, generated_date=date(2026, 6, 15))
    assert draft_a.suggested_slug != draft_b.suggested_slug
    assert len(draft_a.suggested_slug) <= 80

    save_cover_letter_package(tmp_path, draft_a, confirmed=True)
    # Forcing B onto A's slug is refused rather than silently replacing A.
    with pytest.raises(CoverLetterStudioError, match="different role"):
        save_cover_letter_package(tmp_path, draft_b, confirmed=True, slug=draft_a.suggested_slug)
    manifest = json.loads((tmp_path / "resumes" / "tailored" / f"{draft_a.suggested_slug}.manifest.json").read_text(encoding="utf-8"))
    assert manifest["candidate_id"] == first.candidate_id


def test_cover_letter_cannot_take_a_resume_draft_name(tmp_path):
    cand = _software_candidate()
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    with pytest.raises(CoverLetterStudioError, match="must start with 'cover-letter-'"):
        save_cover_letter_package(tmp_path, draft, confirmed=True, slug="cedar_cloud_staff_engineer")
    assert list((tmp_path / "resumes" / "tailored").iterdir()) == []


def test_saving_without_docx_removes_an_older_docx(tmp_path):
    cand = _software_candidate()
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    first = save_cover_letter_package(tmp_path, draft, confirmed=True, include_docx=True)
    assert first.docx_path is not None and first.docx_path.exists()
    second = save_cover_letter_package(tmp_path, draft, confirmed=True, include_docx=False)
    assert second.replaced_existing is True
    assert not first.docx_path.exists()


def test_xml_invalid_characters_do_not_break_the_save(tmp_path):
    cand = _software_candidate()
    cand.company = "R&D <Labs> \x01Co"
    _seed_workspace_from(SOFTWARE_STARTER, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    assert "\x01" not in render_cover_letter_markdown(draft)
    saved = save_cover_letter_package(tmp_path, draft, confirmed=True, include_docx=True)
    assert inspect_cover_letter_docx(saved.docx_path.read_bytes(), expected_draft=draft)["valid_ooxml"]


def test_carriage_returns_do_not_break_the_save_and_cited_line_is_exact(tmp_path):
    cand = _radar_candidate()
    cand.company = "R&D\rLabs"
    _seed_workspace_from(DEMO_WORKSPACE, tmp_path, cand)
    draft = build_cover_letter_draft(tmp_path, cand.candidate_id, generated_date=date(2026, 6, 15))
    saved = save_cover_letter_package(tmp_path, draft, confirmed=True, include_docx=True)
    assert inspect_cover_letter_docx(saved.docx_path.read_bytes(), expected_draft=draft)["valid_ooxml"]

    cited = [cap for p in draft.paragraphs for cap in p.capability_ids]
    md = render_cover_letter_markdown(draft)
    cited_line = next(line for line in md.splitlines() if line.startswith("- **Verified Capabilities Cited:**"))
    for cap in draft.verified_capability_ids:
        assert (cap in cited_line) == (cap in cited)
    manifest = json.loads(saved.manifest_path.read_text(encoding="utf-8"))
    assert manifest["cited_capability_ids"] == list(dict.fromkeys(cited))
