"""Local Streamlit launcher with no import-time UI dependency."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Callable, Sequence

from career_intel.workspaces import WORKSPACE_ENV_VAR, resolve_workspace_root


MISSING_UI_MESSAGE = (
    'The local dashboard needs the optional UI dependency. Install it with: '
    'python -m pip install -e ".[ui]"'
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch the local read-only Career Intel dashboard.")
    parser.add_argument(
        "--root",
        default=None,
        help=f"Career Intel workspace root. Defaults to ${WORKSPACE_ENV_VAR} or current directory.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    root = resolve_workspace_root(args.root)
    if not root.is_dir():
        print("The requested Career Intel repository root does not exist or is not a directory.", file=sys.stderr)
        return 2

    try:
        streamlit_main = _load_streamlit_main()
    except (ImportError, ModuleNotFoundError):
        print(MISSING_UI_MESSAGE, file=sys.stderr)
        return 2

    os.environ["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    app_path = Path(__file__).with_name("app.py")
    streamlit_argv = [
        "streamlit",
        "run",
        str(app_path),
        "--server.address=127.0.0.1",
        "--server.headless=true",
        "--server.enableCORS=true",
        "--server.enableXsrfProtection=true",
        "--browser.gatherUsageStats=false",
        "--client.toolbarMode=minimal",
        "--client.showSidebarNavigation=false",
        "--theme.base=light",
        "--",
        "--root",
        str(root),
    ]
    previous_argv = sys.argv
    try:
        sys.argv = streamlit_argv
        result = streamlit_main()
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, (int, type(None))) else 1
    finally:
        sys.argv = previous_argv
    return int(result or 0)


def _load_streamlit_main() -> Callable[[], object]:
    from streamlit.web.cli import main as streamlit_main

    return streamlit_main


__all__ = ["main"]
