"""Calendar (.ics) export of pursuit follow-up dates.

The export is built in memory for the user to download and import into their
own calendar. Nothing is written to disk, sent, or scheduled by this module.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone

from .pursuits import PursuitRecord, filter_and_sort_pursuits

CALENDAR_PRODUCT_ID = "-//ChatterGuru Consulting//Career Intel//EN"
CALENDAR_NAME = "Career Intel follow-ups"
REMINDER_TIME_OF_DAY = "PT9H"  # 09:00 on the due date, relative to its start.
_MAX_LINE_OCTETS = 75


def follow_up_records(records: Sequence[PursuitRecord]) -> tuple[PursuitRecord, ...]:
    """Active pursuits that have a next-action due date, earliest first."""
    dated = [
        record
        for record in filter_and_sort_pursuits(records, stage_filter="active")
        if record.next_action_due
    ]
    dated.sort(
        key=lambda record: (
            record.next_action_due,
            record.company.casefold(),
            record.title.casefold(),
            record.candidate_id,
        )
    )
    return tuple(dated)


def pursuits_to_ics(
    records: Sequence[PursuitRecord],
    *,
    generated_at: datetime | None = None,
) -> str:
    """Return an RFC 5545 calendar with one all-day event per dated follow-up.

    Each event repeats the role, company, stage, next action, and public source
    link, and carries a 09:00 display reminder. UIDs are stable per pursuit and
    due date, so re-importing after a change updates rather than duplicates in
    calendars that honor UIDs.
    """
    stamp = _utc_stamp(generated_at or datetime.now(timezone.utc))
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{CALENDAR_PRODUCT_ID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(CALENDAR_NAME)}",
    ]
    for record in follow_up_records(records):
        due = date.fromisoformat(record.next_action_due)
        action = record.next_action or "Follow up"
        description = "\n".join(
            [
                f"Role: {record.title}",
                f"Company: {record.company}",
                f"Stage: {record.stage.replace('_', ' ').title()}",
                f"Next action: {action}",
                f"Posting: {record.canonical_source_url}",
            ]
        )
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{_escape(record.candidate_id)}-{due:%Y%m%d}@career-intel.local",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{due:%Y%m%d}",
                f"DTEND;VALUE=DATE:{due + timedelta(days=1):%Y%m%d}",
                f"SUMMARY:{_escape(f'{action} - {record.company}')}",
                f"DESCRIPTION:{_escape(description)}",
                f"URL:{record.canonical_source_url}",
                "TRANSP:TRANSPARENT",
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_escape(action)}",
                f"TRIGGER;RELATED=START:{REMINDER_TIME_OF_DAY}",
                "END:VALARM",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "".join(f"{_fold(line)}\r\n" for line in lines)


def _utc_stamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _escape(value: str) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Fold a content line at 75 octets without splitting a UTF-8 character."""
    encoded = line.encode("utf-8")
    if len(encoded) <= _MAX_LINE_OCTETS:
        return line
    parts: list[str] = []
    current = ""
    limit = _MAX_LINE_OCTETS
    for character in line:
        if len((current + character).encode("utf-8")) > limit:
            parts.append(current)
            current = character
            limit = _MAX_LINE_OCTETS - 1  # Continuation lines start with a space.
        else:
            current += character
    parts.append(current)
    return "\r\n ".join(parts)


__all__ = ["CALENDAR_NAME", "follow_up_records", "pursuits_to_ics"]
