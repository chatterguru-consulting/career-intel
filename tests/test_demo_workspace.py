"""End-to-end validation of the fake demo workspace (Slice E0.1)."""

from __future__ import annotations

import os
import re
import shutil
from datetime import date
from pathlib import Path

from career_intel.career_preferences import load_career_preferences_config
from career_intel.company_coverage import load_company_coverage_workspace
from career_intel.dashboard import load_dashboard
from career_intel.qualification_evidence import load_qualification_evidence_catalog
from career_intel.report import build_report
from career_intel.resume_docx_export import build_docx_bytes, inspect_docx_layout
from career_intel.resume_studio import (
    build_resume_studio_draft,
    load_resume_studio_workspace,
    save_resume_studio_draft,
)
from career_intel.resume_tailoring import load_resume_angle_config
from career_intel.score import load_scoring_config

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"


def test_demo_workspace_configs_and_dashboard_load_cleanly():
    assert (DEMO_WORKSPACE / "PROFILE.md").is_file()
    assert (DEMO_WORKSPACE / "resumes" / "source" / "MASTER_RESUME.md").is_file()

    scoring = load_scoring_config(DEMO_WORKSPACE / "config" / "scoring.yaml")
    assert scoring["targets"]["w2_current_baseline"] == 180000

    prefs = load_career_preferences_config(
        DEMO_WORKSPACE / "config" / "career_preferences.yaml"
    )
    assert "Oakridge" in prefs["locations"]["very_short"]

    catalog = load_qualification_evidence_catalog(
        DEMO_WORKSPACE / "config" / "qualification_evidence.yaml"
    )
    assert catalog.capability("radar_tracking") is not None
    assert catalog.capability("hfss_em_simulation") is not None

    angles = load_resume_angle_config(
        DEMO_WORKSPACE / "config" / "resume_angles.yaml"
    )
    assert "radar_algorithms" in angles["angles"]

    coverage = load_company_coverage_workspace(
        DEMO_WORKSPACE, today=date(2026, 8, 8)
    )
    assert coverage.registry_available is True
    assert coverage.summary.validation_error_count == 0
    assert coverage.summary.automation_ready_count == 2

    dashboard = load_dashboard(DEMO_WORKSPACE)
    assert dashboard.opportunity_count == 2


def test_demo_workspace_supports_report_resume_studio_and_docx_export(tmp_path):
    workspace = tmp_path / "demo"
    shutil.copytree(DEMO_WORKSPACE, workspace)

    report = build_report(
        root=workspace, week="2026-W32", generated_date=date(2026, 8, 8)
    )
    assert "Principal AESA Radar Systems Engineer" in report
    assert "RF & SATCOM Ground Systems Architect" in report

    studio_ws = load_resume_studio_workspace(workspace)
    assert studio_ws.master_resume_available is True
    assert [c.candidate_id for c in studio_ws.accepted_opportunities] == [
        "cand-demo-apex-aesa-001"
    ]

    draft = build_resume_studio_draft(workspace, "cand-demo-apex-aesa-001")
    saved = save_resume_studio_draft(
        workspace, draft, confirmed=True, slug="demo_aesa_draft"
    )
    assert saved.markdown_path.is_file()
    assert saved.manifest_path.is_file()

    from career_intel.resume_docx_export import load_reviewed_draft_source

    reviewed = load_reviewed_draft_source(workspace, "demo_aesa_draft")
    assert reviewed.candidate_name == "Jordan Alvarez"
    docx_bytes = build_docx_bytes(reviewed)
    layout = inspect_docx_layout(docx_bytes, expected_document=reviewed)
    assert layout.valid_ooxml is True
    assert layout.estimated_pages <= 2


_CONTACT_FIELDS = ("Name", "Email", "Phone", "LinkedIn", "Location")
_PRIVATE_LIST_ENV = "CAREER_INTEL_PRIVATE_STRINGS"


def _owner_private_strings() -> set[str]:
    """Collect the owner's private strings from their own files, when present.

    The strings are read at test time and never written into the repository.
    An optional list kept outside the repository (one string per line) can be
    named with the CAREER_INTEL_PRIVATE_STRINGS environment variable.
    """
    found: set[str] = set()
    resume = REPO_ROOT / "resumes" / "source" / "MASTER_RESUME.md"
    if resume.is_file():
        for line in resume.read_text(encoding="utf-8").splitlines():
            stripped = line.strip().lstrip("-").strip()
            for field in _CONTACT_FIELDS:
                prefix = f"{field}:"
                if stripped.startswith(prefix):
                    value = stripped[len(prefix):].strip()
                    if field == "Location":
                        value = value.split(",")[0]
                    if len(value) >= 4 and "appointment" not in value.casefold():
                        found.add(value)
    prefs = REPO_ROOT / "config" / "career_preferences.yaml"
    if prefs.is_file():
        config = load_career_preferences_config(prefs)
        found.update(
            str(town) for town in config.get("locations", {}).get("very_short", [])
        )
    scoring = REPO_ROOT / "config" / "scoring.yaml"
    if scoring.is_file():
        baseline = load_scoring_config(scoring)["targets"].get("w2_current_baseline")
        if baseline:
            found.add(str(int(baseline)))
    external = os.environ.get(_PRIVATE_LIST_ENV)
    if external:
        found.update(
            line.strip()
            for line in Path(external).read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    return {value for value in found if len(value) >= 4}


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _demo_text_files():
    for path in DEMO_WORKSPACE.rglob("*"):
        if path.is_file():
            yield path, path.read_text(encoding="utf-8")


def test_demo_workspace_contains_no_owner_personal_strings():
    private = _owner_private_strings()
    private_phones = {_digits(v) for v in private if len(_digits(v)) >= 10}
    for path, text in _demo_text_files():
        folded = text.casefold()
        rel = path.relative_to(REPO_ROOT)
        for value in private:
            assert value.casefold() not in folded, f"Owner private string found in {rel}"
        digits = _digits(text)
        for phone in private_phones:
            assert phone[-10:] not in digits, f"Owner phone number found in {rel}"


def test_demo_workspace_contact_details_are_reserved_fictional_values():
    for path, text in _demo_text_files():
        rel = path.relative_to(REPO_ROOT)
        for email in re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", text):
            assert email == "example.com" or email.endswith((".example", ".example.com")), (
                f"Non-reserved email domain {email} in {rel}"
            )
        for exchange, line in re.findall(r"\(\d{3}\)\s*(\d{3})-(\d{4})", text):
            assert exchange == "555" and line.startswith("01"), (
                f"Phone number outside the fictional 555-01xx range in {rel}"
            )


def test_defaults_are_empty_without_repository_config(monkeypatch, tmp_path):
    """A workspace with no evidence never inherits the fictional demo's evidence."""
    from career_intel import qualification_evidence, resume_tailoring

    fake_module = tmp_path / "src" / "career_intel" / "module.py"
    for module in (qualification_evidence, resume_tailoring):
        monkeypatch.setattr(module, "__file__", str(fake_module))
    monkeypatch.setattr(qualification_evidence, "_DEFAULT_CATALOG", None)
    monkeypatch.setattr(resume_tailoring, "_DEFAULT_ANGLE_CONFIG_CACHE", None)

    assert qualification_evidence.default_qualification_evidence_catalog().capabilities == ()
    assert resume_tailoring.default_resume_angle_config()["angles"] == {}
