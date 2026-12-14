from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import yaml

from career_intel.adapters.base import (
    DiscoveryAdapterError,
    DiscoveryOptions,
    DiscoveryProviderError,
    DiscoveryRunResult,
)
from career_intel.cli import main
from career_intel.company_sources import (
    CompanyCareerSource,
    load_company_career_source_registry,
)
from career_intel.discovery import (
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    ensure_candidate_id,
    load_candidate,
    save_candidate,
)
from career_intel.discovery_last_good import DiscoveryLastGoodError
from career_intel.discovery_scanner import (
    MAX_DISCOVERY_WORKERS,
    DiscoveryScanner,
    DiscoveryScanPolicyError,
    ordered_discovery_sources,
)

EXPECTED_COMMITTED_SCAN_ORDER = [
    "Aerospace Corporation",
    "Anduril",
    "Astranis",
    "BlackSky",
    "CesiumAstro",
    "General Dynamics Mission Systems",
    "IonQ",
    "Johns Hopkins APL",
    "LeoLabs",
    "Leonardo DRS",
    "Reliable Robotics",
    "SES Space & Defense",
    "Slingshot Aerospace",
    "Terran Orbital",
    "Thales Defense & Security",
    "AeroVironment",
    "Palantir",
    "Shield AI",
]
EXPECTED_COMMITTED_SOURCE_NAMES = {
    "Aerospace Corporation": "Workday/aero/External",
    "Anduril": "Greenhouse/andurilindustries",
    "Astranis": "Greenhouse/astranis",
    "BlackSky": "Greenhouse/blacksky",
    "CesiumAstro": "Lever",
    "General Dynamics Mission Systems": "iCIMS",
    "IonQ": "Greenhouse/ionq",
    "Johns Hopkins APL": "JHU APL",
    "Leonardo DRS": "SuccessFactors/careers.leonardodrs.com",
    "LeoLabs": "Greenhouse/leolabsinc",
    "Reliable Robotics": "Ashby/reliable-robotics",
    "SES Space & Defense": "SuccessFactors/careers.sessd.com",
    "Slingshot Aerospace": "Ashby/slingshot-aerospace",
    "Terran Orbital": "Greenhouse/terranorbitalcorporation",
    "Thales Defense & Security": "SuccessFactors/careers.thalesdsi.com",
    "AeroVironment": "Workday/avav/AVAV",
    "Palantir": "Lever",
    "Shield AI": "Lever",
}


def _source(
    name: str,
    *,
    provider: str = "lever",
    application_provider: str = "workday",
    priority: str = "high",
    enabled: bool = True,
    mode: str = "structured_api",
    policy: str = "approved_structured_public",
    reviewed_at: str = "2026-07-12",
    identifier: str | None = None,
) -> CompanyCareerSource:
    return CompanyCareerSource(
        canonical_company_name=name,
        official_careers_url=f"https://{name.lower().replace(' ', '-')}.example/careers",
        careers_domain=f"{name.lower().replace(' ', '-')}.example",
        discovery_provider=provider,
        application_ats_provider=application_provider,
        provider_evidence_url=f"https://jobs.example/{name.lower().replace(' ', '-')}",
        discovery_mode=mode,
        source_identifier=identifier or name.lower().replace(" ", "-"),
        source_policy_status=policy,
        source_policy_notes="Fake public-safe source for tests.",
        source_policy_reviewed_at=reviewed_at,
        priority=priority,
        enabled=enabled,
    )


def _entry(source: CompanyCareerSource) -> dict:
    return {
        "canonical_company_name": source.canonical_company_name,
        "official_careers_url": source.official_careers_url,
        "careers_domain": source.careers_domain,
        "discovery_provider": source.discovery_provider,
        "application_ats_provider": source.application_ats_provider,
        "provider_evidence_url": source.provider_evidence_url,
        "discovery_mode": source.discovery_mode,
        "source_identifier": source.source_identifier,
        "source_policy_status": source.source_policy_status,
        "source_policy_notes": source.source_policy_notes,
        "source_policy_reviewed_at": source.source_policy_reviewed_at,
        "priority": source.priority,
        "enabled": source.enabled,
    }


def _write_registry(
    root: Path, sources: list[CompanyCareerSource], *, schema_version: str = "1"
) -> None:
    config_dir = root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "company_career_sources.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": schema_version,
                "companies": [_entry(source) for source in sources],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def _candidate(
    company: str,
    external_id: str,
    *,
    source_name: str = "FakeProvider",
    url: str | None = None,
    title: str = "Principal Radar Systems Engineer",
    employment: str = "FullTime",
) -> DiscoveryCandidate:
    canonical_url = (
        url or f"https://jobs.example/{company.lower().replace(' ', '-')}/{external_id}"
    )
    candidate = DiscoveryCandidate(
        source_external_id=external_id,
        source_name=source_name,
        source_type="structured_public_api",
        lead_source_name=f"{company} / FakeProvider",
        lead_source_url=f"https://jobs.example/{company.lower().replace(' ', '-')}",
        canonical_source_name=f"{company} / FakeProvider",
        canonical_source_url=canonical_url,
        adapter_name="fake_batch_adapter",
        adapter_version="1",
        discovered_at="2026-07-13T10:00:00Z",
        source_updated_at="2026-07-12T10:00:00Z",
        retrieved_at="2026-07-13T10:00:00Z",
        source_policy="approved_structured_public",
        title=title,
        company=company,
        location="Remote",
        work_model="Remote",
        compensation_text="$250,000",
        opportunity_type="W-2 job",
        short_excerpt="Fake public-safe discovery candidate.",
        public_content="Fake public-safe radar, RF, and systems engineering opportunity.",
        public_content_available=True,
        conflict_review_status="needs review",
        created_at="2026-07-13T10:00:00Z",
        updated_at="2026-07-13T10:00:00Z",
    )
    if source_name.lower().startswith("ashby"):
        candidate.extra_fields["ashby_employment_type"] = employment
    else:
        candidate.extra_fields["lever_commitment"] = employment
    ensure_candidate_id(candidate)
    return candidate


class FakeAdapter:
    def __init__(self, outcomes, source):
        self.outcomes = outcomes
        self.source = source

    def discover(self, source, options):
        outcome = self.outcomes.get(source.canonical_company_name)
        if isinstance(outcome, Exception):
            raise outcome
        candidates = list(outcome or [])
        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider=source.discovery_provider.title(),
            mode="dry-run" if options.dry_run else "write",
            fetched_count=len(candidates),
            normalized_count=len(candidates),
            warnings=(
                ["candidate warning"]
                if source.canonical_company_name.endswith("Warning")
                else []
            ),
            candidates=candidates,
        )


def _patch_factory(monkeypatch, outcomes, calls):
    import career_intel.discovery_scanner as scanner_module

    def fake_factory(source, transport=None):
        calls.append(
            (
                source.canonical_company_name,
                source.discovery_provider,
                source.application_ats_provider,
            )
        )
        return FakeAdapter(outcomes, source)

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", fake_factory)


def test_batch_committed_config_selects_current_ready_sources_in_priority_order():
    sources_path = Path("config/company_career_sources.yaml")
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    registry = load_company_career_source_registry(sources_path)
    ready = ordered_discovery_sources(registry.automation_ready_entries())

    assert [
        source.canonical_company_name for source in ready
    ] == EXPECTED_COMMITTED_SCAN_ORDER
    assert [source.discovery_provider for source in ready] == [
        "workday",
        "greenhouse",
        "greenhouse",
        "greenhouse",
        "lever",
        "icims",
        "greenhouse",
        "jhuapl",
        "greenhouse",
        "successfactors",
        "ashby",
        "successfactors",
        "ashby",
        "greenhouse",
        "successfactors",
        "workday",
        "lever",
        "lever",
    ]


def test_scan_all_committed_config_uses_ready_sources_without_hard_coded_names(
    tmp_path, monkeypatch
):
    sources_path = Path("config/company_career_sources.yaml")
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "company_career_sources.yaml").write_text(
        sources_path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    calls = []
    outcomes = {
        company: [
            _candidate(
                company,
                company.lower().replace(" ", "-"),
                source_name=EXPECTED_COMMITTED_SOURCE_NAMES[company],
            )
        ]
        for company in EXPECTED_COMMITTED_SCAN_ORDER
    }
    _patch_factory(monkeypatch, outcomes, calls)

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5)
    )

    assert result.exit_code == 0
    assert [
        outcome.company for outcome in result.outcomes
    ] == EXPECTED_COMMITTED_SCAN_ORDER
    assert [call[0] for call in calls] == EXPECTED_COMMITTED_SCAN_ORDER
    assert result.would_add_count == len(EXPECTED_COMMITTED_SCAN_ORDER)
    assert not (tmp_path / "data" / "discovery").exists()


def test_scan_all_committed_config_shares_duplicate_index_across_new_sources(
    tmp_path, monkeypatch
):
    sources_path = Path("config/company_career_sources.yaml")
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "company_career_sources.yaml").write_text(
        sources_path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    shared_url = "https://jobs.example/shared/high-confidence"
    outcomes = {
        company: [
            _candidate(
                company,
                company.lower().replace(" ", "-"),
                source_name=EXPECTED_COMMITTED_SOURCE_NAMES[company],
            )
        ]
        for company in EXPECTED_COMMITTED_SCAN_ORDER
    }
    outcomes["Anduril"] = [
        _candidate(
            "Anduril",
            "one",
            source_name=EXPECTED_COMMITTED_SOURCE_NAMES["Anduril"],
            url=shared_url,
        )
    ]
    outcomes["Astranis"] = [
        _candidate(
            "Astranis",
            "two",
            source_name=EXPECTED_COMMITTED_SOURCE_NAMES["Astranis"],
            url=shared_url,
        )
    ]
    _patch_factory(monkeypatch, outcomes, [])

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5)
    )

    assert result.would_add_count == len(EXPECTED_COMMITTED_SCAN_ORDER) - 1
    assert result.already_known_count == 1
    astranis = next(
        outcome for outcome in result.outcomes if outcome.company == "Astranis"
    )
    assert astranis.already_known_count == 1


def test_scan_all_included_companies_keep_ready_order_and_shared_duplicate_index(
    tmp_path, monkeypatch
):
    sources = [
        _source("Zulu Ready", priority="medium"),
        _source("Alpha Ready", priority="high"),
        _source("Beta Ready", priority="high"),
    ]
    _write_registry(tmp_path, sources)
    shared_url = "https://jobs.example/shared/selected-role"
    calls = []
    outcomes = {
        "Alpha Ready": [_candidate("Alpha Ready", "alpha", url=shared_url)],
        "Beta Ready": [_candidate("Beta Ready", "beta", url=shared_url)],
        "Zulu Ready": [_candidate("Zulu Ready", "zulu")],
    }
    _patch_factory(monkeypatch, outcomes, calls)

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5),
        included_companies={"Beta Ready", "Alpha Ready"},
    )

    assert [call[0] for call in calls] == ["Alpha Ready", "Beta Ready"]
    assert [outcome.company for outcome in result.outcomes] == [
        "Alpha Ready",
        "Beta Ready",
    ]
    assert result.would_add_count == 1
    assert result.already_known_count == 1
    assert not (tmp_path / "data" / "discovery").exists()


def test_scan_all_rejects_unknown_included_company_before_adapter_or_queue_access(
    tmp_path, monkeypatch
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    calls = []
    _patch_factory(monkeypatch, {"Alpha Ready": []}, calls)

    result = DiscoveryScanner(tmp_path).scan_all(included_companies={"Not Approved"})

    assert result.outcomes == []
    assert "not automation-ready" in result.selection_error
    assert calls == []
    assert not (tmp_path / "data").exists()


def test_scan_all_reports_progress_for_success_warning_policy_and_provider_failure(
    tmp_path, monkeypatch
):
    sources = [
        _source("Alpha Ready"),
        _source("Beta Warning"),
        _source("Delta Policy Failure"),
        _source("Gamma Failure"),
    ]
    _write_registry(tmp_path, sources)
    outcomes = {
        "Alpha Ready": [_candidate("Alpha Ready", "alpha")],
        "Beta Warning": [_candidate("Beta Warning", "beta")],
        "Delta Policy Failure": DiscoveryAdapterError("fake adapter policy failure"),
        "Gamma Failure": DiscoveryProviderError("fake provider unavailable"),
    }
    _patch_factory(monkeypatch, outcomes, [])
    progress = []

    result = DiscoveryScanner(tmp_path).scan_all(
        progress_callback=lambda outcome, completed, total: progress.append(
            (outcome.company, outcome.status, completed, total)
        )
    )

    assert [outcome.status for outcome in result.outcomes] == [
        "success",
        "success_with_warnings",
        "policy_error",
        "provider_error",
    ]
    assert progress == [
        ("Alpha Ready", "success", 1, 4),
        ("Beta Warning", "success_with_warnings", 2, 4),
        ("Delta Policy Failure", "policy_error", 3, 4),
        ("Gamma Failure", "provider_error", 4, 4),
    ]


def test_opt_in_concurrency_overlaps_calls_but_keeps_deterministic_deduplication(
    tmp_path,
    monkeypatch,
):
    sources = [
        _source("Alpha Ready", priority="high"),
        _source("Beta Ready", priority="high"),
        _source("Gamma Ready", priority="medium"),
    ]
    _write_registry(tmp_path, sources)
    shared_url = "https://jobs.example/shared/out-of-order"
    candidates = {
        "Alpha Ready": [_candidate("Alpha Ready", "alpha", url=shared_url)],
        "Beta Ready": [_candidate("Beta Ready", "beta", url=shared_url)],
        "Gamma Ready": [_candidate("Gamma Ready", "gamma")],
    }
    lock = threading.Lock()
    release = threading.Event()
    active = 0
    maximum_active = 0
    progress = []

    class ConcurrentAdapter:
        def discover(self, source, options):
            nonlocal active, maximum_active
            with lock:
                active += 1
                maximum_active = max(maximum_active, active)
                if active >= 2:
                    release.set()
            assert release.wait(timeout=1)
            if source.canonical_company_name == "Alpha Ready":
                time.sleep(0.04)
            with lock:
                active -= 1
            values = candidates[source.canonical_company_name]
            return DiscoveryRunResult(
                company=source.canonical_company_name,
                provider="Lever",
                mode="dry-run",
                fetched_count=len(values),
                normalized_count=len(values),
                candidates=values,
                coverage_complete=True,
                coverage_reason="complete",
            )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda source, transport=None: ConcurrentAdapter(),
    )

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5),
        max_workers=2,
        progress_callback=lambda outcome, completed, total: progress.append(
            (outcome.company, completed, total)
        ),
    )

    assert maximum_active == 2
    assert [outcome.company for outcome in result.outcomes] == [
        "Alpha Ready",
        "Beta Ready",
        "Gamma Ready",
    ]
    assert result.outcomes[0].already_known_count == 0
    assert result.outcomes[1].already_known_count == 1
    assert progress[0][0] == "Beta Ready"
    assert [item[1:] for item in progress] == [(1, 3), (2, 3), (3, 3)]


@pytest.mark.parametrize("workers", [0, MAX_DISCOVERY_WORKERS + 1, True, 1.5])
def test_scan_all_rejects_invalid_worker_bounds(tmp_path, workers):
    _write_registry(tmp_path, [_source("Alpha Ready")])

    with pytest.raises(DiscoveryAdapterError, match="max_workers"):
        DiscoveryScanner(tmp_path).scan_all(max_workers=workers)


def test_write_scan_rejects_concurrency_and_preview_cache_options(tmp_path):
    _write_registry(tmp_path, [_source("Alpha Ready")])

    for kwargs in (
        {"max_workers": 2},
        {"update_last_good": True},
        {"use_last_good_fallback": True},
    ):
        with pytest.raises(
            DiscoveryAdapterError,
            match="only for dry-run previews",
        ):
            DiscoveryScanner(tmp_path).scan_all(write=True, **kwargs)


def test_provider_failure_uses_preserved_last_good_and_rechecks_current_queue(
    tmp_path,
    monkeypatch,
):
    source = _source("Alpha Ready")
    _write_registry(tmp_path, [source])
    candidate = _candidate("Alpha Ready", "cached")
    outcomes = {"Alpha Ready": [candidate]}
    _patch_factory(monkeypatch, outcomes, [])
    scanner = DiscoveryScanner(tmp_path)

    first = scanner.scan_all(
        options=DiscoveryOptions(max_results=5),
        update_last_good=True,
    )
    cache_files = list((tmp_path / "data" / "discovery" / "last_good").glob("*.json"))
    assert len(cache_files) == 1
    cached_bytes = cache_files[0].read_bytes()
    assert first.outcomes[0].cache_used is False

    DiscoveryQueue(tmp_path).add_candidate(candidate)
    outcomes["Alpha Ready"] = DiscoveryProviderError("fake live provider unavailable")
    fallback = scanner.scan_all(
        options=DiscoveryOptions(max_results=5),
        update_last_good=True,
        use_last_good_fallback=True,
    )

    outcome = fallback.outcomes[0]
    assert outcome.status == "provider_error_cached"
    assert outcome.cache_used is True
    assert outcome.cached_at
    assert outcome.error == "fake live provider unavailable"
    assert outcome.coverage_complete is False
    assert outcome.coverage_reason == "cached_after_provider_error"
    assert outcome.already_known_count == 1
    assert outcome.would_add_count == 0
    assert [item.candidate_id for item in outcome.candidates] == [
        candidate.candidate_id
    ]
    assert cache_files[0].read_bytes() == cached_bytes


def test_cache_update_failure_keeps_live_preview_usable_and_warns(
    tmp_path,
    monkeypatch,
):
    source = _source("Alpha Ready")
    _write_registry(tmp_path, [source])
    candidate = _candidate("Alpha Ready", "live")
    _patch_factory(monkeypatch, {"Alpha Ready": [candidate]}, [])

    class FailingStore:
        def save(self, *args, **kwargs):
            raise DiscoveryLastGoodError("fake cache write failure")

    progress = []
    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5),
        update_last_good=True,
        last_good_store=FailingStore(),
        progress_callback=lambda outcome, completed, total: progress.append(outcome),
    )

    assert result.would_add_count == 1
    assert result.outcomes[0].status == "success_with_warnings"
    assert result.outcomes[0].cache_used is False
    assert "could not be updated" in result.outcomes[0].warnings[0]
    assert progress[0].status == "success_with_warnings"


def test_load_last_good_never_invokes_adapter_and_isolates_invalid_source_cache(
    tmp_path,
    monkeypatch,
):
    sources = [_source("Alpha Ready"), _source("Beta Ready")]
    _write_registry(tmp_path, sources)
    outcomes = {
        source.canonical_company_name: [
            _candidate(source.canonical_company_name, source.source_identifier)
        ]
        for source in sources
    }
    _patch_factory(monkeypatch, outcomes, [])
    scanner = DiscoveryScanner(tmp_path)
    scanner.scan_all(
        options=DiscoveryOptions(max_results=5),
        update_last_good=True,
    )
    cache_files = sorted((tmp_path / "data" / "discovery" / "last_good").glob("*.json"))
    cache_files[0].write_text("not json", encoding="utf-8")

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda *args, **kwargs: pytest.fail("cache load contacted an adapter"),
    )
    cached = scanner.load_last_good(options=DiscoveryOptions(max_results=5))

    assert [outcome.status for outcome in cached.outcomes] == [
        "cache_error",
        "cached",
    ]
    assert cached.outcomes[0].candidates == []
    assert len(cached.outcomes[1].candidates) == 1
    assert cached.outcomes[1].coverage_complete is False
    assert cached.outcomes[1].coverage_reason == "cached_result"


def test_scan_all_committed_config_isolates_new_source_failure(tmp_path, monkeypatch):
    sources_path = Path("config/company_career_sources.yaml")
    if not sources_path.is_file():
        pytest.skip("Owner-private repo config/company_career_sources.yaml not present in clean snapshot.")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "company_career_sources.yaml").write_text(
        sources_path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    calls = []
    outcomes = {
        company: [
            _candidate(
                company,
                company.lower().replace(" ", "-"),
                source_name=EXPECTED_COMMITTED_SOURCE_NAMES[company],
            )
        ]
        for company in EXPECTED_COMMITTED_SCAN_ORDER
    }
    outcomes["Palantir"] = DiscoveryProviderError(
        "network unavailable without response body"
    )
    _patch_factory(monkeypatch, outcomes, calls)

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5)
    )

    assert [call[0] for call in calls] == EXPECTED_COMMITTED_SCAN_ORDER
    assert result.outcomes[-2].company == "Palantir"
    assert result.outcomes[-2].status == "provider_error"
    assert result.outcomes[-1].company == "Shield AI"
    assert result.outcomes[-1].status == "success"
    assert result.exit_code == 3


def test_batch_orders_by_discovery_priority_then_company_name_only():
    sources = [
        _source("Zulu Unknown", priority="unknown"),
        _source("Bravo High", priority="high"),
        _source("Alpha High", priority="high"),
        _source("Medium Co", priority="medium"),
        _source("Critical Co", priority="critical"),
        _source("Odd Priority", priority="unexpected"),
    ]

    ordered = ordered_discovery_sources(sources)

    assert [source.canonical_company_name for source in ordered] == [
        "Critical Co",
        "Alpha High",
        "Bravo High",
        "Medium Co",
        "Odd Priority",
        "Zulu Unknown",
    ]


def test_scan_all_selection_excludes_non_ready_sources_without_policy_failure_outcomes(
    tmp_path, monkeypatch
):
    ready = _source("Alpha Ready", provider="lever")
    disabled = _source("Disabled Co", enabled=False)
    needs_review = _source("Needs Review", policy="needs_review")
    stale = _source("Stale Co", provider="lever", reviewed_at="2024-01-01")
    unsupported = _source("Unsupported Co", provider="custom")
    _write_registry(tmp_path, [disabled, needs_review, stale, unsupported, ready])
    calls = []
    _patch_factory(
        monkeypatch, {"Alpha Ready": [_candidate("Alpha Ready", "one")]}, calls
    )

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5)
    )

    assert [outcome.company for outcome in result.outcomes] == ["Alpha Ready"]
    assert [call[0] for call in calls] == ["Alpha Ready"]
    assert result.selected_count == 1
    assert result.attempted_count == 1
    assert result.completed_count == 1
    assert result.failed_count == 0
    assert result.exit_code == 0


def test_scan_all_global_registry_errors_stop_before_adapter_invocation(
    tmp_path, monkeypatch
):
    _write_registry(tmp_path, [_source("Alpha Ready")], schema_version="999")
    calls = []
    _patch_factory(monkeypatch, {}, calls)

    with pytest.raises(DiscoveryScanPolicyError):
        DiscoveryScanner(tmp_path).scan_all(options=DiscoveryOptions(max_results=1))

    assert calls == []


def test_scan_all_no_ready_sources_returns_controlled_result_without_network(
    tmp_path, monkeypatch
):
    _write_registry(tmp_path, [_source("Needs Review", policy="needs_review")])
    calls = []
    _patch_factory(monkeypatch, {}, calls)

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=1)
    )

    assert result.exit_code == 2
    assert (
        result.selection_error == "No automation-ready company sources are available."
    )
    assert result.outcomes == []
    assert calls == []


def test_scan_all_future_supported_provider_uses_provider_neutral_factory(
    tmp_path, monkeypatch
):
    future = _source("Future Provider", provider="custom", application_provider="ashby")
    _write_registry(tmp_path, [future])
    calls = []
    _patch_factory(
        monkeypatch, {"Future Provider": [_candidate("Future Provider", "one")]}, calls
    )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "is_supported_discovery_provider",
        lambda provider: provider == "custom",
    )
    monkeypatch.setattr(
        scanner_module,
        "is_supported_discovery_contract",
        lambda provider, mode, policy: (
            provider == "custom"
            and mode == "structured_api"
            and policy == "approved_structured_public"
        ),
    )

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=1)
    )

    assert result.completed_count == 1
    assert calls == [("Future Provider", "custom", "ashby")]


def test_scan_all_dry_run_uses_shared_duplicate_index_across_companies(
    tmp_path, monkeypatch
):
    first = _source("Alpha Ready", provider="lever", priority="high")
    second = _source("Beta Ready", provider="ashby", priority="high")
    _write_registry(tmp_path, [first, second])
    duplicate_url = "https://jobs.example/shared/high-confidence"
    outcomes = {
        "Alpha Ready": [
            _candidate("Alpha Ready", "one", source_name="Lever", url=duplicate_url)
        ],
        "Beta Ready": [
            _candidate("Beta Ready", "two", source_name="Ashby/beta", url=duplicate_url)
        ],
    }
    calls = []
    _patch_factory(monkeypatch, outcomes, calls)

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5)
    )

    assert result.exit_code == 0
    assert result.would_add_count == 1
    assert result.already_known_count == 1
    assert [outcome.already_known_count for outcome in result.outcomes] == [0, 1]
    assert not (tmp_path / "data" / "discovery").exists()


def test_scan_all_detects_same_provider_external_identity_across_batch(
    tmp_path, monkeypatch
):
    first = _source("Alpha Ready", provider="lever", priority="high")
    second = _source("Beta Ready", provider="lever", priority="high")
    _write_registry(tmp_path, [first, second])
    outcomes = {
        "Alpha Ready": [
            _candidate("Alpha Ready", "same-external", source_name="Lever")
        ],
        "Beta Ready": [
            _candidate(
                "Beta Ready",
                "same-external",
                source_name="Lever",
                url="https://jobs.example/beta/other",
            )
        ],
    }
    _patch_factory(monkeypatch, outcomes, [])

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5)
    )

    assert result.would_add_count == 1
    assert result.already_known_count == 1


def test_scan_all_write_observes_only_successful_writes(tmp_path, monkeypatch):
    first = _source("Alpha Ready", provider="lever", priority="high")
    second = _source("Beta Ready", provider="ashby", priority="high")
    _write_registry(tmp_path, [first, second])
    duplicate_url = "https://jobs.example/shared/write-failure"
    outcomes = {
        "Alpha Ready": [
            _candidate("Alpha Ready", "one", source_name="Lever", url=duplicate_url)
        ],
        "Beta Ready": [
            _candidate("Beta Ready", "two", source_name="Ashby/beta", url=duplicate_url)
        ],
    }
    _patch_factory(monkeypatch, outcomes, [])

    original_add = DiscoveryQueue.add_candidate
    add_calls = []

    def flaky_add(self, candidate):
        add_calls.append(candidate.candidate_id)
        if len(add_calls) == 1:
            raise DiscoveryQueueError("simulated queue write failure")
        return original_add(self, candidate)

    monkeypatch.setattr(DiscoveryQueue, "add_candidate", flaky_add)

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5), write=True
    )

    assert result.written_count == 1
    assert result.already_known_count == 0
    assert result.failed_write_count == 1
    assert result.warning_count == 1
    assert result.exit_code == 1
    assert [outcome.failed_write_count for outcome in result.outcomes] == [1, 0]
    assert len(DiscoveryQueue(tmp_path).list_candidates()) == 1


def test_scan_all_write_successful_candidate_blocks_later_company_duplicate(
    tmp_path, monkeypatch
):
    first = _source("Alpha Ready", provider="lever", priority="high")
    second = _source("Beta Ready", provider="ashby", priority="high")
    _write_registry(tmp_path, [first, second])
    duplicate_url = "https://jobs.example/shared/write-success"
    outcomes = {
        "Alpha Ready": [
            _candidate("Alpha Ready", "one", source_name="Lever", url=duplicate_url)
        ],
        "Beta Ready": [
            _candidate("Beta Ready", "two", source_name="Ashby/beta", url=duplicate_url)
        ],
    }
    _patch_factory(monkeypatch, outcomes, [])

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5), write=True
    )

    assert result.written_count == 1
    assert result.already_known_count == 1
    assert result.failed_write_count == 0
    assert [outcome.written_count for outcome in result.outcomes] == [1, 0]
    assert [outcome.already_known_count for outcome in result.outcomes] == [0, 1]
    assert len(DiscoveryQueue(tmp_path).list_candidates()) == 1


def test_scan_all_write_does_not_requeue_terminal_state_or_lose_notes(
    tmp_path, monkeypatch
):
    source = _source("Alpha Ready", provider="lever")
    _write_registry(tmp_path, [source])
    candidate = _candidate("Alpha Ready", "terminal", source_name="Lever")
    candidate.discovery_status = "rejected"
    candidate.status_reason = "Already reviewed."
    candidate.human_notes = "Human note survives."
    save_candidate(
        candidate,
        tmp_path / "data" / "discovery" / "rejected" / f"{candidate.candidate_id}.json",
    )
    _patch_factory(
        monkeypatch,
        {"Alpha Ready": [_candidate("Alpha Ready", "terminal", source_name="Lever")]},
        [],
    )

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5), write=True
    )
    preserved = load_candidate(
        tmp_path / "data" / "discovery" / "rejected" / f"{candidate.candidate_id}.json"
    )

    assert result.written_count == 0
    assert result.already_known_count == 1
    assert preserved.discovery_status == "rejected"
    assert preserved.human_notes == "Human note survives."


def test_scan_all_raw_capture_duplicate_is_known_and_not_queued(tmp_path, monkeypatch):
    source = _source("Alpha Ready", provider="lever")
    _write_registry(tmp_path, [source])
    canonical_url = "https://jobs.example/alpha/raw-duplicate"
    raw_dir = tmp_path / "data" / "raw" / "job_posts"
    raw_dir.mkdir(parents=True)
    (raw_dir / "existing.md").write_text(
        f"""# Existing Capture

Title: Existing Capture
Company: Alpha Ready
Location: Remote
Remote: Remote
Opportunity Type: W-2 job
Source URL: {canonical_url}?utm_source=local
Discovery Candidate ID: cand-existing-raw
Saved Date: 2026-07-13
Conflict Review: No conflict

Public-safe existing capture.
""",
        encoding="utf-8",
    )
    _patch_factory(
        monkeypatch,
        {"Alpha Ready": [_candidate("Alpha Ready", "raw", url=canonical_url)]},
        [],
    )

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5), write=True
    )

    assert result.written_count == 0
    assert result.already_known_count == 1
    assert not (tmp_path / "data" / "discovery").exists()
    assert len(list(raw_dir.glob("*.md"))) == 1


def test_scan_all_failure_isolation_and_exit_severity(tmp_path, monkeypatch):
    clean = _source("Alpha Clean", provider="lever", priority="high")
    warning = _source("Beta Warning", provider="ashby", priority="high")
    policy_fail = _source("Delta Policy", provider="lever", priority="high")
    provider_fail = _source("Gamma Fail", provider="lever", priority="high")
    unsupported = _source("Delta Unsupported", provider="custom", priority="high")
    _write_registry(tmp_path, [provider_fail, clean, unsupported, warning, policy_fail])
    outcomes = {
        "Alpha Clean": [_candidate("Alpha Clean", "one")],
        "Beta Warning": [_candidate("Beta Warning", "two", source_name="Ashby/beta")],
        "Delta Policy": DiscoveryAdapterError("controlled policy misconfiguration"),
        "Gamma Fail": DiscoveryProviderError(
            "network unavailable without response body"
        ),
    }
    calls = []
    _patch_factory(monkeypatch, outcomes, calls)

    result = DiscoveryScanner(tmp_path).scan_all(
        options=DiscoveryOptions(max_results=5)
    )

    assert [outcome.company for outcome in result.outcomes] == [
        "Alpha Clean",
        "Beta Warning",
        "Delta Policy",
        "Gamma Fail",
    ]
    assert {outcome.company: outcome.status for outcome in result.outcomes} == {
        "Alpha Clean": "success",
        "Beta Warning": "success_with_warnings",
        "Delta Policy": "policy_error",
        "Gamma Fail": "provider_error",
    }
    assert result.exit_code == 3
    assert "response body" in result.outcomes[-1].error


def test_scan_all_cli_dry_run_write_show_all_and_no_ready_sources(
    tmp_path, capsys, monkeypatch
):
    first = _source("Alpha Ready", provider="lever", priority="high")
    second = _source("Beta Ready", provider="ashby", priority="high")
    _write_registry(tmp_path, [second, first])
    outcomes = {
        "Alpha Ready": [_candidate("Alpha Ready", "one", employment="Full-time")],
        "Beta Ready": [
            _candidate(
                "Beta Ready", "two", source_name="Ashby/beta", employment="FullTime"
            )
        ],
    }
    _patch_factory(monkeypatch, outcomes, [])

    assert (
        main(["discovery", "--root", str(tmp_path), "scan-all", "--max-results", "5"])
        == 0
    )
    dry_output = capsys.readouterr().out
    assert "Discovery Batch Scan" in dry_output
    assert "Alpha Ready | Lever | success" in dry_output
    assert "Beta Ready | Ashby | success" in dry_output
    assert "would_add: 2" in dry_output
    assert "No queue files were written" in dry_output
    assert not (tmp_path / "data" / "discovery").exists()

    assert (
        main(
            ["discovery", "--root", str(tmp_path), "scan-all", "--write", "--show-all"]
        )
        == 0
    )
    write_output = capsys.readouterr().out
    assert "added_to_review_inbox: 2" in write_output
    assert "Alpha Ready Candidates (success)" in write_output
    assert (
        "ID | Disposition | Title | Location | Work Model | Employment | Canonical URL"
        in write_output
    )
    assert "added" in write_output
    assert "Full-time" in write_output
    assert "FullTime" in write_output
    assert len(DiscoveryQueue(tmp_path).list_candidates()) == 2

    outcomes["Alpha Ready"] = [
        _candidate("Alpha Ready", "one", employment="Full-time"),
        _candidate("Alpha Ready", "three", employment="Part-time"),
    ]
    assert main(["discovery", "--root", str(tmp_path), "scan-all", "--show-all"]) == 0
    mixed_output = capsys.readouterr().out
    assert "already_known" in mixed_output
    assert "would_add" in mixed_output
    assert "Part-time" in mixed_output

    no_ready_root = tmp_path / "no-ready"
    _write_registry(no_ready_root, [_source("Needs Review", policy="needs_review")])
    assert main(["discovery", "--root", str(no_ready_root), "scan-all"]) == 2
    no_ready_output = capsys.readouterr().out
    assert (
        "selection_error: No automation-ready company sources are available."
        in no_ready_output
    )


def test_scan_all_cli_show_all_marks_queue_failed_disposition(
    tmp_path, capsys, monkeypatch
):
    source = _source("Alpha Ready", provider="lever")
    _write_registry(tmp_path, [source])
    _patch_factory(monkeypatch, {"Alpha Ready": [_candidate("Alpha Ready", "one")]}, [])

    def failing_add(self, candidate):
        raise DiscoveryQueueError("simulated queue write failure")

    monkeypatch.setattr(DiscoveryQueue, "add_candidate", failing_add)

    assert (
        main(
            ["discovery", "--root", str(tmp_path), "scan-all", "--write", "--show-all"]
        )
        == 1
    )
    output = capsys.readouterr().out

    assert "queue_failed: 1" in output
    assert (
        "ID | Disposition | Title | Location | Work Model | Employment | Canonical URL"
        in output
    )
    assert "queue_failed" in output
    assert len(DiscoveryQueue(tmp_path).list_candidates()) == 0


def test_scan_all_cli_warning_policy_and_provider_exit_codes(tmp_path, monkeypatch):
    warning_root = tmp_path / "warning"
    _write_registry(warning_root, [_source("Beta Warning", provider="lever")])
    _patch_factory(
        monkeypatch, {"Beta Warning": [_candidate("Beta Warning", "one")]}, []
    )
    assert main(["discovery", "--root", str(warning_root), "scan-all"]) == 1

    policy_root = tmp_path / "policy"
    _write_registry(policy_root, [_source("Unsupported", provider="custom")])
    assert main(["discovery", "--root", str(policy_root), "scan-all"]) == 2

    provider_root = tmp_path / "provider"
    _write_registry(provider_root, [_source("Provider Fail", provider="lever")])
    _patch_factory(
        monkeypatch, {"Provider Fail": DiscoveryProviderError("network failed")}, []
    )
    assert main(["discovery", "--root", str(provider_root), "scan-all"]) == 3
