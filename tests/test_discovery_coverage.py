from __future__ import annotations

import pytest

from career_intel.adapters.base import (
    DiscoveryAdapterError,
    DiscoveryCoverage,
    DiscoveryCoverageCause,
    DiscoveryRunResult,
)
from career_intel.discovery_last_good import _result_to_payload
from career_intel.discovery_weekly import WeeklySourceOutcome


def test_coverage_requires_a_valid_cause_and_consistent_completeness():
    assert DiscoveryCoverage(True, DiscoveryCoverageCause.COMPLETE).reason == "complete"
    assert DiscoveryCoverage(False, DiscoveryCoverageCause.MAX_RESULTS).reason == "max_results"

    with pytest.raises(DiscoveryAdapterError, match="valid typed value"):
        DiscoveryCoverage(False, "max_results")
    with pytest.raises(DiscoveryAdapterError, match="Complete discovery coverage"):
        DiscoveryCoverage(True, DiscoveryCoverageCause.MAX_RESULTS)
    with pytest.raises(DiscoveryAdapterError, match="not recognized"):
        DiscoveryRunResult(
            company="Example",
            provider="Example",
            mode="dry-run",
            coverage_complete=False,
            coverage_reason="unbounded_new_reason",
        )


def test_typed_coverage_keeps_deterministic_legacy_serialization():
    result = DiscoveryRunResult(
        company="Example",
        provider="Example",
        mode="dry-run",
        coverage=DiscoveryCoverage(False, DiscoveryCoverageCause.DETAIL_ERRORS),
    )

    assert result.coverage_complete is False
    assert result.coverage_reason == "detail_errors"
    assert _result_to_payload(result)["coverage_reason"] == "detail_errors"


def test_weekly_outcome_rejects_conflicting_legacy_coverage_fields():
    with pytest.raises(DiscoveryAdapterError, match="fields disagree"):
        WeeklySourceOutcome(
            company="Example",
            provider="Example",
            source_identifier="example",
            status="success",
            baseline_status="not_established",
            coverage_complete=True,
            coverage_reason="complete",
            coverage=DiscoveryCoverage(False, DiscoveryCoverageCause.MAX_RESULTS),
        )
