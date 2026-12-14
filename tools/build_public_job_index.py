#!/usr/bin/env python3
"""Build and E0.3-gate the shared read-only public_job_index.json (Slice E3.3).

Run at most once a day from the repository root, for example:

    python tools/build_public_job_index.py --output site/public_job_index.json \
        --providers greenhouse,lever,ashby --provider-terms-checked

``--provider-terms-checked`` is required: it records that the person running the
refresh has read each listed provider's public terms (the E0.4 provider terms
record, #114, will replace this manual confirmation). The refresh is skipped when
the existing index is less than 20 hours old (so a daily schedule refreshes
every day), unless ``--force`` is given.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from career_intel.public_job_index import (  # noqa: E402
    DEFAULT_ALLOWED_PROVIDERS,
    DEFAULT_MAX_COMPANIES_PER_PROVIDER,
    DEFAULT_MAX_POSTINGS_PER_COMPANY,
    DEFAULT_MAX_POSTINGS_PER_PROVIDER,
    DEFAULT_PAUSE_BETWEEN_PROVIDER_REQUESTS_SECONDS,
    CompanyPostingsFetcher,
    PublicJobIndexError,
    build_public_job_index,
    default_adapter_fetcher,
    index_age_hours,
    publish_public_job_index,
)

# Under 24 h, so a daily schedule whose scan runs a little late still refreshes every day.
MIN_REFRESH_INTERVAL_HOURS = 20.0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_public_job_index",
        description="Refresh the shared read-only public_job_index.json and pass it through the E0.3 private-data gate.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Destination path for public_job_index.json.",
    )
    parser.add_argument(
        "--private-list",
        type=Path,
        default=None,
        help="External private-string list for tools/check_public_safe.py (defaults to $CAREER_INTEL_PRIVATE_STRINGS).",
    )
    parser.add_argument(
        "--providers",
        required=True,
        help=(
            "Comma-separated public providers to scan, each one whose public terms you have checked "
            f"(supported: {','.join(DEFAULT_ALLOWED_PROVIDERS)})."
        ),
    )
    parser.add_argument(
        "--provider-terms-checked",
        action="store_true",
        help="Confirm that each listed provider's public terms allow this refresh (required).",
    )
    parser.add_argument(
        "--directories",
        type=Path,
        default=REPO_ROOT / "directories",
        help="Folder of directory packs (default: directories/).",
    )
    parser.add_argument(
        "--max-per-company",
        type=int,
        default=DEFAULT_MAX_POSTINGS_PER_COMPANY,
        help="Maximum postings retained per company.",
    )
    parser.add_argument(
        "--max-companies-per-provider",
        type=int,
        default=DEFAULT_MAX_COMPANIES_PER_PROVIDER,
        help="Maximum companies scanned per provider.",
    )
    parser.add_argument(
        "--max-per-provider",
        type=int,
        default=DEFAULT_MAX_POSTINGS_PER_PROVIDER,
        help="Maximum total postings retained per provider.",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=DEFAULT_PAUSE_BETWEEN_PROVIDER_REQUESTS_SECONDS,
        help="Seconds between two requests to the same provider.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=f"Refresh even if the existing index is under {MIN_REFRESH_INTERVAL_HOURS:g} hours old.",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    fetcher: CompanyPostingsFetcher = default_adapter_fetcher,
) -> int:
    args = build_arg_parser().parse_args(argv)
    if not args.provider_terms_checked:
        sys.stderr.write(
            "Refusing to scan: pass --provider-terms-checked once each listed provider's public "
            "terms have been checked (E0.4).\n"
        )
        return 2
    providers = [p.strip().lower() for p in args.providers.split(",") if p.strip()]
    unsupported = sorted(set(providers) - set(DEFAULT_ALLOWED_PROVIDERS))
    if not providers or unsupported:
        sys.stderr.write(
            f"Unsupported or missing providers: {', '.join(unsupported) or '(none given)'}. "
            f"Supported: {', '.join(DEFAULT_ALLOWED_PROVIDERS)}.\n"
        )
        return 2

    age = index_age_hours(args.output)
    if age is not None and 0 <= age < MIN_REFRESH_INTERVAL_HOURS and not args.force:
        sys.stdout.write(
            f"Skipped: {args.output} is {age:.1f} hours old (refresh at most every "
            f"{MIN_REFRESH_INTERVAL_HOURS:g} hours; use --force to override).\n"
        )
        return 0

    try:
        index = build_public_job_index(
            directories_root=args.directories,
            allowed_providers=providers,
            max_postings_per_company=args.max_per_company,
            max_companies_per_provider=args.max_companies_per_provider,
            max_postings_per_provider=args.max_per_provider,
            fetcher=fetcher,
            pause_seconds=args.pause,
        )
        published = publish_public_job_index(
            index,
            args.output,
            private_list=args.private_list,
        )
    except PublicJobIndexError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    failed = sum(1 for s in index.sources if s.status == "failed")
    sys.stdout.write(
        f"Published gated public job index ({index.posting_count} postings across "
        f"{index.source_count} sources, {failed} failed) -> {published}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
