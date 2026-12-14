"""Overview page: next steps, follow-up reminders, pipeline, and review backlog."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import streamlit as st

from career_intel.dashboard import (
    QUEUE_STATUS_ORDER,
    DashboardViewModel,
    plain_label,
)
from career_intel.discovery_relevance import REVIEW_BANDS
from career_intel.discovery_weekly import CHANGE_CLASSIFICATIONS
from career_intel.pursuits import (
    FOLLOW_UP_WINDOW_DAYS,
    PURSUIT_STAGES,
    PursuitError,
    PursuitRecord,
    PursuitStore,
    summarize_follow_ups,
)
from career_intel.ui import shared
from career_intel.ui.pages.weekly import (
    _render_count_metrics,
    _render_source_health,
    _weekly_metrics,
)


def _render_overview(model: DashboardViewModel, root: Path | None = None) -> None:
    st.title("Overview")
    st.caption("Your private job-search workspace at a glance")
    shared._render_notices(model.notices)

    with st.container(border=True):
        st.subheader("What should I do next?")
        for step in model.next_steps:
            st.markdown(f"- {step}")

    if root is not None:
        _render_follow_ups(root)

    left, right = st.columns(2)
    with left:
        with st.container(border=True):
            st.subheader("Review backlog")
            if model.opportunity_count:
                st.dataframe(
                    [
                        {
                            "Status": plain_label(status),
                            "Count": model.backlog_counts.get(status, 0),
                        }
                        for status in QUEUE_STATUS_ORDER
                    ],
                    hide_index=True,
                    width="stretch",
                )
            else:
                st.info(
                    "No saved jobs yet. Open **Find Jobs** to preview openings from approved "
                    "job boards, **Discover Companies** to explore curated employers, or "
                    "**Add Official Job** to paste a posting URL."
                )
    with right:
        with st.container(border=True):
            st.subheader("Shortlist bands")
            if sum(model.shortlist_counts.values()):
                st.dataframe(
                    [
                        {
                            "Review band": plain_label(band),
                            "Count": model.shortlist_counts.get(band, 0),
                        }
                        for band in REVIEW_BANDS
                    ],
                    hide_index=True,
                    width="stretch",
                )
            else:
                st.info(
                    "Your review inbox is empty. Save promising jobs from **Find Jobs** "
                    "or **Add Official Job** to see ranked fit bands here."
                )

    with st.container(border=True):
        st.subheader("Latest weekly source health")
        if model.latest_weekly is None:
            st.info(
                "No weekly check-in history yet. Run a refresh in **Find Jobs** to start "
                "tracking new, updated, and closed postings over time."
            )
            return
        weekly = model.latest_weekly
        st.caption(
            f"Generated {weekly.generated_at} | Mode: {plain_label(weekly.mode)}"
        )
        _weekly_metrics(weekly)
        _render_source_health(weekly)

        st.subheader("Latest change counts")
        _render_count_metrics(weekly.change_counts, CHANGE_CLASSIFICATIONS)


def _render_follow_ups(root: Path, *, today: date | None = None) -> None:
    """Show pursuit reminders and pipeline counts. Read-only; never writes."""
    with st.container(border=True):
        st.subheader("Follow-ups and applications")
        try:
            loaded = PursuitStore(root).load()
        except PursuitError as exc:
            st.warning(f"Pursuit records could not be read: {exc}")
            return
        if loaded.warnings:
            st.caption(
                f"{len(loaded.warnings)} pursuit record(s) could not be read; "
                "open Pursuits for details."
            )
        if not loaded.records:
            st.caption(
                "No applications are tracked yet. Accept an opportunity in Review "
                "Inbox, then start tracking it in Pursuits to get reminders here."
            )
            return
        follow_ups = summarize_follow_ups(loaded.records, today=today)
        with st.container(horizontal=True):
            st.metric("Overdue", len(follow_ups.overdue), border=True)
            st.metric(
                f"Due in {FOLLOW_UP_WINDOW_DAYS} days",
                len(follow_ups.due_soon),
                border=True,
            )
            st.metric(
                "Active, no date set",
                len(follow_ups.without_due_date),
                border=True,
            )
        if follow_ups.overdue:
            count = len(follow_ups.overdue)
            st.error(f"{count} follow-up{'s are' if count != 1 else ' is'} past due.")
        reminders = (*follow_ups.overdue, *follow_ups.due_soon)
        if reminders:
            st.dataframe(
                [_reminder_row(record, follow_ups.today) for record in reminders],
                hide_index=True,
                width="stretch",
            )
        else:
            st.caption(f"Nothing is due in the next {FOLLOW_UP_WINDOW_DAYS} days.")
        st.caption(
            "Pipeline: "
            + " | ".join(
                f"{plain_label(stage)} {follow_ups.stage_counts.get(stage, 0)}"
                for stage in PURSUIT_STAGES
            )
        )


def _reminder_row(record: PursuitRecord, today: date) -> dict[str, object]:
    days = (date.fromisoformat(record.next_action_due) - today).days
    if days < 0:
        when = f"{-days} day{'s' if days != -1 else ''} overdue"
    elif days == 0:
        when = "Today"
    else:
        when = f"In {days} day{'s' if days != 1 else ''}"
    return {
        "When": when,
        "Due": record.next_action_due,
        "Company": record.company,
        "Role": record.title,
        "Stage": plain_label(record.stage),
        "Next action": record.next_action or "Not recorded",
    }
