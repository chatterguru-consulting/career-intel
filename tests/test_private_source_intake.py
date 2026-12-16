"""Validation tests for the private source intake workflow and gitignore safety."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DOC = REPO_ROOT / "docs" / "private_source_intake_workflow.md"
TEMPLATE_DIR = REPO_ROOT / "templates" / "private_intake"
EXPECTED_TEMPLATES = (
    "resume_master_public_safe.template.md",
    "target_companies.private.template.md",
    "recruiter_contacts.private.template.md",
    "career_signals.private.template.md",
)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}")


def test_private_intake_workflow_doc_covers_required_folders_and_boundaries():
    assert WORKFLOW_DOC.is_file()
    text = WORKFLOW_DOC.read_text(encoding="utf-8")

    for folder in (
        "data/profile/private/",
        "data/profile/resumes/",
        "data/profile/company_lists/",
        "data/profile/email_summaries/",
    ):
        assert folder in text

    for target_name in (
        "resume_master_public_safe.md",
        "target_companies.private.md",
        "recruiter_contacts.private.md",
        "career_signals.private.md",
    ):
        assert target_name in text

    assert "conflict" in text.casefold()
    assert "non-goals" in text.casefold()


def test_private_intake_templates_exist_and_contain_fake_data_only():
    for filename in EXPECTED_TEMPLATES:
        path = TEMPLATE_DIR / filename
        assert path.is_file(), f"Missing template: {filename}"
        text = path.read_text(encoding="utf-8")
        assert "FAKE DATA" in text
        assert not EMAIL_RE.search(text), f"Email found in template {filename}"
        assert not PHONE_RE.search(text), f"Phone number found in template {filename}"


@pytest.mark.parametrize(
    "sample_path",
    [
        "data/profile/private/recruiter_contacts.private.md",
        "data/profile/private/career_signals.private.md",
        "data/profile/resumes/historical_resume.docx",
        "data/profile/resumes/historical_resume.pdf",
        "data/profile/company_lists/target_companies.private.md",
        "data/profile/email_summaries/recruiter_note.eml",
        "data/profile/email_summaries/summary.md",
        "data/profile/linkedin_export.csv",
        "notes/anything.private.md",
        "notes/anything.local.md",
        # Owner files live in a separate private workspace, never in this public repo.
        "PROFILE.md",
        "profile.yaml",
        "config/scoring.yaml",
        "data/raw/job_posts/capture.txt",
        "reports/weekly_report.txt",
        "resumes/source/MASTER_RESUME.md",
        "resumes/source/Example_Master_Resume.docx",
    ],
)
def test_gitignore_blocks_private_intake_paths(sample_path):
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("git executable or .git directory unavailable")

    result = subprocess.run(
        ["git", "check-ignore", "--no-index", sample_path],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Path is NOT ignored by .gitignore: {sample_path}"
