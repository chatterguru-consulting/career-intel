"""Follow-up reminders and pipeline counts built from local pursuit records."""

import json
from datetime import date

import pytest

from career_intel.pursuits import (
    PURSUIT_SCHEMA_VERSION,
    PursuitError,
    PursuitRecord,
    pursuit_to_dict,
    summarize_follow_ups,
)

TODAY = date(2026, 12, 2)


def _record(candidate_id, *, stage="applied", due="", action="Send follow-up note", company=None):
    return PursuitRecord(
        schema_version=PURSUIT_SCHEMA_VERSION,
        candidate_id=candidate_id,
        title=f"Fake Role {candidate_id}",
        company=company or f"Example Company {candidate_id}",
        canonical_source_url=f"https://careers.example.com/jobs/{candidate_id}",
        stage=stage,
        outcome="accepted" if stage == "closed" else "",
        next_action=action,
        next_action_due=due,
        stage_changed_at="2026-11-20T10:00:00Z",
        created_at="2026-11-20T10:00:00Z",
        updated_at="2026-11-20T10:00:00Z",
    )


def test_follow_ups_split_overdue_due_soon_and_undated_active_pursuits():
    records = (
        _record("late-2", due="2026-11-30"),
        _record("late-1", due="2026-11-25", stage="interviewing"),
        _record("today", due="2026-12-02", stage="screening"),
        _record("in-7", due="2026-12-09"),
        _record("in-8", due="2026-12-10"),
        _record("undated", stage="preparing"),
        _record("closed-late", due="2026-11-01", stage="closed"),
    )

    follow_ups = summarize_follow_ups(records, today=TODAY)

    assert [r.candidate_id for r in follow_ups.overdue] == ["late-1", "late-2"]
    assert [r.candidate_id for r in follow_ups.due_soon] == ["today", "in-7"]
    assert [r.candidate_id for r in follow_ups.without_due_date] == ["undated"]
    assert follow_ups.needs_attention == 4
    assert follow_ups.stage_counts == {
        "preparing": 1,
        "applied": 3,
        "screening": 1,
        "interviewing": 1,
        "offer": 0,
        "closed": 1,
    }


def test_follow_up_window_is_validated():
    with pytest.raises(PursuitError):
        summarize_follow_ups((), today=TODAY, window_days=-1)
    with pytest.raises(PursuitError):
        summarize_follow_ups((), today=TODAY, window_days=True)
    empty = summarize_follow_ups((), today=TODAY, window_days=0)
    assert empty.needs_attention == 0


def _write_records(root, records):
    directory = root / "data" / "pursuits" / "records"
    directory.mkdir(parents=True)
    for record in records:
        (directory / f"{record.candidate_id}.json").write_text(
            json.dumps(pursuit_to_dict(record)), encoding="utf-8"
        )


def _overview_app(root_text):
    from datetime import date as _date
    from pathlib import Path

    from career_intel.ui.pages.overview import _render_follow_ups

    _render_follow_ups(Path(root_text), today=_date(2026, 12, 2))


def test_overview_lists_overdue_and_upcoming_follow_ups_without_writing(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    _write_records(
        tmp_path,
        (
            _record("late", due="2026-11-29", action="Email the recruiter"),
            _record("soon", due="2026-12-04", stage="interviewing", action="Prepare panel"),
            _record("later", due="2027-01-15"),
            _record("done", stage="closed", due="2026-11-01"),
        ),
    )
    before = sorted(path.name for path in tmp_path.rglob("*"))

    app = AppTest.from_function(_overview_app, args=(str(tmp_path),)).run(timeout=30)

    assert not app.exception
    metrics = {item.label: item.value for item in app.metric}
    assert metrics == {"Overdue": "1", "Due in 7 days": "1", "Active, no date set": "0"}
    assert any("1 follow-up is past due." in item.value for item in app.error)
    table = app.dataframe[0].value
    assert list(table["When"]) == ["3 days overdue", "In 2 days"]
    assert list(table["Next action"]) == ["Email the recruiter", "Prepare panel"]
    assert any(
        "Pipeline: Preparing 0 | Applied 2 | Screening 0 | Interviewing 1 | Offer 0 | Closed 1"
        in item.value
        for item in app.caption
    )
    assert sorted(path.name for path in tmp_path.rglob("*")) == before


def test_overview_follow_ups_explain_how_to_start_when_nothing_is_tracked(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(_overview_app, args=(str(tmp_path),)).run(timeout=30)

    assert not app.exception
    assert any("No applications are tracked yet" in item.value for item in app.caption)
    assert not (tmp_path / "data").exists()
