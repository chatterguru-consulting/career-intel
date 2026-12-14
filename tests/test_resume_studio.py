"""Tests for the local evidence-grounded Resume Studio."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from career_intel.discovery import DiscoveryCandidate, save_candidate
from career_intel.resume_studio import (
    ResumeStudioError,
    build_resume_studio_draft,
    load_resume_studio_workspace,
    render_draft_markdown,
    render_manifest_json,
    save_resume_studio_draft,
    validate_safe_slug,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"
APP_TEST_TIMEOUT_SECONDS = 15


def _seed_workspace(root: Path, *, status: str = "accepted") -> DiscoveryCandidate:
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
        candidate_id="cand-fake-radar-001",
        source_external_id="fake-ext-001",
        source_name="Example Defense",
        source_type="public_career_page",
        source_policy="approved_public_page",
        canonical_source_url="https://careers.example.com/jobs/fake-radar-001",
        title="Principal AESA Radar Systems Engineer",
        company="Example Defense Systems",
        location="Rockville, Maryland",
        work_model="Hybrid",
        compensation_text="$250,000 - $285,000 annual salary",
        clearance_text="Active TS/SCI required",
        opportunity_type="W-2 job",
        public_content=(
            "Required Qualifications:\n"
            "- Radar algorithms, AESA phased-array beam steering, and G/T performance analysis.\n"
            "- MATLAB and Python simulation tooling.\n"
            "- Kubernetes cluster administration.\n"
            "- Active TS/SCI clearance.\n"
            "Preferred Qualifications:\n"
            "- HFSS electromagnetic simulation output analysis.\n"
        ),
        public_content_available=True,
        short_excerpt="Fake public-safe AESA radar role.",
        discovery_status=status,
        conflict_review_status="clear",
    )
    folder = "inbox" if status in {"new", "needs_review"} else status
    dest_dir = root / "data" / "discovery" / folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    save_candidate(candidate, dest_dir / f"{candidate.candidate_id}.json")
    return candidate


def test_deterministic_draft_traceability_and_master_resume_unchanged(tmp_path):
    candidate = _seed_workspace(tmp_path)
    master_path = tmp_path / "resumes" / "source" / "MASTER_RESUME.md"
    master_before = master_path.read_bytes()
    master_text = master_path.read_text(encoding="utf-8")

    first = build_resume_studio_draft(tmp_path, candidate.candidate_id)
    second = build_resume_studio_draft(tmp_path, candidate.candidate_id)

    assert first == second
    assert render_draft_markdown(first) == render_draft_markdown(second)
    assert render_manifest_json(first, slug=first.suggested_slug) == render_manifest_json(
        second, slug=second.suggested_slug
    )

    assert first.primary_angle_id == "radar_algorithms"
    assert first.evidence_strength == "strong"
    assert len(first.evidence_map) >= 10

    # Every master-sourced bullet in evidence_map must appear verbatim in MASTER_RESUME.md.
    for entry in first.evidence_map:
        if entry.source_file == "resumes/source/MASTER_RESUME.md":
            assert entry.text in master_text
        else:
            assert entry.source_file == "config/resume_angles.yaml"

    # Unsupported requirement stays in unsupported_requirements and never becomes invented experience.
    assert any("Kubernetes" in item for item in first.unsupported_requirements)
    assert any("TS/SCI" in item for item in first.unsupported_requirements)
    md = render_draft_markdown(first)
    assert "Kubernetes cluster administration" not in md.split("## Human Review")[0]
    assert master_path.read_bytes() == master_before


def test_requires_accepted_opportunity_and_explicit_confirmation(tmp_path):
    candidate = _seed_workspace(tmp_path, status="new")
    with pytest.raises(ResumeStudioError, match="accepted"):
        build_resume_studio_draft(tmp_path, candidate.candidate_id)

    accepted = _seed_workspace(tmp_path / "accepted_case", status="accepted")
    draft = build_resume_studio_draft(tmp_path / "accepted_case", accepted.candidate_id)

    with pytest.raises(ResumeStudioError, match="confirmation"):
        save_resume_studio_draft(tmp_path / "accepted_case", draft, confirmed=False)
    assert list((tmp_path / "accepted_case" / "resumes" / "tailored").iterdir()) == []


@pytest.mark.parametrize(
    "bad_slug",
    [
        "",
        "../escape",
        "nested/path",
        r"nested\path",
        "CON",
        "nul",
        "com1",
        "UpperCase_Not_Allowed_With Spaces!",
        "a" * 81,
    ],
)
def test_rejects_unsafe_and_windows_reserved_slugs(bad_slug):
    with pytest.raises(ResumeStudioError):
        validate_safe_slug(bad_slug)


def test_save_repeat_generation_and_gitignore_coverage(tmp_path):
    candidate = _seed_workspace(tmp_path)
    draft = build_resume_studio_draft(tmp_path, candidate.candidate_id)

    first_save = save_resume_studio_draft(
        tmp_path, draft, confirmed=True, slug="fake_aesa_draft"
    )
    assert first_save.replaced_existing is False
    assert first_save.markdown_path == tmp_path / "resumes" / "tailored" / "fake_aesa_draft.md"
    assert (
        first_save.manifest_path
        == tmp_path / "resumes" / "tailored" / "fake_aesa_draft.manifest.json"
    )
    manifest = json.loads(first_save.manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "1"
    assert manifest["candidate_id"] == candidate.candidate_id
    assert len(manifest["evidence_map"]) == first_save.evidence_count

    # Repeat save reports replaced_existing=True and produces identical bytes.
    md_bytes = first_save.markdown_path.read_bytes()
    manifest_bytes = first_save.manifest_path.read_bytes()
    second_save = save_resume_studio_draft(
        tmp_path, draft, confirmed=True, slug="fake_aesa_draft"
    )
    assert second_save.replaced_existing is True
    assert second_save.markdown_path.read_bytes() == md_bytes
    assert second_save.manifest_path.read_bytes() == manifest_bytes

    # Verify committed .gitignore ignores generated tailored drafts & manifests.
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "resumes/tailored/*" in gitignore


def test_atomic_failure_preserves_existing_draft_and_cleans_temp_files(
    tmp_path, monkeypatch
):
    candidate = _seed_workspace(tmp_path)
    draft = build_resume_studio_draft(tmp_path, candidate.candidate_id)
    initial = save_resume_studio_draft(
        tmp_path, draft, confirmed=True, slug="stable_draft"
    )
    original_md = initial.markdown_path.read_bytes()
    original_manifest = initial.manifest_path.read_bytes()

    real_replace = os.replace
    call_count = 0

    def fail_on_manifest(src, dst):
        nonlocal call_count
        call_count += 1
        if str(dst).endswith(".manifest.json"):
            raise OSError("Simulated Windows/OneDrive file lock failure")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_on_manifest)

    with pytest.raises(ResumeStudioError, match="atomically"):
        save_resume_studio_draft(tmp_path, draft, confirmed=True, slug="stable_draft")

    assert initial.markdown_path.read_bytes() == original_md
    assert initial.manifest_path.read_bytes() == original_manifest
    temp_files = list((tmp_path / "resumes" / "tailored").glob("*.tmp"))
    assert temp_files == []


def test_malformed_manifest_and_missing_master_are_controlled(tmp_path):
    tailored = tmp_path / "resumes" / "tailored"
    tailored.mkdir(parents=True)
    (tailored / "broken.manifest.json").write_text("{not json", encoding="utf-8")

    workspace = load_resume_studio_workspace(tmp_path)
    assert workspace.master_resume_available is False
    assert any("MASTER_RESUME.md" in w.source for w in workspace.warnings)
    assert any("broken.manifest.json" in w.source for w in workspace.warnings)


def test_resume_studio_apptest_preview_and_confirmed_save_no_network(
    tmp_path, monkeypatch
):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    candidate = _seed_workspace(tmp_path)
    tailored_dir = tmp_path / "resumes" / "tailored"

    def forbid_network(*args, **kwargs):
        raise AssertionError("Resume Studio must not access the network.")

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
    # Preview alone writes nothing and leaves Save button disabled.
    assert list(tailored_dir.iterdir()) == []
    save_btn = app.button(key=f"resume_studio_save_{candidate.candidate_id}")
    assert save_btn.disabled is True
    assert any("Kubernetes" in item.value for item in app.markdown)

    # Confirm and save writes both .md and .manifest.json under resumes/tailored/.
    app.checkbox(key=f"resume_studio_confirm_{candidate.candidate_id}").check().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    save_btn = app.button(key=f"resume_studio_save_{candidate.candidate_id}")
    assert save_btn.disabled is False
    save_btn.click().run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert not app.exception
    assert any("Saved resumes/tailored/" in item.value for item in app.success)
    written_md = list(tailored_dir.glob("*.md"))
    written_manifest = list(tailored_dir.glob("*.manifest.json"))
    assert len(written_md) == 1
    assert len(written_manifest) == 1


def test_resume_studio_page_module_import_does_not_import_app_shell():
    source_root = REPO_ROOT / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import career_intel.ui.pages.resume_studio; "
                "assert 'career_intel.ui.app' not in sys.modules"
            ),
        ],
        capture_output=True,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                value
                for value in (str(source_root), os.environ.get("PYTHONPATH", ""))
                if value
            ),
        },
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
