"""Existing Streamlit page rendering extracted from the app shared."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import streamlit as st

from career_intel.compensation import format_annual_range, format_hourly_range
from career_intel.dashboard import (
    plain_label,
)
from career_intel.discovery_preview import (
    DEFAULT_PREVIEW_MAX_RESULTS,
    MAX_PREVIEW_RESULTS,
    DiscoveryCandidatePreview,
    DiscoveryPreviewError,
    DiscoveryPreviewResult,
    DiscoveryProgressView,
    load_cached_discovery_preview,
    load_discovery_source_options,
    run_discovery_preview,
)
from career_intel.discovery_preview_save import (
    DiscoveryPreviewSaveError,
    DiscoveryPreviewSaveResult,
    save_discovery_preview_candidates,
)
from career_intel.discovery_relevance import REVIEW_BANDS
from career_intel.discovery_workspace import (
    DISCOVERY_GEOGRAPHY_VIEWS,
    DISCOVERY_WORKSPACE_SORTS,
    filter_discovery_candidate_previews,
    geography_view_labels,
)
from career_intel.hosted_session import (
    HostedSessionError,
    check_hosted_network_rate_limit,
)
from career_intel.official_job_intake import (
    OfficialJobIntake,
    OfficialJobIntakeError,
    preview_official_job,
)
from career_intel.ui import shared
from career_intel.workspace_profile import WorkspaceProfileError, load_workspace_profile

DISCOVERY_GEOGRAPHY_LABELS = geography_view_labels()
DISCOVERY_WORKSPACE_SORT_LABELS = {
    "fit_desc": "Best fit",
    "annual_ceiling_desc": "Highest annual pay",
    "annual_ceiling_evidence_desc": "Highest pay + fewer evidence gaps",
    "required_evidence_review": "Fewest required-evidence gaps",
}


def _render_find_jobs(root: Path) -> None:
    st.title("Find Jobs")
    st.caption(
        "Preview local or remote openings from approved public job boards. "
        "Saved results load offline; nothing runs a live check or enters Review Inbox "
        "until you confirm (see Help for full guardrails)."
    )
    try:
        sources = load_discovery_source_options(root)
    except DiscoveryPreviewError as exc:
        st.error(str(exc))
        return
    if not sources:
        st.info("No automation-ready public sources are available.")
        return

    company_options = [source.company for source in sources]
    with st.expander("Advanced scan settings"):
        selected_companies = st.multiselect(
            "Companies to search",
            company_options,
            default=company_options,
            help=(
                "Only sources that pass the repository's existing automation-ready "
                "policy appear here."
            ),
        )
        left, right = st.columns(2)
        with left:
            max_results = st.number_input(
                "Maximum jobs per company",
                min_value=1,
                max_value=MAX_PREVIEW_RESULTS,
                value=DEFAULT_PREVIEW_MAX_RESULTS,
                step=1,
                help=(
                    "A lower limit makes the preview faster but may produce partial "
                    "source coverage."
                ),
            )
        with right:
            timeout_seconds = st.number_input(
                "Request timeout per provider call (seconds)",
                min_value=1,
                max_value=60,
                value=15,
                step=1,
            )
        st.markdown("**Approved public sources**")
        st.dataframe(
            [
                {
                    "Company": source.company,
                    "Provider": source.provider,
                    "Scan order": plain_label(source.priority),
                }
                for source in sources
            ],
            hide_index=True,
            width="stretch",
        )
        st.caption(
            "Scan order is deterministic. It is not an employer-quality, pay, "
            "culture, or opportunity recommendation."
        )
    st.caption(
        f"Ready to search {len(selected_companies)} of {len(company_options)} "
        "approved company sources, with up to four independent sources checked at once."
    )
    confirmed = st.checkbox(
        "I understand this search will contact the selected approved public job sources.",
    )
    submitted = st.button(
        "Refresh public jobs",
        type="primary",
        disabled=not confirmed or not selected_companies,
    )

    if submitted:
        try:
            check_hosted_network_rate_limit(st.session_state)
        except HostedSessionError as exc:
            st.warning(str(exc))
            return
        st.session_state.pop("career_discovery_save_result", None)
        progress_bar = st.progress(0, text="Starting approved public-source preview...")
        progress_status = st.empty()

        def show_progress(event: DiscoveryProgressView) -> None:
            fraction = event.completed / event.total if event.total else 1.0
            progress_bar.progress(
                fraction,
                text=f"Checked {event.completed} of {event.total}: {event.company}",
            )
            progress_status.caption(
                f"{event.company} | {event.provider} | {plain_label(event.status)}"
            )

        try:
            result = run_discovery_preview(
                root,
                selected_companies,
                max_results=int(max_results),
                timeout_seconds=float(timeout_seconds),
                confirmed=confirmed,
                progress_callback=show_progress,
            )
        except DiscoveryPreviewError as exc:
            progress_bar.empty()
            progress_status.empty()
            st.error(str(exc))
        else:
            progress_bar.progress(1.0, text="Preview complete")
            progress_status.empty()
            st.session_state["career_discovery_preview"] = result

    result = st.session_state.get("career_discovery_preview")
    if not isinstance(result, DiscoveryPreviewResult):
        try:
            cached_result = load_cached_discovery_preview(
                root,
                company_options,
                max_results=DEFAULT_PREVIEW_MAX_RESULTS,
            )
        except DiscoveryPreviewError as exc:
            st.caption(f"Local last-good results are unavailable: {exc}")
        else:
            if cached_result is not None:
                result = cached_result
                st.session_state["career_discovery_preview"] = cached_result
    if not isinstance(result, DiscoveryPreviewResult):
        st.caption(
            "No last-good preview is available yet. Confirm a refresh to contact "
            "the selected approved public sources."
        )
        return
    _render_discovery_preview_result(root, result)


def _render_add_official_job(root: Path) -> None:
    st.title("Add Official Job")
    st.caption("Preview one employer or official ATS posting that you found elsewhere.")
    st.info(
        "This form never opens, fetches, or scrapes the URL. Paste only public job-posting "
        "text; the preview stays in this browser session until you separately confirm a save."
    )

    with st.form("official_job_intake_form", clear_on_submit=False):
        official_job_url = st.text_input(
            "Official job URL",
            placeholder="https://careers.example.com/jobs/example-requisition",
            help=(
                "Use the employer or official ATS job-specific HTTPS page. "
                "LinkedIn and other aggregator links are rejected."
            ),
        )
        company = st.text_input("Company")
        title = st.text_input("Job title")
        left, right = st.columns(2)
        with left:
            location = st.text_input(
                "Public location (optional)",
                placeholder="City, State",
            )
        with right:
            compensation = st.text_input(
                "Public compensation (optional)",
                placeholder="$190,000 - $250,000 plus equity",
            )
        public_content = st.text_area(
            "Pasted public job text",
            height=320,
            help=(
                "Paste the public description and qualifications. Do not paste recruiter "
                "messages, private notes, internal material, CUI, export-controlled data, "
                "classified information, or non-public customer information."
            ),
        )
        confirmed_public = st.checkbox(
            "I confirm that this is an official public job URL and the pasted text is public."
        )
        # A checkbox inside st.form does not rerun the page until submit, so a
        # submit button disabled on it could never become enabled in a browser.
        # The confirmation is enforced when the form is submitted instead.
        submitted = st.form_submit_button("Preview official job", type="primary")

    if submitted:
        st.session_state.pop("career_official_job_preview", None)
        st.session_state.pop("career_discovery_save_result", None)
        try:
            result = preview_official_job(
                root,
                OfficialJobIntake(
                    official_job_url=official_job_url,
                    company=company,
                    title=title,
                    public_content=public_content,
                    location=location,
                    compensation_text=compensation,
                ),
                confirmed_public=confirmed_public,
            )
        except OfficialJobIntakeError as exc:
            st.error(str(exc))
        else:
            st.session_state["career_official_job_preview"] = result

    result = st.session_state.get("career_official_job_preview")
    if not isinstance(result, DiscoveryPreviewResult):
        st.caption("No official-job preview has run in this browser session yet.")
        return
    _render_discovery_preview_result(root, result)


def _render_discovery_preview_result(
    root: Path, result: DiscoveryPreviewResult
) -> None:
    st.divider()
    st.subheader("Latest results")
    if result.preview_kind == "manual_official_url":
        st.caption(
            f"Generated {result.generated_at} | Preview only | No network request"
        )
        st.warning(
            "This pasted official job has not been saved to the Review Inbox. "
            "Refreshing or closing the browser can discard this preview."
        )
    elif result.preview_kind == "approved_source_cache":
        st.caption(
            f"Local last-good preview | {result.cached_source_count} cached source(s) "
            "| No network request"
        )
        st.warning(
            "Cached jobs may have changed or closed since retrieval. Refresh before "
            "acting on them; they have not been saved to the Review Inbox."
        )
    else:
        st.caption(
            f"Generated {result.generated_at} | Preview only | Up to {result.max_results} jobs per company "
            f"| {result.timeout_seconds:g}-second request timeout"
        )
        if result.cached_source_count:
            st.warning(
                f"{result.cached_source_count} source(s) use last-good results because "
                "their live refresh failed. Cached jobs may be stale and are not evidence "
                "that a posting remains open."
            )
        else:
            st.warning(
                "Potential new jobs are stored only as a local last-good preview. "
                "They have not been saved to the Review Inbox."
            )
    source_states = [_source_health_state(source) for source in result.sources]
    if result.preview_kind == "manual_official_url":
        metrics = [
            ("Jobs found", len(result.candidates)),
            ("Potential new", result.potential_new_count),
            ("Already known", result.already_known_count),
            ("Network requests", "None"),
        ]
    elif result.preview_kind == "approved_source_cache":
        metrics = [
            ("Jobs cached", result.normalized_count),
            ("Potential new", result.potential_new_count),
            ("Cached sources", result.cached_source_count),
            ("Network requests", "None"),
        ]
    else:
        metrics = [
            ("Jobs fetched", result.fetched_count),
            ("Potential new", result.potential_new_count),
            ("Sources successful", source_states.count("success")),
            (
                "Source issues",
                source_states.count("partial")
                + source_states.count("failed")
                + source_states.count("cached"),
            ),
        ]
    with st.container(horizontal=True):
        for label, value in metrics:
            st.metric(label, value, border=True)

    _render_discovery_opportunity_workspace(root, result)
    if result.sources or result.analysis_notices:
        _render_source_diagnostics(result)


def _render_discovery_opportunity_workspace(
    root: Path,
    result: DiscoveryPreviewResult,
) -> None:
    st.subheader("Opportunities")
    if result.preview_kind == "manual_official_url":
        st.caption(
            "The pasted job uses the existing fit model. Listing confidence remains a separate "
            "evidence check; a manually supplied URL is not treated as an adapter-verified live "
            "posting and does not predict an interview or offer."
        )
    else:
        st.caption(
            "Potential-new jobs are ranked by the existing fit model. Listing confidence is "
            "a separate check of official-source, identity, date, and posting-language evidence; "
            "it does not predict an interview or offer."
        )
    if not result.candidates:
        st.info("The selected sources returned no normalized public opportunities.")
        return

    disposition = st.radio(
        "Show",
        ("potential_new", "already_known", "all"),
        horizontal=True,
        format_func=lambda value: {
            "potential_new": "Potential new",
            "already_known": "Already known",
            "all": "All fetched",
        }[value],
        key=f"preview_disposition_{result.result_id}",
    )

    active_geography = None
    region_label = ""
    try:
        profile = load_workspace_profile(root)
        geo = profile.geography
        region_label = geo.region_label
        has_configured_geo = bool(
            geo.home_zones
            or geo.nearby_zones
            or geo.moderate_zones
            or geo.long_zones
            or geo.target_states
            or geo.remote_preference == "remote_only"
        )
        if profile.source_kind != "neutral_default" and has_configured_geo:
            active_geography = geo
    except WorkspaceProfileError:
        active_geography = None

    geo_labels = geography_view_labels(region_label)
    first, second, third, fourth = st.columns(4)
    if result.preview_kind == "manual_official_url":
        default_geography = "all"
    elif active_geography is None:
        # Without a configured region every on-site job is "unclear", so show those.
        default_geography = "local_remote_unclear"
    else:
        default_geography = "local_remote"
    with first:
        geography_view = st.selectbox(
            "Location",
            DISCOVERY_GEOGRAPHY_VIEWS,
            index=DISCOVERY_GEOGRAPHY_VIEWS.index(default_geography),
            format_func=lambda value: geo_labels[value],
            key=f"preview_geography_{result.result_id}",
            help=(
                "The default keeps explicit remote jobs and local jobs matching "
                "your active workspace profile. Unclear and clearly distant "
                "on-site/hybrid locations stay hidden. Until you set a region, "
                "unclear locations are shown too."
            ),
        )
    with second:
        preview_sort = st.selectbox(
            "Quick view",
            DISCOVERY_WORKSPACE_SORTS,
            format_func=lambda value: DISCOVERY_WORKSPACE_SORT_LABELS[value],
            key=f"preview_sort_{result.result_id}",
        )
    with third:
        minimum_annual_ceiling = st.number_input(
            "Minimum annual ceiling ($)",
            min_value=0,
            max_value=1_000_000,
            value=0,
            step=10_000,
            key=f"preview_minimum_pay_{result.result_id}",
            help=(
                "Zero means no minimum. A positive minimum excludes jobs with "
                "unknown annual pay; hourly pay is never annualized."
            ),
        )
    with fourth:
        known_annual_pay_only = st.checkbox(
            "Known annual pay only",
            value=False,
            key=f"preview_known_pay_{result.result_id}",
            help="Unknown annual pay remains unknown rather than being treated as zero.",
        )

    available_fit_bands = tuple(
        band
        for band in (*REVIEW_BANDS, "unavailable")
        if any(candidate.fit_band == band for candidate in result.candidates)
    )
    filter_left, filter_middle, filter_right = st.columns(3)
    with filter_left:
        text_query = st.text_input(
            "Title, company, or skill contains",
            key=f"preview_text_filter_{result.result_id}",
        )
    with filter_middle:
        fit_bands = st.multiselect(
            "Fit bands",
            available_fit_bands,
            default=available_fit_bands,
            format_func=plain_label,
            key=f"preview_fit_bands_{result.result_id}",
        )
    with filter_right:
        gap_filter = st.selectbox(
            "Maximum required items needing review",
            ("any", "0", "1", "2", "3", "5", "10"),
            format_func=lambda value: (
                "Any / unknown"
                if value == "any"
                else f"{value} or fewer (known analysis only)"
            ),
            key=f"preview_gap_filter_{result.result_id}",
            help=(
                "When set, jobs with unavailable analysis or no extracted required "
                "statements are excluded rather than treated as zero gaps."
            ),
        )

    dispositions = {
        "potential_new": ("potential_new",),
        "already_known": ("already_known",),
        "all": None,
    }[disposition]
    rows = filter_discovery_candidate_previews(
        result.candidates,
        geography_view=geography_view,
        geography=active_geography,
        dispositions=dispositions,
        minimum_annual_ceiling=(
            float(minimum_annual_ceiling) if minimum_annual_ceiling else None
        ),
        known_annual_pay_only=known_annual_pay_only,
        fit_bands=fit_bands,
        maximum_unresolved_required=(None if gap_filter == "any" else int(gap_filter)),
        text_query=text_query,
        sort_by=preview_sort,
    )
    shared._render_review_sort_guidance(preview_sort)
    matching_disposition_count = sum(
        dispositions is None or candidate.disposition in dispositions
        for candidate in result.candidates
    )
    st.caption(
        f"Showing {len(rows)} of {matching_disposition_count} "
        f"{plain_label(disposition).lower()} jobs after filters. "
        "Use All locations to review relocation or clearly distant roles."
    )
    if not rows:
        st.info(
            "No jobs match the current filters. Broaden the location view, lower "
            "the salary threshold, or include more fit bands."
        )
        return

    st.dataframe(
        [
            {
                "Title": row.title,
                "Company": row.company,
                "Location": row.location,
                "Work model": plain_label(row.work_model),
                "Annual pay": format_annual_range(
                    row.annual_compensation_floor,
                    row.annual_compensation_ceiling,
                ),
                "Fit": _preview_fit_label(row),
                "Required review": _required_review_label(row),
                "Listing": plain_label(row.listing_confidence),
                "Source": row.source_url,
            }
            for row in rows
        ],
        hide_index=True,
        width="stretch",
        column_config={
            "Source": st.column_config.LinkColumn("Source", display_text="Open")
        },
    )
    by_id = {row.candidate_id: row for row in rows}
    candidate_key = f"preview_candidate_{result.result_id}_{disposition}"
    if st.session_state.get(candidate_key) not in by_id:
        st.session_state[candidate_key] = next(iter(by_id))
    selected_id = st.selectbox(
        "Opportunity details",
        list(by_id),
        format_func=lambda value: by_id[value].display_label,
        key=candidate_key,
    )
    _render_discovery_candidate_detail(
        by_id[selected_id],
        result_id=result.result_id,
    )
    _render_preview_save(
        root,
        result,
        visible_candidate_ids=tuple(by_id),
    )


def _render_discovery_candidate_detail(
    row: DiscoveryCandidatePreview,
    *,
    result_id: str,
) -> None:
    with st.container(border=True):
        st.subheader(shared._escape_markdown(row.title))
        st.caption(
            shared._escape_markdown(
                f"{row.company} | {row.location} | {plain_label(row.work_model)}"
            )
        )
        with st.container(horizontal=True):
            st.metric(
                "Fit review priority",
                (
                    "Not available"
                    if row.fit_score is None
                    else f"{plain_label(row.fit_band)} ({row.fit_score:.1f})"
                ),
                border=True,
            )
            st.metric(
                "Listing confidence",
                plain_label(row.listing_confidence),
                border=True,
            )
            st.metric(
                "Public source date",
                _listing_source_date_label(row),
                border=True,
            )
        st.markdown("**Posted compensation**")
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
    st.caption(f"Raw posted text: {row.compensation}")
    st.caption(
        "Normalization source: "
        + (
            plain_label(row.compensation_source)
            if row.compensation_source
            else "No usable posted range"
        )
    )
    if row.compensation_warnings:
        st.warning("Compensation checks: " + "; ".join(row.compensation_warnings))
    shared._render_qualification_evidence(
        available=row.qualification_analysis_available,
        required_count=row.qualification_required_count,
        preferred_count=row.qualification_preferred_count,
        unresolved_required_count=row.qualification_unresolved_required_count,
        requirements=row.qualification_requirements,
        warnings=row.qualification_warnings,
    )
    if row.fit_reasons:
        st.markdown("**Why it fits**")
        for reason in row.fit_reasons[:4]:
            st.markdown(f"- {shared._escape_markdown(reason)}")
    if row.listing_evidence:
        st.markdown("**Listing evidence**")
        for evidence in row.listing_evidence:
            st.markdown(f"- {shared._escape_markdown(evidence)}")
    if row.listing_warnings:
        st.warning("Listing checks: " + "; ".join(row.listing_warnings))
    if row.source_url:
        st.link_button("Open public source", row.source_url)
    st.text_area(
        "Public content preview",
        row.public_preview,
        height=240,
        disabled=True,
        key=f"preview_content_{result_id}_{row.candidate_id}",
    )
    with st.expander("Technical details"):
        st.markdown(f"**Internal preview ID:** `{row.candidate_id}`")
        st.markdown(
            f"**Preview disposition:** {shared._escape_markdown(plain_label(row.disposition))}"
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
        if row.listing_warning_codes:
            st.markdown(
                "**Listing warning codes:** "
                + ", ".join(
                    f"`{shared._escape_markdown(value)}`"
                    for value in row.listing_warning_codes
                )
            )


def _render_source_diagnostics(result: DiscoveryPreviewResult) -> None:
    st.divider()
    st.subheader("Source diagnostics" if result.sources else "Analysis details")
    if result.sources:
        st.caption(
            "Success means complete coverage for this bounded preview. Partial means "
            "the source responded but hit a cap or other coverage limit; it is not a "
            "failed pull. Cached means a local last-good result is shown and may be "
            "stale. Failed means the source could not return usable live or cached results."
        )
        st.dataframe(
            [
                {
                    "State": plain_label(_source_health_state(source)),
                    "Company": source.company,
                    "Provider": source.provider,
                    "Fetched": source.fetched_count,
                    "Potential new": source.potential_new_count,
                    "Already known": source.already_known_count,
                    "Note": _source_health_note(source),
                }
                for source in result.sources
            ],
            hide_index=True,
            width="stretch",
        )
        partial_count = sum(
            _source_health_state(source) == "partial" for source in result.sources
        )
        failed_count = sum(
            _source_health_state(source) == "failed" for source in result.sources
        )
        cached_count = sum(
            _source_health_state(source) == "cached" for source in result.sources
        )
        if partial_count:
            st.info(
                f"{partial_count} source(s) returned partial coverage. Missing jobs "
                "from this run must not be interpreted as closed."
            )
        if failed_count:
            st.warning(
                f"{failed_count} source(s) failed. Other source results remain usable."
            )
        if cached_count:
            st.warning(
                f"{cached_count} source(s) show last-good local results. Refresh errors "
                "remain visible, and cached absence never implies a job closed."
            )
        for source in result.sources:
            if source.warnings or source.error:
                with st.expander(
                    f"{source.company}: "
                    f"{plain_label(_source_health_state(source))} details"
                ):
                    for warning in source.warnings:
                        st.warning(warning)
                    if source.error:
                        st.error(source.error)
    if result.analysis_notices:
        with st.expander("Fit, pay, listing, and qualification analysis notices"):
            for notice in result.analysis_notices:
                st.warning(notice)


def _source_health_state(source) -> str:
    if source.cache_used:
        return "cached"
    status = str(source.status or "").strip().casefold()
    if source.error or status in {"failed", "failure", "error"}:
        return "failed"
    if source.coverage_complete:
        return "success"
    return "partial"


def _source_health_note(source) -> str:
    state = _source_health_state(source)
    if state == "success":
        return "Complete bounded preview"
    if state == "partial":
        return f"Partial: {source.coverage_reason}"
    if state == "cached":
        stamp = f" from {source.cached_at}" if source.cached_at else ""
        return f"Last-good local result{stamp}; not live-open evidence"
    return source.error or "Source scan failed"


def _preview_fit_label(row: DiscoveryCandidatePreview) -> str:
    if row.fit_score is None:
        return "Unknown"
    return f"{plain_label(row.fit_band)} ({row.fit_score:.0f})"


def _required_review_label(row: DiscoveryCandidatePreview) -> str:
    if (
        not row.qualification_analysis_available
        or row.qualification_required_count <= 0
    ):
        return "Unknown"
    return (
        f"{row.qualification_unresolved_required_count} of "
        f"{row.qualification_required_count}"
    )


def _render_preview_save(
    root: Path,
    result: DiscoveryPreviewResult,
    *,
    visible_candidate_ids: Iterable[str] | None = None,
) -> None:
    st.subheader("Save selected jobs to Review Inbox")
    visible = (
        None
        if visible_candidate_ids is None
        else frozenset(str(value) for value in visible_candidate_ids)
    )
    potential = tuple(
        row
        for row in result.candidates
        if row.disposition == "potential_new"
        and (visible is None or row.candidate_id in visible)
    )
    latest = st.session_state.get("career_discovery_save_result")
    if (
        isinstance(latest, DiscoveryPreviewSaveResult)
        and latest.preview_result_id == result.result_id
    ):
        if latest.failed_count:
            st.warning(
                f"Saved {latest.saved_count}; skipped {latest.skipped_count}; "
                f"failed {latest.failed_count}. Review the results below."
            )
        else:
            st.success(
                f"Saved {latest.saved_count} job(s) to the Review Inbox; "
                f"skipped {latest.skipped_count} already-known job(s)."
            )
        st.dataframe(
            [
                {
                    "Result": plain_label(item.status),
                    "Title": item.title,
                    "Company": item.company,
                    "Message": item.message,
                }
                for item in latest.items
            ],
            hide_index=True,
            width="stretch",
        )
    if not potential:
        st.info("This preview contains no potential-new jobs to save.")
        return

    by_id = {row.candidate_id: row for row in potential}
    selection_key = f"preview_save_selection_{result.result_id}"
    if selection_key not in st.session_state:
        st.session_state[selection_key] = []
    else:
        st.session_state[selection_key] = [
            candidate_id
            for candidate_id in st.session_state[selection_key]
            if candidate_id in by_id
        ]
    st.caption(
        "Nothing is selected automatically. Saving uses the exact completed preview already in memory; "
        "it does not contact the job sources again."
    )
    with st.container(horizontal=True):
        if st.button(
            "Select all visible potential-new jobs",
            key=f"preview_select_all_{result.result_id}",
        ):
            st.session_state[selection_key] = list(by_id)
        if st.button("Clear selection", key=f"preview_clear_all_{result.result_id}"):
            st.session_state[selection_key] = []
    selected_ids = st.multiselect(
        "Jobs to save",
        list(by_id),
        format_func=lambda value: by_id[value].display_label,
        key=selection_key,
        help="Inspect public details below, then select only the jobs you want in the Review Inbox.",
    )
    confirmation_key = f"preview_save_confirm_{result.result_id}"
    confirmation_selection_key = f"{confirmation_key}_selection"
    selected_revision = tuple(sorted(selected_ids))
    if st.session_state.get(confirmation_selection_key) != selected_revision:
        st.session_state[confirmation_selection_key] = selected_revision
        st.session_state[confirmation_key] = False
    if not selected_ids:
        st.info(
            "Select one or more potential-new jobs to reveal the save confirmation."
        )
        return

    st.warning(
        f"This will add {len(selected_ids)} selected job(s) to the ignored local Review Inbox. "
        "It will not apply, accept, score, promote, or advance a weekly baseline."
    )
    confirmed = st.checkbox(
        f"I confirm that these {len(selected_ids)} selected job(s) may be saved locally.",
        key=confirmation_key,
    )
    submitted = st.button(
        "Save selected jobs",
        type="primary",
        disabled=not confirmed,
        key=f"preview_save_submit_{result.result_id}",
    )
    if not submitted:
        return
    try:
        save_result = save_discovery_preview_candidates(
            root,
            result,
            selected_ids,
            confirmed=confirmed,
        )
    except DiscoveryPreviewSaveError as exc:
        st.error(str(exc))
        return
    st.session_state["career_discovery_save_result"] = save_result
    st.rerun()


def _listing_source_date_label(row: DiscoveryCandidatePreview) -> str:
    if not row.listing_source_date:
        return "Not provided"
    date = row.listing_source_date[:10]
    kind = "Posted" if row.listing_source_date_kind == "published" else "Updated"
    if row.listing_age_days is None:
        return f"{kind} {date}"
    if row.listing_age_days < 0:
        return f"{kind} {date} (future)"
    return f"{kind} {date} ({row.listing_age_days}d)"
