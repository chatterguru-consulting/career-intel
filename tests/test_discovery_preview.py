from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from career_intel.adapters.base import DiscoveryRunResult
from career_intel.career_preferences import load_career_preferences_config
from career_intel.company_sources import (
    CompanyCareerSource,
    load_company_career_source_registry,
)
from career_intel.discovery import (
    DiscoveryCandidate,
    DiscoveryQueue,
    candidate_to_dict,
    ensure_candidate_id,
)
from career_intel.discovery_preview import (
    DISCOVERY_PREVIEW_SORTS,
    MAX_PUBLIC_PREVIEW,
    DiscoveryCandidatePreview,
    DiscoveryPreviewError,
    load_cached_discovery_preview,
    load_discovery_source_options,
    run_discovery_preview,
    sort_discovery_candidate_previews,
)
from career_intel.discovery_relevance import (
    load_discovery_relevance_config,
    triage_discovery_candidate,
)


def _source(name: str, *, priority: str = "high") -> CompanyCareerSource:
    identifier = name.lower().replace(" ", "-")
    return CompanyCareerSource(
        canonical_company_name=name,
        official_careers_url=f"https://{identifier}.example/careers",
        careers_domain=f"{identifier}.example",
        discovery_provider="lever",
        application_ats_provider="workday",
        provider_evidence_url=f"https://jobs.example/{identifier}",
        discovery_mode="structured_api",
        source_identifier=identifier,
        source_policy_status="approved_structured_public",
        source_policy_notes="Fake public-safe source for preview tests.",
        source_policy_reviewed_at="2026-07-01",
        priority=priority,
        enabled=True,
    )


def _write_registry(root: Path, sources: list[CompanyCareerSource]) -> None:
    config = root / "config"
    config.mkdir(parents=True)
    (config / "company_career_sources.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "1",
                "companies": [
                    {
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
                    for source in sources
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def _candidate(
    company: str,
    external_id: str,
    *,
    url: str | None = None,
    content: str = "Fake public-safe radar and RF opportunity.",
    title: str = "Principal Radar Systems Engineer",
    source_updated_at: str = "2026-07-20T12:00:00Z",
) -> DiscoveryCandidate:
    candidate = DiscoveryCandidate(
        source_external_id=external_id,
        source_name="Lever",
        source_type="structured_public_api",
        lead_source_name=f"{company} / Lever",
        lead_source_url=f"https://jobs.example/{company.lower().replace(' ', '-')}",
        canonical_source_name=f"{company} / Lever",
        canonical_source_url=url
        or f"https://jobs.example/{company.lower().replace(' ', '-')}/{external_id}",
        adapter_name="fake_preview_adapter",
        adapter_version="1",
        discovered_at="2026-07-21T12:00:00Z",
        source_updated_at=source_updated_at,
        retrieved_at="2026-07-21T12:00:00Z",
        source_policy="approved_structured_public",
        title=title,
        company=company,
        location="Rockville, Maryland",
        work_model="Hybrid",
        compensation_text="$250,000 - $280,000",
        opportunity_type="W-2 job",
        short_excerpt="Fake public-safe opportunity.",
        public_content=content,
        public_content_available=True,
        conflict_review_status="needs review",
        created_at="2026-07-21T12:00:00Z",
        updated_at="2026-07-21T12:00:00Z",
    )
    ensure_candidate_id(candidate)
    return candidate


class FakeAdapter:
    def __init__(self, outcomes, calls):
        self.outcomes = outcomes
        self.calls = calls

    def discover(self, source, options):
        self.calls.append(
            (
                source.canonical_company_name,
                options.max_results,
                options.timeout_seconds,
                options.dry_run,
            )
        )
        candidates = list(self.outcomes.get(source.canonical_company_name, []))
        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider="Lever",
            mode="dry-run",
            fetched_count=len(candidates),
            normalized_count=len(candidates),
            candidates=candidates,
            coverage_complete=True,
            coverage_reason="complete",
        )


def _patch_adapter(monkeypatch, outcomes, calls):
    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda source, transport=None: FakeAdapter(outcomes, calls),
    )


def _filesystem_snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_source_options_reuse_scanner_ready_order(tmp_path):
    _write_registry(
        tmp_path,
        [
            _source("Zulu Medium", priority="medium"),
            _source("Beta High"),
            _source("Alpha High"),
        ],
    )

    sources = load_discovery_source_options(tmp_path)

    assert [source.company for source in sources] == [
        "Alpha High",
        "Beta High",
        "Zulu Medium",
    ]
    assert all(source.provider == "Lever" for source in sources)


def test_preview_requires_confirmation_and_selection_before_adapter_calls(
    tmp_path, monkeypatch
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    calls = []
    _patch_adapter(monkeypatch, {"Alpha Ready": []}, calls)

    with pytest.raises(DiscoveryPreviewError, match="Confirm"):
        run_discovery_preview(tmp_path, ["Alpha Ready"], confirmed=False)
    with pytest.raises(DiscoveryPreviewError, match="Select at least one"):
        run_discovery_preview(tmp_path, [], confirmed=True)

    assert calls == []
    assert not (tmp_path / "data").exists()


def test_selected_preview_reports_progress_duplicate_state_and_writes_only_cache(
    tmp_path, monkeypatch
):
    _write_registry(
        tmp_path,
        [_source("Alpha Ready"), _source("Beta Ready"), _source("Gamma Ready")],
    )
    known = _candidate("Alpha Ready", "known")
    DiscoveryQueue(tmp_path).add_candidate(known)
    new = _candidate("Beta Ready", "new")
    calls = []
    _patch_adapter(
        monkeypatch,
        {
            "Alpha Ready": [known],
            "Beta Ready": [new],
            "Gamma Ready": [_candidate("Gamma Ready", "not-selected")],
        },
        calls,
    )
    progress = []
    before = _filesystem_snapshot(tmp_path)

    result = run_discovery_preview(
        tmp_path,
        ["Beta Ready", "Alpha Ready"],
        max_results=12,
        timeout_seconds=9,
        confirmed=True,
        progress_callback=progress.append,
    )

    assert result.mode == "dry-run"
    assert result.selected_count == 2
    assert result.potential_new_count == 1
    assert result.already_known_count == 1
    assert [candidate.disposition for candidate in result.candidates] == [
        "potential_new",
        "already_known",
    ]
    assert {call[0] for call in calls} == {"Alpha Ready", "Beta Ready"}
    assert all(call[1:] == (12, 9.0, True) for call in calls)
    assert {event.company for event in progress} == {
        "Alpha Ready",
        "Beta Ready",
    }
    assert [(event.completed, event.total) for event in progress] == [
        (1, 2),
        (2, 2),
    ]
    after = _filesystem_snapshot(tmp_path)
    new_paths = set(after) - set(before)
    assert len(new_paths) == 2
    assert all(
        path.startswith("data/discovery/last_good/") and path.endswith(".json")
        for path in new_paths
    )
    assert {
        key: value for key, value in after.items() if key not in new_paths
    } == before


def test_cached_preview_loads_without_network_and_rechecks_current_queue(
    tmp_path,
    monkeypatch,
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    candidate = _candidate("Alpha Ready", "last-good")
    _patch_adapter(monkeypatch, {"Alpha Ready": [candidate]}, [])

    live = run_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
        confirmed=True,
    )
    assert live.preview_kind == "approved_source_scan"
    assert live.cached_source_count == 0

    DiscoveryQueue(tmp_path).add_candidate(candidate)

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda *args, **kwargs: pytest.fail("cached preview contacted a public source"),
    )
    cached = load_cached_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
    )

    assert cached is not None
    assert cached.preview_kind == "approved_source_cache"
    assert cached.cached_source_count == 1
    assert cached.failed_count == 0
    assert cached.candidates[0].candidate_id == candidate.candidate_id
    assert cached.candidates[0].disposition == "already_known"
    assert cached.sources[0].cache_used is True
    assert cached.sources[0].cached_at
    assert cached.sources[0].coverage_complete is False


def test_cached_preview_surfaces_invalid_only_cache_without_network(
    tmp_path,
    monkeypatch,
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    _patch_adapter(
        monkeypatch,
        {"Alpha Ready": [_candidate("Alpha Ready", "invalid-cache")]},
        [],
    )
    run_discovery_preview(tmp_path, ["Alpha Ready"], confirmed=True)
    cache_path = next((tmp_path / "data" / "discovery" / "last_good").glob("*.json"))
    cache_path.write_text("not json", encoding="utf-8")

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda *args, **kwargs: pytest.fail("cached preview contacted a public source"),
    )
    cached = load_cached_discovery_preview(tmp_path, ["Alpha Ready"])

    assert cached is not None
    assert cached.candidates == ()
    assert cached.failed_count == 1
    assert cached.sources[0].status == "cache_error"
    assert cached.sources[0].cache_used is False
    assert "invalid local last-good" in cached.sources[0].error


def test_preview_reuses_existing_fit_model_and_ranks_potential_new_jobs(
    tmp_path, monkeypatch
):
    source = _source("Alpha Ready")
    _write_registry(tmp_path, [source])
    recruiter = _candidate(
        "Alpha Ready",
        "recruiter",
        title="Technical Recruiter",
        content="Fake public-safe recruiting and talent-acquisition opportunity.",
        source_updated_at="",
    )
    radar = _candidate(
        "Alpha Ready",
        "radar",
        title="Principal Radar and RF Systems Engineer",
        content=(
            "Fake public-safe radar, RF, electronic warfare, signal processing, "
            "tracking, modeling, and systems engineering opportunity."
        ),
        source_updated_at="",
    )
    payload_before = {
        candidate.candidate_id: candidate_to_dict(candidate)
        for candidate in (recruiter, radar)
    }
    _patch_adapter(monkeypatch, {"Alpha Ready": [recruiter, radar]}, [])

    result = run_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
        confirmed=True,
    )

    assert [row.candidate_id for row in result.candidates] == [
        radar.candidate_id,
        recruiter.candidate_id,
    ]
    config = load_discovery_relevance_config(
        tmp_path / "config" / "discovery_relevance.yaml"
    )
    preferences = load_career_preferences_config(
        tmp_path / "config" / "career_preferences.yaml"
    )
    registry = load_company_career_source_registry(
        tmp_path / "config" / "company_career_sources.yaml"
    )
    expected = triage_discovery_candidate(
        radar,
        config=config,
        career_preferences=preferences,
        company_registry=registry,
    )
    ranked = result.candidates[0]
    assert ranked.fit_score == expected.relevance
    assert ranked.fit_band == expected.band
    assert ranked.fit_reasons == tuple(expected.reasons)
    assert ranked.listing_confidence == "medium"
    assert ranked.listing_warning_codes == ("posting_date_unavailable",)
    assert ranked.compensation_status == "posted"
    assert ranked.compensation_source == "compensation_text"
    assert ranked.annual_compensation_floor == 250_000
    assert ranked.annual_compensation_midpoint == 265_000
    assert ranked.annual_compensation_ceiling == 280_000
    assert {
        candidate.candidate_id: candidate_to_dict(candidate)
        for candidate in result.candidate_payloads
    } == payload_before


def test_preview_exposes_qualification_evidence_without_changing_candidate(
    tmp_path, monkeypatch
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    candidate = _candidate(
        "Alpha Ready",
        "qualification-evidence",
        content=(
            "Required Qualifications:\n"
            "- Radar systems engineering and MATLAB.\n"
            "- Active TS/SCI with polygraph.\n"
            "Preferred Qualifications:\n"
            "- Production C++ experience preferred."
        ),
    )
    before = candidate_to_dict(candidate)
    _patch_adapter(monkeypatch, {"Alpha Ready": [candidate]}, [])

    result = run_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
        confirmed=True,
    )

    row = result.candidates[0]
    assert row.qualification_analysis_available is True
    assert row.qualification_required_count == 2
    assert row.qualification_preferred_count == 1
    assert row.qualification_unresolved_required_count == 1
    states = {
        item.statement: item.evidence_state for item in row.qualification_requirements
    }
    assert states["Radar systems engineering and MATLAB."] == "evidence_found"
    assert states["Active TS/SCI with polygraph."] == "verification_required"
    assert states["Production C++ experience preferred."] == "partial_evidence"
    assert candidate_to_dict(candidate) == before


def test_preview_catalog_failure_keeps_candidate_visible(tmp_path, monkeypatch):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    (tmp_path / "config" / "qualification_evidence.yaml").write_text(
        "{",
        encoding="utf-8",
    )
    candidate = _candidate("Alpha Ready", "catalog-failure")
    _patch_adapter(monkeypatch, {"Alpha Ready": [candidate]}, [])

    result = run_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
        confirmed=True,
    )

    assert len(result.candidates) == 1
    assert result.candidates[0].qualification_analysis_available is False
    assert any(
        "Qualification evidence is unavailable" in notice
        for notice in result.analysis_notices
    )
    assert str(tmp_path) not in " ".join(result.analysis_notices)


def test_preview_salary_sorts_keep_unknown_last_and_do_not_change_fit():
    def row(
        candidate_id,
        *,
        fit_score,
        annual_floor=None,
        annual_midpoint=None,
        annual_ceiling=None,
        hourly_ceiling=None,
    ):
        return DiscoveryCandidatePreview(
            candidate_id=candidate_id,
            disposition="potential_new",
            title=f"Fake Role {candidate_id}",
            company="Example Space Systems",
            location="Remote",
            work_model="Remote",
            compensation="Fake posted public compensation",
            source_url=f"https://jobs.example/{candidate_id}",
            public_preview="Fake public-safe role.",
            fit_score=fit_score,
            annual_compensation_floor=annual_floor,
            annual_compensation_midpoint=annual_midpoint,
            annual_compensation_ceiling=annual_ceiling,
            hourly_compensation_ceiling=hourly_ceiling,
        )

    rows = (
        row(
            "lower-fit-higher-pay",
            fit_score=70,
            annual_floor=220_000,
            annual_midpoint=260_000,
            annual_ceiling=300_000,
            hourly_ceiling=250,
        ),
        row(
            "higher-fit-lower-pay",
            fit_score=95,
            annual_floor=210_000,
            annual_midpoint=230_000,
            annual_ceiling=250_000,
            hourly_ceiling=200,
        ),
        row("unknown-pay", fit_score=99),
    )

    assert [item.candidate_id for item in sort_discovery_candidate_previews(rows)] == [
        "unknown-pay",
        "higher-fit-lower-pay",
        "lower-fit-higher-pay",
    ]
    assert [
        item.candidate_id
        for item in sort_discovery_candidate_previews(
            rows, sort_by="annual_ceiling_desc"
        )
    ] == [
        "lower-fit-higher-pay",
        "higher-fit-lower-pay",
        "unknown-pay",
    ]
    assert [
        item.candidate_id
        for item in sort_discovery_candidate_previews(rows, sort_by="annual_floor_desc")
    ] == [
        "lower-fit-higher-pay",
        "higher-fit-lower-pay",
        "unknown-pay",
    ]
    assert [
        item.candidate_id
        for item in sort_discovery_candidate_previews(
            rows, sort_by="hourly_ceiling_desc"
        )
    ] == [
        "lower-fit-higher-pay",
        "higher-fit-lower-pay",
        "unknown-pay",
    ]
    assert rows[0].fit_score == 70
    assert set(DISCOVERY_PREVIEW_SORTS) == {
        "fit_desc",
        "required_evidence_review",
        "annual_ceiling_evidence_desc",
        "annual_ceiling_desc",
        "annual_midpoint_desc",
        "annual_floor_desc",
        "hourly_ceiling_desc",
    }


def test_preview_salary_and_evidence_review_sorts_are_transparent_and_stable():
    def row(
        candidate_id,
        *,
        disposition="potential_new",
        annual_ceiling=None,
        analysis_available=True,
        required_count=0,
        unresolved_count=0,
        fit_score=80,
    ):
        return DiscoveryCandidatePreview(
            candidate_id=candidate_id,
            disposition=disposition,
            title=f"Fake Role {candidate_id}",
            company="Example Space Systems",
            location="Remote",
            work_model="Remote",
            compensation="Fake posted public compensation",
            source_url=f"https://jobs.example/{candidate_id}",
            public_preview="Fake public-safe role.",
            fit_score=fit_score,
            annual_compensation_ceiling=annual_ceiling,
            qualification_analysis_available=analysis_available,
            qualification_required_count=required_count,
            qualification_unresolved_required_count=unresolved_count,
        )

    rows = (
        row(
            "zero-gap-new",
            annual_ceiling=200_000,
            required_count=3,
        ),
        row(
            "zero-gap-known",
            disposition="already_known",
            annual_ceiling=200_000,
            required_count=3,
        ),
        row(
            "one-gap-more-evidence",
            annual_ceiling=260_000,
            required_count=5,
            unresolved_count=1,
        ),
        row(
            "one-gap-less-evidence",
            annual_ceiling=400_000,
            required_count=2,
            unresolved_count=1,
        ),
        row(
            "no-explicit-requirements",
            annual_ceiling=400_000,
            required_count=0,
            fit_score=99,
        ),
        row(
            "analysis-unavailable",
            annual_ceiling=400_000,
            analysis_available=False,
            fit_score=98,
        ),
        row(
            "known-evidence-unknown-pay",
            required_count=1,
        ),
    )
    before = tuple(rows)

    assert [
        item.candidate_id
        for item in sort_discovery_candidate_previews(
            rows,
            sort_by="required_evidence_review",
        )
    ] == [
        "zero-gap-new",
        "zero-gap-known",
        "known-evidence-unknown-pay",
        "one-gap-more-evidence",
        "one-gap-less-evidence",
        "no-explicit-requirements",
        "analysis-unavailable",
    ]
    assert [
        item.candidate_id
        for item in sort_discovery_candidate_previews(
            rows,
            sort_by="annual_ceiling_evidence_desc",
        )
    ] == [
        "one-gap-less-evidence",
        "no-explicit-requirements",
        "analysis-unavailable",
        "one-gap-more-evidence",
        "zero-gap-new",
        "zero-gap-known",
        "known-evidence-unknown-pay",
    ]
    assert tuple(rows) == before


def test_preview_analysis_failure_keeps_fetched_jobs_visible(tmp_path, monkeypatch):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    candidate = _candidate("Alpha Ready", "analysis-failure")
    _patch_adapter(monkeypatch, {"Alpha Ready": [candidate]}, [])

    import career_intel.discovery_preview as preview_module

    monkeypatch.setattr(
        preview_module,
        "triage_discovery_candidate",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError(f"fake fit failure under {tmp_path}")
        ),
    )

    result = run_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
        confirmed=True,
    )

    assert len(result.candidates) == 1
    assert result.candidates[0].fit_score is None
    assert result.candidates[0].fit_band == "unavailable"
    assert result.candidates[0].listing_confidence != "unavailable"
    assert any("Fit is unavailable" in notice for notice in result.analysis_notices)
    assert str(tmp_path) not in " ".join(result.analysis_notices)


@pytest.mark.parametrize(
    "unsafe_url",
    [
        "https://username:password@jobs.example/alpha-ready/unsafe",
        "https://evil.example/alpha-ready/unsafe",
        "https://jobs.example:444/alpha-ready/unsafe",
        "https://jobs.example/alpha-ready/unsafe#details",
        "http://jobs.example/alpha-ready/unsafe",
    ],
)
def test_preview_replaces_untrusted_candidate_url_and_bounds_public_content(
    tmp_path, monkeypatch, unsafe_url
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    candidate = _candidate(
        "Alpha Ready",
        "unsafe",
        url=unsafe_url,
        content="x" * (MAX_PUBLIC_PREVIEW + 500),
    )
    candidate.lead_source_url = ""
    _patch_adapter(monkeypatch, {"Alpha Ready": [candidate]}, [])

    result = run_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
        confirmed=True,
    )

    assert result.candidates[0].source_url == "https://jobs.example/alpha-ready"
    assert len(result.candidates[0].public_preview) == MAX_PUBLIC_PREVIEW
    assert result.candidates[0].listing_confidence == "needs_verification"
    assert "Verified public job link" not in result.candidates[0].listing_evidence
    assert result.candidate_payloads[0].public_content == candidate.public_content


def test_preview_preserves_exact_trusted_job_url(tmp_path, monkeypatch):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    candidate = _candidate(
        "Alpha Ready",
        "trusted",
        url="https://jobs.example/alpha-ready/trusted",
    )
    candidate.lead_source_url = "https://evil.example/phishing"
    _patch_adapter(monkeypatch, {"Alpha Ready": [candidate]}, [])

    result = run_discovery_preview(
        tmp_path,
        ["Alpha Ready"],
        confirmed=True,
    )

    assert result.candidates[0].source_url == (
        "https://jobs.example/alpha-ready/trusted"
    )


@pytest.mark.parametrize(
    ("max_results", "timeout_seconds", "message"),
    [
        (0, 15, "between 1 and 100"),
        (101, 15, "between 1 and 100"),
        (1.5, 15, "whole number"),
        (5, 0, "between 1 and 60"),
        (5, 61, "between 1 and 60"),
    ],
)
def test_preview_rejects_unbounded_options_before_adapter_calls(
    tmp_path,
    monkeypatch,
    max_results,
    timeout_seconds,
    message,
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    calls = []
    _patch_adapter(monkeypatch, {"Alpha Ready": []}, calls)

    with pytest.raises(DiscoveryPreviewError, match=message):
        run_discovery_preview(
            tmp_path,
            ["Alpha Ready"],
            max_results=max_results,
            timeout_seconds=timeout_seconds,
            confirmed=True,
        )

    assert calls == []


def test_preview_rejects_source_that_is_not_in_ready_set(tmp_path, monkeypatch):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    calls = []
    _patch_adapter(monkeypatch, {"Alpha Ready": []}, calls)

    with pytest.raises(DiscoveryPreviewError, match="no longer approved"):
        run_discovery_preview(tmp_path, ["Unapproved Co"], confirmed=True)

    assert calls == []


def test_malformed_registry_is_controlled_and_does_not_expose_root(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "company_career_sources.yaml").write_text("{", encoding="utf-8")

    with pytest.raises(DiscoveryPreviewError) as raised:
        load_discovery_source_options(tmp_path)

    assert "Approved public sources could not be loaded" in str(raised.value)
    assert str(tmp_path) not in str(raised.value)


def test_malformed_queue_blocks_network_and_preserves_local_state(
    tmp_path, monkeypatch
):
    _write_registry(tmp_path, [_source("Alpha Ready")])
    inbox = tmp_path / "data" / "discovery" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "cand-malformed.json").write_text("{", encoding="utf-8")
    calls = []
    _patch_adapter(monkeypatch, {"Alpha Ready": []}, calls)
    before = _filesystem_snapshot(tmp_path)

    with pytest.raises(DiscoveryPreviewError) as raised:
        run_discovery_preview(tmp_path, ["Alpha Ready"], confirmed=True)

    assert "discovery preview could not run" in str(raised.value).lower()
    assert str(tmp_path) not in str(raised.value)
    assert calls == []
    assert _filesystem_snapshot(tmp_path) == before
