"""Existing Streamlit page rendering extracted from the app shared."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from career_intel.dashboard import (
    DashboardViewModel,
    OpportunityView,
    filter_opportunities,
    plain_label,
)
from career_intel.discovery_feedback import REASON_TAGS
from career_intel.review_actions import (
    FEEDBACK_JUDGMENT_ORDER,
    OPPORTUNITY_LANE_ORDER,
    PROMOTION_CONFLICT_OPTIONS,
    PROMOTION_OPPORTUNITY_TYPES,
    ReviewActionError,
    apply_queue_action,
    available_queue_actions,
    duplicate_target_choices,
    record_feedback,
)
from career_intel.ui import shared
from career_intel.ui.pages.opportunities import (
    _render_opportunity_detail as render_opportunity_detail,
)

ACTION_LABELS = {
    "accept_promote": "Accept & promote",
    "defer": "Defer",
    "reject": "Reject",
    "duplicate": "Mark duplicate",
    "requeue": "Requeue for review",
}


def _render_review_inbox(root: Path, model: DashboardViewModel) -> None:
    st.title("Review Inbox")
    st.caption(
        "Review one opportunity at a time. Feedback and queue decisions are separate."
    )
    shared._render_notices(model.notices)
    shared._render_review_flash()
    if not model.opportunities:
        with st.container(border=True):
            st.subheader("Nothing waiting in your Review Inbox")
            st.write(
                "Save postings from **Find Jobs** or **Add Official Job** to review fit "
                "one role at a time and decide which ones to pursue."
            )
        return

    include_decided = st.checkbox(
        "Include accepted, rejected, duplicate, and stale records",
        value=False,
        help="Turn this on to inspect completed decisions or requeue a record where the lifecycle permits it.",
    )
    text_query = st.text_input(
        "Search",
        placeholder="Search title, company, location, skills, or posting text",
        key="review_inbox_search",
        help="Every word must appear. For example: remote senior python",
    )
    rows = [
        row
        for row in filter_opportunities(model.opportunities, text_query=text_query)
        if include_decided or row.queue_status in {"new", "needs_review", "deferred"}
    ]
    if not rows:
        st.info(
            "No records match this search."
            if text_query.strip()
            else "No records currently need review. Include completed decisions to inspect prior work."
        )
        return
    st.caption(f"{len(rows)} record{'s' if len(rows) != 1 else ''} to review")

    by_id = {row.candidate_id: row for row in rows}
    selected_id = st.selectbox(
        "Opportunity to review",
        [row.candidate_id for row in rows],
        format_func=lambda value: by_id[value].display_label,
        key="review_inbox_candidate",
    )
    row = by_id[selected_id]
    render_opportunity_detail(row, root=root)

    feedback_col, decision_col = st.columns(2)
    with feedback_col:
        with st.container(border=True):
            _render_feedback_form(root, row)
    with decision_col:
        with st.container(border=True):
            _render_queue_decision_form(root, row)


def _render_feedback_form(root: Path, row: OpportunityView) -> None:
    st.subheader("1. Shortlist feedback")
    st.caption(
        "This teaches us whether the relevance ranking was useful. "
        "It never accepts, rejects, defers, duplicates, or promotes the opportunity."
    )
    if row.feedback_judgment:
        reasons = (
            ", ".join(plain_label(value) for value in row.feedback_reason_tags)
            or "No reason tags"
        )
        st.info(
            f"Current feedback: {plain_label(row.feedback_judgment)} | "
            f"{plain_label(row.opportunity_lane)} | {reasons}"
        )

    judgment_index = (
        FEEDBACK_JUDGMENT_ORDER.index(row.feedback_judgment)
        if row.feedback_judgment in FEEDBACK_JUDGMENT_ORDER
        else 0
    )
    lane_index = (
        OPPORTUNITY_LANE_ORDER.index(row.opportunity_lane)
        if row.opportunity_lane in OPPORTUNITY_LANE_ORDER
        else 0
    )
    default_reasons = [
        value for value in REASON_TAGS if value in row.feedback_reason_tags
    ]
    with st.form(f"feedback_form_{row.candidate_id}", clear_on_submit=False):
        judgment = st.radio(
            "How relevant is this opportunity?",
            FEEDBACK_JUDGMENT_ORDER,
            index=judgment_index,
            format_func=plain_label,
            horizontal=True,
            key=f"feedback_judgment_{row.candidate_id}",
        )
        lane = st.radio(
            "Best lane",
            OPPORTUNITY_LANE_ORDER,
            index=lane_index,
            format_func=plain_label,
            horizontal=True,
            key=f"feedback_lane_{row.candidate_id}",
        )
        reasons = st.multiselect(
            "Why?",
            REASON_TAGS,
            default=default_reasons,
            format_func=plain_label,
            key=f"feedback_reasons_{row.candidate_id}",
        )
        notes = st.text_area(
            "Optional private note",
            value="",
            placeholder="Leave blank to preserve any existing private note.",
            help="Existing private feedback notes are intentionally not displayed by the dashboard.",
            key=f"feedback_note_{row.candidate_id}",
        )
        confirmed = st.checkbox(
            "I confirm this feedback label.",
            key=f"feedback_confirm_{row.candidate_id}",
        )
        submitted = st.form_submit_button(
            "Save feedback",
            type="primary",
            key=f"feedback_submit_{row.candidate_id}",
        )

    if not submitted:
        return
    try:
        result = record_feedback(
            root,
            row.candidate_id,
            judgment=judgment,
            opportunity_lane=lane,
            reason_tags=reasons,
            notes=notes,
            confirmed=confirmed,
            expected_status=row.queue_status,
            expected_updated_at=row.candidate_updated_at,
            expected_feedback_revision=row.feedback_revision,
        )
    except ReviewActionError as exc:
        st.error(str(exc))
        return
    shared._set_review_flash(
        "success",
        f"Saved {plain_label(result.judgment)} feedback for {row.title}. Queue status was not changed.",
    )


def _render_queue_decision_form(
    root: Path,
    row: OpportunityView,
) -> None:
    st.subheader("2. Queue decision")
    st.caption(
        "This changes lifecycle state but never writes shortlist feedback. "
        "Accept & promote creates the ignored local Markdown capture used by formal scoring."
    )
    try:
        actions = available_queue_actions(row.queue_status)
    except ReviewActionError as exc:
        st.error(str(exc))
        return
    if not actions:
        st.info(
            f"{plain_label(row.queue_status)} is terminal; no queue decision is available."
        )
        return

    action = st.selectbox(
        "Decision",
        ("", *actions),
        format_func=lambda value: (
            ACTION_LABELS[value] if value else "Choose a decision"
        ),
        key=f"decision_action_{row.candidate_id}",
    )
    if not action:
        st.info("Choose a queue decision to reveal its confirmation form.")
        return
    duplicate_choices = ()
    if action == "duplicate":
        try:
            duplicate_choices = duplicate_target_choices(root, row.candidate_id)
        except ReviewActionError as exc:
            st.error(str(exc))
            return
        if not duplicate_choices:
            st.info("No other queue records are available as duplicate targets.")
            return

    with st.form(f"decision_form_{row.candidate_id}_{action}", clear_on_submit=False):
        duplicate_of = ""
        conflict_review = ""
        opportunity_type = ""
        if action == "accept_promote":
            st.warning(
                "Accept & promote is a consequential local action. It validates the record and creates "
                "a Markdown capture for downstream scoring; it does not tailor, contact, or apply."
            )
            conflict_options = ["", *PROMOTION_CONFLICT_OPTIONS]
            current_conflict = (
                row.conflict_review_status
                if row.conflict_review_status in PROMOTION_CONFLICT_OPTIONS
                else ""
            )
            conflict_review = st.selectbox(
                "Conflict review",
                conflict_options,
                index=conflict_options.index(current_conflict),
                format_func=lambda value: (
                    plain_label(value) if value else "Select a reviewed outcome"
                ),
                key=f"decision_conflict_{row.candidate_id}",
            )
            type_options = ["", *PROMOTION_OPPORTUNITY_TYPES]
            current_type = (
                row.opportunity_type
                if row.opportunity_type in PROMOTION_OPPORTUNITY_TYPES
                else ""
            )
            opportunity_type = st.selectbox(
                "Opportunity type",
                type_options,
                index=type_options.index(current_type),
                format_func=lambda value: value or "Select a scoring lane",
                key=f"decision_type_{row.candidate_id}",
            )
        elif action == "duplicate":
            choice_by_id = {choice.candidate_id: choice for choice in duplicate_choices}
            duplicate_of = st.selectbox(
                "This opportunity duplicates",
                ["", *choice_by_id],
                format_func=lambda value: (
                    choice_by_id[value].display_label
                    if value
                    else "Choose a duplicate target"
                ),
                key=f"decision_duplicate_target_{row.candidate_id}",
            )
            if duplicate_of:
                selected_choice = choice_by_id[duplicate_of]
                if selected_choice.hint:
                    st.caption(f"Duplicate hint: {selected_choice.hint}")

        reason = st.text_area(
            "Reason for this decision",
            placeholder=shared._decision_reason_placeholder(action),
            key=f"decision_reason_{row.candidate_id}_{action}",
        )
        confirmed = st.checkbox(
            f"I confirm: {ACTION_LABELS[action]} this opportunity.",
            key=f"decision_confirm_{row.candidate_id}_{action}",
        )
        submitted = st.form_submit_button(
            ACTION_LABELS[action],
            type="primary",
            key=f"decision_submit_{row.candidate_id}_{action}",
        )

    if not submitted:
        return
    try:
        result = apply_queue_action(
            root,
            row.candidate_id,
            action=action,
            reason=reason,
            confirmed=confirmed,
            expected_status=row.queue_status,
            expected_updated_at=row.candidate_updated_at,
            duplicate_of=duplicate_of,
            conflict_review_status=conflict_review,
            opportunity_type=opportunity_type,
        )
    except ReviewActionError as exc:
        st.error(str(exc))
        return
    detail = f" Saved to {result.output_path}." if result.output_path else ""
    shared._set_review_flash("success", f"{result.message}{detail}")
