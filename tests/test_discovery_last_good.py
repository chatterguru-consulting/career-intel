from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from career_intel.adapters.base import DiscoveryRunResult
from career_intel.company_sources import CompanyCareerSource
from career_intel.discovery import DiscoveryCandidate, ensure_candidate_id
from career_intel.discovery_last_good import (
    DiscoveryLastGoodError,
    DiscoveryLastGoodStore,
    last_good_source_key,
)


def _create_symlink_or_skip(
    link: Path,
    target: Path,
    *,
    target_is_directory: bool = False,
) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip(
                "Windows symlink creation requires Developer Mode or elevated privileges."
            )
        raise


def test_symlink_test_helper_skips_windows_privilege_error(tmp_path, monkeypatch):
    privilege_error = OSError("A required privilege is not held by the client")
    privilege_error.winerror = 1314

    def deny_symlink(*args, **kwargs):
        raise privilege_error

    monkeypatch.setattr(Path, "symlink_to", deny_symlink)

    with pytest.raises(pytest.skip.Exception, match="Windows symlink creation"):
        _create_symlink_or_skip(tmp_path / "link", tmp_path / "target")


def _source(name: str = "Example Systems") -> CompanyCareerSource:
    identifier = name.lower().replace(" ", "-")
    return CompanyCareerSource(
        canonical_company_name=name,
        official_careers_url=f"https://{identifier}.example/careers",
        careers_domain=f"{identifier}.example",
        discovery_provider="lever",
        application_ats_provider="lever",
        provider_evidence_url=f"https://jobs.example/{identifier}",
        discovery_mode="structured_api",
        source_identifier=identifier,
        source_policy_status="approved_structured_public",
        source_policy_notes="Fake public-safe source for cache tests.",
        source_policy_reviewed_at="2026-07-28",
        priority="high",
        enabled=True,
    )


def _candidate(
    source: CompanyCareerSource,
    external_id: str = "fake-1",
) -> DiscoveryCandidate:
    candidate = DiscoveryCandidate(
        source_external_id=external_id,
        source_name="Lever",
        source_type="structured_public_api",
        lead_source_name=f"{source.canonical_company_name} / Lever",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} / Lever",
        canonical_source_url=f"{source.provider_evidence_url}/{external_id}",
        adapter_name="fake_cache_adapter",
        adapter_version="1",
        discovered_at="2026-07-28T12:00:00Z",
        source_updated_at="2026-07-28T11:00:00Z",
        retrieved_at="2026-07-28T12:00:00Z",
        source_policy="approved_structured_public",
        title="Principal Radar Systems Engineer",
        company=source.canonical_company_name,
        location="Remote",
        work_model="Remote",
        compensation_text="$220,000 - $260,000",
        opportunity_type="W-2 job",
        short_excerpt="Fake public-safe radar role.",
        public_content="Fake public-safe radar and RF systems engineering role.",
        public_content_available=True,
        conflict_review_status="needs review",
        created_at="2026-07-28T12:00:00Z",
        updated_at="2026-07-28T12:00:00Z",
    )
    ensure_candidate_id(candidate)
    return candidate


def _result(
    source: CompanyCareerSource,
    candidates: list[DiscoveryCandidate],
) -> DiscoveryRunResult:
    return DiscoveryRunResult(
        company=source.canonical_company_name,
        provider="Lever",
        mode="dry-run",
        fetched_count=len(candidates),
        normalized_count=len(candidates),
        warnings=["Fake bounded source warning."],
        candidates=candidates,
        coverage_complete=True,
        coverage_reason="complete",
    )


def test_last_good_round_trip_uses_separate_ignored_preview_directory(tmp_path):
    source = _source()
    candidate = _candidate(source)
    store = DiscoveryLastGoodStore(tmp_path)
    cached_at = datetime(2026, 7, 28, 12, 30, tzinfo=timezone.utc)

    path = store.save(
        source,
        _result(source, [candidate]),
        max_results=25,
        cached_at=cached_at,
    )
    loaded = store.load(source, max_results=25)

    assert path == (
        tmp_path
        / "data"
        / "discovery"
        / "last_good"
        / f"{last_good_source_key(source)}.json"
    )
    assert loaded is not None
    assert loaded.cached_at == "2026-07-28T12:30:00Z"
    assert loaded.result.coverage_complete is True
    assert loaded.result.coverage_reason == "complete"
    assert [item.candidate_id for item in loaded.result.candidates] == [
        candidate.candidate_id
    ]
    assert loaded.result.candidates[0] is not candidate
    assert loaded.result.candidates[0].public_content == candidate.public_content


def test_last_good_key_separates_companies_that_share_a_provider_board():
    first = _source("Example Parent")
    second = _source("Example Subsidiary")
    second.source_identifier = first.source_identifier

    assert last_good_source_key(first) != last_good_source_key(second)


def test_last_good_smaller_current_limit_is_explicitly_partial(tmp_path):
    source = _source()
    candidates = [_candidate(source, f"fake-{index}") for index in range(3)]
    store = DiscoveryLastGoodStore(tmp_path)
    store.save(source, _result(source, candidates), max_results=3)

    loaded = store.load(source, max_results=2)

    assert loaded is not None
    assert len(loaded.result.candidates) == 2
    assert loaded.result.normalized_count == 2
    assert loaded.result.coverage_complete is False
    assert loaded.result.coverage_reason == "max_results"
    assert any("current maximum-jobs" in item for item in loaded.result.warnings)


def test_last_good_rejects_invalid_persisted_coverage_reason(tmp_path):
    source = _source()
    store = DiscoveryLastGoodStore(tmp_path)
    path = store.save(source, _result(source, [_candidate(source)]), max_results=1)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["result"]["coverage_reason"] = "unknown_coverage_reason"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DiscoveryLastGoodError, match="coverage is invalid"):
        store.load(source, max_results=1)


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("schema_version", "999"),
        ("company", "Different Company"),
        ("provider", "greenhouse"),
        ("source_identifier", "different-source"),
        ("cached_at", "not-a-timestamp"),
    ],
)
def test_last_good_rejects_mismatched_or_invalid_identity_state(
    tmp_path,
    field_name,
    value,
):
    source = _source()
    store = DiscoveryLastGoodStore(tmp_path)
    path = store.save(source, _result(source, [_candidate(source)]), max_results=25)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload[field_name] = value
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DiscoveryLastGoodError):
        store.load(source, max_results=25)


def test_last_good_rejects_invalid_candidate_and_duplicate_identity(tmp_path):
    source = _source()
    store = DiscoveryLastGoodStore(tmp_path)
    path = store.save(source, _result(source, [_candidate(source)]), max_results=25)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["result"]["candidates"][0]["canonical_source_url"] = "javascript:bad()"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DiscoveryLastGoodError, match="invalid candidate"):
        store.load(source, max_results=25)

    valid = _candidate(source)
    path = store.save(source, _result(source, [valid]), max_results=25)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["result"]["candidates"].append(payload["result"]["candidates"][0])
    payload["result"]["normalized_count"] = 2
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DiscoveryLastGoodError, match="duplicate candidate"):
        store.load(source, max_results=25)


def test_failed_replacement_preserves_previous_last_good_bytes(tmp_path):
    source = _source()
    store = DiscoveryLastGoodStore(tmp_path)
    candidate = _candidate(source)
    path = store.save(source, _result(source, [candidate]), max_results=25)
    before = path.read_bytes()
    candidate.extra_fields["not_json"] = {"set values are invalid"}

    with pytest.raises(DiscoveryLastGoodError, match="JSON serializable"):
        store.save(source, _result(source, [candidate]), max_results=25)

    assert path.read_bytes() == before
    assert store.load(source, max_results=25) is not None


def test_last_good_rejects_symlink(tmp_path):
    source = _source()
    store = DiscoveryLastGoodStore(tmp_path)
    path = store.cache_path(source)
    path.parent.mkdir(parents=True)
    target = tmp_path / "outside.json"
    target.write_text("{}", encoding="utf-8")
    _create_symlink_or_skip(path, target)

    with pytest.raises(DiscoveryLastGoodError, match="regular file"):
        store.load(source, max_results=25)


def test_last_good_rejects_oversized_file(tmp_path):
    source = _source()
    store = DiscoveryLastGoodStore(tmp_path)
    path = store.cache_path(source)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * (32 * 1024 * 1024 + 1))

    with pytest.raises(DiscoveryLastGoodError, match="file-size"):
        store.load(source, max_results=25)


def test_last_good_rejects_symlinked_parent_directory(tmp_path):
    source = _source()
    outside = tmp_path / "outside"
    outside.mkdir()
    _create_symlink_or_skip(
        tmp_path / "data",
        outside,
        target_is_directory=True,
    )
    store = DiscoveryLastGoodStore(tmp_path)

    with pytest.raises(DiscoveryLastGoodError, match="symbolic links"):
        store.load(source, max_results=25)
    with pytest.raises(DiscoveryLastGoodError, match="symbolic links"):
        store.save(source, _result(source, [_candidate(source)]), max_results=25)

    assert list(outside.iterdir()) == []
