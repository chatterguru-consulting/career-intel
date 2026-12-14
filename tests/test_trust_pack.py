"""Tests verifying FR-0.4 Trust Pack documents, MIT LICENSE, and E0.3 public-safe pass (Slice E0.4)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from career_intel.adapters import SUPPORTED_DISCOVERY_PROVIDERS
from career_intel.public_job_index import DEFAULT_ALLOWED_PROVIDERS

REPO_ROOT = Path(__file__).resolve().parents[1]
LICENSE_FILE = REPO_ROOT / "LICENSE"
TRUST_DOCS = (
    REPO_ROOT / "docs" / "PRIVACY_NOTICE.md",
    REPO_ROOT / "docs" / "TERMS_AND_DISCLAIMERS.md",
    REPO_ROOT / "docs" / "PROVIDER_TERMS_RECORD.md",
)


def test_mit_license_exists_and_names_owner_entity():
    assert LICENSE_FILE.is_file(), "Root MIT LICENSE file is required for E0.4 public release."
    text = LICENSE_FILE.read_text(encoding="utf-8")
    assert "MIT License" in text
    assert "Chatterguru Consulting LLC" in text
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in text


def test_trust_pack_documents_exist_and_cover_required_disclosures():
    for doc in TRUST_DOCS:
        assert doc.is_file(), f"Missing trust pack document: {doc.name}"

    privacy = TRUST_DOCS[0].read_text(encoding="utf-8").casefold()
    assert "career intel" in privacy
    assert "localstorage" in privacy
    assert "127.0.0.1" in privacy
    assert "no telemetry" in privacy
    assert "chatterguru.com/contact.html" in privacy
    assert "reset demo session" in privacy
    assert "1 hour" in privacy

    terms = TRUST_DOCS[1].read_text(encoding="utf-8").casefold()
    assert "career intel" in terms
    assert "mit license" in terms
    assert "legal advice" in terms
    assert "financial advice" in terms
    assert "never submit unreviewed" in terms
    assert "no automated applications" in terms
    assert "[x]" in terms

    providers = TRUST_DOCS[2].read_text(encoding="utf-8").casefold()
    for provider in ("greenhouse", "lever", "ashby", "workday", "icims", "successfactors", "smartrecruiters"):
        assert provider in providers, f"Provider missing from audit record: {provider}"


def test_trust_pack_and_license_pass_e0_3_private_data_release_gate(tmp_path):
    terms_file = tmp_path / "private_terms.txt"
    terms_file.write_text("SYNTHETIC_SECRET_FOUNDER_TOKEN_123\n555-867-5309\n", encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "check_public_safe.py"),
            "--private-list",
            str(terms_file),
            str(LICENSE_FILE),
            str(REPO_ROOT / "README.md"),
            *(str(doc) for doc in TRUST_DOCS),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Trust pack failed E0.3 gate: {proc.stdout}\n{proc.stderr}"


def _privacy_sections() -> tuple[str, str]:
    text = TRUST_DOCS[0].read_text(encoding="utf-8")
    current, sep, planned = text.partition("## Planned, Not in This Release")
    assert sep, "Privacy notice must keep unbuilt features under a 'Planned, Not in This Release' heading."
    return current.casefold(), planned.casefold()


def test_privacy_notice_ai_section_claims_only_what_the_code_does():
    current, planned = _privacy_sections()
    # AI Workbench UI is live for preview & offline engines, while live dispatch is not wired yet.
    assert "nothing in this release sends your data to an ai provider" in current
    assert "ai workbench" in current
    assert "what will be sent" in current
    assert "invoke_ai_request" in current
    assert "invoke_ai_request" in planned
    assert "this release does not connect a keyring" in current
    assert "does **not** pattern-block pay figures" in current


def test_privacy_notice_lite_desktop_and_hosted_claims_match_the_code():
    current, _ = _privacy_sections()
    assert "one click" not in current
    assert "reset local data" in current
    assert "not your watchlist" in current
    assert "pdf export of reviewed resume drafts" in current
    assert "full cv drafting with docx export" in current
    assert "styled docx and pure-python pdf export" in current
    assert "data/discovery/saved_searches.json" in current
    assert "data/discovery/visit_state.json" in current
    assert "config/ai_provider.yaml" in current
    assert "15 scans/hour per session" in current
    assert "60 scans/hour server-wide" in current


def test_privacy_notice_discloses_careers_url_detector_network_use():
    current, _ = _privacy_sections()
    assert "careers-url detector" in current
    assert "at most 5 redirects" in current
    assert "256 kb" in current


def test_privacy_notice_discloses_what_each_ai_workflow_would_send():
    current, _ = _privacy_sections()
    assert "invoke_ai_request" in current
    for workflow in ("criteria coach", "fit assist", "claim verifier polish"):
        assert workflow in current
    assert "free-text career goals word for word" in current
    assert "apply only when that calling code routes the payload" in current


def test_provider_record_covers_every_supported_discovery_provider():
    record = TRUST_DOCS[2].read_text(encoding="utf-8").casefold()
    for provider in SUPPORTED_DISCOVERY_PROVIDERS:
        assert provider in record, f"Supported discovery provider missing from audit record: {provider}"
    assert "jhuapl" in record
    assert "careers.jhuapl.edu" in record


def test_provider_record_states_what_the_refresh_code_actually_checks():
    record = TRUST_DOCS[2].read_text(encoding="utf-8")
    folded = record.casefold()
    assert "run **only** for providers explicitly marked" not in folded
    assert "operator policy" in folded
    assert "--provider-terms-checked" in record
    assert "does not read this record" in folded
    rows = re.findall(r"^\| \*\*(.+?)\*\*.*$", record, flags=re.MULTILINE)
    assert len(rows) >= len(SUPPORTED_DISCOVERY_PROVIDERS)
    for row in rows:
        line = next(line for line in record.splitlines() if line.startswith(f"| **{row}**"))
        accepted = "| Accepted by refresh tool" in line
        name = row.casefold().split()[0]
        assert accepted == (name in DEFAULT_ALLOWED_PROVIDERS), f"Refresh status wrong for {row}"
        if accepted:
            assert "[x] Approved" in line, f"Expected owner approval for shared-index provider {row}"
        else:
            assert "[x] Local-only" in line, f"Expected local-only sign-off for {row}"
    for provider in DEFAULT_ALLOWED_PROVIDERS:
        assert f"`{provider}`" in record


def test_readme_and_default_config_contain_no_personal_salary_baseline():
    from career_intel.score import DEFAULT_CONFIG

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "current w-2 baseline:" not in readme.casefold()
    assert "current contractor hourly baseline:" not in readme.casefold()
    assert DEFAULT_CONFIG["targets"]["w2_current_baseline"] % 10000 == 0
