import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from career_intel.adapters.base import DiscoveryOptions, DiscoveryProviderError, DiscoveryRunResult
from career_intel.cli import main
from career_intel.company_sources import CompanyCareerSource
from career_intel.discovery import DiscoveryCandidate, DiscoveryQueue, DiscoveryQueueError, ensure_candidate_id, load_candidate
from career_intel.discovery_weekly import (
    DiscoveryStateStore,
    DiscoveryWeeklyError,
    MAX_STATE_BYTES,
    candidate_public_fingerprint,
    load_source_snapshot,
    load_weekly_run_record,
    render_discovery_weekly_markdown,
    run_discovery_weekly,
    source_state_key,
    write_discovery_weekly_briefing,
)


NOW_1 = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)
NOW_2 = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
NOW_3 = datetime(2026, 7, 31, 12, 0, tzinfo=timezone.utc)


def _source(name="Alpha Systems", provider="lever", identifier="alpha", priority="high"):
    return CompanyCareerSource(
        canonical_company_name=name,
        official_careers_url=f"https://{identifier}.example/careers",
        careers_domain=f"{identifier}.example",
        discovery_provider=provider,
        application_ats_provider="workday",
        provider_evidence_url=f"https://jobs.example/{identifier}",
        discovery_mode="structured_api",
        source_identifier=identifier,
        source_policy_status="approved_structured_public",
        source_policy_notes="Fake public-safe source for weekly discovery tests.",
        source_policy_reviewed_at="2026-07-17",
        priority=priority,
        enabled=True,
    )


def _entry(source):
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


def _write_registry(root: Path, sources):
    config = root / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "company_career_sources.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "companies": [_entry(source) for source in sources]}, sort_keys=False),
        encoding="utf-8",
    )


def _candidate(
    source,
    external_id="job-1",
    title="Principal Radar Systems Engineer",
    location="Remote - United States",
    content="Fake public-safe radar, RF, and systems engineering role.",
):
    candidate = DiscoveryCandidate(
        source_external_id=external_id,
        source_name=f"{source.discovery_provider.title()}/{source.source_identifier}",
        source_type="structured_public_api",
        lead_source_name=f"{source.canonical_company_name} careers",
        lead_source_url=source.provider_evidence_url,
        canonical_source_name=f"{source.canonical_company_name} careers",
        canonical_source_url=f"https://jobs.example/{source.source_identifier}/{external_id}",
        adapter_name="fake_weekly_adapter",
        adapter_version="1",
        discovered_at="2026-07-17T11:00:00Z",
        source_updated_at="2026-07-16T11:00:00Z",
        retrieved_at="2026-07-17T11:00:00Z",
        source_policy="approved_structured_public",
        title=title,
        company=source.canonical_company_name,
        location=location,
        work_model="Remote",
        compensation_text="$250,000 - $300,000",
        opportunity_type="W-2 job",
        short_excerpt=content,
        public_content=content,
        public_content_available=True,
        conflict_review_status="needs review",
        created_at="2026-07-17T11:00:00Z",
        updated_at="2026-07-17T11:00:00Z",
        extra_fields={"team": "Engineering", "retrieved_at": "ignored"},
    )
    ensure_candidate_id(candidate)
    return candidate


class FakeAdapter:
    def __init__(self, data):
        self.data = data

    def discover(self, source, options):
        value = self.data[source.canonical_company_name]
        if isinstance(value, Exception):
            raise value
        candidates = list(value.get("candidates", []))
        return DiscoveryRunResult(
            company=source.canonical_company_name,
            provider=source.discovery_provider.title(),
            mode="dry-run" if options.dry_run else "write",
            fetched_count=len(candidates),
            normalized_count=len(candidates),
            warnings=list(value.get("warnings", [])),
            candidates=candidates,
            coverage_complete=value.get("complete", True),
            coverage_reason=value.get("reason", "complete"),
        )


def _patch_factory(monkeypatch, data, calls=None):
    import career_intel.discovery_scanner as scanner_module

    def factory(source, transport=None):
        if calls is not None:
            calls.append(source.canonical_company_name)
        return FakeAdapter(data)

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", factory)


def test_public_fingerprint_ignores_runtime_and_human_fields_but_detects_public_change():
    source = _source()
    first = _candidate(source)
    second = _candidate(source)
    second.discovered_at = "2026-08-01T00:00:00Z"
    second.retrieved_at = "2026-08-01T00:00:00Z"
    second.source_updated_at = "2026-08-01T00:00:00Z"
    second.created_at = "2026-08-01T00:00:00Z"
    second.updated_at = "2026-08-01T00:00:00Z"
    second.human_notes = "Private human note that must not affect source change detection."
    second.discovery_status = "rejected"
    second.extra_fields["retrieved_at"] = "2026-08-01T00:00:00Z"
    second.extra_fields["status_reason"] = "Private lifecycle decision."
    second.extra_fields["private_note"] = "Private review note."

    assert candidate_public_fingerprint(first) == candidate_public_fingerprint(second)

    second.public_content += " Added public MBSE responsibility."
    assert candidate_public_fingerprint(first) != candidate_public_fingerprint(second)


def test_weekly_first_dry_run_bootstraps_without_queue_or_state_writes(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    data = {source.canonical_company_name: {"candidates": [_candidate(source)], "complete": True}}
    _patch_factory(monkeypatch, data)

    result = run_discovery_weekly(tmp_path, options=DiscoveryOptions(max_results=5), now=NOW_1)

    assert result.change_counts["new"] == 1
    assert result.source_outcomes[0].baseline_status == "not_established"
    assert result.batch_result.would_add_count == 1
    assert not (tmp_path / "data" / "discovery").exists()


def test_weekly_write_establishes_baseline_and_repeated_write_is_idempotent(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    candidate = _candidate(source)
    data = {source.canonical_company_name: {"candidates": [candidate], "complete": True}}
    _patch_factory(monkeypatch, data)

    first = run_discovery_weekly(tmp_path, options=DiscoveryOptions(max_results=5), write=True, now=NOW_1)
    second = run_discovery_weekly(tmp_path, options=DiscoveryOptions(max_results=5), write=True, now=NOW_2)

    assert first.batch_result.written_count == 1
    assert first.source_outcomes[0].baseline_status == "established"
    assert first.source_outcomes[0].baseline_advanced is True
    assert second.change_counts["unchanged"] == 1
    assert second.batch_result.written_count == 0
    assert second.batch_result.already_known_count == 1
    assert len(DiscoveryQueue(tmp_path).list_candidates()) == 1
    snapshot = DiscoveryStateStore(tmp_path).load_snapshot(source)
    assert snapshot is not None and snapshot.coverage_complete is True
    record = load_weekly_run_record(second.run_record_path)
    assert record.change_counts["unchanged"] == 1
    assert record.source_records[0]["observations"][0]["classification"] == "unchanged"


def test_same_second_write_runs_get_distinct_atomic_run_records(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    data = {source.canonical_company_name: {"candidates": [_candidate(source)], "complete": True}}
    _patch_factory(monkeypatch, data)

    first = run_discovery_weekly(tmp_path, write=True, now=NOW_1)
    second = run_discovery_weekly(tmp_path, write=True, now=NOW_1)

    assert first.run_record_path != second.run_record_path
    assert first.run_record_path.exists() and second.run_record_path.exists()
    assert not list((tmp_path / "data" / "discovery").rglob("*.tmp"))


def test_weekly_updated_posting_does_not_overwrite_queue_lifecycle_notes_or_feedback(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    data = {source.canonical_company_name: {"candidates": [_candidate(source)], "complete": True}}
    _patch_factory(monkeypatch, data)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)

    queue = DiscoveryQueue(tmp_path)
    queued = queue.list_candidates()[0]
    queued.human_notes = "Keep this private review note."
    inbox_path = tmp_path / "data" / "discovery" / "inbox" / f"{queued.candidate_id}.json"
    inbox_payload = json.loads(inbox_path.read_text(encoding="utf-8"))
    inbox_payload["human_notes"] = queued.human_notes
    inbox_path.write_text(json.dumps(inbox_payload, indent=2) + "\n", encoding="utf-8")
    queue.reject_candidate(queued.candidate_id, reason="Human-reviewed decision.")
    feedback = tmp_path / "data" / "discovery" / "feedback" / f"{queued.candidate_id}.json"
    feedback.parent.mkdir(parents=True)
    feedback.write_text('{"private_note":"preserve"}\n', encoding="utf-8")

    data[source.canonical_company_name]["candidates"] = [
        _candidate(source, content="Fake public-safe radar role with a new MBSE responsibility.")
    ]
    result = run_discovery_weekly(tmp_path, write=True, now=NOW_2)
    preserved = load_candidate(tmp_path / "data" / "discovery" / "rejected" / f"{queued.candidate_id}.json")

    assert result.change_counts["updated"] == 1
    assert result.batch_result.written_count == 0
    assert preserved.discovery_status == "rejected"
    assert preserved.human_notes == "Keep this private review note."
    assert feedback.read_text(encoding="utf-8") == '{"private_note":"preserve"}\n'


def test_complete_scan_can_report_possibly_closed(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    first = _candidate(source, "job-1")
    second = _candidate(source, "job-2", title="Chief RF Systems Engineer")
    data = {source.canonical_company_name: {"candidates": [first, second], "complete": True}}
    _patch_factory(monkeypatch, data)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)

    data[source.canonical_company_name]["candidates"] = [first]
    result = run_discovery_weekly(tmp_path, write=True, now=NOW_2)

    assert result.change_counts["possibly_closed"] == 1
    closed = [item for item in result.source_outcomes[0].observations if item.classification == "possibly_closed"]
    assert closed[0].candidate_id == second.candidate_id
    assert DiscoveryQueue(tmp_path).get_candidate(second.candidate_id).discovery_status == "new"


@pytest.mark.parametrize(
    "value",
    [
        {"complete": False, "reason": "max_results"},
        {"complete": False, "reason": "max_pages"},
    ],
)
def test_incomplete_scan_never_closes_or_replaces_baseline(tmp_path, monkeypatch, value):
    source = _source()
    _write_registry(tmp_path, [source])
    first = _candidate(source, "job-1")
    second = _candidate(source, "job-2")
    data = {source.canonical_company_name: {"candidates": [first, second], "complete": True}}
    _patch_factory(monkeypatch, data)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)
    snapshot_path = DiscoveryStateStore(tmp_path).snapshot_path(source)
    baseline_text = snapshot_path.read_text(encoding="utf-8")

    data[source.canonical_company_name] = {"candidates": [first], **value}
    result = run_discovery_weekly(tmp_path, write=True, now=NOW_2)

    assert result.change_counts["possibly_closed"] == 0
    assert result.change_counts["indeterminate"] == 1
    assert result.source_outcomes[0].baseline_advanced is False
    assert result.source_outcomes[0].baseline_status == "preserved"
    assert snapshot_path.read_text(encoding="utf-8") == baseline_text


def test_source_failure_is_isolated_and_only_complete_source_baseline_advances(tmp_path, monkeypatch):
    alpha = _source("Alpha Systems", "lever", "alpha", "critical")
    beta = _source("Beta Space", "ashby", "beta", "high")
    _write_registry(tmp_path, [alpha, beta])
    alpha_candidate = _candidate(alpha)
    beta_candidate = _candidate(beta)
    data = {
        alpha.canonical_company_name: {"candidates": [alpha_candidate], "complete": True},
        beta.canonical_company_name: {"candidates": [beta_candidate], "complete": True},
    }
    _patch_factory(monkeypatch, data)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)
    store = DiscoveryStateStore(tmp_path)
    alpha_text = store.snapshot_path(alpha).read_text(encoding="utf-8")

    data[alpha.canonical_company_name] = DiscoveryProviderError("fake provider unavailable")
    data[beta.canonical_company_name] = {
        "candidates": [_candidate(beta, content="Updated fake public space systems role.")],
        "complete": True,
    }
    result = run_discovery_weekly(tmp_path, write=True, now=NOW_2)
    by_company = {item.company: item for item in result.source_outcomes}

    assert result.exit_code == 3
    assert by_company[alpha.canonical_company_name].change_counts["indeterminate"] == 1
    assert by_company[alpha.canonical_company_name].baseline_advanced is False
    assert by_company[beta.canonical_company_name].change_counts["updated"] == 1
    assert by_company[beta.canonical_company_name].baseline_advanced is True
    assert store.snapshot_path(alpha).read_text(encoding="utf-8") == alpha_text


def test_possible_repost_requires_previously_missing_strong_match_and_does_not_merge(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    original = _candidate(source, "old-id")
    data = {source.canonical_company_name: {"candidates": [original], "complete": True}}
    _patch_factory(monkeypatch, data)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)
    data[source.canonical_company_name]["candidates"] = []
    closed = run_discovery_weekly(tmp_path, write=True, now=NOW_2)
    assert closed.change_counts["possibly_closed"] == 1

    repost = _candidate(source, "new-id")
    data[source.canonical_company_name]["candidates"] = [repost]
    result = run_discovery_weekly(tmp_path, write=True, now=NOW_3)
    observation = [item for item in result.source_outcomes[0].observations if item.classification == "possible_repost"][0]

    assert observation.previous_candidate_id == original.candidate_id
    assert result.batch_result.written_count == 1
    assert {item.candidate_id for item in DiscoveryQueue(tmp_path).list_candidates()} == {
        original.candidate_id,
        repost.candidate_id,
    }


def test_same_stable_identity_returning_after_absence_is_new_not_unchanged(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    candidate = _candidate(source, "returning-id")
    data = {source.canonical_company_name: {"candidates": [candidate], "complete": True}}
    _patch_factory(monkeypatch, data)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)
    data[source.canonical_company_name]["candidates"] = []
    run_discovery_weekly(tmp_path, write=True, now=NOW_2)
    data[source.canonical_company_name]["candidates"] = [candidate]

    result = run_discovery_weekly(tmp_path, write=True, now=NOW_3)

    assert result.change_counts["new"] == 1
    assert result.change_counts["unchanged"] == 0


@pytest.mark.parametrize("damage", ["malformed", "oversized", "mismatched", "unsupported"])
def test_snapshot_load_failure_is_isolated_while_healthy_source_completes(tmp_path, monkeypatch, damage):
    alpha = _source("Alpha Systems", "lever", "alpha", "critical")
    beta = _source("Beta Space", "ashby", "beta", "high")
    _write_registry(tmp_path, [alpha, beta])
    data = {
        alpha.canonical_company_name: {"candidates": [_candidate(alpha)], "complete": True},
        beta.canonical_company_name: {"candidates": [_candidate(beta)], "complete": True},
    }
    calls = []
    _patch_factory(monkeypatch, data, calls)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)

    store = DiscoveryStateStore(tmp_path)
    alpha_path = store.snapshot_path(alpha)
    if damage == "malformed":
        alpha_path.write_text("{", encoding="utf-8")
    elif damage == "oversized":
        alpha_path.write_bytes(b"x" * (MAX_STATE_BYTES + 1))
    else:
        payload = json.loads(alpha_path.read_text(encoding="utf-8"))
        if damage == "mismatched":
            payload["company"] = "Different Company"
        else:
            payload["schema_version"] = "999"
        alpha_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    damaged_alpha = alpha_path.read_bytes()

    calls.clear()
    data[beta.canonical_company_name] = {
        "candidates": [_candidate(beta, content="Updated fake public space systems role.")],
        "complete": True,
    }
    result = run_discovery_weekly(tmp_path, write=True, now=NOW_2)
    by_company = {item.company: item for item in result.source_outcomes}

    assert calls == [beta.canonical_company_name]
    assert by_company[alpha.canonical_company_name].status == "state_error"
    assert by_company[alpha.canonical_company_name].baseline_status == "load_failed_preserved"
    assert by_company[alpha.canonical_company_name].baseline_advanced is False
    assert by_company[beta.canonical_company_name].status == "success"
    assert by_company[beta.canonical_company_name].change_counts["updated"] == 1
    assert by_company[beta.canonical_company_name].baseline_advanced is True
    assert result.completed_count == 1
    assert result.failed_count == 1
    assert result.exit_code == 2
    assert alpha_path.read_bytes() == damaged_alpha


def test_unsupported_snapshot_schema_is_rejected_cleanly(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    data = {source.canonical_company_name: {"candidates": [_candidate(source)], "complete": True}}
    _patch_factory(monkeypatch, data)
    run_discovery_weekly(tmp_path, write=True, now=NOW_1)
    path = DiscoveryStateStore(tmp_path).snapshot_path(source)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["schema_version"] = "999"
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    with pytest.raises(DiscoveryWeeklyError, match="Unsupported discovery snapshot schema version"):
        load_source_snapshot(path)


def test_state_paths_are_safe_bounded_and_atomically_written(tmp_path):
    source = _source(identifier="../unsafe source")
    store = DiscoveryStateStore(tmp_path)
    path = store.snapshot_path(source)

    assert path.parent == tmp_path / "data" / "discovery" / "cache"
    assert "/" not in path.name and "\\" not in path.name and ".." not in path.name
    assert source_state_key(source.discovery_provider, source.source_identifier) in path.name

    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * (MAX_STATE_BYTES + 1))
    with pytest.raises(DiscoveryWeeklyError, match="size limit"):
        load_source_snapshot(path)
    assert not list(path.parent.glob("*.tmp"))


def test_failed_queue_write_is_reported_and_not_counted_as_added(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    data = {source.canonical_company_name: {"candidates": [_candidate(source)], "complete": True}}
    _patch_factory(monkeypatch, data)

    def fail_add(self, candidate):
        raise DiscoveryQueueError("fake queue write failure")

    monkeypatch.setattr(DiscoveryQueue, "add_candidate", fail_add)
    result = run_discovery_weekly(tmp_path, write=True, now=NOW_1)
    record = load_weekly_run_record(result.run_record_path)

    assert result.batch_result.written_count == 0
    assert result.batch_result.failed_write_count == 1
    assert record.queue_counts == {"added": 0, "already_known": 0, "failed_writes": 1}


def test_weekly_briefing_totals_and_output_path_restriction(tmp_path, monkeypatch):
    source = _source()
    _write_registry(tmp_path, [source])
    data = {source.canonical_company_name: {"candidates": [_candidate(source)], "complete": True}}
    _patch_factory(monkeypatch, data)
    result = run_discovery_weekly(tmp_path, now=NOW_1)
    markdown = render_discovery_weekly_markdown(result)

    assert "# Discovery Weekly Briefing" in markdown
    assert "- new: 1" in markdown
    assert "- Queue added: 0" in markdown
    assert "Controlled weekly discovery error" not in markdown
    output = write_discovery_weekly_briefing(result, Path("reports/discovery_weekly_briefing.md"), tmp_path)
    assert output.exists()
    with pytest.raises(DiscoveryWeeklyError, match="directly under reports"):
        write_discovery_weekly_briefing(result, Path("config/weekly.md"), tmp_path)


def test_weekly_cli_dry_run_prints_summary_without_state_writes(tmp_path, monkeypatch, capsys):
    source = _source()
    _write_registry(tmp_path, [source])
    data = {source.canonical_company_name: {"candidates": [_candidate(source)], "complete": True}}
    _patch_factory(monkeypatch, data)
    import career_intel.cli as cli_module

    actual_run = run_discovery_weekly
    monkeypatch.setattr(
        cli_module,
        "run_discovery_weekly",
        lambda root, *, options=None, write=False: actual_run(root, options=options, write=write, now=NOW_1),
    )

    exit_code = main(["discovery", "--root", str(tmp_path), "weekly", "--max-results", "5"])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert "Discovery Weekly Briefing" in output
    assert "No queue files or baselines were written" in output
    assert "new: 1" in output
    assert "Change | Company" not in output
    assert not (tmp_path / "data" / "discovery").exists()

    show_all_exit = main(
        ["discovery", "--root", str(tmp_path), "weekly", "--max-results", "5", "--show-all"]
    )
    show_all_output = capsys.readouterr().out
    assert show_all_exit == 1
    assert "Change | Company" in show_all_output
    assert "Principal Radar Systems Engineer" in show_all_output
