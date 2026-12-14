"""Existing Streamlit page rendering extracted from the app shared."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import streamlit as st

from career_intel.dashboard import (
    DashboardViewModel,
    WeeklyRunView,
    plain_label,
)
from career_intel.discovery_weekly import CHANGE_CLASSIFICATIONS
from career_intel.saved_searches import SavedSearchError, SavedSearchStore
from career_intel.ui import shared


def _render_weekly_changes(model: DashboardViewModel, root: Path | None = None) -> None:
    st.title("Weekly Changes")
    shared._render_notices(model.notices)
    if root is not None:
        _render_visit_and_saved_search_summary(root)
    weekly = model.latest_weekly
    if weekly is None:
        with st.container(border=True):
            st.subheader("No weekly changes recorded yet")
            st.write(
                "After your first refresh in **Find Jobs**, this view tracks newly posted "
                "openings, updated descriptions, and postings that appear closed or reposted."
            )
        return

    st.caption(f"Generated {weekly.generated_at} | Mode: {plain_label(weekly.mode)}")
    _weekly_metrics(weekly)
    st.subheader("Change classifications")
    _render_count_metrics(weekly.change_counts, CHANGE_CLASSIFICATIONS)
    st.subheader("Source health")
    _render_source_health(weekly)

    st.subheader("Change observations")
    default_classes = ["new", "updated", "possibly_closed", "possible_repost"]
    company_options = sorted(
        {item.company for item in weekly.observations}, key=str.casefold
    )
    left, right = st.columns(2)
    with left:
        companies = st.multiselect("Company", company_options, key="weekly_company")
    with right:
        classifications = st.multiselect(
            "Classification",
            list(CHANGE_CLASSIFICATIONS),
            default=default_classes,
            format_func=plain_label,
        )
    observations = [
        item
        for item in weekly.observations
        if (not companies or item.company in companies)
        and (not classifications or item.classification in classifications)
    ]
    if observations:
        st.dataframe(
            [
                {
                    "Change": plain_label(item.classification),
                    "Company": item.company,
                    "Title": item.title,
                    "Location": item.location,
                    "Reason": item.reason,
                    "Source": item.canonical_url,
                }
                for item in observations
            ],
            hide_index=True,
            width="stretch",
            column_config={
                "Source": st.column_config.LinkColumn("Source", display_text="Open")
            },
        )
    else:
        st.info(
            "No saved observations match the current filters. Older weekly records may not contain observation details."
        )
    with st.expander("Technical details"):
        st.markdown(f"**Run record:** `{weekly.record_name}`")


def _weekly_metrics(weekly: WeeklyRunView) -> None:
    metrics = [
        ("Selected", weekly.selected_count),
        ("Completed", weekly.completed_count),
        ("Complete", weekly.complete_count),
        ("Incomplete", weekly.incomplete_count),
        ("Failed", weekly.failed_count),
    ]
    with st.container(horizontal=True):
        for label, value in metrics:
            st.metric(label, value, border=True)


def _render_source_health(weekly: WeeklyRunView) -> None:
    if not weekly.source_health:
        st.info("No per-source health details were saved for this weekly run.")
        return
    st.dataframe(
        [
            {
                "Company": item.company,
                "Provider": item.provider,
                "Status": plain_label(item.status),
                "Coverage": (
                    "Complete"
                    if item.coverage_complete
                    else f"Incomplete: {item.coverage_reason}"
                ),
                "Baseline": plain_label(item.baseline_status),
                "Warnings": item.warning_count,
                "Error": (
                    plain_label(item.error_category) if item.error_category else ""
                ),
            }
            for item in weekly.source_health
        ],
        hide_index=True,
        width="stretch",
    )


def _render_visit_and_saved_search_summary(root: Path) -> None:
    try:
        store = SavedSearchStore(root)
        searches, warnings = store.load_saved_searches_with_warnings()
        visit_state = store.load_visit_state()
    except SavedSearchError as exc:
        st.warning(str(exc))
        return
    with st.container(border=True):
        st.markdown("#### Saved searches & visit checkpoint")
        with st.container(horizontal=True):
            st.metric("Saved searches", len(searches), border=True)
            st.metric("Tracked seen postings", len(visit_state.seen_items), border=True)
            st.metric(
                "Last visit checkpoint",
                visit_state.last_visit_at or "Not recorded yet",
                border=True,
            )
        if searches:
            st.caption(
                "Active saved searches: " + ", ".join(s.name for s in searches[:8])
            )
        for warn in (*warnings, *visit_state.warnings):
            st.warning(warn)


def _render_count_metrics(counts, order: Iterable[str]) -> None:
    with st.container(horizontal=True):
        for name in order:
            st.metric(plain_label(name), counts.get(name, 0), border=True)
