"""Opportunities page: filterable table, signals, pay transparency, explainer & saved searches."""

from __future__ import annotations

import re
from pathlib import Path

import streamlit as st

from career_intel.compensation import (
    CompensationAnalysis,
    format_annual_range,
    format_hourly_range,
)
from career_intel.dashboard import (
    OPPORTUNITY_SORTS,
    QUEUE_STATUS_ORDER,
    DashboardViewModel,
    OpportunityView,
    filter_opportunities,
    plain_label,
)
from career_intel.discovery import DiscoveryCandidate
from career_intel.discovery_relevance import REVIEW_BANDS
from career_intel.hosted_session import HostedSessionError, enforce_hosted_storage_quota
from career_intel.job_signals import FreshnessSignalReport, assess_posting_freshness
from career_intel.models import Opportunity
from career_intel.pay_transparency import (
    PayTransparencyEntry,
    evaluate_pay_transparency,
    summarize_pay_transparency,
)
from career_intel.ranking_explanation import (
    RankingExplanationError,
    apply_criteria_suggestion,
    explain_opportunity_ranking,
    suggest_criteria_adjustments,
)
from career_intel.saved_searches import (
    SavedSearch,
    SavedSearchError,
    SavedSearchStore,
    compute_new_since_last_visit,
    run_saved_search,
)
from career_intel.score import score_opportunity
from career_intel.ui import shared
from career_intel.workspace_config import workspace_scoring_config
from career_intel.workspace_profile import (
    WorkspaceProfile,
    WorkspaceProfileError,
    load_workspace_profile,
)

SORT_LABELS = {
    "relevance_desc": "Relevance: highest first",
    "relevance_asc": "Relevance: lowest first",
    "required_evidence_review": "Required evidence: fewest needing review",
    "annual_ceiling_evidence_desc": "Annual ceiling, then required evidence",
    "annual_ceiling_desc": "Annual ceiling: highest first",
    "annual_midpoint_desc": "Annual midpoint: highest first",
    "annual_floor_desc": "Annual floor: highest first",
    "hourly_ceiling_desc": "Hourly ceiling: highest first",
    "company_asc": "Company: A to Z",
    "title_asc": "Title: A to Z",
    "location_asc": "Location: A to Z",
    "queue_status_asc": "Review status",
}

FRESHNESS_LABELS = {
    "fresh": "Fresh",
    "watch": "Watch",
    "ghost_risk": "Ghost-job risk",
    "unknown": "Unknown freshness",
}

FEEDBACK_SIGNAL_LABELS = {
    "pay_too_strict": "Pay floor looks too strict for good matches",
    "pay_too_low": "Posted pay feels too low — raise floor/target",
    "location_acceptable": "This location / work model is acceptable",
    "wrong_location": "Avoid this location / commute pattern",
    "missing_skill_interest": "Add a skill / domain keyword from this role",
    "dealbreaker_hit": "Add a dealbreaker term from this role",
}


def _safe_load_profile(root: Path | None) -> WorkspaceProfile | None:
    if root is None:
        return None
    try:
        return load_workspace_profile(root)
    except (OSError, ValueError, WorkspaceProfileError):
        return None


def _row_to_candidate(row: OpportunityView) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id=row.candidate_id,
        company=row.company,
        title=row.title,
        location=row.location,
        work_model=row.work_model,
        compensation_text=row.compensation,
        canonical_source_url=row.source_url,
        source_name=row.source_name,
        opportunity_type=row.opportunity_type,
        public_content=row.public_preview,
        public_content_available=bool(row.public_preview),
        clearance_text=row.clearance,
    )


def _freshness_for_row(row: OpportunityView) -> FreshnessSignalReport:
    return assess_posting_freshness(
        title=row.title,
        company=row.company,
        text=row.public_preview,
        # updated_at moves with every queue action; discovered_at is when the
        # posting was first saved. source_updated_at is the provider's last
        # update, not the opening date, so it must not be passed as posted_at.
        first_seen_at=row.discovered_at,
        source_updated_at=row.source_updated_at,
    )


def _pay_entry_for_row(
    row: OpportunityView,
    profile: WorkspaceProfile | None,
) -> PayTransparencyEntry | None:
    if profile is None:
        return None
    analysis = CompensationAnalysis(
        status=row.compensation_status,
        source_field=row.compensation_source,
        source_text=row.compensation,
        annual_floor=row.annual_compensation_floor,
        annual_midpoint=row.annual_compensation_midpoint,
        annual_ceiling=row.annual_compensation_ceiling,
        hourly_floor=row.hourly_compensation_floor,
        hourly_midpoint=row.hourly_compensation_midpoint,
        hourly_ceiling=row.hourly_compensation_ceiling,
        has_bonus=row.compensation_has_bonus,
        has_equity=row.compensation_has_equity,
        warnings=row.compensation_warnings,
    )
    return evaluate_pay_transparency(
        analysis,
        profile.compensation,
        item_id=row.candidate_id,
        company=row.company,
        title=row.title,
        opportunity_type=row.opportunity_type,
    )


def _slugify_search_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    return slug[:60] or "saved_search"


def _check_hosted_write_quota(root: Path) -> bool:
    if not st.session_state.get("career_intel_hosted_mode"):
        return True
    ws_dir = st.session_state.get("career_intel_hosted_workspaces_dir")
    session_root = Path(str(ws_dir)).parent if ws_dir else root.parent
    try:
        enforce_hosted_storage_quota(session_root)
    except HostedSessionError as exc:
        st.warning(str(exc))
        return False
    return True


def _render_opportunities(model: DashboardViewModel, root: Path | None = None) -> None:
    st.title("Opportunities")
    st.caption(
        f"{model.opportunity_count} saved job{'s' if model.opportunity_count != 1 else ''}"
    )
    shared._render_notices(model.notices)
    if not model.opportunities:
        with st.container(border=True):
            st.subheader("No saved jobs yet")
            st.write(
                "Start by exploring curated employers in **Discover Companies**, "
                "previewing openings in **Find Jobs**, or pasting a posting link in **Add Official Job**."
            )
        return

    profile = _safe_load_profile(root)
    candidates = tuple(_row_to_candidate(row) for row in model.opportunities)
    freshness_by_id = {row.candidate_id: _freshness_for_row(row) for row in model.opportunities}
    pay_by_id: dict[str, PayTransparencyEntry] = {}
    if profile is not None:
        for row in model.opportunities:
            entry = _pay_entry_for_row(row, profile)
            if entry is not None:
                pay_by_id[row.candidate_id] = entry

    _render_signals_and_pay_overview(model.opportunities, freshness_by_id, pay_by_id)

    saved_search_ids_filter: set[str] | None = None
    new_only_ids: set[str] | None = None
    saved_store: SavedSearchStore | None = None
    existing_searches: tuple[SavedSearch, ...] | None = None
    if root is not None:
        (
            saved_search_ids_filter,
            new_only_ids,
            saved_store,
            existing_searches,
        ) = _render_saved_searches_bar(root, candidates)

    companies = sorted({row.company for row in model.opportunities}, key=str.casefold)
    statuses = [
        status
        for status in QUEUE_STATUS_ORDER
        if any(row.queue_status == status for row in model.opportunities)
    ]
    bands = [
        band
        for band in [*REVIEW_BANDS, "unavailable"]
        if any(row.relevance_band == band for row in model.opportunities)
    ]
    work_models = sorted(
        {row.work_model for row in model.opportunities}, key=str.casefold
    )
    lanes = sorted(
        {row.opportunity_lane for row in model.opportunities}, key=str.casefold
    )

    text_query = st.text_input(
        "Search",
        placeholder="Search title, company, location, skills, or posting text",
        key="opportunities_search",
        help="Every word must appear. For example: remote senior python",
    )
    first, second, third = st.columns(3)
    with first:
        selected_companies = st.multiselect("Company", companies)
        selected_statuses = st.multiselect(
            "Review status", statuses, format_func=plain_label
        )
    with second:
        selected_bands = st.multiselect(
            "Relevance band", bands, format_func=plain_label
        )
        selected_work_models = st.multiselect(
            "Work model", work_models, format_func=plain_label
        )
    with third:
        selected_lanes = st.multiselect(
            "Opportunity lane", lanes, format_func=plain_label
        )
        location_query = st.text_input("Location contains")

    if root is not None:
        _render_save_search_expander(
            root,
            store=saved_store,
            existing=existing_searches,
            text_query=text_query,
            selected_companies=selected_companies,
            selected_work_models=selected_work_models,
            location_query=location_query,
        )

    sort_by = st.selectbox(
        "Sort", OPPORTUNITY_SORTS, format_func=lambda value: SORT_LABELS[value]
    )
    shared._render_review_sort_guidance(sort_by)
    rows = filter_opportunities(
        model.opportunities,
        companies=selected_companies,
        queue_statuses=selected_statuses,
        relevance_bands=selected_bands,
        location_query=location_query,
        work_models=selected_work_models,
        opportunity_lanes=selected_lanes,
        sort_by=sort_by,
        text_query=text_query,
    )
    if saved_search_ids_filter is not None:
        rows = [row for row in rows if row.candidate_id in saved_search_ids_filter]
    if new_only_ids is not None:
        rows = [row for row in rows if row.candidate_id in new_only_ids]

    if not rows:
        st.info("No opportunities match the current search and filters.")
        return
    if len(rows) != model.opportunity_count:
        st.caption(f"Showing {len(rows)} of {model.opportunity_count} records.")
    if root is not None and saved_store is not None:
        candidate_by_id = {candidate.candidate_id: candidate for candidate in candidates}
        _render_mark_seen_control(
            root,
            saved_store,
            tuple(candidate_by_id[row.candidate_id] for row in rows),
        )

    table_rows = []
    for row in rows:
        base = shared._opportunity_table_row(row)
        fresh = freshness_by_id[row.candidate_id]
        base["Freshness"] = FRESHNESS_LABELS.get(fresh.freshness_band, fresh.freshness_band)
        if row.candidate_id in pay_by_id:
            base["Pay vs target"] = pay_by_id[row.candidate_id].badge
        table_rows.append(base)

    st.dataframe(
        table_rows,
        hide_index=True,
        width="stretch",
        column_config={
            "Source": st.column_config.LinkColumn("Source", display_text="Open")
        },
    )

    by_id = {row.candidate_id: row for row in rows}
    selected_id = st.selectbox(
        "Selected opportunity",
        [row.candidate_id for row in rows],
        format_func=lambda value: by_id[value].display_label,
    )
    _render_opportunity_detail(by_id[selected_id], root=root, profile=profile)


def _render_signals_and_pay_overview(
    opportunities: tuple[OpportunityView, ...] | list[OpportunityView],
    freshness_by_id: dict[str, FreshnessSignalReport],
    pay_by_id: dict[str, PayTransparencyEntry],
) -> None:
    ghost_count = sum(
        1 for report in freshness_by_id.values() if report.freshness_band == "ghost_risk"
    )
    watch_count = sum(
        1 for report in freshness_by_id.values() if report.freshness_band == "watch"
    )
    with st.container(horizontal=True):
        if pay_by_id:
            pay_summary = summarize_pay_transparency(tuple(pay_by_id.values()))
            st.metric(
                "Pay transparency",
                f"{pay_summary.transparency_rate_pct:.0f}% posted",
                border=True,
            )
            meets_or_floor = pay_summary.position_counts.get(
                "meets_target", 0
            ) + pay_summary.position_counts.get("above_floor", 0)
            st.metric("Meets target / floor", meets_or_floor, border=True)
        st.metric("Ghost-job risk flags", ghost_count, border=True)
        st.metric("Freshness watch", watch_count, border=True)


def _render_saved_searches_bar(
    root: Path,
    candidates: tuple[DiscoveryCandidate, ...],
) -> tuple[
    set[str] | None,
    set[str] | None,
    SavedSearchStore | None,
    tuple[SavedSearch, ...] | None,
]:
    """Render saved-search and new-since-visit controls.

    Returns (saved-search id filter, new-only id filter, store, searches). The
    store and searches are None when the saved-search files cannot be read, so
    callers never write over a file they could not parse.
    """
    try:
        store = SavedSearchStore(root)
        searches, search_warnings = store.load_saved_searches_with_warnings()
        visit_state = store.load_visit_state()
    except SavedSearchError as exc:
        st.warning(f"Saved searches are unavailable: {exc}")
        return None, None, None, None

    report = compute_new_since_last_visit(
        candidates,
        visit_state=visit_state,
        saved_searches=searches,
    )
    new_ids = set(report.new_item_ids)
    new_by_search = {entry.search_id: entry.new_matches for entry in report.by_saved_search}

    saved_filter_ids: set[str] | None = None
    only_new_ids: set[str] | None = None
    with st.container(border=True):
        top_left, top_mid = st.columns(2)
        with top_left:
            st.markdown(f"**New since last visit:** {report.new_count} of {report.total_count}")
            if report.last_visit_at:
                st.caption(f"Last checkpoint: {report.last_visit_at}")
            else:
                st.caption("No visit checkpoint saved yet — all postings are shown as new.")
            only_new = st.checkbox(
                "Show only new since last visit",
                value=False,
                key="opportunities_only_new_since_visit",
            )
            if only_new:
                only_new_ids = new_ids
        with top_mid:
            search_options = ("", *(s.search_id for s in searches))
            by_sid = {s.search_id: s for s in searches}
            chosen_sid = st.selectbox(
                "Apply saved search",
                search_options,
                format_func=lambda sid: (
                    "All saved jobs (no saved search)"
                    if not sid
                    else f"{by_sid[sid].name} ({new_by_search.get(sid, 0)} new)"
                ),
                key="opportunities_active_saved_search",
            )
            if chosen_sid and chosen_sid in by_sid:
                matched = run_saved_search(by_sid[chosen_sid], candidates)
                saved_filter_ids = {
                    item.candidate_id for item in matched if isinstance(item, DiscoveryCandidate)
                }

        for warn in (*search_warnings, *visit_state.warnings):
            st.warning(warn)

    return saved_filter_ids, only_new_ids, store, searches


def _render_mark_seen_control(
    root: Path,
    store: SavedSearchStore,
    visible: tuple[DiscoveryCandidate, ...],
) -> None:
    """Checkpoint only the postings shown under the current search and filters."""
    with st.container(horizontal=True):
        confirm_seen = st.checkbox(
            "Confirm updating visit checkpoint",
            key="opportunities_confirm_mark_seen",
        )
        if st.button(
            "Mark current list as seen",
            disabled=not confirm_seen,
            key="opportunities_mark_seen_btn",
            help=f"Marks the {len(visible)} posting(s) shown with the current filters.",
        ):
            if _check_hosted_write_quota(root):
                try:
                    ts = store.record_visit_checkpoint(items=visible, confirmed=True)
                except SavedSearchError as exc:
                    st.error(str(exc))
                else:
                    st.success(f"Visit checkpoint updated ({ts}).")
                    st.rerun()


def _render_save_search_expander(
    root: Path,
    *,
    store: SavedSearchStore | None,
    existing: tuple[SavedSearch, ...] | None,
    text_query: str,
    selected_companies: list[str],
    selected_work_models: list[str],
    location_query: str,
) -> None:
    with st.expander("Save or manage searches"):
        if store is None or existing is None:
            st.warning(
                "Saved searches cannot be read, so saving and deleting are disabled to "
                "avoid overwriting data/discovery/saved_searches.json. Fix or move that "
                "file, then reload."
            )
            return
        existing_by_id = {s.search_id: s for s in existing}
        with st.form("opportunities_save_search_form", clear_on_submit=False):
            name = st.text_input(
                "Saved search name",
                placeholder="e.g., Remote Senior Python Roles",
                key="opportunities_new_search_name",
            )
            posted_pay_only = st.checkbox(
                "Require posted pay range",
                value=False,
                key="opportunities_new_search_posted_pay",
            )
            overwrite = st.checkbox(
                "Overwrite an existing saved search with the same name",
                key="opportunities_new_search_overwrite",
            )
            confirm_save = st.checkbox(
                "I confirm saving this search to the workspace.",
                key="opportunities_new_search_confirm",
            )
            save_clicked = st.form_submit_button("Save search", type="primary")
        if save_clicked:
            clash = existing_by_id.get(_slugify_search_id(name)) if name.strip() else None
            if not name.strip():
                st.error("Enter a name for the saved search first.")
            elif not confirm_save:
                st.error("Explicit confirmation is required to save a saved search.")
            elif clash is not None and not overwrite:
                st.warning(
                    f"A saved search named '{clash.name}' already exists. Tick "
                    "'Overwrite an existing saved search with the same name' to "
                    "replace it, or choose a different name."
                )
            elif _check_hosted_write_quota(root):
                keywords = tuple(part for part in text_query.split() if part.strip())
                locations = (location_query.strip(),) if location_query.strip() else ()
                valid_models = tuple(
                    m for m in selected_work_models if m.lower() in {"remote", "hybrid", "onsite"}
                )
                try:
                    saved = store.save_saved_search(
                        SavedSearch(
                            search_id=_slugify_search_id(name),
                            name=name.strip(),
                            keywords=keywords,
                            companies=tuple(selected_companies),
                            work_models=valid_models,
                            locations=locations,
                            posted_pay_only=posted_pay_only,
                        ),
                        confirmed=True,
                    )
                except SavedSearchError as exc:
                    st.error(str(exc))
                else:
                    st.success(f"Saved search '{saved.name}'.")
                    st.rerun()

        if existing:
            st.divider()
            by_id = {s.search_id: s for s in existing}
            del_sid = st.selectbox(
                "Delete saved search",
                [s.search_id for s in existing],
                format_func=lambda sid: by_id[sid].name,
                key="opportunities_delete_search_select",
            )
            confirm_del = st.checkbox(
                "I confirm deleting the selected saved search.",
                key="opportunities_delete_search_confirm",
            )
            if st.button(
                "Delete search",
                disabled=not confirm_del,
                key="opportunities_delete_search_btn",
            ):
                if _check_hosted_write_quota(root):
                    try:
                        store.delete_saved_search(del_sid, confirmed=True)
                    except SavedSearchError as exc:
                        st.error(str(exc))
                    else:
                        st.success("Deleted saved search.")
                        st.rerun()


_PROFILE_NOT_LOADED = object()


def _render_opportunity_detail(
    row: OpportunityView,
    root: Path | None = None,
    *,
    profile: WorkspaceProfile | None | object = _PROFILE_NOT_LOADED,
) -> None:
    freshness = _freshness_for_row(row)
    if profile is _PROFILE_NOT_LOADED:
        profile = _safe_load_profile(root)
    pay_entry = _pay_entry_for_row(row, profile)

    with st.container(border=True):
        st.subheader(shared._escape_markdown(row.title))
        st.caption(
            shared._escape_markdown(
                f"{row.company} | {row.location} | {plain_label(row.work_model)}"
            )
        )
        with st.container(horizontal=True):
            st.metric(
                "Relevance",
                (
                    "Not available"
                    if row.relevance_score is None
                    else f"{row.relevance_score:.1f}"
                ),
                border=True,
            )
            st.metric("Review band", plain_label(row.relevance_band), border=True)
            st.metric("Queue status", plain_label(row.queue_status), border=True)
            st.metric("Opportunity lane", plain_label(row.opportunity_lane), border=True)
            st.metric(
                "Freshness",
                FRESHNESS_LABELS.get(freshness.freshness_band, freshness.freshness_band),
                border=True,
            )
            if pay_entry is not None:
                st.metric("Pay vs target", pay_entry.badge, border=True)

        if freshness.flags:
            flag_text = " | ".join(f"{flag.label}: {flag.reason}" for flag in freshness.flags)
            if freshness.freshness_band == "ghost_risk":
                st.warning(f"Ghost-job / freshness signals: {flag_text}")
            else:
                st.info(f"Freshness notes: {flag_text}")

        if row.source_url:
            st.link_button("Open public source", row.source_url)

    # One tab per topic keeps the detail short: the header already shows the
    # company, location, and work model, and each topic appears exactly once.
    summary, pay, requirements, ranking, posting, details = st.tabs(
        ["Summary", "Compensation", "Requirements", "Why ranked", "Posting", "Details"]
    )
    with summary:
        if row.assessment is not None:
            _render_opportunity_workbench(row)
        else:
            st.info("An assessment summary is not available for this record.")
        _render_freshness_detail(freshness)
    with pay:
        _render_compensation(row, pay_entry=pay_entry)
    with requirements:
        shared._render_qualification_evidence(
            available=row.qualification_analysis_available,
            required_count=row.qualification_required_count,
            preferred_count=row.qualification_preferred_count,
            unresolved_required_count=row.qualification_unresolved_required_count,
            requirements=row.qualification_requirements,
            warnings=row.qualification_warnings,
        )
    with ranking:
        _render_relevance_explanation(
            row, root=root, profile=profile, pay_shown=pay_entry is not None
        )
    with posting:
        st.text_area(
            "Public content preview", row.public_preview, height=320, disabled=True
        )
    with details:
        _render_technical_details(row)


def _render_freshness_detail(freshness: FreshnessSignalReport) -> None:
    st.markdown("#### Posting freshness & ghost-job checks")
    st.caption(
        f"Status: {FRESHNESS_LABELS.get(freshness.freshness_band, freshness.freshness_band)}"
        + (f" | Open age: {freshness.open_age_days} days" if freshness.open_age_days is not None else "")
        + (f" | Observations: {freshness.observation_count}" if freshness.observation_count else "")
    )
    if freshness.flags:
        for flag in freshness.flags:
            ev = f" ({'; '.join(flag.evidence)})" if flag.evidence else ""
            st.markdown(
                f"- **{_escape_workbench_text(flag.label)} ({flag.severity}):** "
                f"{_escape_workbench_text(flag.reason)}{_escape_workbench_text(ev)}"
            )
    else:
        st.info("No ghost-job or staleness flags triggered from available public metadata.")


def _render_compensation(
    row: OpportunityView,
    *,
    pay_entry: PayTransparencyEntry | None = None,
) -> None:
    if pay_entry is not None:
        st.markdown(f"**Pay transparency position:** {pay_entry.badge}")
        st.caption(_escape_workbench_text(pay_entry.summary))
    with st.container(horizontal=True):
        st.metric(
            "Annual range",
            format_annual_range(
                row.annual_compensation_floor,
                row.annual_compensation_ceiling,
            ),
            border=True,
        )
        st.metric(
            "Hourly range",
            format_hourly_range(
                row.hourly_compensation_floor,
                row.hourly_compensation_ceiling,
            ),
            border=True,
        )
        st.metric(
            "Additional pay",
            shared._additional_pay_label(
                row.compensation_has_bonus,
                row.compensation_has_equity,
            ),
            border=True,
        )
    st.caption(f"Raw posted text: {_escape_workbench_text(row.compensation)}")
    st.caption(
        "Annual midpoint: "
        f"{format_annual_range(row.annual_compensation_midpoint, row.annual_compensation_midpoint)}"
        " | Normalization source: "
        + (
            plain_label(row.compensation_source)
            if row.compensation_source
            else "No usable posted range"
        )
    )
    if row.compensation_warnings:
        st.warning("Compensation checks: " + "; ".join(row.compensation_warnings))


# Errors the preview re-score can raise from config loading or scoring input.
_PREVIEW_RESCORE_ERRORS = (OSError, ValueError, TypeError, KeyError)


def _render_relevance_explanation(
    row: OpportunityView,
    *,
    root: Path | None = None,
    profile: WorkspaceProfile | None = None,
    pay_shown: bool = False,
) -> None:
    scored = None
    if root is not None:
        explanation = None
        try:
            opp = Opportunity(
                source_path=root / f"{row.candidate_id}.md",
                title=row.title,
                company=row.company,
                location=row.location,
                remote_status=row.work_model,
                salary_range=row.compensation,
                clearance=row.clearance,
                opportunity_type=row.opportunity_type,
                text=row.public_preview,
            )
            scored = score_opportunity(opp, config=workspace_scoring_config(root))
            explanation = explain_opportunity_ranking(scored, profile=profile)
        except _PREVIEW_RESCORE_ERRORS as exc:
            scored = None
            st.caption(
                "The preview re-score could not run for this record "
                f"({type(exc).__name__}); discovery triage signals are shown below."
            )
        if explanation is not None:
            _render_preview_rescore(row, explanation, pay_shown=pay_shown)
            st.divider()

    if row.relevance_reasons:
        st.markdown("**Discovery triage signals**")
        for reason in row.relevance_reasons:
            st.markdown(f"- {shared._escape_markdown(reason)}")
    elif scored is None:
        st.info("A relevance explanation is not available for this record.")
    signals = [
        ("Matched domains", row.matched_domains),
        ("Seniority signals", row.matched_seniority),
        ("Location signals", row.location_signals),
        ("Cautions", row.caution_signals),
    ]
    signal_rows = [
        {"Signal group": label, "Signals": ", ".join(values)}
        for label, values in signals
        if values
    ]
    if signal_rows:
        st.dataframe(signal_rows, hide_index=True, width="stretch")

    if root is not None and profile is not None:
        _render_criteria_suggestion_box(root, profile, scored, row.candidate_id)


def _render_preview_rescore(row: OpportunityView, explanation, *, pay_shown: bool) -> None:
    """Show the rule-based re-score, labelled so it is not read as the Relevance score.

    The Relevance metric comes from discovery triage over the stored candidate,
    while this re-score sees only the public preview, so the two can differ.
    When the Pay vs target badge is shown, the re-score's pay view is left out
    so the screen never carries two pay verdicts.
    """
    dims = tuple(
        d for d in explanation.dimensions if not (pay_shown and d.dimension == "pay")
    )
    strengths = [d.summary for d in dims if d.stance == "strength"]
    tradeoffs = [d.summary for d in dims if d.stance == "tradeoff"]
    unknowns = [d.summary for d in dims if d.stance == "unknown"]
    tier = explanation.headline.partition(" (")[0]
    st.markdown(
        f"#### Preview-only re-score: {_escape_workbench_text(tier)} "
        f"({explanation.total_score:g}/100)"
    )
    relevance = (
        "not available" if row.relevance_score is None else f"{row.relevance_score:.1f}"
    )
    st.caption(
        "Rule-based re-score of the public preview text only. It is not the "
        f"Relevance score above ({relevance}), which comes from discovery triage, "
        "so the two numbers can differ."
        + (" Pay is judged by the Pay vs target badge." if pay_shown else "")
    )
    for heading, items in (
        ("Strengths", strengths),
        ("Tradeoffs", tradeoffs),
        ("Unknowns (scored neutrally)", unknowns),
    ):
        if items:
            st.markdown(f"**{heading}**")
            for item in items:
                st.markdown(f"- {_escape_workbench_text(item)}")


def _render_criteria_suggestion_box(
    root: Path,
    profile: WorkspaceProfile,
    scored,
    candidate_id: str,
) -> None:
    with st.expander("Suggest a criteria tweak from this role"):
        st.caption(
            "Feedback previews an exact single-field change to profile.yaml. "
            "Nothing changes until you explicitly confirm."
        )
        signal = st.selectbox(
            "What felt off about this ranking?",
            list(FEEDBACK_SIGNAL_LABELS.keys()),
            format_func=lambda key: FEEDBACK_SIGNAL_LABELS[key],
            key=f"criteria_signal_{candidate_id}",
        )
        custom_val: str | int | None = None
        if signal in {"missing_skill_interest", "dealbreaker_hit"}:
            custom_text = st.text_input(
                "Keyword or term to add",
                placeholder="e.g., distributed systems or heavy travel",
                key=f"criteria_custom_{candidate_id}",
            ).strip()
            custom_val = custom_text or None
        try:
            suggestions = suggest_criteria_adjustments(
                signal,
                profile=profile,
                scored=scored,
                custom_value=custom_val,
            )
        except RankingExplanationError as exc:
            st.info(str(exc))
            return
        if not suggestions:
            st.info("No profile tweak was suggested for the current selection.")
            return
        chosen_idx = st.selectbox(
            "Proposed change",
            list(range(len(suggestions))),
            format_func=lambda i: suggestions[i].summary,
            key=f"criteria_choice_{candidate_id}",
        )
        chosen = suggestions[chosen_idx]
        st.markdown(f"**Field:** `{chosen.field_path}`")
        st.markdown(f"**Before:** `{chosen.before_value}` → **After:** `{chosen.after_value}`")
        st.caption(chosen.rationale)
        confirm_apply = st.checkbox(
            "I confirm updating my workspace profile with this change.",
            key=f"criteria_confirm_{candidate_id}",
        )
        if st.button(
            "Apply criteria change",
            disabled=not confirm_apply,
            key=f"criteria_apply_{candidate_id}",
        ):
            if _check_hosted_write_quota(root):
                try:
                    apply_criteria_suggestion(root, chosen, confirmed=True)
                except (RankingExplanationError, WorkspaceProfileError) as exc:
                    st.error(str(exc))
                else:
                    st.success(f"Updated `{chosen.field_path}` in workspace profile.")
                    st.rerun()


def _render_technical_details(row: OpportunityView) -> None:
    st.markdown(f"**Internal record ID:** `{row.candidate_id}`")
    st.markdown(f"**Source:** {shared._escape_markdown(row.source_name)}")
    st.markdown(
        f"**Opportunity type:** {shared._escape_markdown(row.opportunity_type)}"
    )
    st.markdown(
        f"**Conflict review:** {shared._escape_markdown(plain_label(row.conflict_review_status))}"
    )
    st.markdown(
        "**Compensation status:** "
        + shared._escape_markdown(plain_label(row.compensation_status))
    )
    st.markdown(
        "**Compensation source field:** "
        + (
            f"`{shared._escape_markdown(row.compensation_source)}`"
            if row.compensation_source
            else "Not available"
        )
    )
    st.markdown(f"**Clearance:** {shared._escape_markdown(row.clearance)}")


def _escape_workbench_text(value: str) -> str:
    return shared._escape_markdown(value).replace("$", r"\$")


def _render_opportunity_workbench(row: OpportunityView) -> None:
    """Render facts only; selection deliberately invokes no workflow action."""
    assessment = row.assessment
    if assessment is None:
        return
    st.markdown("#### Why it matches")
    if assessment.strongest_capabilities:
        for item in assessment.strongest_capabilities:
            st.markdown(f"- {_escape_workbench_text(item)}")
    else:
        st.info("No direct public-safe evidence is established yet.")
    st.caption(_escape_workbench_text(assessment.seniority_fit))
    st.markdown("#### Compensation")
    st.markdown(_escape_workbench_text(assessment.compensation))
    st.caption(_escape_workbench_text(assessment.compensation_position))
    st.markdown("#### Requirements / evidence")
    req_cov = assessment.required_coverage
    pref_cov = assessment.preferred_coverage
    if assessment.requirements:
        st.caption(
            _escape_workbench_text(
                f"Required ({req_cov.total}): {req_cov.direct} direct, "
                f"{req_cov.adjacent} adjacent, {req_cov.verify} verify | "
                f"Preferred ({pref_cov.total}): {pref_cov.direct} direct, "
                f"{pref_cov.adjacent} adjacent, {pref_cov.verify} verify"
            )
        )
        for item in assessment.requirements:
            anchor_suffix = (
                f" ({'; '.join(item.evidence_anchors)})"
                if item.evidence_anchors
                else ""
            )
            st.markdown(
                f"- **{_escape_workbench_text(item.requirement_type.title())} — "
                f"{_escape_workbench_text(item.evidence_label)}:** "
                f"{_escape_workbench_text(item.statement)}"
                f"{_escape_workbench_text(anchor_suffix)}"
            )
    else:
        st.info("No explicit required or preferred requirements were extracted from public text.")
    st.caption(_escape_workbench_text(assessment.location_work_model))
    st.caption(_escape_workbench_text(assessment.clearance_leverage))
    st.caption(_escape_workbench_text(assessment.listing_confidence))
    st.markdown("#### Next human action")
    for question in assessment.questions or ("Verify public details before using the existing Review Inbox actions.",):
        st.markdown(f"- {_escape_workbench_text(question)}")
