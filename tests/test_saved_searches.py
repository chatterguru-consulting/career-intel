"""Tests for saved searches and 'New since your last visit' tracking (Slice E7.2)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from career_intel import saved_searches

from career_intel.discovery import DiscoveryCandidate
from career_intel.public_job_index import PublicJobPosting
from career_intel.saved_searches import (
    SavedSearch,
    SavedSearchError,
    SavedSearchStore,
    compute_new_since_last_visit,
    run_saved_search,
)


def _sample_candidates() -> tuple[DiscoveryCandidate, ...]:
    return (
        DiscoveryCandidate(
            candidate_id="cand-old-py",
            source_name="greenhouse:cedar",
            source_type="structured_public_api",
            source_policy="approved_structured_public",
            source_external_id="1",
            canonical_source_url="https://boards.greenhouse.io/cedar/jobs/1",
            company="Cedar Cloud",
            title="Staff Python Platform Engineer",
            location="Remote (US)",
            work_model="remote",
            compensation_text="$210,000 - $245,000",
            short_excerpt="Distributed Python and PostgreSQL platform.",
            discovered_at="2026-06-01T10:00:00Z",
        ),
        DiscoveryCandidate(
            candidate_id="cand-new-py",
            source_name="greenhouse:solstice",
            source_type="structured_public_api",
            source_policy="approved_structured_public",
            source_external_id="2",
            canonical_source_url="https://boards.greenhouse.io/solstice/jobs/2",
            company="Solstice Grid",
            title="Principal Python Grid Engineer",
            location="Remote (US)",
            work_model="remote",
            compensation_text="$220,000 - $260,000",
            short_excerpt="Python telemetry and Kubernetes.",
            discovered_at="2026-06-12T15:00:00Z",
        ),
        DiscoveryCandidate(
            candidate_id="cand-new-unposted-oncall",
            source_name="lever:cascade",
            source_type="structured_public_api",
            source_policy="approved_structured_public",
            source_external_id="3",
            canonical_source_url="https://jobs.lever.co/cascade/3",
            company="Cascade Corp",
            title="Senior Python Engineer",
            location="Austin, TX",
            work_model="hybrid",
            compensation_text="",
            short_excerpt="Python backend with 24/7 primary on-call.",
            discovered_at="2026-06-14T09:00:00Z",
        ),
        DiscoveryCandidate(
            candidate_id="cand-undated",
            source_name="lever:harbor",
            source_type="structured_public_api",
            source_policy="approved_structured_public",
            source_external_id="4",
            canonical_source_url="https://jobs.lever.co/harbor/4",
            company="Harbor Labs",
            title="Data Architect",
            location="Austin, TX",
            work_model="hybrid",
            compensation_text="$150/hr",
            short_excerpt="Hourly contract without timestamps.",
            discovered_at="",
            source_updated_at="",
        ),
    )


def _posting(
    posting_id: str,
    *,
    posted_at: str = "",
    company: str = "Cedar Cloud",
    title: str = "Staff Python Engineer",
    location: str = "Remote",
    work_model: str = "remote",
    excerpt: str = "Python distributed systems.",
) -> PublicJobPosting:
    return PublicJobPosting(
        posting_id=posting_id,
        company=company,
        pack_id="fintech_saas",
        provider="greenhouse",
        title=title,
        location=location,
        work_model=work_model,
        compensation_text="$215,000 - $245,000",
        canonical_url=f"https://boards.greenhouse.io/cedar/jobs/{posting_id}",
        posted_at=posted_at,
        short_excerpt=excerpt,
    )


def test_saved_search_filtering_and_round_trip_with_confirmation(tmp_path):
    store = SavedSearchStore(tmp_path)
    search = SavedSearch(
        search_id="remote-python-200k",
        name="Remote Python $200k+",
        keywords=("Python",),
        work_models=("remote",),
        exclude_terms=("24/7 primary on-call",),
        posted_pay_only=True,
        min_pay_annual=200_000,
    )

    # Unconfirmed write leaves disk completely empty.
    with pytest.raises(SavedSearchError, match="Explicit confirmation"):
        store.save_saved_search(search, confirmed=False)
    assert not store.searches_path.exists()

    saved = store.save_saved_search(search, confirmed=True)
    assert saved.created_at
    loaded = store.load_saved_searches()
    assert len(loaded) == 1
    assert loaded[0].search_id == "remote-python-200k"
    assert loaded[0].to_dict()["min_pay_annual"] == 200_000

    items = _sample_candidates()
    matched = run_saved_search(loaded[0], items)
    assert [m.candidate_id for m in matched] == ["cand-old-py", "cand-new-py"]

    # Hourly-only item must NOT pass min_pay_annual (no fabricated annual conversion).
    hourly_only_search = SavedSearch(
        search_id="annual-floor",
        name="Annual floor only",
        min_pay_annual=100_000,
    )
    annual_matched = run_saved_search(hourly_only_search, items)
    assert "cand-undated" not in [m.candidate_id for m in annual_matched]

    # Confirmed delete removes the search cleanly.
    with pytest.raises(SavedSearchError, match="Explicit confirmation"):
        store.delete_saved_search("remote-python-200k", confirmed=False)
    assert store.delete_saved_search("remote-python-200k", confirmed=True) is True
    assert store.load_saved_searches() == ()


def test_new_since_last_visit_uses_seen_ids_and_public_postings(tmp_path):
    store = SavedSearchStore(tmp_path)
    items = _sample_candidates()
    search = SavedSearch(
        search_id="remote-py",
        name="Remote Python",
        keywords=("Python",),
        work_models=("remote",),
    )

    # Before any visit checkpoint is recorded, report is honestly marked is_first_visit=True.
    first_report = compute_new_since_last_visit(
        items, visit_state=store.load_visit_state(), saved_searches=(search,)
    )
    assert first_report.is_first_visit is True
    assert first_report.new_count == 0
    assert first_report.by_saved_search[0].total_matches == 2
    assert first_report.by_saved_search[0].new_matches == 0

    # Record a visit that saw the first and last items (confirmation-gated).
    with pytest.raises(SavedSearchError, match="Explicit confirmation"):
        store.record_visit_checkpoint(
            items=(items[0], items[3]),
            visited_at=datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc),
            confirmed=False,
        )
    assert not store.visit_state_path.exists()
    ts = store.record_visit_checkpoint(
        items=(items[0], items[3]),
        visited_at=datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc),
        confirmed=True,
    )
    assert ts == "2026-06-10T12:00:00Z"

    report = compute_new_since_last_visit(
        items, visit_state=store.load_visit_state(), saved_searches=(search,)
    )
    assert report.is_first_visit is False
    assert report.last_visit_at == ts
    assert report.new_count == 2
    assert set(report.new_item_ids) == {"cand-new-py", "cand-new-unposted-oncall"}
    assert report.by_saved_search[0].total_matches == 2
    assert report.by_saved_search[0].new_matches == 1
    assert report.by_saved_search[0].new_matched_ids == ("cand-new-py",)
    assert report.to_dict()["new_count"] == 2

    # PublicJobPosting support works identically.
    pub = _posting("pub-new-1", posted_at="2026-06-13T08:00:00Z")
    pub_report = compute_new_since_last_visit(
        (pub,), visit_state=store.load_visit_state(), saved_searches=(search,)
    )
    assert pub_report.new_item_ids == ("pub-new-1",)
    assert pub_report.by_saved_search[0].new_matches == 1


def test_saved_search_validation_rejects_reserved_ids_and_invalid_models():
    with pytest.raises(SavedSearchError, match="Invalid search_id"):
        SavedSearch(search_id="con", name="Bad ID")
    with pytest.raises(SavedSearchError, match="Unsupported work_model"):
        SavedSearch(search_id="bad-wm", name="Bad WM", work_models=("telepathy",))


def test_newness_ignores_posted_at_update_dates(tmp_path):
    store = SavedSearchStore(tmp_path)
    seen_but_updated = _posting("pub-seen", posted_at="2026-07-01T00:00:00Z")
    unseen_but_old = _posting("pub-unseen", posted_at="2026-01-01T00:00:00Z")
    undated = _posting("pub-undated", posted_at="")
    store.record_visit_checkpoint(
        items=("pub-seen",),
        visited_at=datetime(2026, 6, 10, tzinfo=timezone.utc),
        confirmed=True,
    )
    report = compute_new_since_last_visit(
        (seen_but_updated, unseen_but_old, undated), visit_state=store.load_visit_state()
    )
    assert report.new_item_ids == ("pub-unseen", "pub-undated")


def test_checkpoint_never_goes_backwards_or_forgets_ids(tmp_path):
    store = SavedSearchStore(tmp_path)
    later = store.record_visit_checkpoint(
        items=("a", "b"), visited_at=datetime(2026, 6, 20, tzinfo=timezone.utc), confirmed=True
    )
    kept = store.record_visit_checkpoint(
        items=("c",), visited_at=datetime(2026, 6, 1, tzinfo=timezone.utc), confirmed=True
    )
    assert kept == later == "2026-06-20T00:00:00Z"
    state = store.load_visit_state()
    assert state.last_visit_at == "2026-06-20T00:00:00Z"
    assert state.seen_item_ids == {"a", "b", "c"}
    # Re-seeing an id refreshes its last-seen time; a backdated visit never lowers it.
    store.record_visit_checkpoint(
        items=("a",), visited_at=datetime(2026, 7, 1, tzinfo=timezone.utc), confirmed=True
    )
    store.record_visit_checkpoint(
        items=("a",), visited_at=datetime(2026, 5, 1, tzinfo=timezone.utc), confirmed=True
    )
    state = store.load_visit_state()
    assert dict(state.seen_items)["a"] == "2026-07-01T00:00:00Z"
    assert state.last_visit_at == "2026-07-01T00:00:00Z"


def test_visit_state_is_bounded_dropping_oldest_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(saved_searches, "MAX_SEEN_ITEM_IDS", 3)
    store = SavedSearchStore(tmp_path)
    for day, item_id in enumerate(("old-1", "old-2", "mid", "new"), start=1):
        store.record_visit_checkpoint(
            items=(item_id,),
            visited_at=datetime(2026, 6, day, tzinfo=timezone.utc),
            confirmed=True,
        )
    assert store.load_visit_state().seen_item_ids == {"old-2", "mid", "new"}


def test_malformed_visit_state_entries_are_skipped_with_warning(tmp_path):
    store = SavedSearchStore(tmp_path)
    store.discovery_dir.mkdir(parents=True)
    store.visit_state_path.write_text(
        json.dumps(
            {
                "schema_version": "2",
                "last_visit_at": "2026-06-10T00:00:00Z",
                "seen_items": [
                    ["good", "2026-06-10T00:00:00Z"],
                    [7, "2026-06-10T00:00:00Z"],
                    ["bad-time", "yesterday"],
                    "not-a-pair",
                ],
            }
        ),
        encoding="utf-8",
    )
    state = store.load_visit_state()
    assert state.seen_item_ids == {"good"}
    assert any("Skipped 3 malformed" in w for w in state.warnings)
    report = compute_new_since_last_visit((_posting("good"), _posting("fresh")), visit_state=state)
    assert report.new_item_ids == ("fresh",)
    assert report.warnings == state.warnings

    store.visit_state_path.write_text("{not json", encoding="utf-8")
    broken = store.load_visit_state()
    assert broken.has_checkpoint is False
    assert broken.warnings


def test_malformed_saved_search_entries_are_skipped_and_preserved(tmp_path):
    store = SavedSearchStore(tmp_path)
    store.discovery_dir.mkdir(parents=True)
    bad_entry = {"search_id": "CON", "name": "Reserved"}
    store.searches_path.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "searches": [
                    {"search_id": "ok-one", "name": "OK", "keywords": ["python"]},
                    bad_entry,
                    {"search_id": "str-kw", "name": "Bad keywords", "keywords": "python"},
                ],
            }
        ),
        encoding="utf-8",
    )
    loaded, warnings = store.load_saved_searches_with_warnings()
    assert [item.search_id for item in loaded] == ["ok-one"]
    assert len(warnings) == 2
    store.save_saved_search(SavedSearch(search_id="ok-two", name="Two"), confirmed=True)
    on_disk = json.loads(store.searches_path.read_text(encoding="utf-8"))["searches"]
    assert bad_entry in on_disk
    assert [item.search_id for item in store.load_saved_searches()] == ["ok-one", "ok-two"]


def test_filters_match_whole_words_and_exact_companies():
    go_search = SavedSearch(search_id="go", name="Go", keywords=("Go",))
    assert run_saved_search(go_search, (_posting("p1", excerpt="Good Google tooling."),)) == ()
    assert len(run_saved_search(go_search, (_posting("p2", excerpt="Go services."),))) == 1

    exclude = SavedSearch(search_id="no-lead", name="No lead", exclude_terms=("lead",))
    assert len(run_saved_search(exclude, (_posting("p3", excerpt="Shows leadership."),))) == 1
    assert run_saved_search(exclude, (_posting("p4", title="Lead Engineer"),)) == ()

    loc = SavedSearch(search_id="dc", name="DC", locations=("Washington DC",))
    assert len(run_saved_search(loc, (_posting("p5", location="Washington, D.C."),))) == 1
    austin = SavedSearch(search_id="austin", name="Austin", locations=("Austin",))
    assert run_saved_search(austin, (_posting("p6", location="Austinville, OH"),)) == ()

    company = SavedSearch(search_id="cedar", name="Cedar", companies=("Cedar",))
    assert run_saved_search(company, (_posting("p7", company="Cedar Cloud"),)) == ()
    exact = SavedSearch(search_id="cedar-cloud", name="Cedar Cloud", companies=("cedar cloud",))
    assert len(run_saved_search(exact, (_posting("p8", company="Cedar Cloud, Inc."),))) == 1


def test_remote_filter_falls_back_to_location_and_handles_remote_variants():
    remote = SavedSearch(search_id="remote", name="Remote", work_models=("remote",))
    unknown_remote = _posting("p1", work_model="Unknown", location="Remote (US)")
    variant = _posting("p2", work_model="Remote (US)", location="Anywhere")
    unknown_city = _posting("p3", work_model="Unknown", location="Austin, TX")
    matched = run_saved_search(remote, (unknown_remote, variant, unknown_city))
    assert [m.posting_id for m in matched] == ["p1", "p2"]


def test_long_open_postings_survive_ongoing_turnover(tmp_path, monkeypatch):
    # Cap of 14 with 8 long-open postings and 4 postings replaced on every visit, so
    # the file is always full and something must be evicted on each checkpoint.
    monkeypatch.setattr(saved_searches, "MAX_SEEN_ITEM_IDS", 14)
    store = SavedSearchStore(tmp_path)
    stable = [f"stable-{i}" for i in range(8)]
    for visit in range(6):
        churn = [f"churn-{visit}-{i}" for i in range(4)]
        live = stable + churn
        state = store.load_visit_state()
        report = compute_new_since_last_visit([_posting(i) for i in live], visit_state=state)
        if visit:
            assert set(report.new_item_ids) == set(churn)
        store.record_visit_checkpoint(
            items=live,
            visited_at=datetime(2026, 6, 1 + visit, tzinfo=timezone.utc),
            confirmed=True,
        )
        assert set(live) <= store.load_visit_state().seen_item_ids


def test_cap_keeps_current_visit_then_most_recent_others(tmp_path, monkeypatch):
    monkeypatch.setattr(saved_searches, "MAX_SEEN_ITEM_IDS", 5)
    store = SavedSearchStore(tmp_path)
    for day, item_id in enumerate(("gone-1", "gone-2", "gone-3", "gone-4", "gone-5"), start=1):
        store.record_visit_checkpoint(
            items=(item_id,), visited_at=datetime(2026, 6, day, tzinfo=timezone.utc), confirmed=True
        )
    store.record_visit_checkpoint(
        items=("live-1", "live-2", "live-3", "live-4"),
        visited_at=datetime(2026, 6, 10, tzinfo=timezone.utc),
        confirmed=True,
    )
    assert store.load_visit_state().seen_item_ids == {
        "live-1", "live-2", "live-3", "live-4", "gone-5"
    }


def test_full_visit_state_stays_under_file_limit_and_long_ids_are_remembered(tmp_path):
    store = SavedSearchStore(tmp_path)
    worst_case = [f"{i:05d}".ljust(saved_searches.MAX_SEEN_KEY_LENGTH, "x")
                  for i in range(saved_searches.MAX_SEEN_ITEM_IDS - 1)]
    long_id = "very-long-id/" + "z" * 300
    store.record_visit_checkpoint(
        items=[long_id, *worst_case],
        visited_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
        confirmed=True,
    )
    assert store.visit_state_path.stat().st_size <= saved_searches.MAX_FILE_BYTES
    state = store.load_visit_state()
    assert not state.warnings
    assert len(state.seen_items) == saved_searches.MAX_SEEN_ITEM_IDS
    assert saved_searches.seen_key(long_id) in state.seen_item_ids
    report = compute_new_since_last_visit(
        [_posting(long_id), _posting(worst_case[0])], visit_state=state
    )
    assert report.new_item_ids == ()


def test_record_visit_checkpoint_requires_items(tmp_path):
    with pytest.raises(TypeError):
        SavedSearchStore(tmp_path).record_visit_checkpoint(confirmed=True)  # type: ignore[call-arg]


def test_schema_1_visit_state_loads_as_first_visit_and_keeps_checkpoint(tmp_path):
    store = SavedSearchStore(tmp_path)
    store.discovery_dir.mkdir(parents=True)
    store.visit_state_path.write_text(
        json.dumps({"schema_version": "1", "last_visit_at": "2026-06-20T12:00:00Z"}),
        encoding="utf-8",
    )
    state = store.load_visit_state()
    assert state.last_visit_at == "2026-06-20T12:00:00Z"
    assert state.has_checkpoint is False
    assert any("seen_items" in w for w in state.warnings)
    report = compute_new_since_last_visit((_posting("p1"),), visit_state=state)
    assert report.is_first_visit is True
    assert report.new_count == 0
    # Upgrading never moves the checkpoint backwards.
    ts = store.record_visit_checkpoint(
        items=("p1",), visited_at=datetime(2026, 6, 1, tzinfo=timezone.utc), confirmed=True
    )
    assert ts == "2026-06-20T12:00:00Z"
    assert store.load_visit_state().has_checkpoint is True


def test_blank_normalised_company_filter_never_matches_blank_company():
    search = SavedSearch(search_id="the", name="The", companies=("The",))
    assert run_saved_search(search, (_posting("p1", company=""), _posting("p2"))) == ()


def test_negated_remote_text_is_not_remote():
    remote = SavedSearch(search_id="remote", name="Remote", work_models=("remote",))
    onsite = SavedSearch(search_id="onsite", name="Onsite", work_models=("onsite",))
    item = _posting("p1", work_model="Not remote - onsite", location="Austin, TX")
    no_wm = _posting("p2", work_model="Unknown", location="Austin, TX (non-remote)")
    assert run_saved_search(remote, (item, no_wm)) == ()
    assert [m.posting_id for m in run_saved_search(onsite, (item, no_wm))] == ["p1", "p2"]
