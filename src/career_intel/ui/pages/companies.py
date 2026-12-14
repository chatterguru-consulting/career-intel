"""Read-only Companies and Source Coverage Streamlit workspace."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import streamlit as st

from career_intel.company_coverage import (
    PRIORITY_LABELS,
    PRIORITY_ORDER,
    READINESS_LABELS,
    READINESS_ORDER,
    CompanyCoverageRow,
    CompanyCoverageWorkspace,
    filter_company_coverage,
    load_company_coverage_workspace,
)
from career_intel.dashboard import plain_label
from career_intel.ui import shared


def _escape_text(value: str) -> str:
    return shared._escape_markdown(value).replace("$", r"\$")


def _render_companies_coverage(
    root: Path,
    *,
    today: date | None = None,
) -> None:
    """Render read-only company coverage without network requests or mutations."""
    workspace = load_company_coverage_workspace(root, today=today)
    _render_companies_coverage_workspace(workspace)


def _render_companies_coverage_workspace(
    workspace: CompanyCoverageWorkspace,
) -> None:
    st.title("Companies & Source Coverage")
    st.caption(
        "Read-only view of target companies, official careers sources, policy status, "
        "and validation coverage."
    )
    st.info(
        "Read-only workspace: navigating or filtering makes no network request and "
        "does not edit YAML, approve sources, crawl career sites, score employers, "
        "or read private notes. Scan priority controls deterministic scan order only "
        "and is not an employer ranking."
    )

    for notice in workspace.notices:
        if notice.severity == "error":
            st.error(notice.message)
        elif notice.severity == "warning":
            st.warning(notice.message)
        else:
            st.info(notice.message)

    summary = workspace.summary
    with st.container(horizontal=True):
        st.metric("Target companies", summary.total_targets, border=True)
        st.metric("Automated sources", summary.automation_ready_count, border=True)
        st.metric("Covered targets", summary.matched_targets, border=True)
        st.metric("Uncovered targets", summary.uncovered_targets, border=True)
        st.metric(
            "Needs review / manual",
            summary.needs_review_count + summary.manual_only_count,
            border=True,
        )
    st.caption(
        f"Registry entries: {summary.registry_entries} | "
        f"Disabled: {summary.disabled_count} | "
        f"Registry-only (orphan): {summary.orphan_registry_count} | "
        f"Validation errors: {summary.validation_error_count} | "
        f"Validation warnings: {summary.validation_warning_count}"
    )

    if not workspace.rows:
        st.info("No target companies or registry sources are configured yet.")
        return

    readiness_options = [
        value
        for value in READINESS_ORDER
        if any(row.readiness == value for row in workspace.rows)
    ]
    provider_options = sorted(
        {row.discovery_provider for row in workspace.rows},
        key=str.casefold,
    )
    priority_options = [
        value
        for value in PRIORITY_ORDER
        if any(row.scan_priority == value for row in workspace.rows)
    ]

    filter_col1, filter_col2, filter_col3 = st.columns(3, vertical_alignment="bottom")
    with filter_col1:
        selected_readiness = st.multiselect(
            "Readiness",
            readiness_options,
            format_func=lambda value: READINESS_LABELS.get(value, plain_label(value)),
            key="companies_coverage_readiness",
        )
    with filter_col2:
        selected_providers = st.multiselect(
            "Provider",
            provider_options,
            format_func=_provider_label,
            key="companies_coverage_provider",
        )
    with filter_col3:
        selected_priorities = st.multiselect(
            "Scan priority",
            priority_options,
            format_func=lambda value: PRIORITY_LABELS.get(value, plain_label(value)),
            help="Controls deterministic scan order only; not an employer ranking.",
            key="companies_coverage_priority",
        )

    search_query = st.text_input(
        "Search company, alias, relationship, or hints",
        key="companies_coverage_search",
    )

    rows = filter_company_coverage(
        workspace.rows,
        readiness=selected_readiness,
        providers=selected_providers,
        priorities=selected_priorities,
        search_query=search_query,
    )
    st.caption(
        f"Showing {len(rows)} of {len(workspace.rows)} companies/sources in "
        "deterministic readiness, scan-priority, and name order."
    )
    if not rows:
        st.info("No companies or sources match the current filters.")
        return

    st.dataframe(
        [_table_row(row) for row in rows],
        hide_index=True,
        width="stretch",
        column_config={
            "Official careers": st.column_config.LinkColumn(
                "Official careers", display_text="Open"
            )
        },
    )

    by_company = {row.company: row for row in rows}
    selected_company = st.selectbox(
        "Inspect company source details",
        [row.company for row in rows],
        format_func=lambda value: by_company[value].display_label,
        key="companies_coverage_selected",
    )
    _render_company_detail(by_company[selected_company])


def _table_row(row: CompanyCoverageRow) -> dict[str, object]:
    return {
        "Company": row.company,
        "Aliases": ", ".join(row.aliases),
        "Relationship": row.relationship,
        "Scan priority": PRIORITY_LABELS.get(row.scan_priority, row.scan_priority),
        "Readiness": READINESS_LABELS.get(row.readiness, row.readiness),
        "Provider": _provider_label(row.discovery_provider),
        "Mode": plain_label(row.discovery_mode),
        "Policy": plain_label(row.source_policy_status),
        "Policy review": row.review_freshness_detail,
        "Location hints": ", ".join(row.location_hints),
        "Domain hints": ", ".join(row.domain_hints),
        "Validation / gap": row.gap_reason,
        "Official careers": row.official_careers_url,
    }


def _render_company_detail(row: CompanyCoverageRow) -> None:
    with st.container(border=True):
        st.subheader(_escape_text(row.company))
        st.caption(
            _escape_text(
                f"{READINESS_LABELS.get(row.readiness, row.readiness)} | "
                f"Scan priority: {PRIORITY_LABELS.get(row.scan_priority, row.scan_priority)} | "
                f"Provider: {_provider_label(row.discovery_provider)} | "
                f"Mode: {plain_label(row.discovery_mode)} | "
                f"Policy: {plain_label(row.source_policy_status)}"
            )
        )
        if row.official_careers_url:
            st.link_button("Open official careers page", row.official_careers_url)
        elif row.raw_official_careers_url:
            st.warning(
                "Official careers link was suppressed because it did not pass public-safe URL validation."
            )

        if row.aliases:
            st.markdown(f"**Aliases:** {_escape_text(', '.join(row.aliases))}")
        if row.relationship:
            st.markdown(f"**Relationship:** {_escape_text(row.relationship)}")
        st.markdown(
            f"**Policy review freshness:** {_escape_text(row.review_freshness_detail)}"
        )
        if row.location_hints:
            st.markdown(
                f"**Location hints:** {_escape_text(', '.join(row.location_hints))}"
            )
        if row.domain_hints:
            st.markdown(f"**Domain hints:** {_escape_text(', '.join(row.domain_hints))}")
        st.markdown(f"**Validation / gap summary:** {_escape_text(row.gap_reason)}")

        if row.validation_issues:
            st.markdown("**Validation details:**")
            for issue in row.validation_issues:
                st.markdown(
                    f"- **{_escape_text(issue.severity.title())} (`{_escape_text(issue.field)}`):** "
                    f"{_escape_text(issue.message)}"
                )


def _provider_label(value: str) -> str:
    if value == "none":
        return "None (uncovered)"
    if value == "jhuapl":
        return "JHU APL"
    if value == "icims":
        return "iCIMS"
    return plain_label(value)
