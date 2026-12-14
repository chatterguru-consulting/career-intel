"""Focused Streamlit page for the local pursuit tracker."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from career_intel.calendar_export import follow_up_records, pursuits_to_ics
from career_intel.pursuits import (
    PURSUIT_OUTCOMES,
    PURSUIT_STAGE_FILTERS,
    PURSUIT_STAGES,
    PursuitError,
    PursuitRecord,
    PursuitStore,
    PursuitWorkspace,
    filter_and_sort_pursuits,
    load_pursuit_workspace,
    pursuit_is_overdue,
)


def render_pursuits_page(root: Path) -> None:
    """Render local pursuit creation and update controls without network access."""
    st.title("Pursuits")
    st.caption(
        "Track accepted opportunities from preparation through application, "
        "interviews, offer, and outcome."
    )
    st.info(
        "This page is local only. Tracking never submits an application, opens a "
        "browser, contacts an employer, sends email, or creates a calendar event. "
        "You can download a calendar file of follow-up dates to import yourself."
    )
    _render_flash()

    try:
        workspace = load_pursuit_workspace(root)
    except PursuitError as exc:
        st.error(str(exc))
        return

    _render_warnings(workspace)
    _render_start_pursuit(root, workspace)
    st.divider()
    _render_pursuit_list(root, workspace)


def _render_warnings(workspace: PursuitWorkspace) -> None:
    for warning in workspace.warnings:
        st.warning(f"{warning.record_name}: {warning.message}")


def _render_start_pursuit(root: Path, workspace: PursuitWorkspace) -> None:
    st.subheader("Start a pursuit")
    st.caption(
        "Only an opportunity already accepted and promoted from Review Inbox can "
        "start here. Its accepted state and duplicate identity are checked again "
        "when you save."
    )
    if not workspace.startable:
        st.info("No accepted opportunities are currently available to start.")
        return

    by_id = {choice.candidate_id: choice for choice in workspace.startable}
    selected_id = st.selectbox(
        "Accepted opportunity",
        list(by_id),
        format_func=lambda value: by_id[value].display_label,
        key="pursuit_start_candidate",
    )
    selected = by_id[selected_id]
    st.link_button("Open public source", selected.canonical_source_url)
    confirmed = st.checkbox(
        "I confirm that I want to start local pursuit tracking for this opportunity.",
        key=f"pursuit_start_confirm_{selected_id}",
    )
    submitted = st.button(
        "Start pursuit",
        type="primary",
        disabled=not confirmed,
        key=f"pursuit_start_submit_{selected_id}",
    )
    if not submitted:
        return
    try:
        record = PursuitStore(root).start(selected_id, confirmed=confirmed)
    except PursuitError as exc:
        st.error(str(exc))
        return
    _set_flash(
        "success",
        f"Started local pursuit tracking for {record.title} at Preparing.",
    )
    st.rerun()


def _render_pursuit_list(root: Path, workspace: PursuitWorkspace) -> None:
    st.subheader("Tracked pursuits")
    if not workspace.records:
        st.info("No pursuits have been started yet.")
        return

    stage_filter = st.selectbox(
        "Stage filter",
        PURSUIT_STAGE_FILTERS,
        format_func=_plain_label,
        key="pursuit_stage_filter",
    )
    try:
        rows = filter_and_sort_pursuits(
            workspace.records,
            stage_filter=stage_filter,
        )
    except PursuitError as exc:
        st.error(str(exc))
        return
    if not rows:
        st.info("No pursuits match this stage filter.")
        return

    st.caption(
        "Active pursuits are ordered by overdue due date, upcoming due date, then "
        "items without a due date. Company, title, and internal ID break ties."
    )
    st.dataframe(
        [
            {
                "Title": record.title,
                "Company": record.company,
                "Stage": _plain_label(record.stage),
                "Next action": record.next_action or "Not set",
                "Due": _due_label(record),
                "Source": record.canonical_source_url,
            }
            for record in rows
        ],
        hide_index=True,
        width="stretch",
        column_config={
            "Source": st.column_config.LinkColumn("Source", display_text="Open")
        },
    )

    _render_calendar_download(workspace)

    by_id = {record.candidate_id: record for record in rows}
    selection_key = f"pursuit_selected_{stage_filter}"
    if st.session_state.get(selection_key) not in by_id:
        st.session_state[selection_key] = next(iter(by_id))
    selected_id = st.selectbox(
        "Pursuit details",
        list(by_id),
        format_func=lambda value: by_id[value].display_label,
        key=selection_key,
    )
    _render_pursuit_detail(root, by_id[selected_id])


def _render_calendar_download(workspace: PursuitWorkspace) -> None:
    dated = follow_up_records(workspace.records)
    if not dated:
        st.caption(
            "Set a next-action due date on an active pursuit to download it as a "
            "calendar reminder."
        )
        return
    st.download_button(
        f"Download follow-up calendar ({len(dated)} date{'s' if len(dated) != 1 else ''}, .ics)",
        data=pursuits_to_ics(workspace.records).encode("utf-8"),
        file_name="career-intel-follow-ups.ics",
        mime="text/calendar",
        key="pursuit_calendar_download",
        help=(
            "Builds the file in your browser session only. Import it into your "
            "own calendar; each event has a 9:00 reminder on the due date."
        ),
    )


def _render_pursuit_detail(root: Path, record: PursuitRecord) -> None:
    st.subheader(_escape_markdown(record.title))
    st.caption(_escape_markdown(record.company))
    with st.container(horizontal=True):
        st.metric("Stage", _plain_label(record.stage), border=True)
        st.metric(
            "Outcome",
            _plain_label(record.outcome) if record.outcome else "Open",
            border=True,
        )
        st.metric("Next action due", _due_label(record), border=True)
    st.markdown("**Next action**")
    st.write(record.next_action or "No next action recorded.")
    st.link_button("Open public source", record.canonical_source_url)

    with st.expander("Technical details"):
        st.markdown(f"**Internal record ID:** `{record.candidate_id}`")
        st.markdown(f"**Stage changed:** `{record.stage_changed_at}`")
        st.markdown(f"**Last updated:** `{record.updated_at}`")

    if record.stage == "closed":
        st.info(
            "This pursuit is closed and read-only. Reopening and deletion are not "
            "part of this workflow."
        )
        return

    st.markdown("#### Update pursuit")
    with st.form(
        f"pursuit_update_form_{record.candidate_id}",
        clear_on_submit=False,
    ):
        stage = st.selectbox(
            "Stage",
            PURSUIT_STAGES,
            index=PURSUIT_STAGES.index(record.stage),
            format_func=_plain_label,
            key=f"pursuit_update_stage_{record.candidate_id}",
        )
        outcomes = ("", *PURSUIT_OUTCOMES)
        outcome = st.selectbox(
            "Closed outcome",
            outcomes,
            index=(outcomes.index(record.outcome) if record.outcome else 0),
            format_func=lambda value: _plain_label(value) if value else "Not closed",
            help=(
                "Leave blank for an active pursuit. Selecting Closed requires one "
                "of the listed outcomes."
            ),
            key=f"pursuit_update_outcome_{record.candidate_id}",
        )
        next_action = st.text_area(
            "Next action",
            value=record.next_action,
            max_chars=4000,
            placeholder="Example: Tailor résumé and prepare two radar leadership examples.",
            key=f"pursuit_update_action_{record.candidate_id}",
        )
        next_action_due = st.text_input(
            "Next-action due date (YYYY-MM-DD, optional)",
            value=record.next_action_due,
            key=f"pursuit_update_due_{record.candidate_id}",
        )
        confirmed = st.checkbox(
            "I confirm this local pursuit update.",
            key=f"pursuit_update_confirm_{record.candidate_id}",
        )
        submitted = st.form_submit_button(
            "Save pursuit update",
            type="primary",
            key=f"pursuit_update_submit_{record.candidate_id}",
        )
    if not submitted:
        return
    try:
        updated = PursuitStore(root).update(
            record.candidate_id,
            stage=stage,
            outcome=outcome,
            next_action=next_action,
            next_action_due=next_action_due,
            confirmed=confirmed,
            expected_updated_at=record.updated_at,
        )
    except PursuitError as exc:
        st.error(str(exc))
        return
    _set_flash(
        "success",
        f"Updated {updated.title} to {_plain_label(updated.stage)}.",
    )
    st.rerun()


def _due_label(record: PursuitRecord) -> str:
    if not record.next_action_due:
        return "Not set"
    if pursuit_is_overdue(record):
        return f"Overdue: {record.next_action_due}"
    return record.next_action_due


def _plain_label(value: str) -> str:
    return str(value or "").replace("_", " ").strip().title() or "Unknown"


def _render_flash() -> None:
    flash = st.session_state.pop("career_pursuit_flash", None)
    if not isinstance(flash, tuple) or len(flash) != 2:
        return
    severity, message = flash
    if severity == "success":
        st.success(message)
    elif severity == "warning":
        st.warning(message)
    else:
        st.info(message)


def _set_flash(severity: str, message: str) -> None:
    st.session_state["career_pursuit_flash"] = (severity, message)


def _escape_markdown(value: str) -> str:
    escaped = str(value or "")
    for character in ("\\", "`", "*", "_", "{", "}", "[", "]", "<", ">", "#"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped


__all__ = ["render_pursuits_page"]
