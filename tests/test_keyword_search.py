"""Keyword search across saved opportunities (Opportunities and Review Inbox)."""

import pytest

from career_intel.dashboard import OpportunityView, filter_opportunities

APP_TEST_TIMEOUT_SECONDS = 30


def _search_row(candidate_id, *, title, company, location, preview, domains=()):
    return OpportunityView(
        candidate_id=candidate_id,
        title=title,
        company=company,
        location=location,
        work_model="remote",
        relevance_band="strong_match",
        relevance_score=80.0,
        queue_status="new",
        source_url="",
        source_name="Fake public source",
        opportunity_lane="personal_career",
        opportunity_type="W-2 job",
        compensation="Not stated",
        clearance="Secret",
        public_preview=preview,
        matched_domains=tuple(domains),
    )


def test_keyword_search_requires_every_term_across_public_fields():
    rows = (
        _search_row(
            "a",
            title="Principal Radar Engineer",
            company="Example Defense",
            location="Reston, Virginia",
            preview="Fake role using MATLAB and Python.",
        ),
        _search_row(
            "b",
            title="RF Design Engineer",
            company="Fictional Space Co",
            location="Washington, D.C.",
            preview="Fake antenna design role.",
            domains=("satcom/sda/space",),
        ),
        _search_row(
            "c",
            title="Program Manager",
            company="Sample Avionics",
            location="Remote",
            preview="Fake program role.",
        ),
    )

    def ids(query):
        return [row.candidate_id for row in filter_opportunities(rows, text_query=query)]

    assert ids("") == ["a", "b", "c"]
    assert ids("radar") == ["a"]
    assert ids("ENGINEER") == ["a", "b"]
    assert ids("engineer matlab") == ["a"]
    assert ids("satcom") == ["b"]  # matched domain
    assert ids("dc") == ["b"]  # "D.C." normalizes to dc
    assert ids("secret") == ["a", "b", "c"]  # clearance text
    assert ids("radar antenna") == []
    # Search combines with the other filters.
    assert [
        row.candidate_id
        for row in filter_opportunities(
            rows, text_query="engineer", location_query="reston"
        )
    ] == ["a"]


def test_review_inbox_search_narrows_the_records_to_review(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    def render_review_page(root_text):
        from pathlib import Path

        from career_intel.dashboard import DashboardViewModel, OpportunityView
        from career_intel.ui.pages.review import _render_review_inbox

        def view(candidate_id, title):
            return OpportunityView(
                candidate_id=candidate_id,
                title=title,
                company="Example Defense",
                location="Remote",
                work_model="remote",
                relevance_band="strong_match",
                relevance_score=80.0,
                queue_status="new",
                source_url="",
                source_name="Fake",
                opportunity_lane="personal_career",
                opportunity_type="W-2 job",
                compensation="Not stated",
                clearance="Not stated",
                public_preview="Fake public-safe posting.",
            )

        _render_review_inbox(
            Path(root_text),
            DashboardViewModel(
                opportunities=(
                    view("fake-radar", "Radar Systems Engineer"),
                    view("fake-rf", "RF Design Engineer"),
                ),
                backlog_counts={},
                shortlist_counts={},
                latest_weekly=None,
            ),
        )

    app = AppTest.from_function(render_review_page, args=(str(tmp_path),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    assert any("2 records to review" in item.value for item in app.caption)
    app.text_input(key="review_inbox_search").input("radar").run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert any("1 record to review" in item.value for item in app.caption)
    assert app.selectbox(key="review_inbox_candidate").options == [
        "Radar Systems Engineer | Example Defense - Remote"
    ]
    app.text_input(key="review_inbox_search").input("nothing-matches").run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert any("No records match this search." in item.value for item in app.info)
