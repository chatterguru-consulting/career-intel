from career_intel.compensation import (
    SOURCE_COMPENSATION_TEXT,
    SOURCE_PUBLIC_CONTENT,
    STATUS_POSTED,
    STATUS_UNKNOWN,
    WARNING_MIXED_UNITS,
    WARNING_MULTIPLE_ANNUAL,
    WARNING_MULTIPLE_HOURLY,
    WARNING_NON_USD,
    WARNING_REVERSED_RANGE,
    WARNING_UNSUPPORTED_PERIOD,
    analyze_candidate_compensation,
    format_annual_range,
    format_hourly_range,
)
from career_intel.discovery import DiscoveryCandidate


def _candidate(
    *,
    compensation: str = "",
    content: str = "Fake public-safe radar systems engineering opportunity.",
) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id="fake-compensation-001",
        title="Principal Radar Systems Engineer",
        company="Example Space Systems",
        compensation_text=compensation,
        public_content=content,
        public_content_available=True,
    )


def test_explicit_annual_range_is_normalized_without_replacing_raw_text():
    raw = "$191K–$253K base salary plus annual bonus and equity"
    candidate = _candidate(compensation=raw)

    result = analyze_candidate_compensation(candidate)

    assert result.status == STATUS_POSTED
    assert result.source_field == SOURCE_COMPENSATION_TEXT
    assert result.source_text == raw
    assert (result.annual_floor, result.annual_midpoint, result.annual_ceiling) == (
        191_000,
        222_000,
        253_000,
    )
    assert result.hourly_floor is None
    assert result.has_bonus is True
    assert result.has_equity is True
    assert candidate.compensation_text == raw


def test_bonus_amount_does_not_expand_the_base_salary_range():
    result = analyze_candidate_compensation(
        _candidate(
            compensation=(
                "Base salary range: $191,000 - $253,000 per year; "
                "signing bonus of $15,000 and annual bonus eligibility"
            )
        )
    )

    assert result.annual_floor == 191_000
    assert result.annual_ceiling == 253_000
    assert result.has_bonus is True
    assert WARNING_MULTIPLE_ANNUAL not in result.warnings

    trailing_extras = analyze_candidate_compensation(
        _candidate(compensation="$210,000 - $310,000 plus equity")
    )
    assert trailing_extras.annual_floor == 210_000
    assert trailing_extras.annual_ceiling == 310_000
    assert trailing_extras.has_equity is True

    single_with_extras = analyze_candidate_compensation(
        _candidate(compensation="$250K plus equity and eligible for an annual bonus")
    )
    assert single_with_extras.annual_floor == 250_000
    assert single_with_extras.annual_ceiling == 250_000
    assert single_with_extras.has_equity is True
    assert single_with_extras.has_bonus is True

    bonus_range = analyze_candidate_compensation(
        _candidate(compensation="$10K - $20K signing bonus")
    )
    assert bonus_range.status == STATUS_UNKNOWN
    assert bonus_range.annual_ceiling is None
    assert bonus_range.has_bonus is True


def test_hourly_pay_remains_hourly_and_is_never_annualized():
    result = analyze_candidate_compensation(
        _candidate(compensation="$175.50 to $250 per hour")
    )

    assert result.status == STATUS_POSTED
    assert result.annual_floor is None
    assert (result.hourly_floor, result.hourly_midpoint, result.hourly_ceiling) == (
        175.5,
        212.75,
        250,
    )
    assert format_hourly_range(result.hourly_floor, result.hourly_ceiling) == (
        "$175.5–$250/hr"
    )


def test_public_content_fallback_inspects_compensation_context_only():
    result = analyze_candidate_compensation(
        _candidate(
            content=(
                "Requisition 73020 requires 15 years of fake public-safe experience.\n"
                "The posted base pay range is USD 180,000 to 240,000 per year.\n"
                "A separate signing bonus may be available."
            )
        )
    )

    assert result.source_field == SOURCE_PUBLIC_CONTENT
    assert result.annual_floor == 180_000
    assert result.annual_ceiling == 240_000
    assert result.has_bonus is True
    assert "Requisition 73020" not in result.source_text


def test_public_dei_and_bonus_points_language_are_not_additional_pay():
    result = analyze_candidate_compensation(
        _candidate(
            content=(
                "Example Space Systems supports diversity, equity, and inclusion. "
                "Bonus points if a candidate knows a fake public-safe tool."
            )
        )
    )

    assert result.has_bonus is False
    assert result.has_equity is False

    posted = analyze_candidate_compensation(
        _candidate(
            content=(
                "Base salary range: $200,000 - $250,000 per year. "
                "The role is eligible for an annual bonus and equity grants."
            )
        )
    )
    assert posted.has_bonus is True
    assert posted.has_equity is True


def test_unknown_compensation_is_unknown_not_zero():
    result = analyze_candidate_compensation(
        _candidate(
            compensation="Competitive compensation",
            content="Fake public-safe role with no posted pay range.",
        )
    )

    assert result.status == STATUS_UNKNOWN
    assert result.annual_floor is None
    assert result.annual_midpoint is None
    assert result.annual_ceiling is None
    assert result.hourly_floor is None


def test_multiple_and_mixed_ranges_remain_separate_with_warnings():
    result = analyze_candidate_compensation(
        _candidate(
            compensation=(
                "Annual salary range: $180,000 - $220,000\n"
                "Alternate US location salary range: $195,000 - $250,000\n"
                "Hourly consulting pay: $175 - $225 per hour"
            )
        )
    )

    assert (result.annual_floor, result.annual_midpoint, result.annual_ceiling) == (
        180_000,
        215_000,
        250_000,
    )
    assert (result.hourly_floor, result.hourly_midpoint, result.hourly_ceiling) == (
        175,
        200,
        225,
    )
    assert WARNING_MULTIPLE_ANNUAL in result.warnings
    assert WARNING_MULTIPLE_HOURLY not in result.warnings
    assert WARNING_MIXED_UNITS in result.warnings


def test_same_line_annual_and_hourly_values_use_nearest_unit_signal():
    result = analyze_candidate_compensation(
        _candidate(compensation="Base salary $200K; consulting rate $200/hr")
    )

    assert result.annual_ceiling == 200_000
    assert result.hourly_ceiling == 200
    assert WARNING_MIXED_UNITS in result.warnings


def test_multiple_hourly_ranges_are_combined_without_currency_conversion():
    result = analyze_candidate_compensation(
        _candidate(
            compensation=(
                "Hourly pay: $150-$180 per hour\n"
                "Alternate hourly range: $175-$225/hr"
            )
        )
    )

    assert result.hourly_floor == 150
    assert result.hourly_ceiling == 225
    assert WARNING_MULTIPLE_HOURLY in result.warnings


def test_non_usd_and_unsupported_periods_are_not_made_comparable():
    non_usd = analyze_candidate_compensation(
        _candidate(compensation="Base salary range: CAD 190,000 - 240,000 annually")
    )
    monthly = analyze_candidate_compensation(
        _candidate(compensation="Base pay: $12,000 per month")
    )

    assert non_usd.status == STATUS_UNKNOWN
    assert WARNING_NON_USD in non_usd.warnings
    assert monthly.status == STATUS_UNKNOWN
    assert WARNING_UNSUPPORTED_PERIOD in monthly.warnings


def test_reversed_range_is_normalized_and_disclosed():
    result = analyze_candidate_compensation(
        _candidate(compensation="Salary range: $250,000 - $190,000")
    )

    assert result.annual_floor == 190_000
    assert result.annual_ceiling == 250_000
    assert WARNING_REVERSED_RANGE in result.warnings


def test_ids_years_percentages_and_bonus_only_text_do_not_become_salary():
    result = analyze_candidate_compensation(
        _candidate(
            compensation="Bonus eligible",
            content=(
                "Fake requisition 5121948007. Requires 10-15 years of experience. "
                "Target performance is 95 percent."
            ),
        )
    )

    assert result.status == STATUS_UNKNOWN
    assert result.annual_ceiling is None
    assert result.hourly_ceiling is None
    assert result.has_bonus is True

    retirement = analyze_candidate_compensation(
        _candidate(
            compensation="Salary range: $250,000 to $300,000; 401(k) match"
        )
    )
    assert retirement.annual_floor == 250_000
    assert retirement.annual_ceiling == 300_000
    assert retirement.warnings == ()

    requisition = analyze_candidate_compensation(
        _candidate(
            content=(
                "Compensation and benefits are available. "
                "Fake public requisition number 73020."
            )
        )
    )
    assert requisition.status == STATUS_UNKNOWN
    assert requisition.annual_ceiling is None


def test_normalized_display_preserves_posted_precision():
    assert format_annual_range(191_000, 253_000) == "$191,000–$253,000"
    assert format_annual_range(240_000, 240_000) == "$240,000"
    assert format_annual_range(None, None) == "Unknown"
    assert format_hourly_range(175.25, 175.25) == "$175.25/hr"
    assert format_hourly_range(None, None) == "Unknown"
