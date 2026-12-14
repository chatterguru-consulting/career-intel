"""Locate read-only product resources in a source checkout or a PyInstaller build."""

from __future__ import annotations

import sys
from pathlib import Path


def resource_root(
    *,
    frozen: bool | None = None,
    meipass: str | Path | None = None,
) -> Path:
    """Return the folder that holds ``examples/``, ``directories/`` and the UI sources.

    In a source checkout that is the repository root. In a PyInstaller build it is
    the bundle's ``_MEIPASS`` folder, where the build script places the same
    folders; there ``Path(__file__).parents[2]`` would point outside the bundle.
    """
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        raw_meipass = getattr(sys, "_MEIPASS", None) if meipass is None else meipass
        if raw_meipass:
            return Path(raw_meipass)
    return Path(__file__).resolve().parents[2]
