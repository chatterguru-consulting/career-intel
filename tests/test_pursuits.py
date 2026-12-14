from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

import career_intel.pursuits as pursuits_module
from career_intel.discovery import (
    STATUS_DIRECTORIES,
    DiscoveryCandidate,
    save_candidate,
)
from career_intel.pursuits import (
    MAX_PURSUIT_RECORD_BYTES,
    PURSUIT_FIELDS,
    PURSUIT_OUTCOMES,
    PURSUIT_STAGES,
    PursuitError,
    PursuitStore,
    filter_and_sort_pursuits,
    load_pursuit_workspace,
    pursuit_is_overdue,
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


def _write_candidate(
    root: Path,
    candidate_id: str,
    *,
    status: str = "accepted",
    title: str = "Principal Radar Systems Engineer",
    company: str = "Example Defense Systems",
    url: str | None = None,
) -> DiscoveryCandidate:
    stamp = "2026-07-31T12:00:00Z"
    candidate = DiscoveryCandidate(
        candidate_id=candidate_id,
        source_external_id=candidate_id,
        source_name="Fake Public Source",
        source_type="structured_public_api",
        lead_source_name=f"{company} careers",
        lead_source_url=f"https://jobs.example/{company.lower().replace(' ', '-')}",
        canonical_source_name=f"{company} careers",
        canonical_source_url=url or f"https://jobs.example/{candidate_id}",
        adapter_name="fake_pursuit_adapter",
        adapter_version="1",
        discovered_at=stamp,
        retrieved_at=stamp,
        source_policy="approved_structured_public",
        title=title,
        company=company,
        location="Rockville, Maryland",
        work_model="Hybrid",
        compensation_text="$220,000 - $260,000",
        opportunity_type="W-2 job",
        short_excerpt="Fake public-safe radar role.",
        public_content="Fake public-safe radar and RF systems engineering role.",
        public_content_available=True,
        conflict_review_status="clear",
        discovery_status=status,
        created_at=stamp,
        updated_at=stamp,
    )
    directory = root / "data" / "discovery" / STATUS_DIRECTORIES[status]
    save_candidate(candidate, directory / f"{candidate_id}.json")
    return candidate


def _start(
    root: Path,
    candidate_id: str,
    *,
    now: datetime | None = None,
):
    _write_candidate(root, candidate_id)
    return PursuitStore(root).start(candidate_id, confirmed=True, now=now)


def _record_payload(path: Path) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_start_round_trip_is_minimal_deterministic_and_versioned(tmp_path):
    candidate = _write_candidate(tmp_path, "cand-fake-radar")
    store = PursuitStore(tmp_path)
    stamp = datetime(2026, 7, 31, 13, 0, tzinfo=timezone.utc)

    record = store.start(candidate.candidate_id, confirmed=True, now=stamp)
    path = store.record_path(candidate.candidate_id)
    payload = _record_payload(path)
    loaded = store.load()

    assert path == (tmp_path / "data" / "pursuits" / "records" / "cand-fake-radar.json")
    assert list(payload) == list(PURSUIT_FIELDS)
    assert set(payload) == set(PURSUIT_FIELDS)
    assert "public_content" not in payload
    assert "human_notes" not in payload
    assert "contact" not in payload
    assert record.stage == "preparing"
    assert record.outcome == ""
    assert record.created_at == "2026-07-31T13:00:00.000000Z"
    assert record.stage_changed_at == record.created_at == record.updated_at
    assert loaded.records == (record,)
    assert loaded.warnings == ()
    assert path.read_text(encoding="utf-8").endswith("\n")


def test_start_requires_confirmation_and_current_accepted_state(tmp_path):
    _write_candidate(tmp_path, "cand-unconfirmed")
    store = PursuitStore(tmp_path)

    with pytest.raises(PursuitError, match="Confirm the new pursuit"):
        store.start("cand-unconfirmed", confirmed=False)
    assert not (tmp_path / "data" / "pursuits").exists()

    _write_candidate(
        tmp_path,
        "cand-needs-review",
        status="needs_review",
    )
    with pytest.raises(PursuitError, match="Only an accepted"):
        store.start("cand-needs-review", confirmed=True)
    assert not (tmp_path / "data" / "pursuits").exists()


def test_submission_rechecks_candidate_after_workspace_load(tmp_path):
    candidate = _write_candidate(tmp_path, "cand-state-changed")
    workspace = load_pursuit_workspace(tmp_path)
    assert [choice.candidate_id for choice in workspace.startable] == [
        candidate.candidate_id
    ]

    accepted_path = (
        tmp_path / "data" / "discovery" / "accepted" / f"{candidate.candidate_id}.json"
    )
    rejected_path = (
        tmp_path / "data" / "discovery" / "rejected" / f"{candidate.candidate_id}.json"
    )
    payload = _record_payload(accepted_path)
    payload["discovery_status"] = "rejected"
    rejected_path.parent.mkdir(parents=True)
    rejected_path.write_text(json.dumps(payload), encoding="utf-8")
    accepted_path.unlink()

    with pytest.raises(PursuitError, match="Only an accepted"):
        PursuitStore(tmp_path).start(candidate.candidate_id, confirmed=True)


def test_duplicate_candidate_and_canonical_url_are_rejected(tmp_path):
    first_url = "https://jobs.example/shared-role/?utm_source=fake"
    _write_candidate(tmp_path, "cand-first", url=first_url)
    store = PursuitStore(tmp_path)
    first = store.start("cand-first", confirmed=True)
    before = store.record_path(first.candidate_id).read_bytes()

    with pytest.raises(PursuitError, match="already exists for this opportunity"):
        store.start("cand-first", confirmed=True)
    assert store.record_path(first.candidate_id).read_bytes() == before

    _write_candidate(
        tmp_path,
        "cand-second",
        url="https://jobs.example/shared-role",
    )
    with pytest.raises(PursuitError, match="canonical source URL"):
        store.start("cand-second", confirmed=True)
    assert not store.record_path("cand-second").exists()


def test_concurrent_starts_atomically_reject_duplicate_canonical_url(tmp_path):
    shared_url = "https://jobs.example/shared-concurrent-role"
    _write_candidate(tmp_path, "cand-race-a", url=shared_url)
    _write_candidate(tmp_path, "cand-race-b", url=f"{shared_url}/?utm_source=fake")
    barrier = threading.Barrier(2)

    def attempt(candidate_id):
        barrier.wait()
        try:
            return PursuitStore(tmp_path).start(candidate_id, confirmed=True)
        except PursuitError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, ("cand-race-a", "cand-race-b")))

    assert sum(isinstance(result, PursuitError) for result in results) == 1
    assert len(PursuitStore(tmp_path).load().records) == 1
    assert PursuitStore(tmp_path).load().warnings == ()


def test_concurrent_updates_atomically_reject_stale_revision(tmp_path):
    record = _start(tmp_path, "cand-update-race")
    barrier = threading.Barrier(2)

    def attempt(stage):
        barrier.wait()
        try:
            return PursuitStore(tmp_path).update(
                record.candidate_id,
                stage=stage,
                confirmed=True,
                expected_updated_at=record.updated_at,
            )
        except PursuitError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, ("screening", "interviewing")))

    assert sum(isinstance(result, PursuitError) for result in results) == 1
    loaded = PursuitStore(tmp_path).load()
    assert loaded.warnings == ()
    assert len(loaded.records) == 1
    assert loaded.records[0].stage in {"screening", "interviewing"}


@pytest.mark.parametrize("stage", PURSUIT_STAGES[:-1])
def test_active_stages_require_blank_outcome(tmp_path, stage):
    record = _start(tmp_path, f"cand-{stage}")
    store = PursuitStore(tmp_path)

    updated = store.update(
        record.candidate_id,
        stage=stage,
        outcome="",
        next_action="Prepare a fake public-safe example.",
        next_action_due="2026-08-10",
        confirmed=True,
        expected_updated_at=record.updated_at,
    )
    assert updated.stage == stage
    assert updated.outcome == ""

    with pytest.raises(PursuitError, match="must remain blank"):
        store.update(
            updated.candidate_id,
            stage=stage,
            outcome="accepted",
            confirmed=True,
            expected_updated_at=updated.updated_at,
        )


@pytest.mark.parametrize("outcome", PURSUIT_OUTCOMES)
def test_closing_requires_a_supported_outcome_and_is_terminal(tmp_path, outcome):
    record = _start(tmp_path, f"cand-close-{outcome}")
    store = PursuitStore(tmp_path)

    closed = store.update(
        record.candidate_id,
        stage="closed",
        outcome=outcome,
        confirmed=True,
        expected_updated_at=record.updated_at,
    )
    assert closed.stage == "closed"
    assert closed.outcome == outcome

    with pytest.raises(PursuitError, match="read-only"):
        store.update(
            closed.candidate_id,
            stage="preparing",
            confirmed=True,
            expected_updated_at=closed.updated_at,
        )


def test_invalid_stage_outcome_and_due_date_write_nothing(tmp_path):
    record = _start(tmp_path, "cand-invalid-update")
    store = PursuitStore(tmp_path)
    path = store.record_path(record.candidate_id)
    before = path.read_bytes()

    invalid_updates = (
        {"stage": "closed", "outcome": ""},
        {"stage": "closed", "outcome": "unsupported"},
        {"stage": "unknown", "outcome": ""},
        {"stage": "applied", "outcome": "accepted"},
        {"stage": "applied", "outcome": "", "next_action_due": "08/10/2026"},
    )
    for values in invalid_updates:
        with pytest.raises(PursuitError):
            store.update(
                record.candidate_id,
                stage=values["stage"],
                outcome=values.get("outcome", ""),
                next_action_due=values.get("next_action_due", ""),
                confirmed=True,
                expected_updated_at=record.updated_at,
            )
        assert path.read_bytes() == before


def test_updates_are_monotonic_and_stage_timestamp_changes_only_with_stage(tmp_path):
    start_time = datetime(2026, 7, 31, 13, 0, tzinfo=timezone.utc)
    record = _start(tmp_path, "cand-timestamps", now=start_time)
    store = PursuitStore(tmp_path)

    applied = store.update(
        record.candidate_id,
        stage="applied",
        next_action="Prepare for recruiter screen.",
        confirmed=True,
        expected_updated_at=record.updated_at,
        now=start_time,
    )
    assert applied.updated_at > record.updated_at
    assert applied.stage_changed_at == applied.updated_at

    same_stage = store.update(
        record.candidate_id,
        stage="applied",
        next_action="Review public company background.",
        confirmed=True,
        expected_updated_at=applied.updated_at,
        now=start_time,
    )
    assert same_stage.updated_at > applied.updated_at
    assert same_stage.stage_changed_at == applied.stage_changed_at


def test_unconfirmed_missing_revision_and_stale_updates_preserve_record(tmp_path):
    record = _start(tmp_path, "cand-stale")
    store = PursuitStore(tmp_path)
    path = store.record_path(record.candidate_id)
    before = path.read_bytes()

    with pytest.raises(PursuitError, match="Confirm the pursuit update"):
        store.update(
            record.candidate_id,
            stage="applied",
            confirmed=False,
            expected_updated_at=record.updated_at,
        )
    with pytest.raises(PursuitError, match="expected revision is missing"):
        store.update(
            record.candidate_id,
            stage="applied",
            confirmed=True,
            expected_updated_at="",
        )
    with pytest.raises(PursuitError, match="changed after the page loaded"):
        store.update(
            record.candidate_id,
            stage="applied",
            confirmed=True,
            expected_updated_at="2026-07-31T00:00:00Z",
        )
    assert path.read_bytes() == before


def test_atomic_replacement_failure_preserves_previous_record(
    tmp_path,
    monkeypatch,
):
    record = _start(tmp_path, "cand-atomic")
    store = PursuitStore(tmp_path)
    path = store.record_path(record.candidate_id)
    before = path.read_bytes()

    def fail_replace(source, target):
        raise OSError("controlled fake replacement failure")

    monkeypatch.setattr(pursuits_module.os, "replace", fail_replace)
    with pytest.raises(PursuitError, match="atomically"):
        store.update(
            record.candidate_id,
            stage="applied",
            confirmed=True,
            expected_updated_at=record.updated_at,
        )

    assert path.read_bytes() == before
    assert not list(path.parent.glob("*.tmp"))


def test_overdue_upcoming_no_due_and_closed_order_is_deterministic(tmp_path):
    store = PursuitStore(tmp_path)
    records = []
    values = (
        ("cand-overdue-z", "Zulu Systems", "2026-07-30", "applied", ""),
        ("cand-overdue-a", "Alpha Systems", "2026-07-30", "screening", ""),
        ("cand-upcoming", "Beta Systems", "2026-08-01", "interviewing", ""),
        ("cand-no-due", "Gamma Systems", "", "preparing", ""),
        ("cand-closed", "Aardvark Systems", "2026-07-01", "closed", "declined"),
    )
    for candidate_id, company, due, stage, outcome in values:
        _write_candidate(tmp_path, candidate_id, company=company)
        record = store.start(candidate_id, confirmed=True)
        record = store.update(
            candidate_id,
            stage=stage,
            outcome=outcome,
            next_action="Fake next action",
            next_action_due=due,
            confirmed=True,
            expected_updated_at=record.updated_at,
        )
        records.append(record)

    current = date(2026, 7, 31)
    active = filter_and_sort_pursuits(records, stage_filter="active", today=current)
    all_rows = filter_and_sort_pursuits(records, stage_filter="all", today=current)

    assert [record.candidate_id for record in active] == [
        "cand-overdue-a",
        "cand-overdue-z",
        "cand-upcoming",
        "cand-no-due",
    ]
    assert [record.candidate_id for record in all_rows][-1] == "cand-closed"
    assert pursuit_is_overdue(active[0], today=current) is True
    assert pursuit_is_overdue(active[2], today=current) is False
    assert [
        record.candidate_id
        for record in filter_and_sort_pursuits(
            records,
            stage_filter="screening",
            today=current,
        )
    ] == ["cand-overdue-a"]
    with pytest.raises(PursuitError, match="Unsupported pursuit stage filter"):
        filter_and_sort_pursuits(records, stage_filter="invalid", today=current)


def test_workspace_lists_only_startable_accepted_candidates_deterministically(
    tmp_path,
):
    shared_url = "https://jobs.example/shared"
    _write_candidate(
        tmp_path,
        "cand-zulu",
        title="Radar Lead",
        company="Zulu Systems",
    )
    _write_candidate(
        tmp_path,
        "cand-alpha",
        title="RF Architect",
        company="Alpha Systems",
        url=shared_url,
    )
    _write_candidate(
        tmp_path,
        "cand-duplicate-url",
        title="Duplicate RF Architect",
        company="Beta Systems",
        url=shared_url,
    )
    _write_candidate(
        tmp_path,
        "cand-not-accepted",
        status="needs_review",
    )
    PursuitStore(tmp_path).start("cand-zulu", confirmed=True)

    workspace = load_pursuit_workspace(tmp_path)

    assert [record.candidate_id for record in workspace.records] == ["cand-zulu"]
    assert [choice.candidate_id for choice in workspace.startable] == ["cand-alpha"]
    assert any(
        warning.record_name == "cand-duplicate-url"
        and "shares a canonical source URL" in warning.message
        for warning in workspace.warnings
    )


def test_malformed_records_are_isolated_and_block_mutation(tmp_path):
    valid = _start(tmp_path, "cand-valid")
    store = PursuitStore(tmp_path)
    records_dir = store.records_dir
    (records_dir / "bad-json.json").write_text("{not json", encoding="utf-8")
    (records_dir / "unsafe name.json").write_text("{}", encoding="utf-8")
    (records_dir / "unexpected.txt").write_text("fake", encoding="utf-8")
    (records_dir / "oversized.json").write_bytes(b"x" * (MAX_PURSUIT_RECORD_BYTES + 1))

    wrong_schema = _record_payload(store.record_path(valid.candidate_id))
    wrong_schema["candidate_id"] = "wrong-schema"
    wrong_schema["schema_version"] = "999"
    (records_dir / "wrong-schema.json").write_text(
        json.dumps(wrong_schema),
        encoding="utf-8",
    )
    unsupported = _record_payload(store.record_path(valid.candidate_id))
    unsupported["candidate_id"] = "unsupported"
    unsupported["extra"] = "not allowed"
    (records_dir / "unsupported.json").write_text(
        json.dumps(unsupported),
        encoding="utf-8",
    )

    loaded = store.load()
    assert loaded.records == (valid,)
    assert {warning.record_name for warning in loaded.warnings} == {
        "bad-json.json",
        "oversized.json",
        "unexpected.txt",
        "unsafe name.json",
        "unsupported.json",
        "wrong-schema.json",
    }

    _write_candidate(tmp_path, "cand-blocked")
    with pytest.raises(PursuitError, match="Resolve invalid pursuit records"):
        store.start("cand-blocked", confirmed=True)
    assert not store.record_path("cand-blocked").exists()


def test_duplicate_urls_in_manual_state_are_isolated(tmp_path):
    first = _start(tmp_path, "cand-manual-first")
    second = _start(tmp_path, "cand-manual-second")
    store = PursuitStore(tmp_path)
    second_path = store.record_path(second.candidate_id)
    payload = _record_payload(second_path)
    payload["canonical_source_url"] = first.canonical_source_url
    second_path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.load()
    assert [record.candidate_id for record in loaded.records] == [first.candidate_id]
    assert len(loaded.warnings) == 1
    assert "duplicate pursuit canonical source URL" in loaded.warnings[0].message


def test_record_loader_rejects_invalid_date_timestamp_and_field_type(tmp_path):
    record = _start(tmp_path, "cand-invalid-record")
    store = PursuitStore(tmp_path)
    path = store.record_path(record.candidate_id)
    original = _record_payload(path)

    invalid_values = (
        ("next_action_due", "2026/08/01"),
        ("updated_at", "not-a-timestamp"),
        ("created_at", "2026-07-31T12:00:00"),
        ("stage", "unsupported"),
        ("title", 123),
    )
    for field_name, value in invalid_values:
        payload = dict(original)
        payload[field_name] = value
        path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = store.load()
        assert loaded.records == ()
        assert len(loaded.warnings) == 1


def test_unsafe_candidate_id_cannot_escape_records_directory(tmp_path):
    store = PursuitStore(tmp_path)
    with pytest.raises(PursuitError, match="safe existing candidate"):
        store.start("../escape", confirmed=True)
    assert not (tmp_path / "data" / "pursuits").exists()
    assert not (tmp_path / "escape.json").exists()


def test_symlinked_record_is_isolated(tmp_path):
    store = PursuitStore(tmp_path)
    records_dir = store.records_dir
    records_dir.mkdir(parents=True)
    target = tmp_path / "outside.json"
    target.write_text("{}", encoding="utf-8")
    _create_symlink_or_skip(records_dir / "cand-link.json", target)

    loaded = store.load()

    assert loaded.records == ()
    assert len(loaded.warnings) == 1
    assert "not a regular file" in loaded.warnings[0].message


def test_symlinked_parent_directory_blocks_reads_and_writes(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _create_symlink_or_skip(
        tmp_path / "data",
        outside,
        target_is_directory=True,
    )
    store = PursuitStore(tmp_path)

    with pytest.raises(PursuitError, match="symbolic links"):
        store.load()
    with pytest.raises(PursuitError, match="symbolic links"):
        store.start("cand-fake", confirmed=True)
    assert list(outside.iterdir()) == []


def test_symlink_helper_skips_windows_privilege_error(tmp_path, monkeypatch):
    privilege_error = OSError("A required privilege is not held by the client")
    privilege_error.winerror = 1314

    def deny_symlink(*args, **kwargs):
        raise privilege_error

    monkeypatch.setattr(Path, "symlink_to", deny_symlink)

    with pytest.raises(pytest.skip.Exception, match="Windows symlink creation"):
        _create_symlink_or_skip(tmp_path / "link", tmp_path / "target")
