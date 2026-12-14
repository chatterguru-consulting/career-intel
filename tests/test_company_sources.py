from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
import yaml

from career_intel.adapters import create_discovery_adapter
from career_intel.adapters.ashby import AshbyPostingsAdapter, build_ashby_postings_url
from career_intel.adapters.greenhouse import (
    GreenhousePostingsAdapter,
    build_greenhouse_jobs_url,
)
from career_intel.adapters.lever import LeverPostingsAdapter, build_lever_postings_url
from career_intel.adapters.workday import (
    WorkdayPostingsAdapter,
    workday_source_contract,
)
from career_intel.cli import main
from career_intel.company_sources import (
    CompanyCareerSourceRegistry,
    CompanySourceRegistryError,
    load_company_career_source_registry,
    reconcile_company_sources,
    validate_company_source_registry,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_AUTOMATION_READY = [
    "Anduril",
    "Aerospace Corporation",
    "General Dynamics Mission Systems",
    "Leonardo DRS",
    "Johns Hopkins APL",
    "Shield AI",
    "IonQ",
    "Astranis",
    "BlackSky",
    "Terran Orbital",
    "Reliable Robotics",
    "AeroVironment",
    "CesiumAstro",
    "Slingshot Aerospace",
    "Palantir",
    "LeoLabs",
    "SES Space & Defense",
    "Thales Defense & Security",
]
NEW_APPROVED_SOURCE_EXPECTATIONS = {
    "CesiumAstro": {
        "provider": "lever",
        "identifier": "CesiumAstro",
        "endpoint": "https://api.lever.co/v0/postings/CesiumAstro?mode=json&skip=0&limit=5",
        "evidence": "https://jobs.lever.co/CesiumAstro",
    },
    "Slingshot Aerospace": {
        "provider": "ashby",
        "identifier": "slingshot-aerospace",
        "endpoint": "https://api.ashbyhq.com/posting-api/job-board/slingshot-aerospace?includeCompensation=true",
        "evidence": "https://jobs.ashbyhq.com/slingshot-aerospace",
    },
    "Palantir": {
        "provider": "lever",
        "identifier": "palantir",
        "endpoint": "https://api.lever.co/v0/postings/palantir?mode=json&skip=0&limit=5",
        "evidence": "https://jobs.lever.co/palantir",
    },
    "LeoLabs": {
        "provider": "greenhouse",
        "identifier": "leolabsinc",
        "endpoint": "https://boards-api.greenhouse.io/v1/boards/leolabsinc/jobs",
        "evidence": "https://job-boards.greenhouse.io/leolabsinc",
    },
    "Anduril": {
        "provider": "greenhouse",
        "identifier": "andurilindustries",
        "endpoint": "https://boards-api.greenhouse.io/v1/boards/andurilindustries/jobs",
        "evidence": "https://job-boards.greenhouse.io/andurilindustries",
    },
    "Astranis": {
        "provider": "greenhouse",
        "identifier": "astranis",
        "endpoint": "https://boards-api.greenhouse.io/v1/boards/astranis/jobs",
        "evidence": "https://job-boards.greenhouse.io/astranis",
    },
    "BlackSky": {
        "provider": "greenhouse",
        "identifier": "blacksky",
        "endpoint": "https://boards-api.greenhouse.io/v1/boards/blacksky/jobs",
        "evidence": "https://job-boards.greenhouse.io/blacksky",
    },
    "IonQ": {
        "provider": "greenhouse",
        "identifier": "ionq",
        "endpoint": "https://boards-api.greenhouse.io/v1/boards/ionq/jobs",
        "evidence": "https://job-boards.greenhouse.io/ionq",
    },
    "Terran Orbital": {
        "provider": "greenhouse",
        "identifier": "terranorbitalcorporation",
        "endpoint": "https://boards-api.greenhouse.io/v1/boards/terranorbitalcorporation/jobs",
        "evidence": "https://job-boards.greenhouse.io/terranorbitalcorporation",
    },
    "Aerospace Corporation": {
        "provider": "workday",
        "identifier": "aero",
        "endpoint": "https://aero.wd5.myworkdayjobs.com/wday/cxs/aero/External/jobs",
        "evidence": "https://aero.wd5.myworkdayjobs.com/External",
    },
    "AeroVironment": {
        "provider": "workday",
        "identifier": "avav",
        "endpoint": "https://avav.wd1.myworkdayjobs.com/wday/cxs/avav/AVAV/jobs",
        "evidence": "https://avav.wd1.myworkdayjobs.com/AVAV",
    },
}


def _entry(**overrides):
    values = {
        "canonical_company_name": "Example Defense Systems",
        "aliases": [],
        "official_careers_url": "https://careers.example.com/jobs",
        "careers_domain": "careers.example.com",
        "discovery_provider": "unknown",
        "application_ats_provider": "unknown",
        "provider_evidence_url": "",
        "discovery_mode": "public_career_page",
        "source_identifier": "",
        "source_policy_status": "needs_review",
        "source_policy_notes": "Official careers page verified; adapter access not reviewed.",
        "source_policy_reviewed_at": "2026-07-12",
        "priority": "high",
        "enabled": True,
        "location_filters": ["remote", "Maryland", "Virginia", "Washington DC"],
        "domain_filters": ["radar", "RF", "systems engineering"],
        "notes": "",
    }
    values.update(overrides)
    return values


def _write_registry(path: Path, entries, **top_level):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": "1", "companies": entries}
    payload.update(top_level)
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _load(tmp_path, entries, **top_level):
    return load_company_career_source_registry(
        _write_registry(tmp_path / "company_career_sources.yaml", entries, **top_level)
    )


def _codes(validation):
    return {issue.code for issue in validation.issues}


def test_loads_valid_registry_and_preserves_unknown_fields(tmp_path):
    registry = _load(
        tmp_path,
        [_entry(aliases=["Example Defense"], future_adapter_hint="keep me")],
        registry_notes="public-safe seed registry",
    )

    entry = registry.find("Example Defense")
    validation = validate_company_source_registry(registry, today=date(2026, 7, 12))

    assert registry.extra_fields["registry_notes"] == "public-safe seed registry"
    assert entry.canonical_company_name == "Example Defense Systems"
    assert entry.extra_fields["future_adapter_hint"] == "keep me"
    assert validation.error_count == 0
    assert "unknown_optional_field" in _codes(validation)


def test_enabled_requires_real_yaml_boolean(tmp_path):
    false_registry = _load(tmp_path / "false", [_entry(enabled=False)])
    true_registry = _load(tmp_path / "true", [_entry(enabled=True)])

    assert false_registry.find("Example Defense Systems").enabled is False
    assert true_registry.find("Example Defense Systems").enabled is True

    quoted = tmp_path / "quoted.yaml"
    _write_registry(quoted, [_entry(enabled="false")])
    with pytest.raises(CompanySourceRegistryError, match="YAML boolean"):
        load_company_career_source_registry(quoted)

    numeric = tmp_path / "numeric.yaml"
    _write_registry(numeric, [_entry(enabled=1)])
    with pytest.raises(CompanySourceRegistryError, match="YAML boolean"):
        load_company_career_source_registry(numeric)


def test_malformed_yaml_and_invalid_structure_fail(tmp_path):
    malformed = tmp_path / "malformed.yaml"
    malformed.write_text("{not valid yaml", encoding="utf-8")
    with pytest.raises(CompanySourceRegistryError, match="Malformed YAML"):
        load_company_career_source_registry(malformed)

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text("schema_version: '1'\ncompanies: {}\n", encoding="utf-8")
    with pytest.raises(CompanySourceRegistryError, match="companies"):
        load_company_career_source_registry(invalid)


def test_validation_detects_duplicate_names_and_alias_collisions(tmp_path):
    registry = _load(
        tmp_path,
        [
            _entry(
                canonical_company_name="Alpha Defense",
                aliases=["Shared Alias", "Bravo Defense"],
                official_careers_url="https://alpha.example.com/careers",
                careers_domain="alpha.example.com",
            ),
            _entry(
                canonical_company_name="Bravo Defense",
                aliases=["Shared Alias"],
                official_careers_url="https://bravo.example.com/careers",
                careers_domain="bravo.example.com",
            ),
            _entry(
                canonical_company_name="Alpha Defense",
                aliases=["Alpha Duplicate"],
                official_careers_url="https://duplicate.example.com/careers",
                careers_domain="duplicate.example.com",
            ),
        ],
    )

    validation = validate_company_source_registry(registry, today=date(2026, 7, 12))

    assert {
        "duplicate_canonical_company",
        "alias_collision",
        "alias_to_canonical_collision",
    } <= _codes(validation)


@pytest.mark.parametrize(
    "overrides, expected_code",
    [
        (
            {"official_careers_url": "https://www.linkedin.com/jobs/view/123"},
            "aggregator_url_as_official_source",
        ),
        (
            {"official_careers_url": "ftp://careers.example.com/jobs"},
            "invalid_official_careers_url",
        ),
        (
            {"official_careers_url": "https://user:pass@careers.example.com/jobs"},
            "url_contains_credentials",
        ),
        (
            {"official_careers_url": "https://careers.example.com/jobs#details"},
            "url_contains_fragment",
        ),
        (
            {"careers_domain": "https://careers.example.com/jobs"},
            "invalid_careers_domain",
        ),
        ({"discovery_mode": "rss"}, "invalid_discovery_mode"),
        ({"discovery_provider": "bogus"}, "invalid_discovery_provider"),
        ({"application_ats_provider": "bogus"}, "invalid_application_ats_provider"),
        ({"source_policy_status": "approved"}, "invalid_source_policy_status"),
        ({"priority": "urgent"}, "invalid_priority"),
        (
            {
                "discovery_provider": "lever",
                "application_ats_provider": "lever",
                "provider_evidence_url": "not-a-url",
            },
            "invalid_provider_evidence_url",
        ),
    ],
)
def test_validation_rejects_invalid_source_metadata(tmp_path, overrides, expected_code):
    registry = _load(tmp_path, [_entry(**overrides)])

    validation = validate_company_source_registry(registry, today=date(2026, 7, 12))

    assert expected_code in _codes(validation)


def test_structured_source_requires_provider_identifier_and_approved_policy(tmp_path):
    registry = _load(
        tmp_path,
        [
            _entry(
                discovery_mode="structured_api",
                discovery_provider="unknown",
                source_identifier="",
                source_policy_status="needs_review",
            )
        ],
    )

    validation = validate_company_source_registry(registry, today=date(2026, 7, 12))

    assert {
        "structured_source_missing_provider",
        "structured_source_missing_identifier",
        "structured_source_policy_not_approved",
    } <= _codes(validation)
    assert registry.automation_ready_entries(validation) == []


def test_readiness_requires_approved_enabled_valid_source(tmp_path):
    registry = _load(
        tmp_path,
        [
            _entry(
                canonical_company_name="Ready Structured",
                aliases=["ReadyCo"],
                official_careers_url="https://boards.greenhouse.io/ready",
                careers_domain="boards.greenhouse.io",
                discovery_provider="greenhouse",
                application_ats_provider="greenhouse",
                provider_evidence_url="https://boards.greenhouse.io/ready",
                discovery_mode="structured_api",
                source_identifier="ready",
                source_policy_status="approved_structured_public",
                source_policy_reviewed_at="2026-07-12",
            ),
            _entry(
                canonical_company_name="Needs Review",
                official_careers_url="https://needs.example.com/careers",
                careers_domain="needs.example.com",
            ),
            _entry(
                canonical_company_name="Manual Only",
                official_careers_url="https://manual.example.com/careers",
                careers_domain="manual.example.com",
                discovery_mode="manual_only",
                source_policy_status="manual_only",
            ),
            _entry(
                canonical_company_name="Disabled Approved",
                official_careers_url="https://disabled.example.com/careers",
                careers_domain="disabled.example.com",
                discovery_provider="lever",
                application_ats_provider="lever",
                provider_evidence_url="https://jobs.lever.co/disabled",
                discovery_mode="public_career_page",
                source_policy_status="approved_public_page",
                source_policy_reviewed_at="2026-07-12",
                enabled=False,
            ),
        ],
    )

    validation = validate_company_source_registry(registry, today=date(2026, 7, 12))

    assert validation.error_count == 0
    assert [
        entry.canonical_company_name
        for entry in registry.automation_ready_entries(validation)
    ] == ["Ready Structured"]


def test_approved_sources_need_review_dates_and_consistent_modes(tmp_path):
    registry = _load(
        tmp_path,
        [
            _entry(
                canonical_company_name="Missing Review Date",
                official_careers_url="https://missing.example.com/careers",
                careers_domain="missing.example.com",
                discovery_provider="lever",
                application_ats_provider="lever",
                provider_evidence_url="https://jobs.lever.co/missing",
                source_policy_status="approved_public_page",
                source_policy_reviewed_at="",
            ),
            _entry(
                canonical_company_name="Wrong Mode",
                official_careers_url="https://wrong.example.com/careers",
                careers_domain="wrong.example.com",
                discovery_provider="lever",
                application_ats_provider="lever",
                provider_evidence_url="https://jobs.lever.co/wrong",
                discovery_mode="public_career_page",
                source_policy_status="approved_structured_public",
            ),
            _entry(
                canonical_company_name="Stale Approved",
                official_careers_url="https://stale.example.com/careers",
                careers_domain="stale.example.com",
                discovery_provider="lever",
                application_ats_provider="lever",
                provider_evidence_url="https://jobs.lever.co/stale",
                discovery_mode="public_career_page",
                source_policy_status="approved_public_page",
                source_policy_reviewed_at="2025-01-01",
            ),
        ],
    )

    validation = validate_company_source_registry(registry, today=date(2026, 7, 12))

    assert "approved_source_missing_review_date" in _codes(validation)
    assert "approved_structured_policy_mode_mismatch" in _codes(validation)
    assert "stale_source_policy_review" in _codes(validation)


def test_provider_fields_are_distinct_and_require_public_evidence(tmp_path):
    distinct = _load(
        tmp_path / "distinct",
        [
            _entry(
                discovery_provider="lever",
                application_ats_provider="workday",
                provider_evidence_url="https://jobs.lever.co/example",
            )
        ],
    )
    missing_evidence = _load(
        tmp_path / "missing_evidence",
        [
            _entry(
                discovery_provider="lever",
                application_ats_provider="workday",
                provider_evidence_url="",
            )
        ],
    )
    approved_unknown = _load(
        tmp_path / "approved_unknown",
        [
            _entry(
                source_policy_status="approved_public_page",
                source_policy_reviewed_at="2026-07-12",
            )
        ],
    )

    entry = distinct.find("Example Defense Systems")
    assert entry.discovery_provider == "lever"
    assert entry.application_ats_provider == "workday"
    assert (
        validate_company_source_registry(distinct, today=date(2026, 7, 12)).error_count
        == 0
    )

    assert "provider_classification_missing_evidence" in _codes(
        validate_company_source_registry(missing_evidence, today=date(2026, 7, 12))
    )
    approved_codes = _codes(
        validate_company_source_registry(approved_unknown, today=date(2026, 7, 12))
    )
    assert "approved_source_missing_discovery_provider" in approved_codes
    assert approved_unknown.automation_ready_entries() == []


def test_supported_provider_list_includes_ashby_and_phenom(tmp_path):
    registry = _load(
        tmp_path,
        [
            _entry(
                canonical_company_name="Ashby Source",
                official_careers_url="https://ashby.example.com/jobs",
                careers_domain="ashby.example.com",
                discovery_provider="ashby",
                application_ats_provider="ashby",
                provider_evidence_url="https://jobs.ashbyhq.com/example",
            ),
            _entry(
                canonical_company_name="Phenom Source",
                official_careers_url="https://phenom.example.com/jobs",
                careers_domain="phenom.example.com",
                discovery_provider="phenom",
                application_ats_provider="workday",
                provider_evidence_url="https://phenom.example.com/jobs",
            ),
        ],
    )

    assert (
        validate_company_source_registry(registry, today=date(2026, 7, 12)).error_count
        == 0
    )


def test_validation_surfaces_duplicate_urls_domains_and_source_identifiers(tmp_path):
    registry = _load(
        tmp_path,
        [
            _entry(
                canonical_company_name="First Source",
                official_careers_url="https://first.example.com/careers",
                careers_domain="first.example.com",
                discovery_provider="lever",
                application_ats_provider="lever",
                provider_evidence_url="https://jobs.lever.co/shared",
                discovery_mode="structured_api",
                source_identifier="shared-id",
                source_policy_status="approved_structured_public",
            ),
            _entry(
                canonical_company_name="Second Source",
                aliases=["Second"],
                official_careers_url="https://first.example.com/careers/",
                careers_domain="first.example.com",
                discovery_provider="lever",
                application_ats_provider="lever",
                provider_evidence_url="https://jobs.lever.co/shared",
                discovery_mode="structured_api",
                source_identifier="shared-id",
                source_policy_status="approved_structured_public",
            ),
        ],
    )

    validation = validate_company_source_registry(registry, today=date(2026, 7, 12))

    assert "duplicate_provider_source_identifier" in _codes(validation)
    assert "duplicate_official_careers_url" in _codes(validation)
    assert "duplicate_careers_domain" in _codes(validation)
    assert registry.automation_ready_entries(validation) == []


def test_reconciliation_reports_exact_alias_uncovered_orphan_and_ambiguous_matches(
    tmp_path,
):
    target_config = {
        "target_companies": {
            "core": [
                "Example Defense Systems",
                "Alias Target",
                "Uncovered Target",
                "Target One",
                "Target Two",
            ]
        },
        "aliases": {
            "Alias Target": ["AliasCo"],
            "Target One": ["Shared Target Alias"],
            "Target Two": ["Shared Target Alias"],
        },
    }
    registry = _load(
        tmp_path,
        [
            _entry(canonical_company_name="Example Defense Systems"),
            _entry(
                canonical_company_name="AliasCo Careers",
                aliases=["AliasCo"],
                official_careers_url="https://alias.example.com/careers",
                careers_domain="alias.example.com",
            ),
            _entry(
                canonical_company_name="Outside Company",
                official_careers_url="https://outside.example.com/careers",
                careers_domain="outside.example.com",
            ),
            _entry(
                canonical_company_name="Ambiguous Registry",
                aliases=["Shared Target Alias"],
                official_careers_url="https://ambiguous.example.com/careers",
                careers_domain="ambiguous.example.com",
            ),
        ],
    )

    reconciliation = reconcile_company_sources(target_config, registry)

    assert (
        reconciliation.exact_matches["Example Defense Systems"]
        == "Example Defense Systems"
    )
    assert reconciliation.alias_matches["AliasCo Careers"] == "Alias Target"
    assert "Uncovered Target" in reconciliation.uncovered_target_companies
    assert "Outside Company" in reconciliation.orphan_registry_entries
    assert reconciliation.ambiguous_matches["Ambiguous Registry"] == [
        "Target One",
        "Target Two",
    ]


def test_committed_company_source_registry_is_conservative_and_reconciles():
    sources_path = REPO_ROOT / "config" / "company_career_sources.yaml"
    targets_path = REPO_ROOT / "config" / "target_companies.yaml"
    if not sources_path.is_file() or not targets_path.is_file():
        pytest.skip("Owner-private repo config files not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    target_config = yaml.safe_load(
        targets_path.read_text(encoding="utf-8")
    )
    validation = validate_company_source_registry(registry, today=date(2026, 7, 16))
    reconciliation = reconcile_company_sources(
        target_config, registry, validation=validation
    )

    assert validation.error_count == 0
    assert "missing_official_careers_url" in _codes(validation)
    assert len(registry.companies) >= 25
    assert reconciliation.automation_ready_companies == EXPECTED_AUTOMATION_READY
    assert reconciliation.orphan_registry_entries == []
    bluehalo = registry.find("BlueHalo")
    capella = registry.find("Capella Space")
    ionq = registry.find("IonQ")
    terran = registry.find("Terran Orbital")
    shield = registry.find("Shield AI")
    reliable = registry.find("Reliable Robotics")
    assert shield.is_automation_ready is True
    assert shield.discovery_provider == "lever"
    assert shield.source_identifier == "shieldai"
    assert reliable.is_automation_ready is True
    assert reliable.discovery_provider == "ashby"
    assert reliable.source_identifier == "reliable-robotics"
    assert bluehalo.parent_company == "AeroVironment"
    assert bluehalo.shared_source_with == "AeroVironment"
    assert bluehalo.is_automation_ready is False
    assert "BlueHalo" in reconciliation.disabled_companies
    assert capella.parent_company == "IonQ"
    assert capella.shared_source_with == "IonQ"
    assert capella.is_automation_ready is False
    assert ionq.is_automation_ready is True
    assert ionq.source_identifier == "ionq"
    assert terran.parent_company == "Lockheed Martin"
    assert terran.shared_source_with == ""


@pytest.mark.parametrize(
    "company, expectation", NEW_APPROVED_SOURCE_EXPECTATIONS.items()
)
def test_new_approved_sources_use_existing_provider_adapters_and_expected_endpoints(
    company, expectation
):
    sources_path = REPO_ROOT / "config" / "company_career_sources.yaml"
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    source = registry.find(company)

    adapter = create_discovery_adapter(source)

    assert source.discovery_provider == expectation["provider"]
    assert source.application_ats_provider == expectation["provider"]
    assert source.source_identifier == expectation["identifier"]
    assert source.provider_evidence_url == expectation["evidence"]
    assert source.source_policy_status == "approved_structured_public"
    if expectation["provider"] == "lever":
        assert isinstance(adapter, LeverPostingsAdapter)
        assert (
            build_lever_postings_url(source.source_identifier, limit=5)
            == expectation["endpoint"]
        )
    elif expectation["provider"] == "ashby":
        assert isinstance(adapter, AshbyPostingsAdapter)
        assert (
            build_ashby_postings_url(source.source_identifier)
            == expectation["endpoint"]
        )
    elif expectation["provider"] == "greenhouse":
        assert isinstance(adapter, GreenhousePostingsAdapter)
        assert (
            build_greenhouse_jobs_url(source.source_identifier)
            == expectation["endpoint"]
        )
    else:
        assert isinstance(adapter, WorkdayPostingsAdapter)
        assert workday_source_contract(source).search_url == expectation["endpoint"]


@pytest.mark.parametrize("company", NEW_APPROVED_SOURCE_EXPECTATIONS)
def test_incomplete_policy_evidence_blocks_new_source_automation_readiness(company):
    sources_path = REPO_ROOT / "config" / "company_career_sources.yaml"
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    source = registry.find(company)
    incomplete = CompanyCareerSourceRegistry(
        schema_version="1",
        companies=[replace(source, provider_evidence_url="")],
    )

    validation = validate_company_source_registry(incomplete, today=date(2026, 7, 14))

    assert validation.error_count > 0
    assert incomplete.automation_ready_entries(validation) == []


def test_sources_cli_list_show_validate_coverage_and_filters(tmp_path, capsys):
    root = tmp_path
    config_dir = root / "config"
    _write_registry(
        config_dir / "company_career_sources.yaml",
        [
            _entry(
                canonical_company_name="Ready Structured",
                aliases=["ReadyCo"],
                official_careers_url="https://boards.greenhouse.io/ready",
                careers_domain="boards.greenhouse.io",
                discovery_provider="greenhouse",
                application_ats_provider="workday",
                provider_evidence_url="https://boards.greenhouse.io/ready",
                discovery_mode="structured_api",
                source_identifier="ready",
                source_policy_status="approved_structured_public",
                source_policy_reviewed_at="2026-07-12",
                priority="high",
            ),
            _entry(
                canonical_company_name="Needs Review",
                aliases=["NeedsCo"],
                official_careers_url="https://needs.example.com/careers",
                careers_domain="needs.example.com",
                discovery_provider="workday",
                application_ats_provider="workday",
                provider_evidence_url="https://needs.example.com/careers",
                priority="medium",
            ),
        ],
    )
    (config_dir / "target_companies.yaml").write_text(
        """target_companies:
  core: [Ready Structured, Needs Review]
aliases:
  Ready Structured: [ReadyCo]
  Needs Review: [NeedsCo]
""",
        encoding="utf-8",
    )

    assert main(["sources", "--root", str(root), "validate"]) == 0
    assert "status: ok" in capsys.readouterr().out

    assert main(["sources", "--root", str(root), "list"]) == 0
    list_output = capsys.readouterr().out
    assert "Discovery Priority" in list_output
    assert "Discovery Provider" in list_output
    assert "Ready Structured" in list_output
    assert "Needs Review" in list_output

    assert main(["sources", "--root", str(root), "list", "--ready"]) == 0
    ready_output = capsys.readouterr().out
    assert "Ready Structured" in ready_output
    assert "Needs Review" not in ready_output

    assert main(["sources", "--root", str(root), "list", "--priority", "high"]) == 0
    assert "Ready Structured" in capsys.readouterr().out

    assert main(["sources", "--root", str(root), "list", "--provider", "workday"]) == 0
    assert "Needs Review" in capsys.readouterr().out

    assert (
        main(["sources", "--root", str(root), "list", "--policy", "needs_review"]) == 0
    )
    assert "Needs Review" in capsys.readouterr().out

    assert main(["sources", "--root", str(root), "show", "ReadyCo"]) == 0
    show_output = capsys.readouterr().out
    assert "automation_ready: yes" in show_output
    assert "discovery_provider: greenhouse" in show_output
    assert "application_ats_provider: workday" in show_output
    assert "target_reconciliation: exact target match: Ready Structured" in show_output

    assert main(["sources", "--root", str(root), "coverage"]) == 0
    coverage_output = capsys.readouterr().out
    assert "automation_ready_companies: 1" in coverage_output
    assert "uncovered_target_companies: 0" in coverage_output
    assert "uncovered_core_domain_targets:" in coverage_output


def test_sources_cli_shows_bluehalo_relationship_without_readiness(capsys):
    if not (REPO_ROOT / "config" / "company_career_sources.yaml").is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    assert main(["sources", "--root", str(REPO_ROOT), "show", "BlueHalo"]) == 0

    output = capsys.readouterr().out
    assert "automation_ready: no" in output
    assert "parent_company: AeroVironment" in output
    assert "shared_source_with: AeroVironment" in output


def test_company_source_docs_define_discovery_priority_not_employer_rank():
    docs = (REPO_ROOT / "docs" / "company_career_source_registry.md").read_text(
        encoding="utf-8"
    )

    assert "discovery/search priority only" in docs
    assert "It is not an employer ranking" in docs
    assert "Actual opportunity scoring remains job-specific" in docs


def test_sources_cli_does_not_break_existing_report_command(tmp_path, capsys):
    root = tmp_path
    (root / "config").mkdir()
    (root / "data" / "raw" / "job_posts").mkdir(parents=True)
    (root / "data" / "raw" / "contracting_opportunities").mkdir(parents=True)
    (root / "reports").mkdir()
    (root / "PROFILE.md").write_text("Radar RF systems engineering", encoding="utf-8")
    (root / "config" / "scoring.yaml").write_text("", encoding="utf-8")

    assert main(["--root", str(root), "--week", "2026-W27"]) == 0

    assert "Wrote" in capsys.readouterr().out
    assert (root / "reports" / "weekly_report.md").exists()
