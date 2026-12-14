"""Read-only discovery and session isolation for multi-workspace switching (Slice E1.3b)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, MutableMapping
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

from .workspace_profile import WorkspaceProfileError, load_workspace_profile

WORKSPACE_ENV_VAR = "CAREER_INTEL_WORKSPACE"

WORKSPACE_MARKER_FILES: tuple[str, ...] = (
    "profile.yaml",
    "config/profile.yaml",
    "PROFILE.md",
    "config/scoring.yaml",
    "config/career_preferences.yaml",
)

DEFAULT_WORKSPACES_SUBDIR = "workspaces"


def resolve_workspace_root(
    explicit_root: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Path:
    """Resolve the active workspace root from --root, CAREER_INTEL_WORKSPACE, or cwd.

    Precedence:
      1. Explicit ``--root`` path when provided and non-empty.
      2. ``CAREER_INTEL_WORKSPACE`` environment variable when set and non-empty.
      3. ``cwd`` (defaults to ``Path(".")``).
    """
    if explicit_root is not None:
        raw_explicit = str(explicit_root).strip()
        if raw_explicit:
            return Path(raw_explicit).expanduser().resolve()
    env_map = os.environ if env is None else env
    raw_env = str(env_map.get(WORKSPACE_ENV_VAR, "") or "").strip()
    if raw_env:
        return Path(raw_env).expanduser().resolve()
    fallback = Path(".") if cwd is None else Path(cwd)
    return fallback.expanduser().resolve()


def new_workspaces_base(root: Path, workspaces_dir: Path | None = None) -> Path:
    """Folder where the setup wizard creates new workspaces.

    The ``--workspaces-dir`` folder when given, else ``<root>/workspaces``
    (git-ignored), which the sidebar switcher also scans.
    """
    if workspaces_dir is not None:
        return Path(workspaces_dir).expanduser()
    return Path(root).expanduser() / DEFAULT_WORKSPACES_SUBDIR


SWITCHER_PRESERVED_SESSION_KEYS: frozenset[str] = frozenset(
    {
        "career_intel_workspaces_dir",
        "career_intel_active_workspace",
        "career_intel_workspace_selector",
        "career_intel_nav_page",
    }
)


@dataclass(frozen=True)
class WorkspaceEntry:
    """Read-only descriptor for one local workspace directory."""

    workspace_id: str
    display_name: str
    path: Path
    source_kind: str
    region_label: str = ""

    @property
    def label(self) -> str:
        if self.region_label and self.region_label.casefold() not in self.display_name.casefold():
            return f"{self.display_name} ({self.region_label})"
        return self.display_name


def is_workspace_directory(path: Path) -> bool:
    """Return True if path is a non-symlink directory containing workspace config markers."""
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_dir():
        return False
    for rel in WORKSPACE_MARKER_FILES:
        marker = candidate / rel
        if marker.is_file() and not marker.is_symlink():
            return True
    return False


def describe_workspace(path: Path) -> WorkspaceEntry:
    """Inspect a workspace directory read-only and build a display descriptor."""
    resolved = Path(path).resolve()
    display_name = resolved.name or str(resolved)
    source_kind = "neutral_default"
    region_label = ""
    try:
        profile = load_workspace_profile(resolved)
        source_kind = profile.source_kind
        region_label = profile.geography.region_label
        if profile.display_name:
            display_name = f"{profile.display_name} — {resolved.name}"
    except WorkspaceProfileError:
        source_kind = "invalid_profile"
    return WorkspaceEntry(
        workspace_id=resolved.name,
        display_name=display_name,
        path=resolved,
        source_kind=source_kind,
        region_label=region_label,
    )


def discover_workspaces(
    base_dir: Path,
    *,
    active_root: Path | None = None,
) -> tuple[WorkspaceEntry, ...]:
    """Discover isolated local workspaces under base_dir without writing to disk.

    Never follows symlinks. When ``base_dir`` itself is a workspace, it is included
    alongside any immediate child workspace directories. When ``base_dir`` is a
    parent container folder holding multiple workspaces, only valid non-symlink
    child workspaces are listed.
    """
    base = Path(base_dir).expanduser()
    entries_by_path: dict[Path, WorkspaceEntry] = {}

    def _add(candidate: Path) -> None:
        if candidate.is_symlink() or not candidate.is_dir():
            return
        resolved = candidate.resolve()
        if resolved not in entries_by_path:
            entries_by_path[resolved] = describe_workspace(resolved)

    if base.exists() and not base.is_symlink() and base.is_dir():
        if is_workspace_directory(base):
            _add(base)
        try:
            children = sorted(base.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            children = []
        for child in children:
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            if is_workspace_directory(child):
                _add(child)

    if active_root is not None:
        active = Path(active_root).expanduser()
        if is_workspace_directory(active):
            _add(active)

    ordered = sorted(
        entries_by_path.values(),
        key=lambda item: (item.display_name.casefold(), str(item.path).casefold()),
    )
    return tuple(ordered)


def clear_workspace_session_state(
    session_state: MutableMapping[str, Any],
    *,
    keep_keys: Collection[str] = SWITCHER_PRESERVED_SESSION_KEYS,
) -> tuple[str, ...]:
    """Remove all workspace-scoped keys from Streamlit session_state on switch."""
    preserved = set(keep_keys)
    removed: list[str] = []
    for key in list(session_state.keys()):
        key_str = str(key)
        if key_str not in preserved and not key_str.startswith("$$"):
            del session_state[key]
            removed.append(key_str)
    return tuple(sorted(removed))
