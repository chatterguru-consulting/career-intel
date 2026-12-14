#!/usr/bin/env python3
"""Re-verify every curated directory employer and write a source health report (Slice E3.2).

Run on a schedule (for example weekly) from the repository root:

    python tools/check_directory_health.py

The JSON and Markdown reports go to reports/ by default, which git ignores. Every
company appears in the report; anything not ``live`` is flagged for upkeep review.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from career_intel.directory_health import (  # noqa: E402
    DEFAULT_TIMEOUT_SECONDS,
    UrlProbe,
    default_http_probe,
    run_directory_health_check,
    write_health_report,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_directory_health",
        description="Re-verify curated directory careers pages and job boards; flag stale entries.",
    )
    parser.add_argument(
        "--directories",
        type=Path,
        default=REPO_ROOT / "directories",
        help="Folder of directory packs (default: directories/).",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=REPO_ROOT / "reports" / "directory_health.json",
        dest="json_path",
        help="JSON report path (default: reports/directory_health.json).",
    )
    parser.add_argument(
        "--markdown",
        type=Path,
        default=REPO_ROOT / "reports" / "directory_health.md",
        dest="markdown_path",
        help="Markdown report path (default: reports/directory_health.md).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Per-request timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS:g}).",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=1.0,
        help="Seconds to wait between companies (default: 1).",
    )
    parser.add_argument(
        "--fail-on-flagged",
        action="store_true",
        help="Exit with status 1 when any entry needs attention (for schedulers that alert on failure).",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, probe: UrlProbe = default_http_probe) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.timeout <= 0 or args.pause < 0:
        sys.stderr.write("--timeout must be positive and --pause non-negative.\n")
        return 2
    report = run_directory_health_check(
        directories_root=args.directories,
        probe=probe,
        timeout_seconds=args.timeout,
        pause_seconds=args.pause,
    )
    json_out, md_out = write_health_report(
        report, json_path=args.json_path, markdown_path=args.markdown_path
    )
    breakdown = ", ".join(f"{k}={v}" for k, v in report.counts_by_status.items())
    sys.stdout.write(
        f"Checked {report.total_companies} companies ({breakdown}); "
        f"{report.flagged_count} flagged for review.\n"
        f"Reports: {json_out} and {md_out}\n"
    )
    return 1 if args.fail_on_flagged and report.flagged_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
