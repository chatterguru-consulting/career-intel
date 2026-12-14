"""Tests for ghost-job and posting freshness flags (Slice E7.1)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from career_intel.discovery import DiscoveryCandidate
from career_intel.discovery_weekly import ChangeObservation, SnapshotEntry
from career_intel.job_signals import (
    FreshnessFlag,
    FreshnessThresholds,
    JobSignalError,
    PostingObservation,
    assess_candidate_freshness,
    assess_posting_freshness,
    assess_public_posting_freshness,
)
from career_intel.public_job_index import PublicJobPosting

AS_OF = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)


def _sample_candidate(**overrides) -> DiscoveryCandidate:
    base = dict(
        candidate_id="cand-fresh-1",
        source_name="greenhouse:cedarcloud",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        source_external_id="gh-1001",
        canonical_source_url="https://boards.greenhouse.io/cedarcloud/jobs/1001",
        company="Cedar Cloud",
        title="Staff Platform Engineer",
        location="Remote (US)",
        work_model="remote",
        opportunity_type="W-2 job",
        short_excerpt="Build distributed data systems.",
        public_content="Lead backend reliability and Python platform services.",
        public_content_available=True,
        source_updated_at="2026-06-10T10:00:00Z",
        discovered_at="2026-06-11T08:00:00Z",
    )
    base.update(overrides)
    return DiscoveryCandidate(**base)


def test_freshness_flag_enforces_non_empty_reason_and_evidence():
    with pytest.raises(JobSignalError, match="reason"):
        FreshnessFlag(
            flag_id="long_open",
            severity="watch",
            label="Long-open posting",
            reason="   ",
            evidence=("Posted 75 days ago.",),
        )

    with pytest.raises(JobSignalError, match="evidence"):
        FreshnessFlag(
            flag_id="long_open",
            severity="watch",
            label="Long-open posting",
            reason="Open for 75 days.",
            evidence=(),
        )

    with pytest.raises(JobSignalError, match="Unsupported flag_id"):
        FreshnessFlag(
            flag_id="made_up_flag",
            severity="watch",
            label="Bad",
            reason="Bad flag",
            evidence=("none",),
        )


def test_unknown_dates_return_unknown_band_without_fabricated_flags():
    report = assess_posting_freshness(
        title="Senior Backend Engineer",
        company="Northstar Labs",
        text="Build APIs and data pipelines.",
        assessed_at=AS_OF,
    )
    assert report.freshness_band == "unknown"
    assert report.open_age_days is None
    assert report.source_age_days is None
    assert report.flags == ()
    assert "unavailable" in report.summary.casefold()


def test_recent_clean_candidate_is_marked_fresh_with_no_flags():
    cand = _sample_candidate(
        source_updated_at="2026-06-10T10:00:00Z",
        discovered_at="2026-06-11T08:00:00Z",
        extra_fields={"greenhouse_first_published": "2026-06-08T09:00:00Z"},
    )
    report = assess_candidate_freshness(cand, assessed_at=AS_OF)
    assert report.freshness_band == "fresh"
    assert report.open_age_days == 7
    assert report.source_age_days == 5
    assert report.flags == ()
    assert report.to_dict()["freshness_band"] == "fresh"


def test_possible_repost_from_reappearance_and_multiple_ids():
    obs = (
        PostingObservation("2026-04-01T12:00:00Z", fingerprint="fp-a", present=True, external_id="req-101"),
        PostingObservation("2026-04-15T12:00:00Z", fingerprint="fp-a", present=False, external_id="req-101"),
        PostingObservation("2026-05-01T12:00:00Z", fingerprint="fp-a", present=True, external_id="req-202"),
        PostingObservation("2026-05-15T12:00:00Z", fingerprint="fp-a", present=False, external_id="req-202"),
        PostingObservation("2026-06-01T12:00:00Z", fingerprint="fp-a", present=True, external_id="req-303"),
    )
    report = assess_posting_freshness(
        title="Principal Engineer",
        company="Cedar Cloud",
        observations=obs,
        assessed_at=AS_OF,
    )
    flag_ids = {flag.flag_id for flag in report.flags}
    assert "possible_repost" in flag_ids
    repost_flag = next(flag for flag in report.flags if flag.flag_id == "possible_repost")
    assert repost_flag.severity == "ghost_risk"
    assert repost_flag.reason.strip()
    assert len(repost_flag.evidence) >= 2
    assert report.repost_count >= 2
    assert report.freshness_band == "ghost_risk"


def test_possible_repost_from_weekly_change_observation():
    cand = _sample_candidate(source_updated_at="2026-06-12T10:00:00Z", discovered_at="2026-06-12T10:00:00Z")
    change = ChangeObservation(
        company="Cedar Cloud",
        provider="greenhouse",
        candidate_id=cand.candidate_id,
        classification="possible_repost",
        title=cand.title,
        location=cand.location,
        canonical_url=cand.canonical_source_url,
        reason="Matched previously closed listing cand-old-99.",
        previous_candidate_id="cand-old-99",
    )
    report = assess_candidate_freshness(cand, change_observations=(change,), assessed_at=AS_OF)
    assert [f.flag_id for f in report.flags] == ["possible_repost"]
    assert report.freshness_band == "watch"
    assert "cand-old-99" in report.flags[0].evidence[0]


def test_long_open_and_stale_source_date_thresholds():
    # 70 days open -> watch; 105 days open -> ghost_risk
    watch_report = assess_posting_freshness(
        title="Data Architect",
        company="Harbor Analytics",
        posted_at="2026-04-06T00:00:00Z",
        source_updated_at="2026-06-10T00:00:00Z",
        assessed_at=AS_OF,
    )
    assert [f.flag_id for f in watch_report.flags] == ["long_open"]
    assert watch_report.flags[0].severity == "watch"
    assert watch_report.freshness_band == "watch"

    risk_report = assess_posting_freshness(
        title="Data Architect",
        company="Harbor Analytics",
        posted_at="2026-02-01T00:00:00Z",
        source_updated_at="2026-02-05T00:00:00Z",
        assessed_at=AS_OF,
    )
    flag_map = {f.flag_id: f for f in risk_report.flags}
    assert "long_open" in flag_map
    assert "stale_source_date" in flag_map
    assert flag_map["long_open"].severity == "ghost_risk"
    assert flag_map["stale_source_date"].severity == "ghost_risk"
    assert risk_report.freshness_band == "ghost_risk"


def test_unchanged_recurring_requires_both_scan_count_and_time_span():
    # 4 scans on the same day must NOT trigger unchanged_recurring.
    same_day_obs = (
        PostingObservation("2026-06-15T08:00:00Z", fingerprint="fp-1", present=True),
        PostingObservation("2026-06-15T09:00:00Z", fingerprint="fp-1", present=True),
        PostingObservation("2026-06-15T10:00:00Z", fingerprint="fp-1", present=True),
        PostingObservation("2026-06-15T11:00:00Z", fingerprint="fp-1", present=True),
    )
    same_day_report = assess_posting_freshness(observations=same_day_obs, assessed_at=AS_OF)
    assert "unchanged_recurring" not in {f.flag_id for f in same_day_report.flags}

    # 5 weekly scans spanning 56 days with identical fingerprint triggers unchanged_recurring.
    weekly_obs = (
        PostingObservation("2026-04-20T12:00:00Z", fingerprint="fp-same", present=True),
        PostingObservation("2026-05-04T12:00:00Z", fingerprint="fp-same", present=True),
        PostingObservation("2026-05-18T12:00:00Z", fingerprint="fp-same", present=True),
        PostingObservation("2026-06-01T12:00:00Z", fingerprint="fp-same", present=True),
        PostingObservation("2026-06-15T12:00:00Z", fingerprint="fp-same", present=True),
    )
    recurring_report = assess_posting_freshness(observations=weekly_obs, assessed_at=AS_OF)
    assert "unchanged_recurring" in {f.flag_id for f in recurring_report.flags}
    unchanged_flag = next(f for f in recurring_report.flags if f.flag_id == "unchanged_recurring")
    assert "5 scans" in unchanged_flag.reason
    assert "56 days" in unchanged_flag.reason


def test_evergreen_pipeline_flag_on_public_job_posting_and_snapshots():
    posting = PublicJobPosting(
        posting_id="pub-evergreen-1",
        company="Summit Systems",
        pack_id="engineering_software_data",
        provider="greenhouse",
        title="Software Engineer (General Application)",
        location="Remote",
        work_model="remote",
        compensation_text="",
        canonical_url="https://boards.greenhouse.io/summit/jobs/999",
        posted_at="2026-06-10T00:00:00Z",
        short_excerpt="Evergreen requisition for building a candidate pipeline for future opportunities.",
    )
    report = assess_public_posting_freshness(posting, assessed_at=AS_OF)
    assert [f.flag_id for f in report.flags] == ["evergreen_pipeline"]
    assert report.flags[0].severity == "ghost_risk"
    assert report.freshness_band == "ghost_risk"
    assert all(f.reason.strip() and f.evidence for f in report.flags)

    # Verify SnapshotEntry adapter preserves first_seen_at for long_open detection.
    cand = _sample_candidate(source_updated_at="2026-06-10T10:00:00Z", discovered_at="2026-06-10T10:00:00Z")
    snap = SnapshotEntry(
        candidate_id=cand.candidate_id,
        source_name=cand.source_name,
        source_external_id=cand.source_external_id,
        fingerprint="fp-old",
        canonical_url=cand.canonical_source_url,
        title=cand.title,
        company=cand.company,
        location=cand.location,
        first_seen_at="2026-03-01T10:00:00Z",
        last_seen_at="2026-06-10T10:00:00Z",
        last_classification="unchanged",
        present=True,
    )
    snap_report = assess_candidate_freshness(cand, snapshot_entries=(snap,), assessed_at=AS_OF)
    assert snap_report.open_age_days == 106
    assert any(f.flag_id == "long_open" for f in snap_report.flags)

    # Validate invalid thresholds fail fast.
    with pytest.raises(JobSignalError):
        FreshnessThresholds(long_open_watch_days=90, long_open_risk_days=30)


def test_one_repost_recorded_three_ways_counts_once():
    # The weekly scan records a single repost as a ChangeObservation, the new
    # snapshot entry's last_classification, and a second provider job ID.
    cand = _sample_candidate(source_external_id="gh-2002")
    change = ChangeObservation(
        company="Cedar Cloud",
        provider="greenhouse",
        candidate_id=cand.candidate_id,
        classification="possible_repost",
        title=cand.title,
        location=cand.location,
        canonical_url=cand.canonical_source_url,
        reason="New stable identity strongly matches one previously missing posting.",
        previous_candidate_id="cand-old-1",
    )

    def _entry(cid, ext, present, cls, last_seen):
        return SnapshotEntry(
            candidate_id=cid,
            source_name=cand.source_name,
            source_external_id=ext,
            fingerprint=f"fp-{ext}",
            canonical_url=cand.canonical_source_url,
            title=cand.title,
            company=cand.company,
            location=cand.location,
            first_seen_at="2026-06-01T10:00:00Z",
            last_seen_at=last_seen,
            last_classification=cls,
            present=present,
        )

    entries = (
        _entry("cand-old-1", "gh-1001", False, "possibly_closed", "2026-06-03T10:00:00Z"),
        _entry(cand.candidate_id, "gh-2002", True, "possible_repost", "2026-06-10T10:00:00Z"),
    )
    report = assess_candidate_freshness(
        cand, snapshot_entries=entries, change_observations=(change,), assessed_at=AS_OF
    )
    repost = next(f for f in report.flags if f.flag_id == "possible_repost")
    assert report.repost_count == 1
    assert repost.severity == "watch"
    assert report.freshness_band == "watch"


def test_public_posting_date_is_a_source_date_not_an_open_date():
    # PublicJobPosting.posted_at comes from the provider's updated_at, so a
    # 70-day-old value is one stale-source signal, not also a long-open one.
    posting = PublicJobPosting(
        posting_id="pub-old-1",
        company="Harbor Analytics",
        pack_id="engineering_software_data",
        provider="greenhouse",
        title="Data Architect",
        location="Remote",
        work_model="remote",
        compensation_text="",
        canonical_url="https://boards.greenhouse.io/harbor/jobs/1",
        posted_at="2026-04-06T00:00:00Z",
        short_excerpt="Design analytics platforms.",
    )
    report = assess_public_posting_freshness(posting, assessed_at=AS_OF)
    assert [f.flag_id for f in report.flags] == ["stale_source_date"]
    assert report.open_age_days is None
    assert report.freshness_band == "watch"


def test_long_open_and_stale_source_at_watch_level_are_one_age_signal():
    report = assess_posting_freshness(
        title="Data Architect",
        company="Harbor Analytics",
        posted_at="2026-04-06T00:00:00Z",
        source_updated_at="2026-04-10T00:00:00Z",
        assessed_at=AS_OF,
    )
    assert {f.flag_id for f in report.flags} == {"long_open", "stale_source_date"}
    assert all(f.severity == "watch" for f in report.flags)
    assert report.freshness_band == "watch"


def test_same_posted_and_source_date_raises_one_flag_not_two():
    report = assess_posting_freshness(
        title="Data Architect",
        company="Harbor Analytics",
        posted_at="2026-04-06T00:00:00Z",
        source_updated_at="2026-04-06T00:00:00Z",
        assessed_at=AS_OF,
    )
    assert [f.flag_id for f in report.flags] == ["long_open"]


def test_fetch_time_is_never_used_as_a_posting_age():
    # Providers without a posting date (iCIMS, Lever, ...) only give us the time
    # we fetched the listing; that must not make it look "fresh".
    cand = _sample_candidate(source_updated_at="", discovered_at="2026-06-15T09:00:00Z")
    report = assess_candidate_freshness(cand, assessed_at=AS_OF)
    assert report.freshness_band == "unknown"
    assert report.open_age_days is None


def test_first_seen_comes_only_from_this_roles_own_snapshot_entry():
    cand = _sample_candidate(candidate_id="cand-new-2", source_external_id="req-a2", source_updated_at="")

    def _entry(cid, ext, present, cls, first_seen, last_seen):
        return SnapshotEntry(
            candidate_id=cid,
            source_name=cand.source_name,
            source_external_id=ext,
            fingerprint=f"fp-{ext}",
            canonical_url=cand.canonical_source_url,
            title=cand.title,
            company=cand.company,
            location=cand.location,
            first_seen_at=first_seen,
            last_seen_at=last_seen,
            last_classification=cls,
            present=present,
        )

    entries = (
        _entry("cand-old-1", "req-a1", False, "possibly_closed", "2026-04-10T00:00:00Z", "2026-05-20T00:00:00Z"),
        _entry("cand-new-2", "req-a2", True, "possible_repost", "2026-06-01T00:00:00Z", "2026-06-12T00:00:00Z"),
    )
    report = assess_candidate_freshness(cand, snapshot_entries=entries, assessed_at=AS_OF)
    assert report.open_age_days == 14
    assert [f.flag_id for f in report.flags] == ["possible_repost"]
    assert report.freshness_band == "watch"


def test_undated_observations_leave_the_band_unknown():
    report = assess_posting_freshness(
        title="Data Architect",
        observations=(PostingObservation(observed_at=""),),
        assessed_at=AS_OF,
    )
    assert report.freshness_band == "unknown"


def test_repeated_scans_of_one_unidentified_repost_count_once():
    obs = (
        PostingObservation("2026-06-01T00:00:00Z", fingerprint="fp", classification="possible_repost"),
        PostingObservation("2026-06-08T00:00:00Z", fingerprint="fp", classification="possible_repost"),
    )
    report = assess_posting_freshness(title="Data Architect", observations=obs, assessed_at=AS_OF)
    assert report.repost_count == 1
    assert report.freshness_band == "watch"


def test_first_scan_is_a_lower_bound_never_a_fresh_age():
    cand = _sample_candidate(source_updated_at="", discovered_at="2026-06-15T09:00:00Z")
    snap = SnapshotEntry(
        candidate_id=cand.candidate_id,
        source_name=cand.source_name,
        source_external_id=cand.source_external_id,
        fingerprint="fp-1",
        canonical_url=cand.canonical_source_url,
        title=cand.title,
        company=cand.company,
        location=cand.location,
        first_seen_at="2026-06-15T09:00:00Z",
        last_seen_at="2026-06-15T09:00:00Z",
        last_classification="new",
        present=True,
    )
    report = assess_candidate_freshness(cand, snapshot_entries=(snap,), assessed_at=AS_OF)
    assert report.freshness_band == "unknown"
    assert report.open_age_is_lower_bound is True
    assert "appears fresh" not in report.summary.casefold()
    assert "First seen in our scans 0 days ago" in report.summary


def test_recent_update_date_is_not_reported_as_the_roles_age():
    report = assess_posting_freshness(
        title="Data Architect",
        source_updated_at="2026-06-12T00:00:00Z",
        first_seen_at="2026-04-26T00:00:00Z",
        assessed_at=AS_OF,
    )
    assert report.freshness_band == "fresh"
    assert "3 days old" not in report.summary or "first seen in our scans 50 days ago" in report.summary
    assert "appears fresh" not in report.summary
