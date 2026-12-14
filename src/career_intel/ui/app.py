"""Streamlit application shell and shared rendering helpers."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import streamlit as st

from career_intel.dashboard import (
    DashboardViewModel,
    dashboard_input_fingerprint,
    load_dashboard,
)
from career_intel.hosted_session import (
    HOSTED_PRESERVED_SESSION_KEYS,
    HOSTED_PRIVACY_NOTICE,
    HOSTED_WRITE_PAGES,
    HostedDashboardCache,
    HostedSessionError,
    enforce_hosted_storage_quota,
    enforce_hosted_workspace_limits,
)
from career_intel.ui.pages.setup_wizard import render_setup_wizard_page
from career_intel.ui.pursuits import render_pursuits_page
from career_intel.workspaces import new_workspaces_base, resolve_workspace_root
from career_intel.ui.workspace_switcher import (
    render_no_workspace_onboarding,
    render_sidebar_workspace_switcher,
)

DASHBOARD_MODEL_PAGES = {"Overview", "Review Inbox", "Opportunities", "Weekly Changes"}


def run() -> None:
    root = _root_from_argv()
    workspaces_dir = _workspaces_dir_from_argv()
    run_workbench(root=root, workspaces_dir=workspaces_dir, hosted_mode=False)


def run_workbench(
    *,
    root: Path,
    workspaces_dir: Path | None = None,
    hosted_mode: bool = False,
    on_reset_hosted_session: object | None = None,
) -> None:
    st.session_state["career_intel_hosted_mode"] = bool(hosted_mode)
    st.set_page_config(
        page_title="ChatterGuru Career Intel",
        page_icon=":material/radar:",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _apply_style()
    with st.sidebar:
        st.markdown("## ChatterGuru")
        st.caption(
            "Career Intel | Hosted isolated demo session"
            if hosted_mode
            else "Career Intel | Local human-review workspace"
        )
        active_root, _ = render_sidebar_workspace_switcher(
            default_root=root,
            workspaces_dir=workspaces_dir,
            extra_preserved_keys=HOSTED_PRESERVED_SESSION_KEYS if hosted_mode else frozenset(),
        )
        page = st.radio(
            "Navigation",
            [
                "Overview",
                "Discover Companies",
                "Find Jobs",
                "Companies & Coverage",
                "Add Official Job",
                "Review Inbox",
                "Pursuits",
                "Resume Studio",
                "Opportunities",
                "Weekly Changes",
                "AI Workbench",
                "Set Up Workspace",
                "Help",
            ],
            key="career_intel_nav_page",
            label_visibility="collapsed",
        )
        st.divider()
        st.caption("Every saved action requires explicit confirmation.")
        if hosted_mode and callable(on_reset_hosted_session):
            if st.button("Reset Demo Session", use_container_width=True):
                on_reset_hosted_session()
                st.rerun()
    if hosted_mode:
        st.info(HOSTED_PRIVACY_NOTICE)
    if active_root is None:
        render_no_workspace_onboarding(workspaces_dir or root)
        render_setup_wizard_page(new_workspaces_base(root, workspaces_dir))
        return
    if hosted_mode and page in HOSTED_WRITE_PAGES:
        session_root = workspaces_dir.parent if workspaces_dir is not None else active_root.parent
        try:
            enforce_hosted_storage_quota(session_root)
        except HostedSessionError as exc:
            st.warning(str(exc))
            return
    if page == "Set Up Workspace":
        target_ws_base = new_workspaces_base(root, workspaces_dir)
        if hosted_mode:
            try:
                enforce_hosted_workspace_limits(target_ws_base)
            except HostedSessionError as exc:
                st.warning(str(exc))
                return
        render_setup_wizard_page(target_ws_base)
        return
    root = active_root
    if page == "AI Workbench":
        _render_ai_workbench(root, hosted_mode=hosted_mode)
        return
    model = _load_dashboard_for_page(root, page, hosted_mode=hosted_mode)
    if page == "Overview":
        assert model is not None
        _render_overview(model, root)
    elif page == "Discover Companies":
        _render_discover_companies(root)
    elif page == "Find Jobs":
        _render_find_jobs(root)
    elif page == "Companies & Coverage":
        _render_companies_coverage(root)
    elif page == "Add Official Job":
        _render_add_official_job(root)
    elif page == "Review Inbox":
        assert model is not None
        _render_review_inbox(root, model)
    elif page == "Pursuits":
        render_pursuits_page(root)
    elif page == "Resume Studio":
        _render_resume_studio(root)
    elif page == "Opportunities":
        assert model is not None
        _render_opportunities(model, root)
    elif page == "Weekly Changes":
        assert model is not None
        _render_weekly_changes(model, root)
    else:
        _render_help()


def _load_dashboard_for_page(
    root: Path,
    page: str,
    *,
    hosted_mode: bool = False,
) -> DashboardViewModel | None:
    """Load local workflow state only for pages that render it."""
    if page not in DASHBOARD_MODEL_PAGES:
        return None
    fingerprint = dashboard_input_fingerprint(root)
    if hosted_mode:
        cache = st.session_state.get("career_intel_hosted_cache")
        if not isinstance(cache, HostedDashboardCache):
            cache = HostedDashboardCache(max_entries=3)
            st.session_state["career_intel_hosted_cache"] = cache
        return cache.get_or_load(root, fingerprint, load_dashboard)
    return _cached_dashboard(str(root), fingerprint)


@st.cache_resource(max_entries=8, show_spinner="Loading local opportunities...")
def _cached_dashboard(root_text: str, fingerprint: tuple) -> DashboardViewModel:
    """Score the local queue once per on-disk state instead of on every click.

    Streamlit reruns the whole script for each widget interaction. Re-triaging
    and re-assessing every queued opportunity took most of a second per click
    with a few hundred records. The fingerprint covers every file the model is
    built from, so a saved decision or config edit still refreshes the view.
    The returned model is shared and must be treated as read-only.
    """
    del fingerprint  # Part of the cache key only.
    return load_dashboard(Path(root_text))


def _render_ai_workbench(root: Path, *, hosted_mode: bool = False) -> None:
    from career_intel.ui.pages.ai_workbench import render_ai_workbench_page

    render_ai_workbench_page(root, hosted_mode=hosted_mode)


def _render_discover_companies(root: Path) -> None:
    from career_intel.ui.pages.discover_companies import (
        render_discover_companies_page as render_page,
    )

    render_page(root)


def _render_find_jobs(root: Path) -> None:
    from career_intel.ui.pages.discovery import _render_find_jobs as render_page

    render_page(root)


def _render_resume_studio(root: Path) -> None:
    from career_intel.ui.pages.resume_studio import (
        _render_resume_studio as render_page,
    )

    render_page(root)


def _render_companies_coverage(root: Path) -> None:
    from career_intel.ui.pages.companies import (
        _render_companies_coverage as render_page,
    )

    render_page(root)


def _render_add_official_job(root: Path) -> None:
    from career_intel.ui.pages.discovery import _render_add_official_job as render_page

    render_page(root)


def _render_discovery_preview_result(root: Path, result: object) -> None:
    from career_intel.ui.pages.discovery import (
        _render_discovery_preview_result as render_page,
    )

    render_page(root, result)


def _render_preview_save(root: Path, result: object) -> None:
    from career_intel.ui.pages.discovery import _render_preview_save as render_page

    render_page(root, result)


def _render_review_inbox(root: Path, model: DashboardViewModel) -> None:
    from career_intel.ui.pages.review import _render_review_inbox as render_page

    render_page(root, model)


def _render_overview(model: DashboardViewModel, root: Path | None = None) -> None:
    from career_intel.ui.pages.overview import _render_overview as render_page

    render_page(model, root)


def _render_opportunities(model: DashboardViewModel, root: Path | None = None) -> None:
    from career_intel.ui.pages.opportunities import _render_opportunities as render_page

    render_page(model, root)


def _render_weekly_changes(model: DashboardViewModel, root: Path | None = None) -> None:
    from career_intel.ui.pages.weekly import _render_weekly_changes as render_page

    render_page(model, root)


def _render_help() -> None:
    from career_intel.ui.pages.help import _render_help as render_page

    render_page()


def _root_from_argv() -> Path:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", default=None)
    args, _ = parser.parse_known_args(sys.argv[1:])
    return resolve_workspace_root(args.root)


def _workspaces_dir_from_argv() -> Path | None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--workspaces-dir", default="")
    args, _ = parser.parse_known_args(sys.argv[1:])
    raw = str(args.workspaces_dir or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def _apply_style() -> None:
    st.markdown(
        """
        <style>
        :root {
            --cg-ink: #17212b;
            --cg-muted: #3b4b5c;
            --cg-surface: #ffffff;
            --cg-canvas: #f5f7f6;
            --cg-border: #cfd9d5;
            --cg-teal: #0b5e57;
            --cg-teal-focus: #5eead4;
            --cg-amber: #8a5608;
        }
        .stApp { background: var(--cg-canvas); color: var(--cg-ink); }
        [data-testid="stSidebar"] { background: #14202b; }
        [data-testid="stSidebar"] * { color: #f4f6f5; }
        [data-testid="stSidebar"] [data-baseweb="select"],
        [data-testid="stSidebar"] [data-baseweb="select"] *,
        [data-testid="stSidebar"] [data-baseweb="input"],
        [data-testid="stSidebar"] [data-baseweb="input"] *,
        [data-testid="stSidebar"] .react-aria-ComboBox,
        [data-testid="stSidebar"] .react-aria-ComboBox *,
        [data-testid="stSidebar"] [data-testid="stSelectbox"] [role="group"],
        [data-testid="stSidebar"] [data-testid="stSelectbox"] [role="group"] *,
        [data-testid="stSidebar"] [role="combobox"],
        [data-testid="stSidebar"] [role="listbox"],
        [data-testid="stSidebar"] [role="listbox"] *,
        [data-testid="stSidebar"] button[kind="secondary"],
        [data-testid="stSidebar"] button[kind="secondary"] * { color: #17212b !important; }
        [data-testid="stSidebarNav"] { display: none; }
        [data-testid="stSidebar"] [role="radiogroup"] label {
            padding: 0.45rem 0.35rem;
            min-height: 40px;
            border-radius: 6px;
        }
        /* Never hide stToolbar: Streamlit places the expand-sidebar button inside it. */
        [data-testid="stAppDeployButton"] { display: none; }
        [data-testid="stExpandSidebarButton"] button,
        [data-testid="collapsedControl"] button {
            color: var(--cg-ink) !important;
            background: var(--cg-surface) !important;
            border: 1px solid var(--cg-border) !important;
            border-radius: 8px !important;
        }
        /* WCAG 2.2 AA visible keyboard focus indicators */
        button:focus-visible,
        a:focus-visible,
        input:focus-visible,
        select:focus-visible,
        textarea:focus-visible,
        [tabindex]:focus-visible {
            outline: 3px solid var(--cg-teal) !important;
            outline-offset: 2px !important;
        }
        [data-testid="stSidebar"] button:focus-visible,
        [data-testid="stSidebar"] a:focus-visible,
        [data-testid="stSidebar"] input:focus-visible,
        [data-testid="stSidebar"] [role="radiogroup"] label:focus-within {
            outline: 3px solid var(--cg-teal-focus) !important;
            outline-offset: 2px !important;
        }
        .stButton > button {
            min-height: 40px;
        }
        .block-container {
            max-width: 1440px;
            padding-top: 4.25rem; /* clear Streamlit's 60px header bar */
            padding-bottom: 3rem;
            padding-left: 2rem;
            padding-right: 2rem;
        }
        h1 { font-size: 1.95rem !important; letter-spacing: -0.01em !important; color: var(--cg-ink); }
        h2, h3 { letter-spacing: -0.005em !important; color: var(--cg-ink); }
        [data-testid="stCaptionContainer"] { color: var(--cg-muted); }
        [data-testid="stVerticalBlockBorderWrapper"] {
            background: var(--cg-surface);
            border-color: var(--cg-border);
            border-radius: 10px;
        }
        [data-testid="stMetric"] {
            background: var(--cg-surface);
            border-left: 3px solid var(--cg-teal);
            border-radius: 8px;
            padding: 0.75rem 0.9rem;
            min-width: 9rem;
        }
        [data-testid="stMetricValue"] { font-size: 1.6rem; line-height: 1.25; }
        [data-testid="stAlert"] {
            border-radius: 8px;
            color: var(--cg-ink);
        }
        [data-testid="stAlert"] p, [data-testid="stAlert"] li {
            color: var(--cg-ink) !important;
        }
        /* Tablet breakpoint (768px) */
        @media (max-width: 900px) {
            .block-container {
                padding-top: 4rem;
                padding-left: 1rem;
                padding-right: 1rem;
            }
            h1 { font-size: 1.55rem !important; }
            [data-testid="stMetric"] { padding: 0.55rem 0.7rem; }
            [data-testid="stMetricValue"] { font-size: 1.25rem; }
        }
        /* Phone breakpoint (390px) */
        @media (max-width: 480px) {
            .block-container {
                padding-top: 4rem;
                padding-left: 0.65rem;
                padding-right: 0.65rem;
            }
            h1 { font-size: 1.35rem !important; }
            /* Keep the page title larger than the section headings. */
            h2, h3 { font-size: 1.15rem !important; }
            .stButton > button,
            [data-testid="stSidebar"] [role="radiogroup"] label {
                min-height: 44px;
            }
            [data-testid="stMetric"] {
                min-width: 7.5rem;
                padding: 0.5rem 0.65rem;
            }
            [data-testid="stMetricValue"] { font-size: 1.15rem; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    run()
