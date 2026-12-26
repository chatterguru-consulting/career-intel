"""Command-line entry point for the career intel MVP."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from .company_sources import (
    CompanyCareerSource,
    CompanySourceRegistryError,
    CompanySourceValidationResult,
    load_company_career_source_registry,
    reconcile_company_sources,
    validate_company_source_registry,
)
from .discovery import (
    DiscoveryQueue,
    DiscoveryQueueError,
    candidate_to_dict,
)
from .discovery_feedback import (
    DiscoveryFeedbackError,
    build_discovery_calibration,
    build_discovery_feedback_progress,
    build_discovery_feedback_sample,
    get_discovery_feedback,
    list_discovery_feedback,
    set_discovery_feedback,
    validate_feedback_records,
    write_discovery_calibration_report,
    write_discovery_feedback_sample_report,
)
from .discovery_relevance import (
    SHORTLIST_REVIEW_NOTE,
    DiscoveryRelevanceConfigError,
    build_discovery_shortlist,
    write_discovery_shortlist_report,
)
from .adapters.base import DiscoveryAdapterError, DiscoveryOptions, DiscoveryProviderError
from .discovery_scanner import DiscoveryScanPolicyError, DiscoveryScanner
from .discovery_weekly import (
    DiscoveryWeeklyError,
    run_discovery_weekly,
    weekly_display_observations,
    write_discovery_weekly_briefing,
)
from .pilot import format_validation_results, has_validation_errors, validate_manual_captures
from .report import build_report
from .target_companies import load_target_companies
from .workspaces import WORKSPACE_ENV_VAR, resolve_workspace_root


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else list(argv)
    if args_list and args_list[0] == "discovery":
        return _discovery_main(args_list[1:])
    if args_list and args_list[0] == "sources":
        return _sources_main(args_list[1:])

    parser = argparse.ArgumentParser(description="Generate the weekly ChatterGuru career intel report.")
    parser.add_argument(
        "--root",
        default=None,
        help=f"Workspace root. Defaults to ${WORKSPACE_ENV_VAR} or current directory.",
    )
    parser.add_argument("--week", default="current", help="Week label for the report.")
    parser.add_argument("--output", default=None, help="Report output path. Defaults to reports/weekly_report.md.")
    parser.add_argument(
        "--validate-captures",
        action="store_true",
        help="Validate local manual opportunity captures and exit without generating a report.",
    )
    parser.add_argument(
        "--validate-and-report",
        action="store_true",
        help="Validate local manual opportunity captures, then generate the weekly report.",
    )
    args = parser.parse_args(args_list)

    root = resolve_workspace_root(args.root)
    if not root.is_dir():
        print(f"Workspace root is not a directory: {root} (check --root or ${WORKSPACE_ENV_VAR})", file=sys.stderr)
        return 2
    output = Path(args.output).resolve() if args.output else None

    if args.validate_captures or args.validate_and_report:
        validation_results = validate_manual_captures(root, today=date.today())
        for line in format_validation_results(validation_results):
            print(line)
        if args.validate_captures:
            return 1 if has_validation_errors(validation_results) else 0

    report = build_report(root=root, week=args.week, output_path=output)
    report_path = output or root / "reports" / "weekly_report.md"
    print(f"Wrote {report_path}")
    print(f"{len(report.splitlines())} report lines generated")
    return 0


def _discovery_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Manage the local discovery-candidate review queue.")
    parser.add_argument(
        "--root",
        default=None,
        help=f"Workspace root. Defaults to ${WORKSPACE_ENV_VAR} or current directory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="List discovery candidates.")
    list_parser.add_argument("--status", default=None, help="Optional status filter.")

    show_parser = subparsers.add_parser("show", help="Show one discovery candidate.")
    show_parser.add_argument("candidate_id")
    show_parser.add_argument("--full", action="store_true", help="Print full public content instead of a preview.")

    validate_parser = subparsers.add_parser("validate", help="Validate discovery candidates.")
    validate_parser.add_argument("candidate_id", nargs="?")

    import_parser = subparsers.add_parser("import", help="Import one fake/manual JSON discovery candidate.")
    import_parser.add_argument("json_file")

    accept_parser = subparsers.add_parser("accept", help="Accept and promote a discovery candidate.")
    accept_parser.add_argument("candidate_id")

    reject_parser = subparsers.add_parser("reject", help="Reject a discovery candidate.")
    reject_parser.add_argument("candidate_id")
    reject_parser.add_argument("--reason", required=True)

    defer_parser = subparsers.add_parser("defer", help="Defer a discovery candidate.")
    defer_parser.add_argument("candidate_id")
    defer_parser.add_argument("--reason", required=True)

    duplicate_parser = subparsers.add_parser("duplicate", help="Mark a discovery candidate as a duplicate.")
    duplicate_parser.add_argument("candidate_id")
    duplicate_parser.add_argument("--of", required=True, dest="duplicate_of")
    duplicate_parser.add_argument("--reason", default="")

    requeue_parser = subparsers.add_parser("requeue", help="Move a candidate back to needs_review.")
    requeue_parser.add_argument("candidate_id")
    requeue_parser.add_argument("--reason", default="")

    scan_parser = subparsers.add_parser("scan", help="Scan an approved structured public source.")
    scan_parser.add_argument("--company", required=True, help="Company source to scan, such as 'Shield AI'.")
    scan_parser.add_argument("--max-results", type=int, default=250, help="Maximum postings to normalize.")
    scan_parser.add_argument("--timeout-seconds", type=float, default=15.0, help="Per-request timeout.")
    scan_parser.add_argument("--show-all", action="store_true", help="Print concise candidate rows.")
    scan_parser.add_argument("--write", action="store_true", help="Add new candidates to the ignored review inbox.")

    scan_all_parser = subparsers.add_parser("scan-all", help="Scan every automation-ready structured public source.")
    scan_all_parser.add_argument("--max-results", type=int, default=250, help="Maximum postings to normalize per company.")
    scan_all_parser.add_argument("--timeout-seconds", type=float, default=15.0, help="Per-request timeout.")
    scan_all_parser.add_argument(
        "--max-response-bytes",
        type=int,
        default=5 * 1024 * 1024,
        help="Maximum response size per provider request.",
    )
    scan_all_parser.add_argument("--show-all", action="store_true", help="Print concise candidate rows by company.")
    scan_all_parser.add_argument("--write", action="store_true", help="Add new candidates to the ignored review inbox.")

    weekly_parser = subparsers.add_parser("weekly", help="Compare approved discovery sources with local baselines.")
    weekly_parser.add_argument("--max-results", type=int, default=250, help="Maximum results per company.")
    weekly_parser.add_argument("--timeout-seconds", type=float, default=15.0, help="Per-request timeout.")
    weekly_parser.add_argument(
        "--max-response-bytes",
        type=int,
        default=5 * 1024 * 1024,
        help="Maximum response size per provider request.",
    )
    weekly_parser.add_argument("--show-all", action="store_true", help="Print concise rows for all classifications.")
    weekly_parser.add_argument(
        "--output",
        default=None,
        help="Optional ignored Markdown briefing, such as reports/discovery_weekly_briefing.md.",
    )
    weekly_parser.add_argument(
        "--write",
        action="store_true",
        help="Add new candidates and advance baselines for successful complete sources.",
    )

    shortlist_parser = subparsers.add_parser("shortlist", help="Rank inbox candidates by discovery relevance.")
    shortlist_parser.add_argument("--limit", type=int, default=None, help="Maximum shortlist rows to display.")
    shortlist_parser.add_argument(
        "--show-low-priority",
        action="store_true",
        help="Include low-priority candidates in displayed rows.",
    )
    shortlist_parser.add_argument(
        "--output",
        default=None,
        help="Optional ignored Markdown report path, such as reports/discovery_shortlist.md.",
    )

    feedback_parser = subparsers.add_parser("feedback", help="Record and inspect local discovery review feedback.")
    feedback_subparsers = feedback_parser.add_subparsers(dest="feedback_command", required=True)

    feedback_set_parser = feedback_subparsers.add_parser("set", help="Create or update feedback for one candidate.")
    feedback_set_parser.add_argument("candidate_id")
    feedback_set_parser.add_argument("--judgment", required=True, help="good_match, maybe, or not_relevant.")
    feedback_set_parser.add_argument("--lane", required=True, dest="opportunity_lane", help="personal_career, chatterguru, or both.")
    feedback_set_parser.add_argument("--reason", action="append", default=[], help="Repeatable controlled reason tag.")
    feedback_set_parser.add_argument("--notes", default=None, help="Optional private/local note.")

    feedback_show_parser = feedback_subparsers.add_parser("show", help="Show one feedback sidecar.")
    feedback_show_parser.add_argument("candidate_id")

    feedback_sample_parser = feedback_subparsers.add_parser("sample", help="Build a deterministic feedback review sample.")
    feedback_sample_parser.add_argument("--limit", type=int, default=20, help="Maximum sample rows to display.")
    feedback_sample_parser.add_argument("--band", action="append", default=[], help="Repeatable review-band filter.")
    feedback_sample_parser.add_argument(
        "--include-reviewed",
        action="store_true",
        help="Include candidates that already have valid feedback.",
    )
    feedback_sample_parser.add_argument(
        "--output",
        default=None,
        help="Optional ignored Markdown worklist path, such as reports/discovery_feedback_sample.md.",
    )

    feedback_subparsers.add_parser("progress", help="Report feedback labeling progress for the discovery inbox.")
    feedback_subparsers.add_parser("list", help="List feedback sidecars.")
    feedback_subparsers.add_parser("validate", help="Validate feedback sidecars.")

    calibrate_parser = subparsers.add_parser("calibrate", help="Compare local feedback against current relevance triage.")
    calibrate_parser.add_argument(
        "--output",
        default=None,
        help="Optional ignored Markdown report path, such as reports/discovery_calibration.md.",
    )

    args = parser.parse_args(argv)
    root = resolve_workspace_root(args.root)
    if not root.is_dir():
        print(f"Workspace root is not a directory: {root} (check --root or ${WORKSPACE_ENV_VAR})", file=sys.stderr)
        return 2
    queue = DiscoveryQueue(root)

    try:
        if args.command == "scan":
            options = DiscoveryOptions(max_results=args.max_results, timeout_seconds=args.timeout_seconds)
            result = DiscoveryScanner(root).scan(args.company, options=options, write=args.write)
            _print_discovery_scan_result(result, show_all=args.show_all)
            return 1 if result.warning_count else 0
        if args.command == "scan-all":
            options = DiscoveryOptions(
                max_results=args.max_results,
                timeout_seconds=args.timeout_seconds,
                max_response_bytes=args.max_response_bytes,
            )
            result = DiscoveryScanner(root).scan_all(options=options, write=args.write)
            _print_discovery_batch_result(result, show_all=args.show_all)
            return result.exit_code
        if args.command == "weekly":
            options = DiscoveryOptions(
                max_results=args.max_results,
                timeout_seconds=args.timeout_seconds,
                max_response_bytes=args.max_response_bytes,
            )
            result = run_discovery_weekly(root, options=options, write=args.write)
            _print_discovery_weekly_result(result, show_all=args.show_all)
            if args.output:
                output_path = write_discovery_weekly_briefing(
                    result,
                    Path(args.output),
                    root,
                    show_all=args.show_all,
                )
                print(f"Wrote {output_path}")
            return result.exit_code
        if args.command == "shortlist":
            result = build_discovery_shortlist(
                root,
                limit=args.limit,
                show_low_priority=args.show_low_priority,
            )
            _print_discovery_shortlist(result)
            if args.output:
                output_path = write_discovery_shortlist_report(result, Path(args.output), root)
                print(f"Wrote {output_path}")
            return 0
        if args.command == "feedback":
            if args.feedback_command == "set":
                record = set_discovery_feedback(
                    root,
                    args.candidate_id,
                    judgment=args.judgment,
                    opportunity_lane=args.opportunity_lane,
                    reason_tags=args.reason,
                    notes=args.notes,
                )
                print(f"Saved feedback for {record.candidate_id}: {record.judgment} / {record.opportunity_lane}")
                print(f"review_snapshot: {record.predicted_band_at_review} ({record.relevance_score_at_review:.1f})")
                return 0
            if args.feedback_command == "show":
                _print_discovery_feedback_record(get_discovery_feedback(root, args.candidate_id), include_notes=True)
                return 0
            if args.feedback_command == "sample":
                result = build_discovery_feedback_sample(
                    root,
                    limit=args.limit,
                    bands=args.band,
                    include_reviewed=args.include_reviewed,
                )
                _print_discovery_feedback_sample(result)
                if args.output:
                    output_path = write_discovery_feedback_sample_report(result, Path(args.output), root)
                    print(f"Wrote {output_path}")
                return 0
            if args.feedback_command == "progress":
                result = build_discovery_feedback_progress(root)
                _print_discovery_feedback_progress(result)
                return 0
            if args.feedback_command == "list":
                _print_discovery_feedback_list(list_discovery_feedback(root))
                return 0
            if args.feedback_command == "validate":
                results = validate_feedback_records(root)
                _print_discovery_feedback_validation_results(results)
                return 1 if any(result.error_count for result in results) else 0
        if args.command == "calibrate":
            result = build_discovery_calibration(root)
            _print_discovery_calibration(result)
            if args.output:
                output_path = write_discovery_calibration_report(result, Path(args.output), root)
                print(f"Wrote {output_path}")
            return 0
        if args.command == "list":
            _print_discovery_list(queue.list_candidates(status=args.status))
            return 0
        if args.command == "show":
            _print_discovery_candidate(
                queue.get_candidate(args.candidate_id),
                validation_result=queue.validate_candidate(args.candidate_id),
                full=args.full,
            )
            return 0
        if args.command == "validate":
            if args.candidate_id:
                result = queue.validate_candidate(args.candidate_id)
                _print_discovery_validation_results([result])
                return 1 if result.error_count else 0
            results = queue.validate_all()
            _print_discovery_validation_results(results)
            return 1 if any(result.error_count for result in results) else 0
        if args.command == "import":
            candidate = queue.import_candidate(Path(args.json_file))
            print(f"Imported {candidate.candidate_id}: {candidate.title}")
            return 0
        if args.command == "accept":
            result = queue.accept_candidate(args.candidate_id)
            state = "already promoted" if result.already_promoted else "promoted"
            print(f"Accepted {result.candidate_id}: {state} to {result.output_path}")
            if result.duplicate_matches:
                print("Duplicate hints:")
                for match in result.duplicate_matches:
                    print(f"- {match.candidate_id} [{match.status}]: {match.reason}")
            return 0
        if args.command == "reject":
            candidate = queue.reject_candidate(args.candidate_id, reason=args.reason)
            print(f"Rejected {candidate.candidate_id}: {candidate.status_reason}")
            return 0
        if args.command == "defer":
            candidate = queue.defer_candidate(args.candidate_id, reason=args.reason)
            print(f"Deferred {candidate.candidate_id}: {candidate.status_reason}")
            return 0
        if args.command == "duplicate":
            candidate = queue.mark_duplicate(args.candidate_id, duplicate_of=args.duplicate_of, reason=args.reason)
            print(f"Marked duplicate {candidate.candidate_id} of {candidate.duplicate_of}")
            return 0
        if args.command == "requeue":
            candidate = queue.requeue_candidate(args.candidate_id, reason=args.reason)
            print(f"Requeued {candidate.candidate_id}: {candidate.discovery_status}")
            return 0
    except DiscoveryQueueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except DiscoveryScanPolicyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except DiscoveryAdapterError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except DiscoveryProviderError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 3
    except DiscoveryRelevanceConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except DiscoveryFeedbackError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except DiscoveryWeeklyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"Error: unsupported discovery command {args.command}", file=sys.stderr)
    return 2


def _sources_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Inspect the target-company career-source registry.")
    parser.add_argument(
        "--root",
        default=None,
        help=f"Workspace root. Defaults to ${WORKSPACE_ENV_VAR} or current directory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="List company career sources.")
    list_parser.add_argument("--ready", action="store_true", help="Only show automation-ready sources.")
    list_parser.add_argument("--priority", default=None, help="Filter by discovery priority.")
    list_parser.add_argument("--provider", default=None, help="Filter by public discovery provider.")
    list_parser.add_argument("--policy", default=None, help="Filter by source policy status.")

    show_parser = subparsers.add_parser("show", help="Show one company career source.")
    show_parser.add_argument("company")

    subparsers.add_parser("validate", help="Validate the company career-source registry.")
    subparsers.add_parser("coverage", help="Show target-company source coverage.")

    args = parser.parse_args(argv)
    root = resolve_workspace_root(args.root)
    if not root.is_dir():
        print(f"Workspace root is not a directory: {root} (check --root or ${WORKSPACE_ENV_VAR})", file=sys.stderr)
        return 2
    try:
        registry = load_company_career_source_registry(root / "config" / "company_career_sources.yaml")
        validation = validate_company_source_registry(registry, today=date.today())
        target_config = load_target_companies(root / "config" / "target_companies.yaml")
        reconciliation = reconcile_company_sources(target_config, registry, validation=validation)

        if args.command == "list":
            entries = registry.automation_ready_entries(validation) if args.ready else list(registry.companies)
            entries = _filter_source_entries(entries, priority=args.priority, provider=args.provider, policy=args.policy)
            ready_names = {entry.canonical_company_name for entry in registry.automation_ready_entries(validation)}
            _print_source_list(entries, ready_names)
            return 0
        if args.command == "show":
            entry = registry.find(args.company)
            _print_source_entry(entry, ready=entry.canonical_company_name in reconciliation.automation_ready_companies)
            print(f"target_reconciliation: {_source_reconciliation_status(entry, reconciliation)}")
            return 0
        if args.command == "validate":
            _print_source_validation(validation)
            return 1 if validation.error_count else 0
        if args.command == "coverage":
            _print_source_coverage(reconciliation, target_config)
            return 0
    except CompanySourceRegistryError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"Error: unsupported sources command {args.command}", file=sys.stderr)
    return 2


def _filter_source_entries(entries, priority=None, provider=None, policy=None):
    filtered = list(entries)
    if priority:
        filtered = [entry for entry in filtered if entry.priority == priority]
    if provider:
        filtered = [entry for entry in filtered if entry.discovery_provider == provider]
    if policy:
        filtered = [entry for entry in filtered if entry.source_policy_status == policy]
    return filtered


def _print_source_list(entries, ready_names: set[str]) -> None:
    if not entries:
        print("No company career sources found.")
        return
    print("Company | Discovery Priority | Enabled | Mode | Discovery Provider | Application ATS | Policy | Ready | Careers URL")
    print("---|---|---|---|---|---|---|---|---")
    for entry in entries:
        print(
            " | ".join(
                [
                    _cli_cell(entry.canonical_company_name),
                    entry.priority,
                    _yes_no(entry.enabled),
                    entry.discovery_mode,
                    entry.discovery_provider,
                    entry.application_ats_provider,
                    entry.source_policy_status,
                    _yes_no(entry.canonical_company_name in ready_names),
                    _cli_cell(entry.official_careers_url or "Unknown"),
                ]
            )
        )


def _print_source_entry(entry: CompanyCareerSource, ready: bool) -> None:
    print(f"canonical_company_name: {entry.canonical_company_name}")
    print(f"aliases: {', '.join(entry.aliases) if entry.aliases else 'None'}")
    print(f"official_careers_url: {entry.official_careers_url or 'Unknown'}")
    print(f"careers_domain: {entry.careers_domain or 'Unknown'}")
    print(f"discovery_provider: {entry.discovery_provider}")
    print(f"application_ats_provider: {entry.application_ats_provider}")
    print(f"provider_evidence_url: {entry.provider_evidence_url or 'None'}")
    print(f"discovery_mode: {entry.discovery_mode}")
    print(f"source_identifier: {entry.source_identifier or 'None'}")
    print(f"source_policy_status: {entry.source_policy_status}")
    print(f"source_policy_notes: {entry.source_policy_notes or 'None'}")
    print(f"source_policy_reviewed_at: {entry.source_policy_reviewed_at or 'None'}")
    print(f"discovery_priority: {entry.priority}")
    print(f"enabled: {_yes_no(entry.enabled)}")
    print(f"automation_ready: {_yes_no(ready)}")
    print(f"parent_company: {entry.parent_company or 'None'}")
    print(f"shared_source_with: {entry.shared_source_with or 'None'}")
    print(f"location_filters: {', '.join(entry.location_filters) if entry.location_filters else 'None'}")
    print(f"domain_filters: {', '.join(entry.domain_filters) if entry.domain_filters else 'None'}")
    print(f"notes: {entry.notes or 'None'}")


def _print_source_validation(validation: CompanySourceValidationResult) -> None:
    print(f"status: {validation.status}")
    for issue in validation.issues:
        label = issue.company or "registry"
        print(f"- [{issue.severity}] {issue.code} ({label}.{issue.field}): {issue.message}")
    print(f"Totals: {validation.error_count} errors, {validation.warning_count} warnings")


def _print_source_coverage(reconciliation, target_config) -> None:
    print(f"total_target_companies: {reconciliation.total_target_companies}")
    print(f"registry_companies: {reconciliation.registry_companies}")
    print(f"matched_target_companies: {len(reconciliation.matched_target_companies)}")
    print(f"uncovered_target_companies: {len(reconciliation.uncovered_target_companies)}")
    print(f"automation_ready_companies: {len(reconciliation.automation_ready_companies)}")
    print(f"manual_only_companies: {len(reconciliation.manual_only_companies)}")
    print(f"needs_review_companies: {len(reconciliation.needs_review_companies)}")
    print(f"disabled_companies: {len(reconciliation.disabled_companies)}")
    print(f"orphan_registry_entries: {len(reconciliation.orphan_registry_entries)}")
    print(f"ambiguous_target_matches: {len(reconciliation.ambiguous_matches)}")
    core_domain = _core_domain_uncovered_targets(reconciliation.uncovered_target_companies, target_config)
    print(f"uncovered_core_domain_targets: {_list_cli(core_domain)}")
    print(f"automation_ready_list: {_list_cli(reconciliation.automation_ready_companies)}")
    print(f"needs_review_list: {_list_cli(reconciliation.needs_review_companies)}")
    print(f"manual_only_list: {_list_cli(reconciliation.manual_only_companies)}")
    print(f"disabled_list: {_list_cli(reconciliation.disabled_companies)}")
    print(f"orphan_registry_list: {_list_cli(reconciliation.orphan_registry_entries)}")
    if reconciliation.ambiguous_matches:
        for registry_name, targets in reconciliation.ambiguous_matches.items():
            print(f"ambiguous_match: {registry_name} -> {', '.join(targets)}")


def _source_reconciliation_status(entry, reconciliation) -> str:
    name = entry.canonical_company_name
    if name in reconciliation.exact_matches:
        return f"exact target match: {reconciliation.exact_matches[name]}"
    if name in reconciliation.alias_matches:
        return f"alias target match: {reconciliation.alias_matches[name]}"
    if name in reconciliation.ambiguous_matches:
        return "ambiguous target match: " + ", ".join(reconciliation.ambiguous_matches[name])
    if name in reconciliation.orphan_registry_entries:
        return "orphan registry entry"
    return "not matched"


def _core_domain_uncovered_targets(uncovered, target_config) -> list[str]:
    categories = target_config.get("target_companies", {})
    core_domain_names = []
    for category in ["profile_preferred", "high_fit_defense_primes", "radar_rf_ew_specialists", "space_sda_satcom"]:
        core_domain_names.extend(categories.get(category, []))
    core_domain_set = set(core_domain_names)
    return [target for target in uncovered if target in core_domain_set]


def _print_discovery_list(candidates) -> None:
    if not candidates:
        print("No discovery candidates found.")
        return
    print("ID | Status | Company | Title | Location | Work Model | Source")
    print("---|---|---|---|---|---|---")
    for candidate in candidates:
        company = candidate.company or candidate.customer or candidate.prime or "Unknown"
        source = candidate.canonical_source_name or candidate.source_name or candidate.lead_source_name or "Unknown"
        print(
            " | ".join(
                [
                    candidate.candidate_id,
                    candidate.discovery_status,
                    _cli_cell(company),
                    _cli_cell(candidate.title or "Unknown"),
                    _cli_cell(candidate.location or "Unknown"),
                    _cli_cell(candidate.work_model or "Unknown"),
                    _cli_cell(source),
                ]
            )
        )


def _print_discovery_candidate(candidate, validation_result=None, full: bool = False) -> None:
    data = candidate_to_dict(candidate)
    preview_fields = [
        "candidate_id",
        "discovery_status",
        "status_reason",
        "duplicate_of",
        "title",
        "company",
        "customer",
        "prime",
        "location",
        "work_model",
        "opportunity_type",
        "source_name",
        "source_external_id",
        "lead_source_name",
        "lead_source_url",
        "canonical_source_name",
        "canonical_source_url",
        "conflict_review_status",
        "human_notes",
    ]
    for field_name in preview_fields:
        value = data.get(field_name, "")
        if value:
            print(f"{field_name}: {value}")
    if validation_result is not None:
        print(f"validation_status: {validation_result.status}")
        for issue in validation_result.issues:
            print(f"validation_issue: [{issue.severity}] {issue.code}: {issue.message}")
    content = str(data.get("public_content", ""))
    if content:
        if full or len(content) <= 500:
            print("\npublic_content:")
            print(content)
        else:
            print("\npublic_content_preview:")
            print(content[:500].rstrip() + "...")


def _print_discovery_validation_results(results) -> None:
    if not results:
        print("No discovery candidates found.")
        return
    for result in results:
        label = result.candidate_id or (result.source_path.as_posix() if result.source_path else "unknown")
        print(f"{label}: {result.status}")
        if result.issues:
            for issue in result.issues:
                print(f"- [{issue.severity}] {issue.code}: {issue.message}")
        else:
            print("- [info] candidate_ok: Candidate passed discovery validation.")


def _print_discovery_scan_result(result, show_all: bool = False) -> None:
    print(f"Company: {result.company}")
    print(f"Provider: {result.provider}")
    print(f"Mode: {result.mode}")
    print(f"Fetched: {result.fetched_count}")
    print(f"Normalized: {result.normalized_count}")
    if result.mode == "write":
        print(f"Added to review inbox: {result.written_count}")
    else:
        print(f"Would add: {result.would_add_count}")
    print(f"Already known: {result.already_known_count}")
    print(f"Warnings: {result.warning_count}")
    if result.mode != "write":
        print("")
        print("No queue files were written. Re-run with --write to add new candidates.")
    if result.warnings:
        print("")
        print("Warning details:")
        for warning in result.warnings:
            print(f"- {_cli_cell(warning)}")
    if show_all:
        print("")
        print("ID | Title | Location | Work Model | Employment | Canonical URL")
        print("---|---|---|---|---|---")
        for candidate in result.candidates:
            print(
                " | ".join(
                    [
                        candidate.candidate_id,
                        _cli_cell(candidate.title or "Unknown"),
                        _cli_cell(candidate.location or "Unknown"),
                        _cli_cell(candidate.work_model or "Unknown"),
                        _cli_cell(_provider_employment_type(candidate)),
                        _cli_cell(candidate.canonical_source_url or "Unknown"),
                    ]
                )
            )


def _print_discovery_batch_result(result, show_all: bool = False) -> None:
    print("Discovery Batch Scan")
    print(f"Mode: {result.mode}")
    print("Selection: automation-ready structured public sources")
    print("Order: discovery priority, then canonical company name")
    print("")
    print("Company | Provider | Status | Fetched | Normalized | Would Add/Added | Known | Queue Failed | Warnings | Error")
    print("---|---|---|---:|---:|---:|---:|---:|---:|---")
    for outcome in result.outcomes:
        print(
            " | ".join(
                [
                    _cli_cell(outcome.company),
                    _cli_cell(outcome.provider),
                    outcome.status,
                    str(outcome.fetched_count),
                    str(outcome.normalized_count),
                    str(outcome.added_or_would_add_count),
                    str(outcome.already_known_count),
                    str(outcome.failed_write_count),
                    str(outcome.warning_count),
                    _cli_cell(outcome.error),
                ]
            )
        )
    if result.selection_error:
        print(f"selection_error: {_cli_cell(result.selection_error)}")

    print("")
    print("Aggregate Totals")
    print(f"selected_companies: {result.selected_count}")
    print(f"attempted_companies: {result.attempted_count}")
    print(f"completed_companies: {result.completed_count}")
    print(f"failed_companies: {result.failed_count}")
    print(f"fetched_postings: {result.fetched_count}")
    print(f"normalized_candidates: {result.normalized_count}")
    if result.mode == "write":
        print(f"added_to_review_inbox: {result.written_count}")
    else:
        print(f"would_add: {result.would_add_count}")
    print(f"already_known: {result.already_known_count}")
    print(f"queue_failed: {result.failed_write_count}")
    print(f"warnings: {result.warning_count}")

    if result.mode != "write":
        print("")
        print("No queue files were written. Re-run with --write to add new candidates.")
    else:
        print("")
        print(f"Added to review inbox: {result.written_count}")

    warning_outcomes = [outcome for outcome in result.outcomes if outcome.warnings]
    if warning_outcomes:
        print("")
        print("Warning details:")
        for outcome in warning_outcomes:
            for warning in outcome.warnings:
                print(f"- {outcome.company}: {_cli_cell(warning)}")

    if show_all:
        for outcome in result.outcomes:
            if not outcome.candidates:
                continue
            print("")
            print(f"{outcome.company} Candidates ({outcome.status})")
            print("ID | Disposition | Title | Location | Work Model | Employment | Canonical URL")
            print("---|---|---|---|---|---|---")
            for candidate in outcome.candidates:
                print(
                    " | ".join(
                        [
                            candidate.candidate_id,
                            _batch_candidate_disposition(candidate.candidate_id, outcome),
                            _cli_cell(candidate.title or "Unknown"),
                            _cli_cell(candidate.location or "Unknown"),
                            _cli_cell(candidate.work_model or "Unknown"),
                            _cli_cell(_provider_employment_type(candidate)),
                            _cli_cell(candidate.canonical_source_url or "Unknown"),
                        ]
                    )
                )


def _print_discovery_weekly_result(result, show_all: bool = False) -> None:
    print("Discovery Weekly Briefing")
    print(f"Mode: {result.mode}")
    print("Baseline policy: only explicit complete write runs advance each source baseline")
    print("")
    print("Company | Provider | Status | Coverage | Baseline | New | Updated | Unchanged | Closed? | Repost? | Indeterminate | Warnings")
    print("---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:")
    for source in result.source_outcomes:
        counts = source.change_counts
        coverage = (
            "complete"
            if source.coverage.complete
            else f"incomplete ({source.coverage.reason})"
        )
        print(
            " | ".join(
                [
                    _cli_cell(source.company),
                    _cli_cell(source.provider),
                    source.status,
                    _cli_cell(coverage),
                    source.baseline_status,
                    str(counts["new"]),
                    str(counts["updated"]),
                    str(counts["unchanged"]),
                    str(counts["possibly_closed"]),
                    str(counts["possible_repost"]),
                    str(counts["indeterminate"]),
                    str(len(source.warnings)),
                ]
            )
        )
    if result.batch_result.selection_error:
        print(f"selection_error: {_cli_cell(result.batch_result.selection_error)}")

    counts = result.change_counts
    print("")
    print("Aggregate Totals")
    print(f"selected_sources: {result.selected_count}")
    print(f"completed_sources: {result.completed_count}")
    print(f"complete_coverage_sources: {result.complete_count}")
    print(f"incomplete_sources: {result.incomplete_count}")
    print(f"failed_sources: {result.failed_count}")
    for classification in ["new", "updated", "unchanged", "possibly_closed", "possible_repost", "indeterminate"]:
        print(f"{classification}: {counts[classification]}")
    if result.mode == "write":
        print(f"added_to_review_inbox: {result.batch_result.written_count}")
    else:
        print(f"would_add: {result.batch_result.would_add_count}")
    print(f"already_known: {result.batch_result.already_known_count}")
    print(f"queue_failed: {result.batch_result.failed_write_count}")
    print(f"warnings: {result.warning_count}")

    print("")
    print("Review Queue Backlog")
    for status in sorted(result.queue_backlog):
        print(f"{status}: {result.queue_backlog[status]}")

    observations = weekly_display_observations(result, show_all=True) if show_all else []
    if show_all and observations:
        print("")
        print("Change | Company | ID | Title | Location | Reason | Canonical URL")
        print("---|---|---|---|---|---|---")
        for item in observations:
            print(
                " | ".join(
                    [
                        item.classification,
                        _cli_cell(item.company),
                        item.candidate_id,
                        _cli_cell(item.title or "Unknown"),
                        _cli_cell(item.location or "Unknown"),
                        _cli_cell(item.reason),
                        _cli_cell(item.canonical_url or "Unknown"),
                    ]
                )
            )

    warnings = [(source.company, warning) for source in result.source_outcomes for warning in source.warnings]
    if warnings:
        print("")
        print("Warning details:")
        for company, warning in warnings:
            print(f"- {company}: {_cli_cell(warning)}")

    print("")
    if result.mode == "write":
        print(f"Added to review inbox: {result.batch_result.written_count}")
        advanced = sum(1 for source in result.source_outcomes if source.baseline_advanced)
        print(f"Advanced source baselines: {advanced}")
    else:
        print("No queue files or baselines were written. Re-run with --write to add candidates and advance complete baselines.")


def _batch_candidate_disposition(candidate_id: str, outcome) -> str:
    if candidate_id in set(outcome.failed_write_candidate_ids):
        return "queue_failed"
    if candidate_id in set(outcome.written_candidate_ids):
        return "added"
    if candidate_id in set(outcome.already_known_candidate_ids):
        return "already_known"
    return "would_add"


def _print_discovery_shortlist(result) -> None:
    counts = result.counts_by_band
    print("Discovery Shortlist")
    print(f"Inbox candidates: {result.inbox_count}")
    print(f"Strong matches: {counts.get('strong_match', 0)}")
    print(f"Possible matches: {counts.get('possible_match', 0)}")
    print(f"Stretch matches: {counts.get('stretch_match', 0)}")
    print(f"Low priority: {counts.get('low_priority', 0)}")
    print(f"Insufficient data: {counts.get('insufficient_data', 0)}")
    if result.hidden_low_priority_count:
        print(f"Low-priority candidates hidden: {result.hidden_low_priority_count}")
    print("")
    print("Rank | Band | Relevance | Candidate ID | Company | Title | Location | Work Model | Why | Source URL")
    print("---:|---|---:|---|---|---|---|---|---|---")
    if not result.displayed_results:
        print("- | - | - | No displayed candidates | - | - | - | - | - | -")
        return
    for rank, item in enumerate(result.displayed_results, start=1):
        print(
            " | ".join(
                [
                    str(rank),
                    _cli_cell(item.band),
                    f"{item.relevance:.1f}",
                    _cli_cell(item.candidate_id),
                    _cli_cell(item.company),
                    _cli_cell(item.title),
                    _cli_cell(item.location),
                    _cli_cell(item.work_model),
                    _cli_cell(item.why),
                    _cli_cell(item.canonical_url or "Unknown"),
                ]
            )
        )
    print("")
    print("Discovery relevance is triage for human review, not the final opportunity score.")
    print(SHORTLIST_REVIEW_NOTE)


def _print_discovery_feedback_record(record, include_notes: bool = False) -> None:
    print(f"candidate_id: {record.candidate_id}")
    print(f"judgment: {record.judgment}")
    print(f"opportunity_lane: {record.opportunity_lane}")
    print(f"reason_tags: {_list_cli(record.reason_tags)}")
    print(f"predicted_band_at_review: {record.predicted_band_at_review}")
    print(f"relevance_score_at_review: {record.relevance_score_at_review:.1f}")
    print(f"created_at: {record.created_at}")
    print(f"updated_at: {record.updated_at}")
    if include_notes and record.notes:
        print(f"notes: {record.notes}")


def _print_discovery_feedback_list(records) -> None:
    if not records:
        print("No discovery feedback records found.")
        return
    print("Candidate ID | Judgment | Lane | Reasons | Review Band | Review Score | Updated")
    print("---|---|---|---|---|---:|---")
    for record in records:
        print(
            " | ".join(
                [
                    _cli_cell(record.candidate_id),
                    _cli_cell(record.judgment),
                    _cli_cell(record.opportunity_lane),
                    _cli_cell(_list_cli(record.reason_tags)),
                    _cli_cell(record.predicted_band_at_review),
                    f"{record.relevance_score_at_review:.1f}",
                    _cli_cell(record.updated_at),
                ]
            )
        )


def _print_discovery_feedback_sample(result) -> None:
    print("Discovery Feedback Sample")
    print(f"Inbox candidates: {result.inbox_count}")
    print(f"Filtered population: {result.population_count}")
    print(f"Eligible candidates: {result.eligible_count}")
    print(f"Pending labels: {result.pending_count}")
    print(f"Reviewed labels: {result.reviewed_count}")
    print(f"Displayed rows: {len(result.rows)}")
    print(f"Limit: {result.limit}")
    print(f"Band filters: {_list_cli(result.band_filters) if result.band_filters else 'all'}")
    print(f"Include reviewed: {_yes_no(result.include_reviewed)}")
    print(f"Sample bands: {_dict_cli(result.counts_by_band)}")
    if result.warnings:
        print("")
        print("Feedback warnings:")
        for warning in result.warnings:
            print(f"- {_cli_cell(warning)}")
    print("")
    print("Rank | Band | Relevance | Reviewed | Candidate ID | Company | Title | Location | Work Model | Why")
    print("---:|---|---:|---|---|---|---|---|---|---")
    if not result.rows:
        print("- | - | - | - | No eligible candidates | - | - | - | - | -")
        return
    for rank, row in enumerate(result.rows, start=1):
        print(
            " | ".join(
                [
                    str(rank),
                    _cli_cell(row.band),
                    f"{row.relevance:.1f}",
                    _yes_no(row.reviewed),
                    _cli_cell(row.candidate_id),
                    _cli_cell(row.company),
                    _cli_cell(row.title),
                    _cli_cell(row.location),
                    _cli_cell(row.work_model),
                    _cli_cell(row.why),
                ]
            )
        )


def _print_discovery_feedback_progress(result) -> None:
    print("Discovery Feedback Progress")
    print(f"Inbox candidates: {result.inbox_count}")
    print(f"Reviewed labels: {result.reviewed_count}")
    print(f"Pending labels: {result.pending_count}")
    print(f"Feedback records: {result.total_feedback_records}")
    print(f"Valid feedback records: {result.valid_feedback_records}")
    print(f"Invalid feedback records: {result.invalid_feedback_records}")
    print(f"Orphan feedback records: {result.orphan_feedback_records}")
    if result.warnings:
        print("")
        print("Feedback warnings:")
        for warning in result.warnings:
            print(f"- {_cli_cell(warning)}")
    print("")
    print("Band | Total | Reviewed | Pending")
    print("---|---:|---:|---:")
    if result.band_counts:
        for item in result.band_counts:
            print(f"{_cli_cell(item.label)} | {item.total} | {item.reviewed} | {item.pending}")
    else:
        print("- | 0 | 0 | 0")
    print("")
    print("Company | Total | Reviewed | Pending")
    print("---|---:|---:|---:")
    if result.company_counts:
        for item in result.company_counts:
            print(f"{_cli_cell(item.label)} | {item.total} | {item.reviewed} | {item.pending}")
    else:
        print("- | 0 | 0 | 0")


def _print_discovery_feedback_validation_results(results) -> None:
    if not results:
        print("No discovery feedback records found.")
        return
    for result in results:
        label = result.candidate_id or (result.source_path.as_posix() if result.source_path else "unknown")
        print(f"{label}: {result.status}")
        if result.issues:
            for issue in result.issues:
                print(f"- [{issue.severity}] {issue.code}: {issue.message}")
        else:
            print("- [info] feedback_ok: Feedback passed discovery feedback validation.")


def _print_discovery_calibration(result) -> None:
    print("Discovery Feedback Calibration")
    print("Scope: discovery-triage metrics, not final career scoring accuracy")
    print(f"Feedback records: {result.total_feedback_records}")
    print(f"Evaluated records: {result.evaluated_records}")
    print(f"Orphan feedback records skipped: {result.orphan_feedback_records}")
    print(f"Agreement: {result.agreement_count}")
    print(f"Disagreement: {result.disagreement_count}")
    print(f"False positives: {result.false_positive_count}")
    print(f"False negatives: {result.false_negative_count}")
    print(f"Maybe excluded: {result.maybe_excluded_count}")
    print(f"Precision: {_metric_cli(result.precision)}")
    print(f"Recall: {_metric_cli(result.recall)}")
    print(f"By judgment: {_dict_cli(result.counts_by_judgment)}")
    print(f"By lane: {_dict_cli(result.counts_by_lane)}")
    print(f"By current band: {_dict_cli(result.counts_by_current_band)}")
    print(f"Common reason tags: {_dict_cli(result.reason_tag_counts)}")
    print("")
    print("Outcome | Candidate ID | Human Judgment | Lane | Review Band | Current Band | Current Score | Company | Title | Reasons")
    print("---|---|---|---|---|---|---:|---|---|---")
    if not result.disagreement_rows:
        print("- | - | - | - | - | - | - | No disagreements | - | -")
        return
    for row in result.disagreement_rows:
        print(
            " | ".join(
                [
                    _cli_cell(row.outcome),
                    _cli_cell(row.candidate_id),
                    _cli_cell(row.human_judgment),
                    _cli_cell(row.opportunity_lane),
                    _cli_cell(row.predicted_band_at_review),
                    _cli_cell(row.current_band),
                    f"{row.current_relevance_score:.1f}",
                    _cli_cell(row.company),
                    _cli_cell(row.title),
                    _cli_cell(_list_cli(row.reason_tags)),
                ]
            )
        )


def _provider_employment_type(candidate) -> str:
    for field_name in ["ashby_employment_type", "lever_commitment"]:
        value = candidate.extra_fields.get(field_name, "")
        if value:
            return str(value)
    if candidate.opportunity_type and candidate.opportunity_type != "unknown":
        return candidate.opportunity_type
    return "Unknown"


def _cli_cell(value: object) -> str:
    return str(value).replace("|", "/").replace("\n", " ").strip()


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def _list_cli(values) -> str:
    if not values:
        return "none"
    return ", ".join(str(value) for value in values)


def _dict_cli(values) -> str:
    if not values:
        return "none"
    return ", ".join(f"{key}={value}" for key, value in values.items())


def _metric_cli(value) -> str:
    if value is None:
        return "n/a"
    return f"{value:.3f}"


if __name__ == "__main__":
    raise SystemExit(main())
