"""Calendar (.ics) export of pursuit follow-up dates."""

import json
from datetime import datetime, timezone

import pytest

from career_intel.calendar_export import follow_up_records, pursuits_to_ics
from career_intel.pursuits import PURSUIT_SCHEMA_VERSION, PursuitRecord, pursuit_to_dict

GENERATED = datetime(2026, 12, 2, 15, 30, tzinfo=timezone.utc)


def _record(candidate_id, *, due="", stage="applied", action="Send follow-up note", company="Example Defense"):
    return PursuitRecord(
        schema_version=PURSUIT_SCHEMA_VERSION,
        candidate_id=candidate_id,
        title=f"Fake Role {candidate_id}",
        company=company,
        canonical_source_url=f"https://careers.example.com/jobs/{candidate_id}",
        stage=stage,
        outcome="withdrawn" if stage == "closed" else "",
        next_action=action,
        next_action_due=due,
        stage_changed_at="2026-11-20T10:00:00Z",
        created_at="2026-11-20T10:00:00Z",
        updated_at="2026-11-20T10:00:00Z",
    )


def _unfold(text):
    return text.replace("\r\n ", "")


def test_only_active_dated_pursuits_become_events_in_due_order():
    records = (
        _record("later", due="2026-12-20"),
        _record("undated"),
        _record("closed", due="2026-12-05", stage="closed"),
        _record("sooner", due="2026-12-04", stage="interviewing"),
    )
    assert [r.candidate_id for r in follow_up_records(records)] == ["sooner", "later"]

    ics = pursuits_to_ics(records, generated_at=GENERATED)
    assert ics.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n")
    assert ics.endswith("END:VCALENDAR\r\n")
    assert ics.count("BEGIN:VEVENT") == 2
    unfolded = _unfold(ics)
    assert unfolded.index("UID:sooner-20261204@career-intel.local") < unfolded.index(
        "UID:later-20261220@career-intel.local"
    )
    assert "DTSTART;VALUE=DATE:20261204\r\nDTEND;VALUE=DATE:20261205" in unfolded
    assert "DTSTAMP:20261202T153000Z" in unfolded
    assert "TRIGGER;RELATED=START:PT9H" in unfolded
    assert "URL:https://careers.example.com/jobs/sooner" in unfolded
    assert "UID:closed" not in unfolded and "UID:undated" not in unfolded


def test_text_is_escaped_and_long_lines_are_folded():
    ics = pursuits_to_ics(
        (
            _record(
                "escape",
                due="2027-01-04",
                action="Call back; confirm panel, room\nand time",
                company="Example, Inc.",
            ),
        ),
        generated_at=GENERATED,
    )
    assert all(len(line.encode("utf-8")) <= 75 for line in ics.split("\r\n"))
    unfolded = _unfold(ics)
    assert (
        "SUMMARY:Call back\\; confirm panel\\, room\\nand time - Example\\, Inc." in unfolded
    )
    assert "Company: Example\\, Inc.\\n" in unfolded


def test_empty_export_is_a_valid_calendar():
    ics = pursuits_to_ics((), generated_at=GENERATED)
    assert "BEGIN:VEVENT" not in ics
    assert ics.endswith("END:VCALENDAR\r\n")


def _pursuits_page(root_text):
    from pathlib import Path

    from career_intel.ui.pursuits import render_pursuits_page

    render_pursuits_page(Path(root_text))


def test_pursuits_page_offers_calendar_download_without_writing(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    directory = tmp_path / "data" / "pursuits" / "records"
    directory.mkdir(parents=True)
    for record in (_record("a", due="2026-12-04"), _record("b")):
        (directory / f"{record.candidate_id}.json").write_text(
            json.dumps(pursuit_to_dict(record)), encoding="utf-8"
        )
    before = sorted(path.name for path in tmp_path.rglob("*"))

    app = AppTest.from_function(_pursuits_page, args=(str(tmp_path),)).run(timeout=30)

    assert not app.exception
    labels = [
        element.proto.label
        for element in app.get("download_button")
    ]
    assert labels == ["Download follow-up calendar (1 date, .ics)"]
    assert sorted(path.name for path in tmp_path.rglob("*")) == before
