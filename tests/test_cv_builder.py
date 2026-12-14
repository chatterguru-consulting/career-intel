"""Tests for full multi-page CV builder (Slice E5.2)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from career_intel.cv_builder import (
    CVBuilderError,
    build_cv_docx_bytes,
    build_cv_manifest,
    build_full_cv_draft,
    inspect_cv_docx,
    render_cv_markdown,
    save_cv_package,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"


def _seed_cv_workspace(tmp_path: Path) -> Path:
    src_dir = tmp_path / "resumes" / "source"
    src_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DEMO_WORKSPACE / "resumes" / "source" / "MASTER_RESUME.md", src_dir / "MASTER_RESUME.md")
    (src_dir / "CV_SECTIONS.yaml").write_text(
        "\n".join(
            [
                'schema_version: "1"',
                "publications:",
                '  - "Alvarez, J. (2024). Phased-Array Calibration Methods in Synthetic Testbeds. IEEE Synthetic Transactions."',
                '  - "Alvarez, J. (2022). LEO Ground Data Screening Architectures. Aerospace Systems Symposium."',
                "presentations:",
                '  - "Keynote: Model-Based Systems Engineering for Multidisciplinary Sensor Teams (2025)."',
                "patents:",
                '  - "US-DEMO-1001: Adaptive Beam-Steering Calibration Harness (2023)."',
                "grants:",
                '  - "Co-PI, Synthetic Radar Modeling Innovation Grant #DEMO-42 (2021-2023)."',
                "teaching:",
                '  - "Guest Lecturer, Graduate Radar Signal Processing, State Polytechnic University (2023-2025)."',
                "advisory:",
                '  - "Technical Program Committee Member, Annual Sensor Systems Conference (2024-Present)."',
                "honors:",
                '  - "Engineering Excellence Award, Apex Sensor Systems (2025)."',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return tmp_path


def test_full_cv_preserves_every_section_order_and_produces_clean_multipage_docx(tmp_path):
    root = _seed_cv_workspace(tmp_path)
    custom_order = (
        "summary",
        "publications",
        "patents",
        "grants",
        "teaching",
        "advisory",
        "experience",
        "education",
    )

    draft = build_full_cv_draft(root, section_order=custom_order)
    assert draft.candidate_name == "Jordan Alvarez"
    assert len(draft.experience) >= 3
    assert len(draft.publications) == 2
    assert len(draft.patents) == 1
    assert len(draft.grants) == 1
    assert len(draft.teaching) == 1
    assert len(draft.advisory) == 1
    assert len(draft.honors) == 1

    # Custom section order is preserved strictly.
    active = draft.active_sections()
    assert active.index("publications") < active.index("experience")
    assert active.index("patents") < active.index("grants") < active.index("teaching")

    md = render_cv_markdown(draft)
    assert "## Publications" in md
    assert "US-DEMO-1001" in md
    assert md.index("## Publications") < md.index("## Professional Experience")

    # DOCX is deterministic, has zero 2-page warnings, and preserves 100% of every entry.
    docx_a = build_cv_docx_bytes(draft)
    docx_b = build_cv_docx_bytes(draft)
    assert docx_a == docx_b
    inspection = inspect_cv_docx(docx_a, expected_draft=draft)
    assert inspection["valid_ooxml"] is True
    assert inspection["two_page_warnings"] == []
    assert inspection["section_headings"][1] == "PUBLICATIONS"

    manifest = build_cv_manifest(draft)
    assert manifest["two_page_limit_applied"] is False
    assert manifest["section_counts"]["publications"] == 2
    assert manifest["section_counts"]["experience"] == len(draft.experience)


def test_save_cv_package_requires_confirmation_and_validates_yaml_and_slugs(tmp_path):
    root = _seed_cv_workspace(tmp_path)
    draft = build_full_cv_draft(root)
    tailored_dir = root / "resumes" / "tailored"

    with pytest.raises(CVBuilderError, match="Explicit confirmation"):
        save_cv_package(root, draft, confirmed=False)
    assert not tailored_dir.exists() or list(tailored_dir.iterdir()) == []

    with pytest.raises(CVBuilderError):
        save_cv_package(root, draft, confirmed=True, slug="aux")

    saved = save_cv_package(root, draft, confirmed=True, include_docx=True)
    assert saved.markdown_path.is_file()
    assert saved.manifest_path.is_file()
    assert saved.docx_path is not None and saved.docx_path.is_file()
    assert json.loads(saved.manifest_path.read_text(encoding="utf-8"))["artifact_type"] == "full_cv"

    # Unknown section key in section_order fails cleanly.
    with pytest.raises(CVBuilderError, match="Unsupported CV section"):
        build_full_cv_draft(root, section_order=("summary", "made_up_section"))


# --- Review fixes: fictional fixture resume (no real resume content) -------

_FICTIONAL_MASTER = """# Devon Park - Fictional Master Resume

## Contact Information

### Default Personal Career / W-2 Profile

- Name: Devon Park
- Email: devon.park@example.com

## Executive / Professional Summary

Fictional systems engineer used only for automated tests.

Public-safe positioning themes:

- Builds imaginary widgets for test suites
- Leads pretend teams.

Human-review notes:

- SUMMARY-REVIEW-NOTE must not appear.

## Professional Experience

### Lead Widget Engineer - Example Widgets Inc, Exampleville

Source date range: 2020 - Present

Public-safe source-supported scope:

- Designed fictional widget calibration flows.
- Wrote widget tests with a bad\x0bchar\x01 inside.

Human-review notes:

- EXPERIENCE-REVIEW-NOTE must not appear.

Reusable widget language:

- Mentored fictional widget apprentices.

### Junior Widget Analyst - Sample Gadgets LLC, Sampletown

Source date range: 2016 - 2020

Human-review notes:

- ROLE-ONLY-REVIEW-NOTE must not appear.

## Publications / Presentations

Source-supported examples requiring human review before use:

- MASTER-PUB-NEEDS-REVIEW must not appear.

## Publications

Examples requiring human review before use:

- LABELLED-PUB-REVIEW must not appear.

Approved list:

- Park, D. (2021). Unlabelled Widget Paper. Example Journal.

## Education

Source-supported education:

- Bachelor of Science in Widgetry, Example State University, 2015.

Human-review notes:

- EDUCATION-REVIEW-NOTE must not appear.
"""

_FICTIONAL_YAML = """schema_version: "1"
publications:
  - "Park, D. (2023). Synthetic Widget Methods. Example Proceedings."
presentations:
  - "Talk: Widgets at Scale (2024)."
"""


def _seed_fictional_workspace(tmp_path: Path, *, with_yaml: bool = True) -> Path:
    src_dir = tmp_path / "resumes" / "source"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "MASTER_RESUME.md").write_text(_FICTIONAL_MASTER, encoding="utf-8")
    if with_yaml:
        (src_dir / "CV_SECTIONS.yaml").write_text(_FICTIONAL_YAML, encoding="utf-8")
    return tmp_path


def _all_draft_text(draft) -> str:
    parts = [draft.summary, *draft.warnings]
    for role in draft.experience:
        parts.extend([role.heading, role.date_range, *role.bullets])
    for key in ("education", "publications", "presentations", "skills", "honors"):
        parts.extend(draft.section_items(key))
    return "\n".join(parts)


def test_human_review_blocks_are_skipped_in_every_section(tmp_path):
    draft = build_full_cv_draft(_seed_fictional_workspace(tmp_path))
    text = _all_draft_text(draft)
    for marker in (
        "SUMMARY-REVIEW-NOTE",
        "EXPERIENCE-REVIEW-NOTE",
        "ROLE-ONLY-REVIEW-NOTE",
        "EDUCATION-REVIEW-NOTE",
    ):
        assert marker not in text
    assert draft.education == ("Bachelor of Science in Widgetry, Example State University, 2015.",)
    # A non-review label after the review notes reopens normal parsing.
    assert "Mentored fictional widget apprentices." in draft.experience[0].bullets


def test_master_publications_presentations_section_is_excluded(tmp_path):
    draft = build_full_cv_draft(_seed_fictional_workspace(tmp_path))
    joined = "\n".join(draft.publications + draft.presentations)
    assert "MASTER-PUB-NEEDS-REVIEW" not in joined
    assert "LABELLED-PUB-REVIEW" not in joined
    assert draft.publications == (
        "Park, D. (2021). Unlabelled Widget Paper. Example Journal.",
        "Park, D. (2023). Synthetic Widget Methods. Example Proceedings.",
    )
    assert draft.presentations == ("Talk: Widgets at Scale (2024).",)


def test_summary_drops_labels_and_bullet_markers(tmp_path):
    draft = build_full_cv_draft(_seed_fictional_workspace(tmp_path))
    assert "positioning themes" not in draft.summary.casefold()
    assert "- " not in draft.summary
    assert draft.summary == (
        "Fictional systems engineer used only for automated tests. "
        "Builds imaginary widgets for test suites. Leads pretend teams."
    )


def test_role_with_date_but_no_bullets_is_kept_with_warning(tmp_path):
    draft = build_full_cv_draft(_seed_fictional_workspace(tmp_path))
    headings = [role.heading for role in draft.experience]
    assert "Junior Widget Analyst - Sample Gadgets LLC, Sampletown" in headings
    junior = draft.experience[headings.index("Junior Widget Analyst - Sample Gadgets LLC, Sampletown")]
    assert junior.date_range == "2016 - 2020"
    assert junior.bullets == ()
    assert any("Junior Widget Analyst" in warning for warning in draft.warnings)
    md = render_cv_markdown(draft)
    assert "### Junior Widget Analyst - Sample Gadgets LLC, Sampletown" in md
    inspect_cv_docx(build_cv_docx_bytes(draft), expected_draft=draft)
    assert build_cv_manifest(draft)["warnings"] == list(draft.warnings)


def test_manifest_records_source_for_every_entry(tmp_path):
    draft = build_full_cv_draft(_seed_fictional_workspace(tmp_path))
    entries = build_cv_manifest(draft)["entries"]
    by_text = {entry["text"]: entry for entry in entries}

    bullet = by_text["Designed fictional widget calibration flows."]
    assert bullet["source_file"] == "resumes/source/MASTER_RESUME.md"
    assert bullet["kind"] == "bullet"
    assert bullet["section"] == "experience"
    assert bullet["id"].startswith("master:experience:")
    assert "Lead Widget Engineer" in bullet["source_section"]

    yaml_pub = by_text["Park, D. (2023). Synthetic Widget Methods. Example Proceedings."]
    assert yaml_pub["id"] == "cv_sections:publications:001"
    assert yaml_pub["source_file"] == "resumes/source/CV_SECTIONS.yaml"

    master_pub = by_text["Park, D. (2021). Unlabelled Widget Paper. Example Journal."]
    assert master_pub["id"].startswith("master:publications:")

    edu = by_text["Bachelor of Science in Widgetry, Example State University, 2015."]
    assert edu["id"].startswith("master:education:")

    # Every emitted role, bullet and list item has exactly one record.
    assert len({entry["id"] for entry in entries}) == len(entries)
    expected = len(draft.experience) + sum(len(role.bullets) for role in draft.experience)
    expected += sum(len(draft.section_items(key)) for key in ("education", "publications", "presentations"))
    assert sum(1 for entry in entries if entry["section"] != "summary") == expected


def test_control_characters_do_not_break_docx(tmp_path):
    draft = build_full_cv_draft(_seed_fictional_workspace(tmp_path))
    text = _all_draft_text(draft) + render_cv_markdown(draft)
    assert not any(ord(ch) < 32 and ch not in "\n\t\r" for ch in text)
    assert "Wrote widget tests with a badchar inside." in draft.experience[0].bullets
    inspection = inspect_cv_docx(build_cv_docx_bytes(draft), expected_draft=draft)
    assert inspection["valid_ooxml"] is True


def test_save_requires_full_cv_prefix_and_refuses_foreign_manifest(tmp_path):
    root = _seed_fictional_workspace(tmp_path)
    draft = build_full_cv_draft(root)
    tailored = root / "resumes" / "tailored"

    with pytest.raises(CVBuilderError, match="full-cv-"):
        save_cv_package(root, draft, confirmed=True, slug="example-widgets-lead-engineer")
    assert not tailored.exists() or list(tailored.iterdir()) == []

    tailored.mkdir(parents=True, exist_ok=True)
    foreign_md = tailored / "full-cv-shared.md"
    foreign_manifest = tailored / "full-cv-shared.manifest.json"
    foreign_md.write_text("cover letter body\n", encoding="utf-8")
    foreign_manifest.write_text(json.dumps({"artifact_type": "cover_letter"}), encoding="utf-8")
    with pytest.raises(CVBuilderError, match="not a full CV manifest"):
        save_cv_package(root, draft, confirmed=True, slug="full-cv-shared")
    assert foreign_md.read_text(encoding="utf-8") == "cover letter body\n"
    assert json.loads(foreign_manifest.read_text(encoding="utf-8")) == {"artifact_type": "cover_letter"}

    # An earlier full CV under the same slug may be replaced.
    first = save_cv_package(root, draft, confirmed=True)
    second = save_cv_package(root, draft, confirmed=True)
    assert first.slug == second.slug and second.replaced_existing is True


def test_save_without_docx_removes_stale_docx(tmp_path):
    root = _seed_fictional_workspace(tmp_path)
    draft = build_full_cv_draft(root)
    first = save_cv_package(root, draft, confirmed=True, include_docx=True)
    assert first.docx_path is not None and first.docx_path.is_file()
    second = save_cv_package(root, draft, confirmed=True, include_docx=False)
    assert second.docx_path is None
    assert not first.docx_path.exists()


def test_save_rolls_back_on_partial_failure(tmp_path, monkeypatch):
    import career_intel.cv_builder as cv_builder

    root = _seed_fictional_workspace(tmp_path)
    draft = build_full_cv_draft(root)
    first = save_cv_package(root, draft, confirmed=True, include_docx=True)
    before = {
        path: path.read_bytes()
        for path in (first.markdown_path, first.manifest_path, first.docx_path)
    }

    changed = build_full_cv_draft(root, section_order=("education", "summary"))
    real_write = cv_builder._atomic_write_bytes

    def failing_write(path, data):
        if path.suffix == ".docx" and data != before[first.docx_path]:
            raise OSError("simulated disk failure")
        real_write(path, data)

    monkeypatch.setattr(cv_builder, "_atomic_write_bytes", failing_write)
    with pytest.raises(OSError, match="simulated"):
        save_cv_package(root, changed, confirmed=True, include_docx=True)
    for path, data in before.items():
        assert path.read_bytes() == data
