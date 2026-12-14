"""Tests for deterministic DOCX export from reviewed Resume Studio drafts."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from career_intel.discovery import DiscoveryCandidate, save_candidate
from career_intel.resume_docx_export import (
    EXPORT_SCHEMA_VERSION,
    ResumeDocxExportError,
    export_reviewed_draft_to_docx,
    inspect_docx_layout,
    load_reviewed_draft_source,
    preview_reviewed_draft_docx,
)
from career_intel.resume_studio import (
    build_resume_studio_draft,
    save_resume_studio_draft,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"
APP_TEST_TIMEOUT_SECONDS = 15
_W_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def _seed_reviewed_draft(root: Path, *, slug: str = "fake_reviewed_radar") -> Path:
    for rel in (
        Path("resumes/source/MASTER_RESUME.md"),
        Path("config/resume_angles.yaml"),
        Path("config/qualification_evidence.yaml"),
        Path("config/scoring.yaml"),
    ):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(DEMO_WORKSPACE / rel, dest)
    (root / "resumes" / "tailored").mkdir(parents=True, exist_ok=True)

    candidate = DiscoveryCandidate(
        candidate_id="cand-fake-docx-001",
        source_external_id="ext-docx-001",
        source_name="Example Defense",
        source_type="public_career_page",
        source_policy="approved_public_page",
        canonical_source_url="https://careers.example.com/jobs/fake-docx-001",
        title="Principal AESA Radar Systems Engineer",
        company="Example Defense Systems",
        location="Rockville, Maryland",
        work_model="Hybrid",
        compensation_text="$255,000 - $285,000 annual salary",
        clearance_text="Active TS/SCI required",
        opportunity_type="W-2 job",
        public_content=(
            "Required Qualifications:\n"
            "- Radar algorithms, AESA phased-array beam steering, and G/T performance analysis.\n"
            "- MATLAB and Python simulation tooling.\n"
            "- Kubernetes administration.\n"
            "Preferred Qualifications:\n"
            "- HFSS electromagnetic simulation output analysis.\n"
        ),
        public_content_available=True,
        short_excerpt="Fake public-safe AESA radar role.",
        discovery_status="accepted",
        conflict_review_status="clear",
    )
    accepted_dir = root / "data" / "discovery" / "accepted"
    accepted_dir.mkdir(parents=True, exist_ok=True)
    save_candidate(candidate, accepted_dir / f"{candidate.candidate_id}.json")

    draft = build_resume_studio_draft(root, candidate.candidate_id)
    saved = save_resume_studio_draft(root, draft, confirmed=True, slug=slug)
    return saved.markdown_path


def _extract_docx_text(docx_path: Path) -> str:
    with zipfile.ZipFile(docx_path, "r") as archive:
        doc = ET.fromstring(archive.read("word/document.xml"))
    return "\n".join(
        "".join(t.text or "" for t in p.findall(".//w:t", _W_NS))
        for p in doc.findall(".//w:body/w:p", _W_NS)
    )


def test_deterministic_docx_structure_content_links_and_two_page_layout(tmp_path):
    md_path = _seed_reviewed_draft(tmp_path)
    manifest_path = tmp_path / "resumes" / "tailored" / "fake_reviewed_radar.manifest.json"
    md_before = md_path.read_bytes()
    manifest_before = manifest_path.read_bytes()

    first = export_reviewed_draft_to_docx(
        tmp_path, "fake_reviewed_radar", confirmed=True
    )
    second = export_reviewed_draft_to_docx(
        tmp_path, "fake_reviewed_radar", confirmed=True
    )

    assert first.replaced_existing is False
    assert second.replaced_existing is True
    assert first.docx_sha256 == second.docx_sha256
    assert first.docx_path.read_bytes() == second.docx_path.read_bytes()

    # Source draft and evidence manifest are strictly preserved byte-for-byte.
    assert md_path.read_bytes() == md_before
    assert manifest_path.read_bytes() == manifest_before

    # Layout verification passes standard 2-page target and OOXML checks.
    layout = inspect_docx_layout(first.docx_path.read_bytes())
    assert layout.valid_ooxml is True
    assert layout.heading_count >= 4
    assert layout.role_count >= 3
    assert layout.bullet_count >= 10
    assert layout.hyperlink_count >= 2
    assert layout.estimated_pages <= 2
    assert layout.within_two_page_target is True
    assert layout.advisories == ()

    # Outward-facing DOCX excludes internal draft banner and unsupported checklist items.
    text = _extract_docx_text(first.docx_path)
    assert "HUMAN REVIEW REQUIRED" not in text
    assert "Kubernetes administration" not in text
    assert "PROFESSIONAL EXPERIENCE" in text
    assert "EDUCATION" in text

    # Export manifest ties DOCX hash directly to reviewed draft + manifest hashes.
    export_manifest = json.loads(
        first.export_manifest_path.read_text(encoding="utf-8")
    )
    assert export_manifest["schema_version"] == EXPORT_SCHEMA_VERSION
    assert export_manifest["docx_sha256"] == hashlib.sha256(
        first.docx_path.read_bytes()
    ).hexdigest()
    assert export_manifest["source_markdown_sha256"] == hashlib.sha256(
        md_before
    ).hexdigest()
    assert export_manifest["source_manifest_sha256"] == hashlib.sha256(
        manifest_before
    ).hexdigest()


def test_export_uses_reviewed_draft_verbatim_without_regenerating_or_truncating(tmp_path):
    md_path = _seed_reviewed_draft(tmp_path)
    reviewed_text = md_path.read_text(encoding="utf-8")
    custom_line = "User-reviewed approved custom bullet preserved verbatim during DOCX export."
    long_bullets = "\n".join(
        f"- Reviewed long evidence bullet {idx:02d}: public-safe radar, RF, and systems analysis detail retained without silent deletion."
        for idx in range(1, 55)
    )
    updated_text = reviewed_text.replace(
        "## Technical Skills",
        f"- {custom_line}\n{long_bullets}\n\n## Technical Skills",
    )
    md_path.write_text(updated_text, encoding="utf-8")

    # Even if MASTER_RESUME.md is deleted after draft review, export still succeeds
    # because export reads only the reviewed draft and does NOT regenerate content.
    (tmp_path / "resumes" / "source" / "MASTER_RESUME.md").unlink()

    result = export_reviewed_draft_to_docx(
        tmp_path,
        "fake_reviewed_radar",
        confirmed=True,
        export_slug="fake_long_export",
    )
    extracted = _extract_docx_text(result.docx_path)
    assert custom_line in extracted
    assert "Reviewed long evidence bullet 01:" in extracted
    assert "Reviewed long evidence bullet 54:" in extracted
    assert result.layout.estimated_pages > 2
    assert result.layout.within_two_page_target is False
    assert any("preserved without silent deletion" in note for note in result.layout.advisories)


def test_requires_confirmation_safe_slugs_and_valid_source_manifest(tmp_path):
    _seed_reviewed_draft(tmp_path)

    with pytest.raises(ResumeDocxExportError, match="confirmation"):
        export_reviewed_draft_to_docx(
            tmp_path, "fake_reviewed_radar", confirmed=False
        )
    assert not (tmp_path / "resumes" / "tailored" / "fake_reviewed_radar.docx").exists()

    for bad_slug in ("../escape", "CON", "nul", "bad/name"):
        with pytest.raises(ResumeDocxExportError):
            export_reviewed_draft_to_docx(
                tmp_path, "fake_reviewed_radar", confirmed=True, export_slug=bad_slug
            )

    with pytest.raises(ResumeDocxExportError, match="not found"):
        load_reviewed_draft_source(tmp_path, "nonexistent_draft")

    # Malformed manifest blocks export cleanly.
    (tmp_path / "resumes" / "tailored" / "fake_reviewed_radar.manifest.json").write_text(
        "{bad json", encoding="utf-8"
    )
    with pytest.raises(ResumeDocxExportError, match="malformed JSON"):
        preview_reviewed_draft_docx(tmp_path, "fake_reviewed_radar")


def test_atomic_failure_preserves_existing_docx_and_cleans_temp_files(
    tmp_path, monkeypatch
):
    _seed_reviewed_draft(tmp_path)
    initial = export_reviewed_draft_to_docx(
        tmp_path, "fake_reviewed_radar", confirmed=True
    )
    original_docx = initial.docx_path.read_bytes()
    original_export_manifest = initial.export_manifest_path.read_bytes()

    real_replace = os.replace

    def fail_on_export_manifest(src, dst):
        if str(dst).endswith(".export.json"):
            raise OSError("Simulated Windows/OneDrive file lock failure")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_on_export_manifest)

    with pytest.raises(ResumeDocxExportError, match="atomically"):
        export_reviewed_draft_to_docx(
            tmp_path, "fake_reviewed_radar", confirmed=True
        )

    assert initial.docx_path.read_bytes() == original_docx
    assert initial.export_manifest_path.read_bytes() == original_export_manifest
    assert list((tmp_path / "resumes" / "tailored").glob("*.tmp")) == []


def test_gitignore_ignores_exported_docx_and_export_manifest():
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("git executable or .git directory unavailable")

    for path in (
        "resumes/tailored/fake_reviewed_radar.docx",
        "resumes/tailored/fake_reviewed_radar.export.json",
    ):
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", path],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"Path is NOT ignored: {path}"


def test_resume_studio_apptest_docx_export_preview_and_confirmed_write(
    tmp_path, monkeypatch
):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    _seed_reviewed_draft(tmp_path, slug="fake_reviewed_radar")
    tailored_dir = tmp_path / "resumes" / "tailored"

    def forbid_network(*args, **kwargs):
        raise AssertionError("DOCX export must not access the network.")

    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)

    def render_page(root_text: str):
        from pathlib import Path as _Path

        from career_intel.ui.pages.resume_studio import _render_resume_studio

        _render_resume_studio(_Path(root_text))

    app = AppTest.from_function(render_page, args=(str(tmp_path),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    assert not (tailored_dir / "fake_reviewed_radar.docx").exists()

    export_btn = app.button(key="resume_studio_export_submit_fake_reviewed_radar")
    assert export_btn.disabled is True

    app.checkbox(key="resume_studio_export_confirm_fake_reviewed_radar").check().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    export_btn = app.button(key="resume_studio_export_submit_fake_reviewed_radar")
    assert export_btn.disabled is False
    export_btn.click().run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert not app.exception
    assert any("Exported resumes/tailored/fake_reviewed_radar.docx" in item.value for item in app.success)
    assert (tailored_dir / "fake_reviewed_radar.docx").is_file()
    assert (tailored_dir / "fake_reviewed_radar.export.json").is_file()
