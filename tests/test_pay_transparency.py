"""Tests for pay transparency view (Slice E7.3)."""

from __future__ import annotations

from career_intel.discovery import DiscoveryCandidate
from career_intel.pay_transparency import (
    evaluate_candidate_pay_transparency,
    evaluate_public_posting_pay_transparency,
    summarize_pay_transparency,
)
from career_intel.public_job_index import PublicJobPosting
from career_intel.workspace_profile import CompensationTargets, WorkspaceProfile


def _profile(*, w2_min=190_000, w2_target=230_000, hourly_min=120, hourly_target=160) -> WorkspaceProfile:
    return WorkspaceProfile(
        display_name="Devon Park",
        compensation=CompensationTargets(
            w2_min=w2_min,
            w2_target=w2_target,
            consulting_hourly_min=hourly_min,
            consulting_hourly_target=hourly_target,
        ),
        source_kind="profile_yaml",
    )


def _cand(
    cid: str,
    comp_text: str,
    *,
    opportunity_type: str = "W-2 job",
    content: str = "",
) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id=cid,
        source_name="greenhouse:cedarcloud",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        source_external_id=cid,
        canonical_source_url=f"https://boards.greenhouse.io/cedarcloud/jobs/{cid}",
        company="Cedar Cloud",
        title="Staff Platform Engineer",
        location="Remote",
        work_model="remote",
        compensation_text=comp_text,
        opportunity_type=opportunity_type,
        public_content=content,
        public_content_available=bool(content),
    )


def test_annual_ranges_compare_cleanly_against_floor_and_target():
    profile = _profile()

    meets = evaluate_candidate_pay_transparency(
        _cand("c-1", "$210,000 - $250,000 annual salary plus equity"),
        profile,
    )
    assert meets.position == "meets_target"
    assert meets.unit == "annual"
    assert meets.annual_floor == 210_000.0
    assert meets.annual_ceiling == 250_000.0
    assert meets.has_equity is True
    assert "equity" in meets.summary.casefold()

    above = evaluate_candidate_pay_transparency(
        _cand("c-2", "$195,000 - $220,000/yr"),
        profile,
    )
    assert above.position == "above_floor"
    assert above.badge == "Above floor"

    straddles = evaluate_candidate_pay_transparency(
        _cand("c-3", "$160,000 - $240,000 base salary"),
        profile,
    )
    assert straddles.position == "straddles_floor"
    assert "reaches your $230,000 target" in straddles.summary

    below = evaluate_candidate_pay_transparency(
        _cand("c-4", "$140,000 - $175,000/year"),
        profile,
    )
    assert below.position == "below_floor"
    assert below.badge == "Below floor"


def test_hourly_ranges_never_convert_to_annual_and_respect_hourly_targets():
    profile_with_hourly = _profile(hourly_min=125, hourly_target=165)
    entry = evaluate_candidate_pay_transparency(
        _cand("c-hr-1", "$140 - $170/hr", opportunity_type="consulting"),
        profile_with_hourly,
    )
    assert entry.unit == "hourly"
    assert entry.position == "meets_target"
    assert entry.annual_floor is None
    assert entry.hourly_floor == 140.0
    assert entry.hourly_ceiling == 170.0
    assert "/hr" in entry.display_range

    # When profile only has annual W-2 targets, hourly postings are NOT converted.
    annual_only_profile = _profile(hourly_min=None, hourly_target=None)
    unconverted = evaluate_candidate_pay_transparency(
        _cand("c-hr-2", "$135 - $155 per hour", opportunity_type="contract"),
        annual_only_profile,
    )
    assert unconverted.unit == "hourly"
    assert unconverted.position == "no_target_configured"
    assert unconverted.annual_floor is None
    assert "not converted" in unconverted.summary.casefold()


def test_missing_or_unposted_pay_stays_unknown_and_never_estimated():
    profile = _profile()

    for raw in ("", "Competitive compensation", "Not disclosed", "TBD"):
        entry = evaluate_candidate_pay_transparency(_cand("c-unk", raw), profile)
        assert entry.status == "unknown"
        assert entry.position == "unknown"
        assert entry.unit == "unknown"
        assert entry.annual_floor is None
        assert entry.hourly_floor is None
        assert "never estimated" in entry.summary.casefold()


def test_public_posting_and_summary_metrics():
    profile = _profile()
    postings = (
        PublicJobPosting(
            posting_id="pub-1",
            company="Cedar Cloud",
            pack_id="engineering_software_data",
            provider="greenhouse",
            title="Staff Engineer",
            location="Remote",
            work_model="remote",
            compensation_text="$220,000 - $260,000",
            canonical_url="https://boards.greenhouse.io/cedarcloud/jobs/1",
            posted_at="2026-06-10T00:00:00Z",
            short_excerpt="Backend platform systems.",
        ),
        PublicJobPosting(
            posting_id="pub-2",
            company="Harbor Labs",
            pack_id="engineering_software_data",
            provider="lever",
            title="Senior Engineer",
            location="Austin, TX",
            work_model="hybrid",
            compensation_text="",
            canonical_url="https://jobs.lever.co/harbor/2",
            posted_at="2026-06-11T00:00:00Z",
            short_excerpt="No salary listed.",
        ),
    )

    entries = [evaluate_public_posting_pay_transparency(p, profile) for p in postings]
    summary = summarize_pay_transparency(entries)
    assert summary.total_count == 2
    assert summary.posted_count == 1
    assert summary.unknown_count == 1
    assert summary.transparency_rate_pct == 50.0
    assert summary.annual_count == 1
    assert summary.position_counts["meets_target"] == 1
    assert summary.position_counts["unknown"] == 1
    assert summary.to_dict()["transparency_rate_pct"] == 50.0


def test_mixed_units_and_target_only_profile_preserve_separate_ranges():
    profile = _profile(w2_min=190_000, w2_target=230_000, hourly_min=100, hourly_target=140)
    mixed = evaluate_candidate_pay_transparency(
        _cand(
            "c-mix",
            "$200,000 - $240,000/yr or $110 - $130/hr",
            opportunity_type="W-2 job",
        ),
        profile,
    )
    assert mixed.unit == "mixed"
    assert mixed.annual_floor == 200_000.0
    assert mixed.hourly_floor == 110.0
    assert mixed.position == "meets_target"
    assert any("not converted" in w.casefold() for w in mixed.warnings)

    # Target-only profile (w2_min=None) evaluates cleanly without crashing.
    target_only = _profile(w2_min=None, w2_target=220_000, hourly_min=None, hourly_target=None)
    below_target = evaluate_candidate_pay_transparency(
        _cand("c-tgt", "$180,000 - $205,000 annual salary"),
        target_only,
    )
    assert below_target.position == "below_target"
    assert below_target.badge == "Below target"
    assert below_target.user_floor is None
    assert below_target.user_target == 220_000


def test_target_only_profile_never_mentions_a_floor():
    target_only = _profile(w2_min=None, w2_target=220_000, hourly_min=None, hourly_target=None)
    cases = {
        "$180,000 - $205,000 annual salary": "below_target",
        "$200,000 - $230,000 annual salary": "meets_target",
        "$225,000 - $260,000 annual salary": "meets_target",
    }
    for text, expected in cases.items():
        entry = evaluate_candidate_pay_transparency(_cand("c-t", text), target_only)
        assert entry.position == expected
        assert "floor" not in entry.summary.casefold()
        assert "floor" not in entry.badge.casefold()

    nothing_set = _profile(w2_min=None, w2_target=None, hourly_min=None, hourly_target=None)
    entry = evaluate_candidate_pay_transparency(_cand("c-n", "$180,000 - $205,000"), nothing_set)
    assert entry.position == "no_target_configured"
    assert "floor" not in entry.summary.casefold()


def test_mixed_units_compare_each_unit_and_keep_the_better_position():
    # Annual band is below the annual floor; hourly band meets the hourly target.
    profile = _profile(w2_min=190_000, w2_target=230_000, hourly_min=100, hourly_target=140)
    entry = evaluate_candidate_pay_transparency(
        _cand("c-mix-2", "$150,000 - $170,000/yr or $120 - $150/hr", opportunity_type="W-2 job"),
        profile,
    )
    assert entry.unit == "mixed"
    assert entry.position == "meets_target"
    assert entry.user_target == 140
    assert entry.annual_floor == 150_000.0
    assert entry.hourly_floor == 120.0
    assert "hourly" in entry.summary
    assert any("both posted" in w.casefold() and "better" in w.casefold() for w in entry.warnings)

    # Consulting preference does not hide a better annual result.
    reverse = evaluate_candidate_pay_transparency(
        _cand("c-mix-3", "$200,000 - $240,000/yr or $60 - $80/hr", opportunity_type="consulting"),
        profile,
    )
    assert reverse.position == "meets_target"
    assert reverse.user_target == 230_000


def test_non_usd_profile_currency_is_not_compared():
    profile = WorkspaceProfile(
        display_name="Devon Park",
        compensation=CompensationTargets(currency="EUR", w2_min=150_000, w2_target=180_000),
        source_kind="profile_yaml",
    )
    entry = evaluate_candidate_pay_transparency(_cand("c-eur", "$210,000 - $250,000"), profile)
    assert entry.status == "posted"
    assert entry.position == "no_target_configured"
    assert entry.user_floor is None
    assert entry.user_target is None
    assert "EUR" in entry.summary
    assert any("EUR" in w and "conversion" in w for w in entry.warnings)


def test_summary_mentions_multiple_posted_bands():
    entry = evaluate_candidate_pay_transparency(
        _cand("c-multi", "Tier 1: $200,000 - $220,000. Tier 2: $230,000 - $260,000."),
        _profile(),
    )
    assert entry.annual_floor == 200_000.0
    assert entry.annual_ceiling == 260_000.0
    assert "multiple annual pay bands" in entry.summary.casefold()
