"""Tests for the E0.3-gated shared public job index builder (Slice E3.3)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from career_intel.company_directory import DirectoryCompany, DirectoryPack
from career_intel.discovery import DiscoveryCandidate
from career_intel.public_job_index import (
    PublicJobIndexError,
    build_public_job_index,
    publish_public_job_index,
    validate_public_job_index_data,
)


def _fixture_pack() -> DirectoryPack:
    return DirectoryPack(
        schema_version="1",
        pack_id="climate_energy",
        display_name="Climate & Energy",
        description="Fixture pack.",
        upkeep_owner="Test Owner",
        companies=(
            DirectoryCompany(
                pack_id="climate_energy",
                canonical_company_name="Fervo Demo",
                official_careers_url="https://fervo-demo.example/careers",
                careers_domain="fervo-demo.example",
                mission_summary="Geothermal.",
                size_band="midsize",
                remote_posture="hybrid",
                hub_metros=("Houston TX",),
                industry_tags=("geothermal", "energy"),
                discovery_provider="greenhouse",
                source_identifier="fervodemo",
            ),
            DirectoryCompany(
                pack_id="climate_energy",
                canonical_company_name="Crusoe Demo",
                official_careers_url="https://crusoe-demo.example/careers",
                careers_domain="crusoe-demo.example",
                mission_summary="Clean cloud.",
                size_band="midsize",
                remote_posture="hybrid",
                hub_metros=("Denver CO",),
                industry_tags=("cloud", "energy"),
                discovery_provider="greenhouse",
                source_identifier="crusoedemo",
            ),
            DirectoryCompany(
                pack_id="climate_energy",
                canonical_company_name="Custom Only Co",
                official_careers_url="https://custom-only.example/careers",
                careers_domain="custom-only.example",
                mission_summary="No structured board.",
                size_band="startup",
                remote_posture="remote_first",
                hub_metros=("Remote US",),
                industry_tags=("climate",),
                discovery_provider="custom_careers_page",
            ),
        ),
    )


def _cand(ext_id: str, title: str, url: str, comp: str = "$180,000 - $210,000") -> DiscoveryCandidate:
    return DiscoveryCandidate(
        source_external_id=ext_id,
        title=title,
        location="Denver, CO",
        work_model="Hybrid",
        compensation_text=comp,
        canonical_source_url=url,
        short_excerpt="Public role summary.",
        source_updated_at="2026-08-01T12:00:00Z",
        human_notes="PRIVATE NOTE THAT MUST NEVER ENTER PUBLIC INDEX",
    )


def test_build_public_job_index_is_deterministic_enforces_caps_and_drops_private_notes():
    fixtures = {
        "Crusoe Demo": [
            _cand("c-1", "Staff Systems Engineer", "https://crusoe-demo.example/jobs/1"),
            _cand("c-2", "Cloud Architect", "https://crusoe-demo.example/jobs/2"),
            _cand("c-3", "Extra Over Cap Role", "https://crusoe-demo.example/jobs/3"),
        ],
        "Fervo Demo": [
            _cand("f-1", "Geothermal Reservoir Engineer", "https://fervo-demo.example/jobs/1"),
            # Aggregator URL must be filtered out automatically.
            _cand("f-bad", "Aggregator Leak", "https://www.linkedin.com/jobs/view/12345"),
        ],
    }

    def fake_fetcher(company: DirectoryCompany, limit: int, timeout: float):
        return fixtures[company.canonical_company_name]

    idx1 = build_public_job_index(
        [_fixture_pack()],
        max_postings_per_company=2,
        max_postings_per_provider=10,
        fetcher=fake_fetcher,
        generated_at="2026-12-04T12:00:00Z",
    )
    idx2 = build_public_job_index(
        [_fixture_pack()],
        max_postings_per_company=2,
        max_postings_per_provider=10,
        fetcher=fake_fetcher,
        generated_at="2026-12-04T12:00:00Z",
    )

    assert idx1.to_json() == idx2.to_json()
    validate_public_job_index_data(json.loads(idx1.to_json()))

    # 2 kept for Crusoe (capped from 3) + 1 kept for Fervo (LinkedIn dropped); Custom Only excluded.
    assert idx1.source_count == 2
    assert idx1.posting_count == 3
    assert "PRIVATE NOTE" not in idx1.to_json()
    assert "linkedin.com" not in idx1.to_json()

    statuses = {s.company: s for s in idx1.sources}
    assert statuses["Crusoe Demo"].status == "partial"
    assert statuses["Fervo Demo"].status == "success"


def test_per_provider_company_and_posting_caps():
    def fake_fetcher(company: DirectoryCompany, limit: int, timeout: float):
        return [
            _cand(f"{company.source_identifier}-1", "Role A", f"https://{company.careers_domain}/jobs/1"),
            _cand(f"{company.source_identifier}-2", "Role B", f"https://{company.careers_domain}/jobs/2"),
        ]

    idx = build_public_job_index(
        [_fixture_pack()],
        max_companies_per_provider=1,
        max_postings_per_company=5,
        fetcher=fake_fetcher,
        generated_at="2026-12-04T12:00:00Z",
    )
    statuses = {s.company: s.status for s in idx.sources}
    assert list(statuses.values()).count("success") == 1
    assert list(statuses.values()).count("skipped_cap") == 1
    assert idx.posting_count == 2


def test_publish_public_job_index_passes_clean_and_refuses_when_e03_gate_fails(tmp_path):
    private_list = tmp_path / "private_strings.txt"
    private_list.write_text("PlantedPrivateLeak7788\n", encoding="utf-8")

    def clean_fetcher(company: DirectoryCompany, limit: int, timeout: float):
        return [_cand("1", "Clean Role", f"https://{company.careers_domain}/jobs/1")]

    clean_index = build_public_job_index(
        [_fixture_pack()],
        max_companies_per_provider=1,
        fetcher=clean_fetcher,
        generated_at="2026-12-04T12:00:00Z",
    )
    out_ok = tmp_path / "public_job_index.json"
    published = publish_public_job_index(
        clean_index, out_ok, private_list=private_list
    )
    assert published.is_file()
    validate_public_job_index_data(json.loads(published.read_text(encoding="utf-8")))

    # Now plant a private string into a posting title and verify E0.3 gate refuses to publish!
    def leaky_fetcher(company: DirectoryCompany, limit: int, timeout: float):
        return [
            _cand(
                "2",
                "Engineer at PlantedPrivateLeak7788",
                f"https://{company.careers_domain}/jobs/2",
            )
        ]

    leaky_index = build_public_job_index(
        [_fixture_pack()],
        max_companies_per_provider=1,
        fetcher=leaky_fetcher,
        generated_at="2026-12-04T12:00:00Z",
    )
    out_fail = tmp_path / "should_not_exist.json"
    with pytest.raises(PublicJobIndexError, match="E0.3 gate failed"):
        publish_public_job_index(leaky_index, out_fail, private_list=private_list)
    assert not out_fail.exists()
    assert not list(tmp_path.glob(".public_index_*.tmp"))


# --- Review additions: partial detection, failure containment, pacing, schema and CLI. ---

import importlib.util
from datetime import datetime, timezone

from career_intel.public_job_index import index_age_hours


def _limit_honouring_fetcher(count_by_company):
    calls = []

    def fetcher(company: DirectoryCompany, limit: int, timeout: float):
        calls.append((company.canonical_company_name, limit))
        n = count_by_company.get(company.canonical_company_name, 0)
        return [
            _cand(f"{company.source_identifier}-{i}", f"Role {i}", f"https://{company.careers_domain}/jobs/{i}")
            for i in range(min(n, limit))
        ]

    return fetcher, calls


def test_partial_is_detected_when_the_adapter_honours_the_limit():
    fetcher, calls = _limit_honouring_fetcher({"Crusoe Demo": 5, "Fervo Demo": 2})
    idx = build_public_job_index(
        [_fixture_pack()], max_postings_per_company=2, fetcher=fetcher, generated_at="t"
    )
    statuses = {s.company: s for s in idx.sources}
    assert statuses["Crusoe Demo"].status == "partial"
    assert statuses["Fervo Demo"].status == "success"
    assert statuses["Fervo Demo"].posting_count == 2
    assert all(limit == 3 for _, limit in calls)


def test_provider_cap_shrinks_the_last_company_and_says_so():
    fetcher, _ = _limit_honouring_fetcher({"Crusoe Demo": 5, "Fervo Demo": 5})
    idx = build_public_job_index(
        [_fixture_pack()],
        max_postings_per_company=4,
        max_postings_per_provider=6,
        fetcher=fetcher,
        generated_at="t",
    )
    statuses = {s.company: s for s in idx.sources}
    assert idx.posting_count == 6
    assert statuses["Fervo Demo"].warning == "Capped at 2 postings (provider cap)."


def test_an_unexpected_fetch_error_fails_one_source_only():
    def fetcher(company: DirectoryCompany, limit: int, timeout: float):
        if company.canonical_company_name == "Crusoe Demo":
            raise KeyError("jobs")
        return [_cand("f-1", "Role", f"https://{company.careers_domain}/jobs/1")]

    idx = build_public_job_index([_fixture_pack()], fetcher=fetcher, generated_at="t")
    statuses = {s.company: s for s in idx.sources}
    assert statuses["Crusoe Demo"].status == "failed"
    assert "KeyError" in statuses["Crusoe Demo"].warning
    assert statuses["Fervo Demo"].status == "success"


def test_pause_only_between_requests_to_the_same_provider():
    pauses: list[float] = []
    fetcher, _ = _limit_honouring_fetcher({"Crusoe Demo": 1, "Fervo Demo": 1})
    build_public_job_index(
        [_fixture_pack()], fetcher=fetcher, generated_at="t", pause_seconds=2.0, sleep=pauses.append
    )
    assert pauses == [2.0]  # two greenhouse boards: one pause between them
    with pytest.raises(PublicJobIndexError, match="pause_seconds"):
        build_public_job_index([_fixture_pack()], fetcher=fetcher, pause_seconds=-1)


def _valid_payload():
    fetcher, _ = _limit_honouring_fetcher({"Crusoe Demo": 2})
    return json.loads(
        build_public_job_index([_fixture_pack()], fetcher=fetcher, generated_at="t").to_json()
    )


def test_validation_rejects_nested_private_keys_duplicates_and_count_drift():
    data = _valid_payload()
    validate_public_job_index_data(data)

    nested = json.loads(json.dumps(data))
    nested["sources"][0]["meta"] = {"Human_Notes": "x"}
    with pytest.raises(PublicJobIndexError, match=r"sources\[0\]\.meta\.Human_Notes"):
        validate_public_job_index_data(nested)

    dup = json.loads(json.dumps(data))
    dup["postings"][1]["posting_id"] = dup["postings"][0]["posting_id"]
    with pytest.raises(PublicJobIndexError, match="duplicate posting_id"):
        validate_public_job_index_data(dup)

    drift = json.loads(json.dumps(data))
    drift["source_count"] += 1
    with pytest.raises(PublicJobIndexError, match="source_count"):
        validate_public_job_index_data(drift)


def test_index_age_hours(tmp_path):
    path = tmp_path / "idx.json"
    assert index_age_hours(path) is None
    path.write_text(json.dumps({"generated_at": "2026-12-04T12:00:00Z"}), encoding="utf-8")
    now = datetime(2026, 12, 5, 6, 0, 0, tzinfo=timezone.utc)
    assert index_age_hours(path, now=now) == pytest.approx(18.0)
    path.write_text("{not json", encoding="utf-8")
    assert index_age_hours(path, now=now) is None


def _load_cli():
    tool = Path(__file__).resolve().parents[1] / "tools" / "build_public_job_index.py"
    spec = importlib.util.spec_from_file_location("build_public_job_index", tool)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_requires_terms_confirmation_and_known_providers(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "idx.json"

    def no_network(*args):
        raise AssertionError("must not scan")

    assert cli.main(["--output", str(out), "--providers", "greenhouse"], fetcher=no_network) == 2
    assert "provider-terms-checked" in capsys.readouterr().err
    assert (
        cli.main(
            ["--output", str(out), "--providers", "greenhouse,indeed", "--provider-terms-checked"],
            fetcher=no_network,
        )
        == 2
    )
    assert "indeed" in capsys.readouterr().err
    assert not out.exists()


def test_cli_publishes_then_skips_a_fresh_index_unless_forced(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "idx.json"
    private_list = tmp_path / "private.txt"
    private_list.write_text("PlantedPrivateLeak7788\n", encoding="utf-8")
    calls = []

    def fetcher(company: DirectoryCompany, limit: int, timeout: float):
        calls.append(company.canonical_company_name)
        return [_cand("1", "Clean Role", f"https://{company.careers_domain}/jobs/1")]

    args = [
        "--output", str(out), "--providers", "greenhouse", "--provider-terms-checked",
        "--private-list", str(private_list), "--pause", "0", "--max-companies-per-provider", "2",
    ]
    assert cli.main(args, fetcher=fetcher) == 0
    assert out.is_file() and len(calls) == 2
    validate_public_job_index_data(json.loads(out.read_text(encoding="utf-8")))

    assert cli.main(args, fetcher=fetcher) == 0
    assert "Skipped" in capsys.readouterr().out
    assert len(calls) == 2

    assert cli.main([*args, "--force"], fetcher=fetcher) == 0
    assert len(calls) == 4


# --- Second review round: non-ASCII private strings, sort-before-truncate, private hosts. ---


def test_gate_catches_a_non_ascii_private_string(tmp_path):
    name = "Jos\u00e9 P\u00e9rez"
    private_list = tmp_path / "private.txt"
    private_list.write_text(name + "\n", encoding="utf-8")

    def fetcher(company: DirectoryCompany, limit: int, timeout: float):
        cand = _cand("1", "Field Engineer", f"https://{company.careers_domain}/jobs/1")
        return [
            DiscoveryCandidate(
                source_external_id=cand.source_external_id,
                title=cand.title,
                canonical_source_url=cand.canonical_source_url,
                short_excerpt=f"Contact {name} at recruiting.",
            )
        ]

    index = build_public_job_index(
        [_fixture_pack()], max_companies_per_provider=1, fetcher=fetcher, generated_at="t"
    )
    assert name in index.to_json()
    out = tmp_path / "idx.json"
    with pytest.raises(PublicJobIndexError, match="E0.3 gate failed"):
        publish_public_job_index(index, out, private_list=private_list)
    assert not out.exists()


def test_kept_postings_do_not_depend_on_board_order():
    base = [
        _cand(f"c-{i}", f"Role {i}", f"https://crusoe-demo.example/jobs/{i}") for i in range(5)
    ]

    def build(order):
        def fetcher(company: DirectoryCompany, limit: int, timeout: float):
            return order if company.canonical_company_name == "Crusoe Demo" else []

        return build_public_job_index(
            [_fixture_pack()], max_postings_per_company=2, fetcher=fetcher, generated_at="t"
        ).to_json()

    assert build(list(base)) == build(list(reversed(base)))


def test_private_and_local_posting_urls_are_dropped():
    def fetcher(company: DirectoryCompany, limit: int, timeout: float):
        return [
            _cand("a", "Local", "https://localhost.localdomain/jobs/1"),
            _cand("b", "Private", "https://10.1.2.3/jobs/2"),
            _cand("c", "Public", f"https://{company.careers_domain}/jobs/3"),
        ]

    idx = build_public_job_index(
        [_fixture_pack()], max_companies_per_provider=1, fetcher=fetcher, generated_at="t"
    )
    assert [p.title for p in idx.postings] == ["Public"]
