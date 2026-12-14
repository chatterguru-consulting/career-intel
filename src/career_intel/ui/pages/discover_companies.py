"""Offline Discover Companies Explorer page (Slice E3.4)."""

from __future__ import annotations

from pathlib import Path

import re
from urllib.parse import urlparse

import streamlit as st

from career_intel.company_detector import (
    CompanyDetectorApprovalError,
    CompanyDetectorError,
    CompanyDetectorPolicyError,
    DetectedCompanySource,
    detect_company_careers_source,
    is_known_ats_host,
)
from career_intel.company_directory import (
    VALID_REMOTE_POSTURES,
    VALID_SIZE_BANDS,
    DirectoryCompany,
    filter_directory_companies,
    load_all_directory_packs,
)
from career_intel.company_explorer import (
    REMOTE_POSTURE_LABELS,
    SIZE_BAND_LABELS,
    CompanyExplorerError,
    add_directory_company_to_watchlist,
    company_matches_workspace_region,
    existing_watchlist_board_keys,
    existing_watchlist_keys,
    is_company_on_watchlist,
)
from career_intel.hosted_session import HostedSessionError, check_hosted_network_rate_limit
from career_intel.workspace_profile import WorkspaceProfileError, load_workspace_profile

_DETECTOR_RESULT_KEY = "company_detector_last_result"
_DETECTOR_INPUTS_KEY = "company_detector_last_inputs"


_FLASH_KEY = "discover_companies_flash"


def render_discover_companies_page(
    root: Path,
    *,
    directories_root: Path | None = None,
) -> None:
    """Render the offline Discover Companies explorer with confirmed watchlist additions."""
    st.title("Discover Companies")
    flash = st.session_state.pop(_FLASH_KEY, None)
    if flash:
        st.success(flash)
    st.caption(
        "Explore curated employers beyond familiar job-board names. "
        "Browsing and filtering run completely offline with zero network calls."
    )

    packs = load_all_directory_packs(directories_root)
    if not packs:
        st.info(
            "No curated company directory packs were found. "
            "Check that the bundled `directories/` folder is available."
        )
        return

    all_companies: list[DirectoryCompany] = [
        company for pack in packs for company in pack.companies
    ]
    pack_labels = {pack.pack_id: pack.display_name for pack in packs}

    existing_names, existing_domains = existing_watchlist_keys(root)
    existing_boards = existing_watchlist_board_keys(root)
    profile = None
    has_profile_geo = False
    try:
        profile = load_workspace_profile(root)
        geo = profile.geography
        has_profile_geo = bool(
            profile.source_kind != "neutral_default"
            and (
                geo.home_zones
                or geo.nearby_zones
                or geo.moderate_zones
                or geo.long_zones
                or geo.target_states
                or geo.remote_preference == "remote_only"
            )
        )
    except WorkspaceProfileError:
        profile = None

    with st.container(border=True):
        st.subheader("Filter employers")
        row1_a, row1_b, row1_c = st.columns(3)
        with row1_a:
            selected_packs = st.multiselect(
                "Industries",
                options=list(pack_labels.keys()),
                default=[],
                format_func=lambda pid: pack_labels.get(pid, str(pid)),
                placeholder="All industries",
                key="discover_companies_packs",
            )
        with row1_b:
            remote_options = sorted(VALID_REMOTE_POSTURES)
            selected_remote = st.multiselect(
                "Work arrangement",
                options=remote_options,
                default=[],
                format_func=lambda key: REMOTE_POSTURE_LABELS.get(key, str(key)),
                placeholder="Any arrangement",
                key="discover_companies_remote",
            )
        with row1_c:
            size_options = sorted(VALID_SIZE_BANDS)
            selected_sizes = st.multiselect(
                "Organization size",
                options=size_options,
                default=[],
                format_func=lambda key: SIZE_BAND_LABELS.get(key, str(key)),
                placeholder="Any size",
                key="discover_companies_sizes",
            )

        row2_a, row2_b, row2_c = st.columns(3)
        with row2_a:
            hub_query = st.text_input(
                "Hub city or state",
                value="",
                placeholder="e.g., Austin, Seattle, DC, Remote",
                key="discover_companies_hub",
            )
        with row2_b:
            text_query = st.text_input(
                "Mission, technology, or company name",
                value="",
                placeholder="e.g., fusion, radar, clinical, Rust",
                key="discover_companies_query",
            )
        with row2_c:
            ats_only = st.checkbox(
                "Structured public job board only",
                value=False,
                key="discover_companies_ats_only",
            )
            match_region = False
            if has_profile_geo and profile is not None:
                region_name = profile.geography.region_label or "my workspace region"
                match_region = st.checkbox(
                    f"Match {region_name} or remote",
                    value=False,
                    key="discover_companies_match_region",
                )

    filtered = list(
        filter_directory_companies(
            packs,
            pack_ids=selected_packs or None,
            size_bands=selected_sizes or None,
            remote_postures=selected_remote or None,
            hub_query=hub_query,
            text_query=text_query,
            ats_ready_only=ats_only,
        )
    )
    if match_region and profile is not None:
        filtered = [
            company
            for company in filtered
            if company_matches_workspace_region(company, profile)
        ]

    on_watchlist_count = sum(
        1
        for company in all_companies
        if is_company_on_watchlist(company, existing_names, existing_domains, existing_boards)
    )
    structured_match_count = sum(1 for company in filtered if company.has_structured_ats)

    with st.container(horizontal=True):
        st.metric("Curated employers", len(all_companies), border=True)
        st.metric("Matching filters", len(filtered), border=True)
        st.metric("Structured job boards", structured_match_count, border=True)
        st.metric("On your watchlist", on_watchlist_count, border=True)

    if not filtered:
        st.info(
            "No curated employers match the current filters. "
            "Clear one or more filters to broaden your search."
        )
        return

    st.dataframe(
        [
            {
                "Company": company.canonical_company_name,
                "Industry": pack_labels.get(company.pack_id, company.pack_id),
                "Work arrangement": REMOTE_POSTURE_LABELS.get(
                    company.remote_posture, company.remote_posture
                ),
                "Size": SIZE_BAND_LABELS.get(company.size_band, company.size_band),
                "Hubs": ", ".join(company.hub_metros[:3]),
                "Job board": (
                    f"Structured ({company.discovery_provider})"
                    if company.has_structured_ats
                    else "Official careers page"
                ),
                "Watchlist": (
                    "On watchlist"
                    if is_company_on_watchlist(company, existing_names, existing_domains, existing_boards)
                    else "Not added"
                ),
            }
            for company in filtered
        ],
        hide_index=True,
        width="stretch",
    )

    by_name = {company.canonical_company_name: company for company in filtered}
    with st.container(border=True):
        st.subheader("Inspect & add to watchlist")
        selected_name = st.selectbox(
            "Select an employer to inspect",
            options=list(by_name.keys()),
            key="discover_companies_selected",
        )
        selected = by_name[selected_name]
        already_added = is_company_on_watchlist(
            selected, existing_names, existing_domains, existing_boards
        )

        st.markdown(f"### {selected.canonical_company_name}")
        st.write(selected.mission_summary)
        st.markdown(
            f"- **Industry:** {pack_labels.get(selected.pack_id, selected.pack_id)}\n"
            f"- **Hubs:** {', '.join(selected.hub_metros)}\n"
            f"- **Tags:** {', '.join(selected.industry_tags)}\n"
            f"- **Official careers page:** {selected.official_careers_url}"
        )

        if already_added:
            st.success("Already on your local watchlist.")
        else:
            st.caption(
                "Adding an employer saves a `needs_review` entry (`enabled: false`) in "
                "`config/company_career_sources.yaml` so nothing scans automatically "
                "until you review and approve it."
            )
            # One confirmation per employer: a tick given for one company must not
            # carry over when the user picks another one in the selector.
            company_key = re.sub(r"[^a-z0-9]+", "_", selected.canonical_company_name.casefold())
            confirmed = st.checkbox(
                f"Confirm adding {selected.canonical_company_name} to my watchlist (needs review)",
                value=False,
                key=f"discover_companies_confirm_add_{company_key}",
            )
            if st.button(
                "Add to watchlist",
                type="primary",
                key="discover_companies_add_button",
                disabled=not confirmed,
            ):
                try:
                    result = add_directory_company_to_watchlist(
                        root,
                        selected,
                        confirmed=confirmed,
                    )
                except CompanyExplorerError as exc:
                    st.error(str(exc))
                else:
                    # Rerun so the table and counts show the new watchlist entry.
                    st.session_state[_FLASH_KEY] = (
                        f"Added {result.canonical_company_name} to your watchlist "
                        f"as needs review ({result.total_companies} total tracked)."
                    )
                    st.rerun()

    _render_add_any_company_detector(root)


def _render_add_any_company_detector(root: Path) -> None:
    """Guided 'Add any company' official careers URL detector (Slice E3.5)."""
    with st.container(border=True):
        st.subheader("Add any company (Official Careers URL Detector)")
        st.caption(
            "Enter an official employer careers URL (no aggregators). After your explicit "
            "confirmation, a bounded check detects supported job boards (Greenhouse, Lever, "
            "Ashby, SmartRecruiters, Workday, iCIMS, SuccessFactors) and drafts a `needs_review` entry."
        )
        c1, c2 = st.columns([2, 1])
        with c1:
            url_input = st.text_input(
                "Official company careers URL",
                placeholder="https://jobs.lever.co/example or https://example.com/careers",
                key="company_detector_url",
            ).strip()
        with c2:
            name_override = st.text_input(
                "Company name (optional)",
                placeholder="Auto-detected if left blank",
                key="company_detector_name",
            ).strip()

        # A stored result belongs to the URL and name it was detected for; drop it as
        # soon as either input changes so a stale detection can never be saved.
        current_inputs = (url_input, name_override)
        if st.session_state.get(_DETECTOR_INPUTS_KEY) != current_inputs:
            st.session_state.pop(_DETECTOR_RESULT_KEY, None)
            st.session_state.pop("company_detector_confirm_save", None)
            st.session_state[_DETECTOR_INPUTS_KEY] = current_inputs

        confirm_probe = st.checkbox(
            "I confirm making one bounded network check to this official public careers URL.",
            value=False,
            key="company_detector_confirm_probe",
        )
        if st.button(
            "Detect job board",
            disabled=not confirm_probe or not url_input,
            key="company_detector_run_btn",
        ):
            try:
                check_hosted_network_rate_limit(st.session_state)
                detected = detect_company_careers_source(
                    url_input,
                    company_name=name_override,
                    confirmed=True,
                )
            except (
                HostedSessionError,
                CompanyDetectorApprovalError,
                CompanyDetectorPolicyError,
                CompanyDetectorError,
            ) as exc:
                st.error(str(exc))
            else:
                st.session_state[_DETECTOR_RESULT_KEY] = detected

        detected = st.session_state.get(_DETECTOR_RESULT_KEY)
        if not isinstance(detected, DetectedCompanySource):
            return

        with st.container(horizontal=True):
            st.metric("Detected company", detected.canonical_company_name, border=True)
            st.metric("Job board provider", detected.discovery_provider or "Manual/custom", border=True)
            st.metric(
                "Structured adapter",
                "Supported" if detected.has_supported_adapter else "Manual review",
                border=True,
            )
        st.caption(
            f"Final URL: {detected.final_url} | Domain: `{detected.careers_domain}`"
            + (f" | Board ID: `{detected.source_identifier}`" if detected.source_identifier else "")
        )
        for warning in detected.warnings:
            st.warning(warning)

        confirm_save = st.checkbox(
            f"I confirm adding {detected.canonical_company_name} to my watchlist as `needs_review` (scanning stays disabled until reviewed).",
            value=False,
            key="company_detector_confirm_save",
        )
        if st.button(
            "Add detected company to watchlist",
            type="primary",
            disabled=not confirm_save,
            key="company_detector_save_btn",
        ):
            synthetic = DirectoryCompany(
                pack_id="custom_detected",
                canonical_company_name=detected.canonical_company_name,
                mission_summary=f"Added via official careers URL detector ({detected.final_url}).",
                # No industry tags: they become domain filters, and a made-up tag would
                # boost unrelated postings.
                industry_tags=(),
                # Size is unknown for a detected company and is not written to the registry.
                size_band="",
                remote_posture="hybrid",
                hub_metros=("Remote / Unspecified",),
                official_careers_url=detected.board_url or detected.final_url,
                careers_domain=_employer_careers_domain(detected),
                discovery_provider=detected.discovery_provider,
                source_identifier=detected.source_identifier,
            )
            try:
                result = add_directory_company_to_watchlist(
                    root,
                    synthetic,
                    confirmed=True,
                    origin_note=f"Added from detected careers URL {detected.requested_url}",
                )
            except CompanyExplorerError as exc:
                st.error(str(exc))
            else:
                st.session_state.pop(_DETECTOR_RESULT_KEY, None)
                st.session_state[_FLASH_KEY] = (
                    f"Added {result.canonical_company_name} via URL detector "
                    f"as needs review ({result.total_companies} total tracked)."
                )
                st.rerun()


def _employer_careers_domain(detected: DetectedCompanySource) -> str:
    """The employer's own careers host, never a job-board provider's shared host.

    Uses the detected final host unless it belongs to an ATS (boards.greenhouse.io,
    jobs.lever.co, ...); then the host the user entered, if that is the employer's;
    otherwise blank, leaving the board identifier to tell companies apart.
    """
    for candidate in (detected.careers_domain, urlparse(detected.requested_url).hostname or ""):
        host = (candidate or "").strip().lower()
        if host and not is_known_ats_host(host):
            return host
    return ""
