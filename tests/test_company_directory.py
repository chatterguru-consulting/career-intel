"""Validation and offline-explorer tests for curated company directory packs (Slice E3.1)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from career_intel.company_directory import (
    DirectoryCompany,
    DirectoryPack,
    default_directories_root,
    filter_directory_companies,
    load_all_directory_packs,
    to_watchlist_registry_draft,
    validate_all_directory_packs,
    validate_directory_pack,
)

EXPECTED_PACK_IDS = (
    "aerospace_defense",
    "climate_energy",
    "fintech_saas",
    "healthtech",
    "national_labs_research",
    "robotics_autonomy",
)


def test_all_bundled_directory_packs_validate_cleanly_offline():
    root = default_directories_root()
    assert (root / "README.md").is_file()
    readme_text = (root / "README.md").read_text(encoding="utf-8")
    assert "Upkeep Owner" in readme_text

    start = time.perf_counter()
    packs = load_all_directory_packs(root)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0, f"Loading directory packs took {elapsed:.3f}s"

    assert tuple(pack.pack_id for pack in packs) == EXPECTED_PACK_IDS
    total_companies = sum(len(pack.companies) for pack in packs)
    assert total_companies >= 36

    validation = validate_all_directory_packs(packs)
    assert validation.valid, [
        f"{i.pack_id}/{i.company}/{i.field}: {i.message}" for i in validation.issues
    ]


def test_offline_filtering_by_industry_remote_hub_size_and_keyword():
    packs = load_all_directory_packs()

    remote_first = filter_directory_companies(packs, remote_postures=("remote_first",))
    assert len(remote_first) >= 4
    assert all(c.remote_posture == "remote_first" for c in remote_first)

    austin_hub = filter_directory_companies(packs, hub_query="Austin")
    austin_names = {c.canonical_company_name for c in austin_hub}
    assert "Cloudflare" in austin_names
    assert "Saronic Technologies" in austin_names

    climate_ats = filter_directory_companies(
        packs, pack_ids=("climate_energy",), ats_ready_only=True
    )
    assert len(climate_ats) == 6
    assert all(c.has_structured_ats for c in climate_ats)

    fusion_matches = filter_directory_companies(packs, text_query="fusion")
    fusion_names = {c.canonical_company_name for c in fusion_matches}
    assert "Commonwealth Fusion Systems" in fusion_names
    assert "Lawrence Livermore National Laboratory" in fusion_names

    labs = filter_directory_companies(packs, size_bands=("research_lab",))
    assert len(labs) == 6


def test_watchlist_draft_requires_human_review_and_stays_disabled():
    packs = load_all_directory_packs()
    fervo = filter_directory_companies(packs, text_query="Fervo")[0]
    draft = to_watchlist_registry_draft(fervo)
    assert draft["canonical_company_name"] == "Fervo Energy"
    assert draft["source_policy_status"] == "needs_review"
    assert draft["enabled"] is False
    assert draft["discovery_provider"] == "greenhouse"
    assert draft["source_identifier"] == "fervoenergy"


@pytest.mark.parametrize(
    "bad_url,expected_code",
    [
        ("http://careers.example.org/jobs", "invalid_careers_url"),
        ("https://www.linkedin.com/company/example/jobs/", "invalid_careers_url"),
        ("https://www.indeed.com/cmp/Example/jobs", "invalid_careers_url"),
        ("https://jobs.glassdoor.com/example", "invalid_careers_url"),
        ("https://localhost/careers", "invalid_careers_url"),
        ("https://127.0.0.1/careers", "invalid_careers_url"),
        ("https://user:pass@careers.example.org/jobs", "invalid_careers_url"),
    ],
)
def test_validator_rejects_aggregators_http_and_local_urls(bad_url, expected_code):
    pack = DirectoryPack(
        schema_version="1",
        pack_id="test_pack",
        display_name="Test Pack",
        description="Synthetic test pack.",
        upkeep_owner="Test Owner",
        companies=(
            DirectoryCompany(
                pack_id="test_pack",
                canonical_company_name="Example Employer",
                official_careers_url=bad_url,
                careers_domain="",
                mission_summary="Synthetic mission.",
                size_band="midsize",
                remote_posture="hybrid",
                hub_metros=("Austin TX",),
                industry_tags=("software",),
            ),
        ),
    )
    res = validate_directory_pack(pack)
    assert not res.valid
    assert any(issue.code == expected_code for issue in res.issues)


def test_validator_rejects_invalid_enums_and_cross_pack_duplicates():
    c1 = DirectoryCompany(
        pack_id="pack_a",
        canonical_company_name="Duplicate Org",
        official_careers_url="https://careers.dup-org.example/jobs",
        careers_domain="careers.dup-org.example",
        mission_summary="Mission.",
        size_band="giant_invalid",
        remote_posture="teleport_invalid",
        hub_metros=("Denver CO",),
        industry_tags=("energy",),
        discovery_provider="unsupported_ats",
    )
    c2 = DirectoryCompany(
        pack_id="pack_b",
        canonical_company_name="Duplicate Org",
        official_careers_url="https://careers.dup-org.example/jobs",
        careers_domain="careers.dup-org.example",
        mission_summary="Mission.",
        size_band="midsize",
        remote_posture="hybrid",
        hub_metros=("Denver CO",),
        industry_tags=("energy",),
    )
    p1 = DirectoryPack("1", "pack_a", "Pack A", "Desc", "Owner", (c1,))
    p2 = DirectoryPack("1", "pack_b", "Pack B", "Desc", "Owner", (c2,))

    res = validate_all_directory_packs((p1, p2))
    codes = {issue.code for issue in res.issues}
    assert "invalid_size_band" in codes
    assert "invalid_remote_posture" in codes
    assert "invalid_discovery_provider" in codes
    assert "cross_pack_duplicate_company" in codes


def test_watchlist_drafts_pass_the_company_source_registry_validator(tmp_path):
    import yaml

    from career_intel.company_directory import (
        load_all_directory_packs,
        to_watchlist_registry_draft,
    )
    from career_intel.company_sources import (
        load_company_career_source_registry,
        validate_company_source_registry,
    )

    companies = [c for pack in load_all_directory_packs() for c in pack.companies]
    drafts = [to_watchlist_registry_draft(c) for c in companies]
    # Location hints belong to the user's workspace, never the employer's office list.
    assert all(draft["location_filters"] == [] for draft in drafts)
    assert all(draft["enabled"] is False for draft in drafts)

    registry_path = tmp_path / "company_career_sources.yaml"
    registry_path.write_text(
        yaml.safe_dump({"schema_version": "1", "companies": drafts}, sort_keys=False),
        encoding="utf-8",
    )
    result = validate_company_source_registry(load_company_career_source_registry(registry_path))
    errors = [issue for issue in result.issues if issue.severity == "error"]
    assert errors == []


def test_structured_provider_needs_a_board_identifier(tmp_path):
    from career_intel.company_directory import (
        DirectoryCompany,
        DirectoryPack,
        validate_directory_pack,
    )

    company = DirectoryCompany(
        pack_id="sample_pack",
        canonical_company_name="Example Robotics",
        official_careers_url="https://careers.example.com/",
        careers_domain="careers.example.com",
        mission_summary="Example mission.",
        size_band="startup",
        remote_posture="hybrid",
        hub_metros=("Austin TX",),
        industry_tags=("robotics",),
        discovery_provider="greenhouse",
        source_identifier="",
    )
    assert company.has_structured_ats is False
    pack = DirectoryPack(
        schema_version="1",
        pack_id="sample_pack",
        display_name="Sample",
        description="Sample pack.",
        upkeep_owner="Example upkeep",
        companies=(company,),
    )
    codes = {issue.code for issue in validate_directory_pack(pack).issues}
    assert "missing_source_identifier" in codes


def test_directory_blocks_every_registry_aggregator():
    from career_intel.company_directory import BLOCKED_AGGREGATOR_DOMAINS
    from career_intel.company_sources import AGGREGATOR_DOMAINS

    assert {d.removeprefix("www.") for d in AGGREGATOR_DOMAINS} <= BLOCKED_AGGREGATOR_DOMAINS
