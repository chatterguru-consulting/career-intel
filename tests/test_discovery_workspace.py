import pytest

from career_intel.discovery_preview import DiscoveryCandidatePreview
from career_intel.discovery_workspace import (
    DISCOVERY_GEOGRAPHY_VIEWS,
    DISCOVERY_WORKSPACE_SORTS,
    classify_discovery_geography,
    filter_discovery_candidate_previews,
    geography_view_labels,
    normalize_geography_view,
)
from career_intel.geography import get_regional_preset
from career_intel.workspace_profile import GeographyProfile, WorkspaceProfile


# No region is built in, so tests that need "local" name one explicitly.
DC_METRO = get_regional_preset("dmv").geography


def _row(
    candidate_id,
    *,
    title=None,
    company="Example Defense Systems",
    location="Bethesda, Maryland",
    work_model="Hybrid",
    disposition="potential_new",
    fit_band="strong_match",
    fit_score=80,
    annual_ceiling=250_000,
    analysis_available=True,
    required_count=2,
    unresolved_count=1,
    public_preview="Fake public-safe radar, RF, and systems engineering role.",
):
    return DiscoveryCandidatePreview(
        candidate_id=candidate_id,
        disposition=disposition,
        title=title or f"Fake Role {candidate_id}",
        company=company,
        location=location,
        work_model=work_model,
        compensation="Fake posted compensation",
        source_url=f"https://jobs.example/{candidate_id}",
        public_preview=public_preview,
        fit_score=fit_score,
        fit_band=fit_band,
        fit_reasons=("radar and RF domain fit",),
        annual_compensation_ceiling=annual_ceiling,
        qualification_analysis_available=analysis_available,
        qualification_required_count=required_count,
        qualification_unresolved_required_count=unresolved_count,
    )


@pytest.mark.parametrize(
    ("location", "work_model", "expected"),
    [
        ("San Francisco, California", "Remote", "remote"),
        ("Bethesda, Maryland", "Hybrid", "local"),
        ("Silver Spring, MD", "Onsite", "local"),
        ("Greenbelt, MD", "Onsite", "local"),
        ("Washington, D.C.", "On-site", "local"),
        ("District of Columbia", "Unknown", "local"),
        ("Reston, Virginia", "Hybrid", "local"),
        ("Arlington, VA", "Onsite", "local"),
        ("Northern Virginia", "Unknown", "local"),
        ("Wichita, Kansas", "Onsite", "distant"),
        ("San Diego, California", "Hybrid", "distant"),
        ("Arlington, Texas", "Onsite", "distant"),
        ("Columbia, MO", "Hybrid", "distant"),
        ("Columbia, Mo", "Hybrid", "distant"),
        ("Alexandria, Louisiana", "Unknown", "distant"),
        ("Helsinki, Finland", "Unknown", "distant"),
        ("", "Unknown", "unclear"),
        ("Unknown", "Onsite", "unclear"),
        ("United States", "Unknown", "unclear"),
        ("Maryland, United States", "Unknown", "unclear"),
        ("Virginia", "Hybrid", "unclear"),
        ("Ocean City, MD", "Onsite", "unclear"),
        ("Richmond, VA", "Hybrid", "unclear"),
        ("Remote, United States", "Unknown", "unclear"),
        ("Washington, DC; Seattle, WA", "Hybrid", "unclear"),
        ("Multiple Locations", "Onsite", "unclear"),
    ],
)
def test_geography_classification_is_conservative(
    location,
    work_model,
    expected,
):
    assert (
        classify_discovery_geography(
            _row("candidate", location=location, work_model=work_model),
            geography=DC_METRO,
        )
        == expected
    )


def test_geography_views_default_to_local_and_remote_with_legacy_aliases():
    rows = (
        _row("local"),
        _row(
            "remote",
            location="Wichita, Kansas",
            work_model="Remote",
        ),
        _row(
            "unclear",
            location="United States",
            work_model="Unknown",
        ),
        _row(
            "distant",
            location="San Francisco, California",
            work_model="Onsite",
        ),
    )

    assert DISCOVERY_GEOGRAPHY_VIEWS == (
        "local_remote",
        "remote_only",
        "local_only",
        "local_remote_unclear",
        "all",
    )
    assert normalize_geography_view("dmv_remote") == "local_remote"
    assert normalize_geography_view("dmv_only") == "local_only"
    assert normalize_geography_view("dmv_remote_unclear") == "local_remote_unclear"

    assert [row.candidate_id for row in filter_discovery_candidate_previews(rows, geography=DC_METRO)] == [
        "local",
        "remote",
    ]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows, geography_view="dmv_remote", geography=DC_METRO
        )
    ] == ["local", "remote"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            geography_view="remote_only",
        )
    ] == ["remote"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            geography_view="local_only",
        )
    ] == ["local"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            geography_view="dmv_only",
        )
    ] == ["local"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            geography_view="local_remote_unclear",
        )
    ] == ["local", "remote", "unclear"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            geography_view="dmv_remote_unclear",
        )
    ] == ["local", "remote", "unclear"]
    assert {
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            geography_view="all",
        )
    } == {"local", "remote", "unclear", "distant"}


def test_non_dmv_profile_filters_local_vs_distant_accurately():
    austin_profile = WorkspaceProfile(
        display_name="Devon Park",
        geography=GeographyProfile(
            region_label="Austin Metro",
            home_zones=("Austin",),
            nearby_zones=("Round Rock", "Cedar Park"),
            broad_region_zones=("Texas",),
            target_states=("TX",),
            remote_preference="remote_first",
        ),
    )
    rows = (
        _row("austin-hybrid", location="Austin, TX", work_model="Hybrid"),
        _row("round-rock", location="Round Rock, Texas", work_model="Onsite"),
        _row("austin-mn", location="Austin, MN", work_model="Onsite"),
        _row("arlington-va", location="Arlington, VA", work_model="Onsite"),
        _row("texas-only", location="Texas", work_model="Hybrid"),
        _row("remote-us", location="Seattle, WA", work_model="Remote"),
    )

    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows, geography_view="local_remote", geography=austin_profile
        )
    ] == ["austin-hybrid", "remote-us", "round-rock"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows, geography_view="local_only", geography=austin_profile
        )
    ] == ["austin-hybrid", "round-rock"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows, geography_view="local_remote_unclear", geography=austin_profile
        )
    ] == ["austin-hybrid", "remote-us", "round-rock", "texas-only"]

    remote_only_geo = GeographyProfile(
        region_label="Remote US",
        remote_preference="remote_only",
    )
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows, geography_view="local_remote", geography=remote_only_geo
        )
    ] == ["remote-us"]

    labels = geography_view_labels("Austin Metro")
    assert labels["local_remote"] == "Austin Metro + Remote"
    assert labels["local_only"] == "Austin Metro only"


def test_workspace_filters_keep_unknown_pay_and_evidence_unknown():
    rows = (
        _row("qualified-high", annual_ceiling=280_000, unresolved_count=0),
        _row("gap-high", annual_ceiling=300_000, unresolved_count=2),
        _row("unknown-pay", annual_ceiling=None, unresolved_count=0),
        _row(
            "unknown-evidence",
            annual_ceiling=320_000,
            analysis_available=False,
            required_count=0,
            unresolved_count=0,
        ),
        _row(
            "no-requirements",
            annual_ceiling=310_000,
            required_count=0,
            unresolved_count=0,
        ),
    )

    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            minimum_annual_ceiling=290_000,
            sort_by="annual_ceiling_desc",
        )
    ] == ["unknown-evidence", "no-requirements", "gap-high"]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            known_annual_pay_only=True,
            sort_by="annual_ceiling_desc",
        )
    ] == [
        "unknown-evidence",
        "no-requirements",
        "gap-high",
        "qualified-high",
    ]
    assert [
        row.candidate_id
        for row in filter_discovery_candidate_previews(
            rows,
            geography=DC_METRO,
            maximum_unresolved_required=0,
        )
    ] == ["qualified-high", "unknown-pay"]


def test_workspace_fit_disposition_and_text_filters_are_deterministic():
    rows = (
        _row(
            "radar-new",
            title="Principal Radar Architect",
            company="Alpha Space",
            fit_band="strong_match",
            fit_score=95,
        ),
        _row(
            "systems-known",
            title="Systems Engineer",
            company="Beta Space",
            disposition="already_known",
            fit_band="possible_match",
            fit_score=75,
            public_preview="Fake public-safe MBSE role.",
        ),
        _row(
            "software-new",
            title="Software Engineer",
            company="Gamma Labs",
            fit_band="stretch",
            fit_score=55,
            public_preview="Fake public-safe application development role.",
        ),
    )
    before = tuple(rows)

    filtered = filter_discovery_candidate_previews(
        rows,
        geography=DC_METRO,
        dispositions=("potential_new", "already_known"),
        fit_bands=("strong_match", "possible_match"),
        text_query="space",
    )

    assert [row.candidate_id for row in filtered] == [
        "radar-new",
        "systems-known",
    ]
    assert tuple(rows) == before
    assert DISCOVERY_WORKSPACE_SORTS == (
        "fit_desc",
        "annual_ceiling_desc",
        "annual_ceiling_evidence_desc",
        "required_evidence_review",
    )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"geography_view": "nearby"}, "geography"),
        ({"sort_by": "company_asc"}, "workspace sort"),
        ({"dispositions": ("future",)}, "disposition"),
        ({"fit_bands": ("perfect",)}, "fit band"),
        ({"minimum_annual_ceiling": -1}, "non-negative"),
        ({"minimum_annual_ceiling": float("nan")}, "non-negative"),
        ({"maximum_unresolved_required": -1}, "non-negative whole number"),
        ({"maximum_unresolved_required": 1.5}, "non-negative whole number"),
    ],
)
def test_workspace_rejects_invalid_filters(kwargs, message):
    with pytest.raises(ValueError, match=message):
        filter_discovery_candidate_previews((_row("candidate"),), **kwargs)


def test_no_region_is_assumed_when_none_is_configured():
    assert classify_discovery_geography(_row("onsite", work_model="Onsite")) == "unclear"
    assert (
        classify_discovery_geography(_row("other", location="Austin, TX", work_model="Onsite"))
        == "unclear"
    )
    assert classify_discovery_geography(_row("remote", work_model="Remote")) == "remote"
