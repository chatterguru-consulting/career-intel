"""Read-only Companies and Source Coverage workspace model."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from .simple_yaml import safe_load_yaml
from .company_sources import (
    AGGREGATOR_DOMAINS,
    STALE_REVIEW_DAYS,
    CompanyCareerSource,
    CompanyCareerSourceRegistry,
    CompanySourceReconciliation,
    CompanySourceRegistryError,
    CompanySourceValidationIssue,
    CompanySourceValidationResult,
    load_company_career_source_registry,
    normalize_company_name,
    reconcile_company_sources,
    validate_company_source_registry,
)
from .target_companies import target_company_terms

READINESS_ORDER = (
    "automation_ready",
    "manual_only",
    "needs_review",
    "disabled",
    "uncovered_target",
)
READINESS_LABELS = {
    "automation_ready": "Automation ready",
    "manual_only": "Manual only",
    "needs_review": "Needs review",
    "disabled": "Disabled",
    "uncovered_target": "Uncovered target",
}
PRIORITY_ORDER = ("critical", "high", "medium", "watch", "unlisted")
PRIORITY_LABELS = {
    "critical": "Critical (scan order)",
    "high": "High (scan order)",
    "medium": "Medium (scan order)",
    "watch": "Watch (scan order)",
    "unlisted": "Unlisted",
}
FRESHNESS_LABELS = {
    "fresh": "Current",
    "stale": "Stale",
    "unreviewed": "Not reviewed",
    "invalid": "Invalid date",
}


@dataclass(frozen=True)
class CompanyCoverageNotice:
    severity: str
    message: str


@dataclass(frozen=True)
class CompanyCoverageRow:
    company: str
    aliases: tuple[str, ...]
    relationship: str
    parent_company: str
    shared_source_with: str
    scan_priority: str
    official_careers_url: str
    raw_official_careers_url: str
    discovery_provider: str
    application_ats_provider: str
    discovery_mode: str
    source_policy_status: str
    readiness: str
    policy_reviewed_at: str
    review_freshness: str
    review_freshness_detail: str
    location_hints: tuple[str, ...]
    domain_hints: tuple[str, ...]
    validation_issues: tuple[CompanySourceValidationIssue, ...]
    gap_reason: str
    in_target_list: bool
    in_registry: bool
    target_categories: tuple[str, ...] = ()

    @property
    def display_label(self) -> str:
        return f"{self.company} ({READINESS_LABELS.get(self.readiness, self.readiness)})"


@dataclass(frozen=True)
class CompanyCoverageSummary:
    total_targets: int = 0
    matched_targets: int = 0
    uncovered_targets: int = 0
    registry_entries: int = 0
    automation_ready_count: int = 0
    manual_only_count: int = 0
    needs_review_count: int = 0
    disabled_count: int = 0
    orphan_registry_count: int = 0
    validation_error_count: int = 0
    validation_warning_count: int = 0


@dataclass(frozen=True)
class CompanyCoverageWorkspace:
    rows: tuple[CompanyCoverageRow, ...]
    summary: CompanyCoverageSummary
    notices: tuple[CompanyCoverageNotice, ...] = ()
    global_issues: tuple[CompanySourceValidationIssue, ...] = ()
    registry_available: bool = False
    target_config_available: bool = False


def load_company_coverage_workspace(
    root: Path,
    *,
    today: date | None = None,
) -> CompanyCoverageWorkspace:
    """Build a read-only coverage view from committed public-safe YAML configs.

    Never reads private local company notes, never performs network requests,
    and never modifies files on disk.
    """
    root = Path(root).resolve()
    current_date = today or date.today()
    notices: list[CompanyCoverageNotice] = []

    target_config, target_available = _load_public_target_config(root, notices)
    registry, registry_available = _load_registry(root, notices)

    if registry is None:
        rows = _rows_from_targets_only(target_config)
        summary = CompanyCoverageSummary(
            total_targets=len(rows),
            uncovered_targets=len(rows),
        )
        return CompanyCoverageWorkspace(
            rows=rows,
            summary=summary,
            notices=tuple(notices),
            global_issues=(),
            registry_available=False,
            target_config_available=target_available,
        )

    validation = validate_company_source_registry(registry, today=current_date)
    reconciliation = reconcile_company_sources(
        target_config, registry, validation=validation
    )
    global_issues = tuple(
        issue for issue in validation.issues if not issue.company.strip()
    )
    for issue in global_issues:
        notices.append(
            CompanyCoverageNotice(
                "error" if issue.severity == "error" else "warning",
                f"Registry validation ({issue.field}): {issue.message}",
            )
        )

    rows = _build_rows(
        registry=registry,
        target_config=target_config,
        validation=validation,
        reconciliation=reconciliation,
        current_date=current_date,
    )
    summary = _build_summary(rows, validation, reconciliation)
    return CompanyCoverageWorkspace(
        rows=rows,
        summary=summary,
        notices=tuple(notices),
        global_issues=global_issues,
        registry_available=registry_available,
        target_config_available=target_available,
    )


def filter_company_coverage(
    rows: Sequence[CompanyCoverageRow],
    *,
    readiness: Iterable[str] = (),
    providers: Iterable[str] = (),
    priorities: Iterable[str] = (),
    search_query: str = "",
) -> tuple[CompanyCoverageRow, ...]:
    """Deterministically filter and sort company coverage rows."""
    readiness_filter = {value for value in readiness if value}
    provider_filter = {value.casefold() for value in providers if value}
    priority_filter = {value.casefold() for value in priorities if value}
    query = search_query.strip().casefold()

    filtered: list[CompanyCoverageRow] = []
    for row in rows:
        if readiness_filter and row.readiness not in readiness_filter:
            continue
        if provider_filter and row.discovery_provider.casefold() not in provider_filter:
            continue
        if priority_filter and row.scan_priority.casefold() not in priority_filter:
            continue
        if query and not _matches_query(row, query):
            continue
        filtered.append(row)

    return tuple(sorted(filtered, key=_row_sort_key))


def safe_official_careers_url(value: str) -> str:
    """Return an http(s) official careers URL only if it passes safety checks."""
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        return ""
    if parsed.username or parsed.password or parsed.fragment:
        return ""
    if host in AGGREGATOR_DOMAINS or any(
        host.endswith(f".{domain}") for domain in AGGREGATOR_DOMAINS
    ):
        return ""
    return text


def _load_public_target_config(
    root: Path, notices: list[CompanyCoverageNotice]
) -> tuple[dict[str, Any], bool]:
    path = root / "config" / "target_companies.yaml"
    if not path.exists():
        notices.append(
            CompanyCoverageNotice(
                "warning",
                "Target company configuration (config/target_companies.yaml) was not found; showing registry entries only.",
            )
        )
        return {"target_companies": {}, "aliases": {}, "scoring": {}}, False
    try:
        raw = safe_load_yaml(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError) as exc:
        notices.append(
            CompanyCoverageNotice(
                "error",
                f"Could not read config/target_companies.yaml: {type(exc).__name__}",
            )
        )
        return {"target_companies": {}, "aliases": {}, "scoring": {}}, False
    if raw is not None and not isinstance(raw, Mapping):
        notices.append(
            CompanyCoverageNotice(
                "error",
                "config/target_companies.yaml must contain a YAML mapping.",
            )
        )
        return {"target_companies": {}, "aliases": {}, "scoring": {}}, False
    # Deliberately load only committed public-safe YAML (never local private notes).
    return (
        {
            "target_companies": raw.get("target_companies", {}) if isinstance(raw, Mapping) else {},
            "aliases": raw.get("aliases", {}) if isinstance(raw, Mapping) else {},
            "scoring": raw.get("scoring", {}) if isinstance(raw, Mapping) else {},
        },
        True,
    )


def _load_registry(
    root: Path, notices: list[CompanyCoverageNotice]
) -> tuple[CompanyCareerSourceRegistry | None, bool]:
    path = root / "config" / "company_career_sources.yaml"
    if not path.exists():
        notices.append(
            CompanyCoverageNotice(
                "warning",
                "Company source registry (config/company_career_sources.yaml) was not found.",
            )
        )
        return None, False
    try:
        return load_company_career_source_registry(path), True
    except CompanySourceRegistryError as exc:
        notices.append(
            CompanyCoverageNotice(
                "error",
                f"Company source registry could not be loaded: {exc}",
            )
        )
        return None, False


def _rows_from_targets_only(
    target_config: Mapping[str, Any],
) -> tuple[CompanyCoverageRow, ...]:
    categories_by_target = _categories_by_target(target_config)
    terms = target_company_terms(target_config)
    rows: list[CompanyCoverageRow] = []
    for target, all_terms in terms.items():
        aliases = tuple(
            term
            for term in all_terms
            if normalize_company_name(term) != normalize_company_name(target)
        )
        rows.append(
            CompanyCoverageRow(
                company=target,
                aliases=aliases,
                relationship="",
                parent_company="",
                shared_source_with="",
                scan_priority="unlisted",
                official_careers_url="",
                raw_official_careers_url="",
                discovery_provider="none",
                application_ats_provider="none",
                discovery_mode="uncovered",
                source_policy_status="uncovered",
                readiness="uncovered_target",
                policy_reviewed_at="",
                review_freshness="unreviewed",
                review_freshness_detail="Not reviewed",
                location_hints=(),
                domain_hints=(),
                validation_issues=(),
                gap_reason="Company source registry is unavailable.",
                in_target_list=True,
                in_registry=False,
                target_categories=categories_by_target.get(target, ()),
            )
        )
    return tuple(sorted(rows, key=_row_sort_key))


def _build_rows(
    *,
    registry: CompanyCareerSourceRegistry,
    target_config: Mapping[str, Any],
    validation: CompanySourceValidationResult,
    reconciliation: CompanySourceReconciliation,
    current_date: date,
) -> tuple[CompanyCoverageRow, ...]:
    categories_by_target = _categories_by_target(target_config)
    target_aliases = _aliases_by_target(target_config)
    issues_by_company: dict[str, list[CompanySourceValidationIssue]] = {}
    has_global_error = False
    for issue in validation.issues:
        if issue.company.strip():
            issues_by_company.setdefault(issue.company, []).append(issue)
        elif issue.severity == "error":
            has_global_error = True

    matched_by_entry: dict[str, str] = {}
    matched_by_entry.update(reconciliation.exact_matches)
    matched_by_entry.update(reconciliation.alias_matches)

    domain_members: dict[str, list[str]] = {}
    for entry in registry.companies:
        if entry.careers_domain:
            domain_members.setdefault(entry.careers_domain.lower(), []).append(
                entry.canonical_company_name
            )

    rows: list[CompanyCoverageRow] = []
    for entry in registry.companies:
        company_issues = tuple(
            sorted(
                issues_by_company.get(entry.canonical_company_name, ()),
                key=lambda item: (0 if item.severity == "error" else 1, item.code),
            )
        )
        matched_target = matched_by_entry.get(entry.canonical_company_name, "")
        merged_aliases = _merge_aliases(
            entry.canonical_company_name,
            entry.aliases,
            target_aliases.get(matched_target, ()),
        )
        readiness = _classify_readiness(
            entry,
            company_issues=company_issues,
            has_global_error=has_global_error,
        )
        freshness, freshness_detail = _review_freshness(
            entry.source_policy_reviewed_at, current_date
        )
        relationship = _relationship_summary(entry, domain_members)
        safe_url = safe_official_careers_url(entry.official_careers_url)
        gap_reason = _concise_gap_reason(
            entry=entry,
            readiness=readiness,
            company_issues=company_issues,
            has_global_error=has_global_error,
            ambiguous_targets=reconciliation.ambiguous_matches.get(
                entry.canonical_company_name, ()
            ),
            in_target_list=bool(matched_target),
            safe_url=safe_url,
        )
        rows.append(
            CompanyCoverageRow(
                company=entry.canonical_company_name,
                aliases=merged_aliases,
                relationship=relationship,
                parent_company=entry.parent_company,
                shared_source_with=entry.shared_source_with,
                scan_priority=entry.priority
                if entry.priority in PRIORITY_ORDER
                else "unlisted",
                official_careers_url=safe_url,
                raw_official_careers_url=entry.official_careers_url,
                discovery_provider=entry.discovery_provider or "unknown",
                application_ats_provider=entry.application_ats_provider or "unknown",
                discovery_mode=entry.discovery_mode or "unknown",
                source_policy_status=entry.source_policy_status or "needs_review",
                readiness=readiness,
                policy_reviewed_at=entry.source_policy_reviewed_at,
                review_freshness=freshness,
                review_freshness_detail=freshness_detail,
                location_hints=tuple(entry.location_filters),
                domain_hints=tuple(entry.domain_filters),
                validation_issues=company_issues,
                gap_reason=gap_reason,
                in_target_list=bool(matched_target),
                in_registry=True,
                target_categories=categories_by_target.get(matched_target, ()),
            )
        )

    for target in reconciliation.uncovered_target_companies:
        rows.append(
            CompanyCoverageRow(
                company=target,
                aliases=target_aliases.get(target, ()),
                relationship="",
                parent_company="",
                shared_source_with="",
                scan_priority="unlisted",
                official_careers_url="",
                raw_official_careers_url="",
                discovery_provider="none",
                application_ats_provider="none",
                discovery_mode="uncovered",
                source_policy_status="uncovered",
                readiness="uncovered_target",
                policy_reviewed_at="",
                review_freshness="unreviewed",
                review_freshness_detail="Not reviewed",
                location_hints=(),
                domain_hints=(),
                validation_issues=(),
                gap_reason="Target company has no registry entry yet.",
                in_target_list=True,
                in_registry=False,
                target_categories=categories_by_target.get(target, ()),
            )
        )

    return tuple(sorted(rows, key=_row_sort_key))


def _build_summary(
    rows: Sequence[CompanyCoverageRow],
    validation: CompanySourceValidationResult,
    reconciliation: CompanySourceReconciliation,
) -> CompanyCoverageSummary:
    return CompanyCoverageSummary(
        total_targets=reconciliation.total_target_companies,
        matched_targets=len(reconciliation.matched_target_companies),
        uncovered_targets=len(reconciliation.uncovered_target_companies),
        registry_entries=reconciliation.registry_companies,
        automation_ready_count=sum(
            1 for row in rows if row.readiness == "automation_ready"
        ),
        manual_only_count=sum(1 for row in rows if row.readiness == "manual_only"),
        needs_review_count=sum(1 for row in rows if row.readiness == "needs_review"),
        disabled_count=sum(1 for row in rows if row.readiness == "disabled"),
        orphan_registry_count=len(reconciliation.orphan_registry_entries),
        validation_error_count=validation.error_count,
        validation_warning_count=validation.warning_count,
    )


def _classify_readiness(
    entry: CompanyCareerSource,
    *,
    company_issues: Sequence[CompanySourceValidationIssue],
    has_global_error: bool,
) -> str:
    has_company_error = any(issue.severity == "error" for issue in company_issues)
    if entry.is_automation_ready and not has_company_error and not has_global_error:
        return "automation_ready"
    if not entry.enabled or entry.source_policy_status == "disabled":
        return "disabled"
    if (
        entry.discovery_mode == "manual_only"
        or entry.source_policy_status == "manual_only"
    ):
        return "manual_only"
    return "needs_review"


def _review_freshness(reviewed_at: str, current_date: date) -> tuple[str, str]:
    text = str(reviewed_at or "").strip()
    if not text:
        return "unreviewed", "Not reviewed"
    try:
        reviewed = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return "invalid", f"Invalid date ({text})"
    age_days = (current_date - reviewed).days
    if age_days > STALE_REVIEW_DAYS:
        return "stale", f"Stale ({text}, {age_days}d ago)"
    if age_days < 0:
        return "fresh", f"Reviewed {text}"
    return "fresh", f"Reviewed {text} ({age_days}d ago)"


def _relationship_summary(
    entry: CompanyCareerSource, domain_members: Mapping[str, list[str]]
) -> str:
    parts: list[str] = []
    if entry.parent_company:
        parts.append(f"Parent: {entry.parent_company}")
    if entry.shared_source_with:
        parts.append(f"Shared source: {entry.shared_source_with}")
    if not entry.shared_source_with and entry.careers_domain:
        peers = [
            name
            for name in domain_members.get(entry.careers_domain.lower(), ())
            if name != entry.canonical_company_name
        ]
        if peers:
            parts.append("Shared domain with: " + ", ".join(sorted(peers)))
    return " | ".join(parts)


def _concise_gap_reason(
    *,
    entry: CompanyCareerSource,
    readiness: str,
    company_issues: Sequence[CompanySourceValidationIssue],
    has_global_error: bool,
    ambiguous_targets: Sequence[str],
    in_target_list: bool,
    safe_url: str,
) -> str:
    reasons: list[str] = []
    for issue in company_issues:
        if issue.severity == "error":
            reasons.append(f"Error: {issue.message}")
    if has_global_error and entry.is_automation_ready:
        reasons.append("Blocked by registry-level validation error.")
    if ambiguous_targets:
        reasons.append(
            "Ambiguous target match: " + ", ".join(sorted(ambiguous_targets)) + "."
        )
    if entry.official_careers_url and not safe_url:
        reasons.append("Official careers link suppressed by URL safety check.")
    if not reasons:
        warnings = [issue.message for issue in company_issues if issue.severity == "warning"]
        if warnings:
            reasons.append(warnings[0])
    if not reasons:
        if readiness == "automation_ready":
            if not in_target_list:
                return "Automation ready (registry-only; not in target_companies.yaml)."
            return "Automation ready."
        if readiness == "disabled":
            return "Disabled in registry."
        if readiness == "manual_only":
            return "Manual-only source; not automated."
        if entry.discovery_provider == "unknown":
            return "Discovery provider and policy approval still require review."
        return "Policy review required before automation."
    return " ".join(reasons[:2])


def _categories_by_target(
    target_config: Mapping[str, Any],
) -> dict[str, tuple[str, ...]]:
    categories_raw = target_config.get("target_companies", {})
    if not isinstance(categories_raw, Mapping):
        return {}
    mapping: dict[str, list[str]] = {}
    for category, names in categories_raw.items():
        if not isinstance(names, list):
            continue
        for name in names:
            key = str(name).strip()
            if key:
                mapping.setdefault(key, [])
                if str(category) not in mapping[key]:
                    mapping[key].append(str(category))
    return {key: tuple(values) for key, values in mapping.items()}


def _aliases_by_target(
    target_config: Mapping[str, Any],
) -> dict[str, tuple[str, ...]]:
    terms = target_company_terms(target_config)
    output: dict[str, tuple[str, ...]] = {}
    for canonical, all_terms in terms.items():
        norm_canonical = normalize_company_name(canonical)
        aliases = [
            term
            for term in all_terms
            if normalize_company_name(term) != norm_canonical
        ]
        output[canonical] = tuple(aliases)
    return output


def _merge_aliases(
    canonical: str,
    entry_aliases: Sequence[str],
    target_aliases: Sequence[str],
) -> tuple[str, ...]:
    canonical_norm = normalize_company_name(canonical)
    seen: set[str] = {canonical_norm}
    merged: list[str] = []
    for item in (*entry_aliases, *target_aliases):
        norm = normalize_company_name(item)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        merged.append(item)
    return tuple(merged)


def _matches_query(row: CompanyCoverageRow, query: str) -> bool:
    haystack = " ".join(
        (
            row.company,
            " ".join(row.aliases),
            row.relationship,
            row.discovery_provider,
            row.discovery_mode,
            row.source_policy_status,
            " ".join(row.location_hints),
            " ".join(row.domain_hints),
            row.gap_reason,
        )
    ).casefold()
    return query in haystack


def _row_sort_key(row: CompanyCoverageRow) -> tuple[int, int, str]:
    readiness_rank = (
        READINESS_ORDER.index(row.readiness)
        if row.readiness in READINESS_ORDER
        else len(READINESS_ORDER)
    )
    priority_rank = (
        PRIORITY_ORDER.index(row.scan_priority)
        if row.scan_priority in PRIORITY_ORDER
        else len(PRIORITY_ORDER)
    )
    return (readiness_rank, priority_rank, row.company.casefold())
