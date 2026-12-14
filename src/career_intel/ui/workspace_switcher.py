"""Streamlit sidebar workspace switcher and first-run empty-state UI (Slice E1.3b)."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from career_intel.starter_packs import list_starter_packs
from career_intel.workspaces import (
    SWITCHER_PRESERVED_SESSION_KEYS,
    WorkspaceEntry,
    DEFAULT_WORKSPACES_SUBDIR,
    clear_workspace_session_state,
    discover_workspaces,
)

KEY_WORKSPACES_DIR = "career_intel_workspaces_dir"
KEY_ACTIVE_WORKSPACE = "career_intel_active_workspace"
KEY_SELECTOR = "career_intel_workspace_selector"


def render_sidebar_workspace_switcher(
    *,
    default_root: Path,
    workspaces_dir: Path | None = None,
    extra_preserved_keys: frozenset[str] = frozenset(),
) -> tuple[Path | None, tuple[WorkspaceEntry, ...]]:
    """Render the read-only sidebar workspace switcher and return the active root.

    Switching between workspaces clears all non-switcher keys from
    ``st.session_state`` and never writes to disk.
    """
    initial_base = (
        Path(workspaces_dir).expanduser().resolve()
        if workspaces_dir is not None
        else Path(default_root).expanduser().resolve()
    )
    if workspaces_dir is not None or KEY_WORKSPACES_DIR not in st.session_state:
        st.session_state[KEY_WORKSPACES_DIR] = str(initial_base)

    base_path = Path(st.session_state[KEY_WORKSPACES_DIR]).expanduser()
    entries = discover_workspaces(
        base_path,
        active_root=(default_root if workspaces_dir is None else None),
    )
    if workspaces_dir is None:
        # Workspaces created by the setup wizard live in <root>/workspaces.
        known = {entry.path for entry in entries}
        extra = discover_workspaces(Path(default_root).expanduser() / DEFAULT_WORKSPACES_SUBDIR)
        entries = tuple(
            sorted(
                (*entries, *(entry for entry in extra if entry.path not in known)),
                key=lambda item: (item.display_name.casefold(), str(item.path).casefold()),
            )
        )

    if not entries:
        previous = st.session_state.get(KEY_ACTIVE_WORKSPACE)
        if previous is not None:
            clear_workspace_session_state(
                st.session_state,
                keep_keys=SWITCHER_PRESERVED_SESSION_KEYS | extra_preserved_keys,
            )
            st.session_state[KEY_ACTIVE_WORKSPACE] = None
        st.caption("Workspace: None configured")
        return None, ()

    path_strings = [str(entry.path) for entry in entries]
    labels_by_path = {str(entry.path): entry.label for entry in entries}

    current_active = st.session_state.get(KEY_ACTIVE_WORKSPACE)
    if current_active not in labels_by_path:
        preferred = str(Path(default_root).expanduser().resolve())
        default_selection = preferred if preferred in labels_by_path else path_strings[0]
        st.session_state[KEY_ACTIVE_WORKSPACE] = default_selection
        st.session_state[KEY_SELECTOR] = default_selection

    if len(entries) > 1:
        selected = st.selectbox(
            "Workspace",
            options=path_strings,
            format_func=lambda path_str: labels_by_path.get(path_str, path_str),
            key=KEY_SELECTOR,
            help="Switch between isolated local career workspaces (read-only).",
        )
    else:
        selected = path_strings[0]
        st.caption(f"Workspace: {labels_by_path[selected]}")

    previous_active = st.session_state.get(KEY_ACTIVE_WORKSPACE)
    if previous_active != selected:
        clear_workspace_session_state(
            st.session_state,
            keep_keys=SWITCHER_PRESERVED_SESSION_KEYS | extra_preserved_keys,
        )
        st.session_state[KEY_ACTIVE_WORKSPACE] = selected

    return Path(selected), entries


def render_no_workspace_onboarding(workspaces_dir: Path) -> None:
    """Display a plain-language first-run prompt when no workspace exists yet."""
    st.title("Welcome to Career Intel")
    st.caption("Set up your private local workspace in minutes — you stay in control.")

    with st.container(border=True):
        st.subheader("No workspace found in this folder yet")
        st.write(
            f"Looked in `{workspaces_dir}` and found no configured workspace "
            "(`profile.yaml` or `PROFILE.md`). Nothing has been written to disk."
        )
        st.write(
            "Pick one of the built-in public-safe starter packs below or run the "
            "Setup Wizard to create your own workspace."
        )

    packs = list_starter_packs()
    if packs:
        st.subheader("Available starter domain packs")
        for pack in packs:
            with st.container(border=True):
                st.markdown(f"**{pack.display_name}** (`{pack.pack_id}`)")
                st.caption(pack.summary)
                st.write(f"Best for: {pack.audience}")
