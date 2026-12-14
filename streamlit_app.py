"""Hosted Streamlit entrypoint for the full Career Intel Workbench (Slice E6.5).

Designed for Streamlit Community Cloud, Render, Docker, or local hosted-demo
testing. Every browser session receives an isolated temporary workspaces folder
seeded strictly from public-safe starter packs (never touching any repository
root personal files), uses session-scoped dashboard caching, enforces both
per-session and application-wide live-discovery rate limits, displays an
explicit hosted privacy notice, and cleans up expired temp sessions.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import streamlit as st

from career_intel.hosted_session import HostedSessionError, HostedSessionManager, SessionRateLimiter
from career_intel.ui.app import run_workbench
from career_intel.workspaces import clear_workspace_session_state

KEY_HOSTED_MODE = "career_intel_hosted_mode"
KEY_SESSION_ID = "career_intel_hosted_session_id"
KEY_WORKSPACES_DIR = "career_intel_hosted_workspaces_dir"
KEY_RATE_LIMITER = "career_intel_hosted_rate_limiter"


def _ensure_hosted_session(manager: HostedSessionManager):
    existing_id = st.session_state.get(KEY_SESSION_ID)
    if isinstance(existing_id, str) and existing_id:
        handle = manager.touch_session(existing_id)
        if handle is not None:
            st.session_state[KEY_HOSTED_MODE] = True
            st.session_state[KEY_WORKSPACES_DIR] = str(handle.workspaces_dir)
            return handle
        # Expired or deleted session: clear stale workspace/cache state before allocating a new one.
        clear_workspace_session_state(st.session_state, keep_keys=())

    handle = manager.create_session()
    st.session_state[KEY_HOSTED_MODE] = True
    st.session_state[KEY_SESSION_ID] = handle.session_id
    st.session_state[KEY_WORKSPACES_DIR] = str(handle.workspaces_dir)
    st.session_state[KEY_RATE_LIMITER] = SessionRateLimiter()
    return handle


def main() -> None:
    manager = HostedSessionManager()
    manager.purge_all_sessions_on_startup()
    manager.ensure_background_sweeper()
    try:
        handle = _ensure_hosted_session(manager)
    except HostedSessionError as exc:
        st.error(str(exc))
        return

    def _reset_session() -> None:
        old_id = st.session_state.get(KEY_SESSION_ID)
        if isinstance(old_id, str) and old_id:
            manager.destroy_session(old_id)
        clear_workspace_session_state(st.session_state, keep_keys=())

    run_workbench(
        root=handle.default_workspace,
        workspaces_dir=handle.workspaces_dir,
        hosted_mode=True,
        on_reset_hosted_session=_reset_session,
    )


if __name__ == "__main__":
    main()
