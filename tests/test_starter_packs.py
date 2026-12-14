"""Validation and offline-load tests for the 5 starter domain packs (Slice E2.1)."""

from __future__ import annotations

import os
import re
import time
from datetime import date
from pathlib import Path

import pytest

from career_intel.career_preferences import load_career_preferences_config
from career_intel.company_coverage import load_company_coverage_workspace
from career_intel.dashboard import load_dashboard
from career_intel.qualification_evidence import load_qualification_evidence_catalog
from career_intel.resume_docx_export import (
    build_docx_bytes,
    inspect_docx_layout,
    load_reviewed_draft_source,
)
from career_intel.resume_studio import (
    build_resume_studio_draft,
    load_resume_studio_workspace,
    save_resume_studio_draft,
)
from career_intel.resume_tailoring import load_resume_angle_config
from career_intel.score import load_scoring_config
from career_intel.starter_packs import (
    StarterPackError,
    default_starter_packs_root,
    get_starter_pack,
    initialize_workspace_from_pack,
    list_starter_packs,
)
from career_intel.target_companies import load_target_companies

REPO_ROOT = Path(__file__).resolve().parents[1]
STARTER_PACKS_ROOT = default_starter_packs_root()
EXPECTED_PACK_IDS = (
    "software_data",
    "aerospace_rf_hardware",
    "healthcare_clinical",
    "operations_business",
    "blank_custom",
)


def test_list_starter_packs_returns_five_expected_packs_in_order():
    packs = list_starter_packs()
    assert tuple(p.pack_id for p in packs) == EXPECTED_PACK_IDS
    for pack in packs:
        assert pack.display_name
        assert pack.summary
        assert pack.audience
        assert pack.path.is_dir()


@pytest.mark.parametrize("pack_id", EXPECTED_PACK_IDS)
def test_every_starter_pack_validates_and_loads_offline_fast(pack_id):
    pack = get_starter_pack(pack_id)
    root = pack.path

    assert (root / "README.md").is_file()
    assert (root / "PROFILE.md").is_file()
    assert (root / "resumes" / "source" / "MASTER_RESUME.md").is_file()

    scoring = load_scoring_config(root / "config" / "scoring.yaml")
    assert "targets" in scoring

    prefs = load_career_preferences_config(root / "config" / "career_preferences.yaml")
    assert "locations" in prefs

    catalog = load_qualification_evidence_catalog(
        root / "config" / "qualification_evidence.yaml"
    )
    assert len(catalog.capabilities) >= 1

    angles = load_resume_angle_config(root / "config" / "resume_angles.yaml")
    assert isinstance(angles.get("angles"), dict)

    targets = load_target_companies(root / "config" / "target_companies.yaml")
    assert isinstance(targets, dict)

    coverage = load_company_coverage_workspace(root, today=date(2026, 8, 8))
    assert coverage.registry_available is True
    assert coverage.summary.validation_error_count == 0

    start = time.perf_counter()
    dashboard = load_dashboard(root)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0, f"Starter pack {pack_id} took {elapsed:.3f}s (> 1.0s)"

    if pack.has_sample_opportunities:
        assert dashboard.opportunity_count >= 1
    else:
        assert dashboard.opportunity_count == 0


@pytest.mark.parametrize("pack_id", EXPECTED_PACK_IDS[:-1])
def test_domain_starter_packs_support_resume_studio_and_docx_export(pack_id, tmp_path):
    dest = tmp_path / f"ws_{pack_id}"
    init_result = initialize_workspace_from_pack(pack_id, dest, confirmed=True)
    assert "pack.yaml" not in init_result.files_written
    assert "PROFILE.md" in init_result.files_written

    studio_ws = load_resume_studio_workspace(dest)
    assert studio_ws.master_resume_available is True
    assert len(studio_ws.accepted_opportunities) == 1

    candidate_id = studio_ws.accepted_opportunities[0].candidate_id
    draft = build_resume_studio_draft(dest, candidate_id)
    saved = save_resume_studio_draft(dest, draft, confirmed=True, slug=f"{pack_id}_draft")
    assert saved.markdown_path.is_file()
    assert saved.manifest_path.is_file()

    reviewed = load_reviewed_draft_source(dest, f"{pack_id}_draft")
    docx_bytes = build_docx_bytes(reviewed)
    layout = inspect_docx_layout(docx_bytes, expected_document=reviewed)
    assert layout.valid_ooxml is True
    assert layout.estimated_pages <= 2


def test_blank_starter_pack_makes_zero_claimed_capabilities():
    pack = get_starter_pack("blank_custom")
    catalog = load_qualification_evidence_catalog(
        pack.path / "config" / "qualification_evidence.yaml"
    )
    assert all(cap.evidence_state != "evidence_found" for cap in catalog.capabilities)


def test_initialize_workspace_requires_confirmation_and_protects_destinations(
    tmp_path, monkeypatch
):
    dest = tmp_path / "new_workspace"
    with pytest.raises(StarterPackError, match="confirmed=True"):
        initialize_workspace_from_pack("software_data", dest, confirmed=False)
    assert not dest.exists()

    with pytest.raises(StarterPackError, match="Invalid starter pack id"):
        initialize_workspace_from_pack("../demo_workspace", dest, confirmed=True)

    with pytest.raises(StarterPackError, match="Unknown starter pack"):
        initialize_workspace_from_pack("nonexistent_pack", dest, confirmed=True)

    with pytest.raises(StarterPackError, match="Windows reserved"):
        initialize_workspace_from_pack("blank_custom", tmp_path / "CON", confirmed=True)

    non_empty = tmp_path / "occupied"
    non_empty.mkdir()
    (non_empty / "existing.txt").write_text("keep me", encoding="utf-8")
    with pytest.raises(StarterPackError, match="non-empty"):
        initialize_workspace_from_pack("blank_custom", non_empty, confirmed=True)

    symlink_dest = tmp_path / "symlink_ws"
    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == symlink_dest:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    with pytest.raises(StarterPackError, match="symlink"):
        initialize_workspace_from_pack("blank_custom", symlink_dest, confirmed=True)


_CONTACT_FIELDS = ("Name", "Email", "Phone", "LinkedIn", "Location")
_PRIVATE_LIST_ENV = "CAREER_INTEL_PRIVATE_STRINGS"


def _owner_private_strings() -> set[str]:
    """Read owner private strings at test time only; never hardcode them in tests."""
    found: set[str] = set()
    resume = REPO_ROOT / "resumes" / "source" / "MASTER_RESUME.md"
    if resume.is_file():
        for line in resume.read_text(encoding="utf-8").splitlines():
            stripped = line.strip().lstrip("-").strip()
            for field in _CONTACT_FIELDS:
                prefix = f"{field}:"
                if stripped.startswith(prefix):
                    value = stripped[len(prefix) :].strip()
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
            if line.strip() and not line.strip().startswith("#")
        )
    return {value for value in found if len(value) >= 4}


def _starter_text_files():
    for path in STARTER_PACKS_ROOT.rglob("*"):
        if path.is_file():
            yield path, path.read_text(encoding="utf-8")


def test_starter_packs_contain_no_owner_personal_strings():
    private = _owner_private_strings()
    private_phones = {re.sub(r"\D", "", v) for v in private if len(re.sub(r"\D", "", v)) >= 10}
    for path, text in _starter_text_files():
        folded = text.casefold()
        rel = path.relative_to(REPO_ROOT)
        for value in private:
            assert value.casefold() not in folded, f"Owner private string found in {rel}"
        digits = re.sub(r"\D", "", text)
        for phone in private_phones:
            assert phone[-10:] not in digits, f"Owner phone number found in {rel}"


def test_starter_packs_contact_details_are_reserved_fictional_values():
    for path, text in _starter_text_files():
        rel = path.relative_to(REPO_ROOT)
        for email in re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", text):
            assert email == "example.com" or email.endswith((".example", ".example.com")), (
                f"Non-reserved email domain {email} in {rel}"
            )
        for exchange, line in re.findall(r"\(\d{3}\)\s*(\d{3})-(\d{4})", text):
            assert exchange == "555" and line.startswith("01"), (
                f"Phone number outside the fictional 555-01xx range in {rel}"
            )
