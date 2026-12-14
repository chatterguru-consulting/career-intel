"""Company career-source registry and target-company reconciliation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence
from urllib.parse import urlparse

import yaml

from .simple_yaml import safe_load_yaml
from .target_companies import target_company_terms


SCHEMA_VERSION = "1"
DISCOVERY_MODES = {"structured_api", "public_career_page", "manual_only", "unknown"}
DISCOVERY_PROVIDERS = {
    "ashby",
    "greenhouse",
    "lever",
    "workday",
    "icims",
    "jhuapl",
    "phenom",
    "smartrecruiters",
    "successfactors",
    "taleo",
    "custom",
    "unknown",
}
APPLICATION_ATS_PROVIDERS = {
    "ashby",
    "brassring",
    "greenhouse",
    "lever",
    "workday",
    "icims",
    "phenom",
    "smartrecruiters",
    "successfactors",
    "taleo",
    "custom",
    "unknown",
}
SOURCE_POLICY_STATUSES = {
    "approved_structured_public",
    "approved_public_page",
    "manual_only",
    "needs_review",
    "disabled",
}
PRIORITIES = {"critical", "high", "medium", "watch"}
AGGREGATOR_DOMAINS = {
    "linkedin.com",
    "www.linkedin.com",
    "indeed.com",
    "www.indeed.com",
    "google.com",
    "www.google.com",
    "clearancejobs.com",
    "www.clearancejobs.com",
    "ziprecruiter.com",
    "www.ziprecruiter.com",
    "glassdoor.com",
    "www.glassdoor.com",
}
ENTRY_FIELDS = {
    "canonical_company_name",
    "aliases",
    "official_careers_url",
    "careers_domain",
    "ats_provider",
    "discovery_provider",
    "application_ats_provider",
    "provider_evidence_url",
    "discovery_mode",
    "source_identifier",
    "source_policy_status",
    "source_policy_notes",
    "source_policy_reviewed_at",
    "priority",
    "enabled",
    "parent_company",
    "shared_source_with",
    "location_filters",
    "domain_filters",
    "notes",
}
SOURCE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9.-]+(?<!-)$")
STALE_REVIEW_DAYS = 365


class CompanySourceRegistryError(RuntimeError):
    """Expected registry load or lookup failure."""


@dataclass
class CompanyCareerSource:
    canonical_company_name: str
    aliases: List[str] = field(default_factory=list)
    official_careers_url: str = ""
    careers_domain: str = ""
    discovery_provider: str = "unknown"
    application_ats_provider: str = "unknown"
    provider_evidence_url: str = ""
    discovery_mode: str = "unknown"
    source_identifier: str = ""
    source_policy_status: str = "needs_review"
    source_policy_notes: str = ""
    source_policy_reviewed_at: str = ""
    priority: str = "watch"
    enabled: bool = False
    parent_company: str = ""
    shared_source_with: str = ""
    location_filters: List[str] = field(default_factory=list)
    domain_filters: List[str] = field(default_factory=list)
    notes: str = ""
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    @property
    def ats_provider(self) -> str:
        """Backward-compatible alias for the public discovery provider."""
        return self.discovery_provider

    @property
    def is_automation_ready(self) -> bool:
        if not self.enabled:
            return False
        if not self.official_careers_url:
            return False
        if self.discovery_provider not in DISCOVERY_PROVIDERS - {"unknown"}:
            return False
        if not self.provider_evidence_url:
            return False
        if self.discovery_mode == "structured_api":
            return (
                self.source_policy_status == "approved_structured_public"
                and bool(self.source_identifier)
                and bool(self.source_policy_reviewed_at)
            )
        if self.discovery_mode == "public_career_page":
            return self.source_policy_status == "approved_public_page" and bool(self.source_policy_reviewed_at)
        return False


@dataclass
class CompanyCareerSourceRegistry:
    schema_version: str
    companies: List[CompanyCareerSource] = field(default_factory=list)
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    def find(self, company_query: str) -> CompanyCareerSource:
        matches = self.find_all(company_query)
        if not matches:
            raise CompanySourceRegistryError(f"Company source not found: {company_query}")
        if len(matches) > 1:
            names = ", ".join(entry.canonical_company_name for entry in matches)
            raise CompanySourceRegistryError(f"Company source query is ambiguous: {company_query} -> {names}")
        return matches[0]

    def find_all(self, company_query: str) -> List[CompanyCareerSource]:
        normalized = normalize_company_name(company_query)
        matches: List[CompanyCareerSource] = []
        for entry in self.companies:
            terms = [entry.canonical_company_name] + entry.aliases
            if normalized in {normalize_company_name(term) for term in terms}:
                matches.append(entry)
        return matches

    def automation_ready_entries(self, validation: "CompanySourceValidationResult | None" = None) -> List[CompanyCareerSource]:
        validation = validation or validate_company_source_registry(self)
        blocked_companies = {
            issue.company
            for issue in validation.issues
            if issue.severity == "error" and issue.company
        }
        if any(issue.severity == "error" and not issue.company for issue in validation.issues):
            return []
        return [
            entry
            for entry in self.companies
            if entry.is_automation_ready and entry.canonical_company_name not in blocked_companies
        ]


@dataclass
class CompanySourceValidationIssue:
    severity: str
    code: str
    company: str
    field: str
    message: str


@dataclass
class CompanySourceValidationResult:
    issues: List[CompanySourceValidationIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")

    @property
    def status(self) -> str:
        if self.error_count:
            return "error"
        if self.warning_count:
            return "warning"
        return "ok"


@dataclass
class CompanySourceReconciliation:
    total_target_companies: int
    registry_companies: int
    matched_target_companies: List[str] = field(default_factory=list)
    exact_matches: Dict[str, str] = field(default_factory=dict)
    alias_matches: Dict[str, str] = field(default_factory=dict)
    ambiguous_matches: Dict[str, List[str]] = field(default_factory=dict)
    uncovered_target_companies: List[str] = field(default_factory=list)
    orphan_registry_entries: List[str] = field(default_factory=list)
    automation_ready_companies: List[str] = field(default_factory=list)
    manual_only_companies: List[str] = field(default_factory=list)
    needs_review_companies: List[str] = field(default_factory=list)
    disabled_companies: List[str] = field(default_factory=list)


def load_company_career_source_registry(path: Path) -> CompanyCareerSourceRegistry:
    """Load a public-safe company career-source registry from YAML."""
    path = Path(path)
    try:
        raw = safe_load_yaml(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise CompanySourceRegistryError(f"Malformed YAML in {path}: {exc}") from exc
    except OSError as exc:
        raise CompanySourceRegistryError(f"Could not read company source registry: {path}") from exc

    if not isinstance(raw, Mapping):
        raise CompanySourceRegistryError("Company source registry must be a YAML mapping.")

    schema_version = str(raw.get("schema_version", "")).strip()
    companies_raw = raw.get("companies")
    if not isinstance(companies_raw, list):
        raise CompanySourceRegistryError("Company source registry requires a 'companies' list.")

    extra = {str(key): value for key, value in raw.items() if key not in {"schema_version", "companies"}}
    companies: List[CompanyCareerSource] = []
    for index, item in enumerate(companies_raw):
        if not isinstance(item, Mapping):
            raise CompanySourceRegistryError(f"Company source entry {index} must be a mapping.")
        companies.append(_entry_from_mapping(item, index=index))
    return CompanyCareerSourceRegistry(schema_version=schema_version, companies=companies, extra_fields=extra)


def validate_company_source_registry(
    registry: CompanyCareerSourceRegistry,
    today: date | None = None,
) -> CompanySourceValidationResult:
    result = CompanySourceValidationResult()
    current_date = today or date.today()

    if registry.schema_version != SCHEMA_VERSION:
        _add(result, "error", "unsupported_schema_version", "", "schema_version", f"Schema version must be {SCHEMA_VERSION}.")
    if not registry.companies:
        _add(result, "error", "missing_companies", "", "companies", "Registry must contain at least one company.")

    canonical_seen: Dict[str, str] = {}
    alias_seen: Dict[str, str] = {}
    url_seen: Dict[str, str] = {}
    domain_seen: Dict[str, str] = {}
    source_seen: Dict[tuple[str, str], str] = {}

    for entry in registry.companies:
        company = entry.canonical_company_name
        normalized_company = normalize_company_name(company)
        if not company.strip():
            _add(result, "error", "missing_canonical_company_name", company, "canonical_company_name", "Canonical company name is required.")
        elif normalized_company in canonical_seen:
            _add(result, "error", "duplicate_canonical_company", company, "canonical_company_name", f"Duplicate company identity also used by {canonical_seen[normalized_company]}.")
        else:
            canonical_seen[normalized_company] = company

        for field_name in entry.extra_fields:
            _add(result, "warning", "unknown_optional_field", company, field_name, "Unknown registry field is preserved for forward compatibility.")

        _validate_aliases(entry, result, alias_seen)
        _validate_url_and_domain(entry, result, url_seen, domain_seen)
        _validate_mode_policy(entry, result)
        _validate_review_date(entry, result, current_date)

        if entry.source_identifier:
            if not SOURCE_IDENTIFIER_RE.fullmatch(entry.source_identifier):
                _add(result, "error", "invalid_source_identifier", company, "source_identifier", "Source identifier must be filename/config safe.")
            provider_key = (entry.discovery_provider, entry.source_identifier)
            if entry.discovery_provider != "unknown" and provider_key in source_seen:
                _add(result, "error", "duplicate_provider_source_identifier", source_seen[provider_key], "source_identifier", f"Provider/source identifier duplicates {company}.")
                _add(result, "error", "duplicate_provider_source_identifier", company, "source_identifier", f"Provider/source identifier duplicates {source_seen[provider_key]}.")
            else:
                source_seen[provider_key] = company

    for entry in registry.companies:
        for alias in entry.aliases:
            normalized_alias = normalize_company_name(alias)
            owner = alias_seen.get(normalized_alias)
            canonical_owner = canonical_seen.get(normalized_alias)
            if canonical_owner and canonical_owner != entry.canonical_company_name:
                _add(result, "error", "alias_to_canonical_collision", entry.canonical_company_name, "aliases", f"Alias '{alias}' collides with canonical company {canonical_owner}.")
            if owner and owner != entry.canonical_company_name:
                _add(result, "error", "alias_collision", entry.canonical_company_name, "aliases", f"Alias '{alias}' also belongs to {owner}.")

    return result


def reconcile_company_sources(
    target_config: Mapping[str, Any],
    registry: CompanyCareerSourceRegistry,
    validation: CompanySourceValidationResult | None = None,
) -> CompanySourceReconciliation:
    validation = validation or validate_company_source_registry(registry)
    terms_by_target = target_company_terms(target_config)
    target_names = list(terms_by_target.keys())
    term_to_targets: Dict[str, List[str]] = {}
    for target, terms in terms_by_target.items():
        for term in terms:
            term_to_targets.setdefault(normalize_company_name(term), []).append(target)

    matched_targets: List[str] = []
    exact_matches: Dict[str, str] = {}
    alias_matches: Dict[str, str] = {}
    ambiguous_matches: Dict[str, List[str]] = {}
    orphan_entries: List[str] = []

    for entry in registry.companies:
        registry_terms = [entry.canonical_company_name] + entry.aliases
        candidates: List[str] = []
        for term in registry_terms:
            for target in term_to_targets.get(normalize_company_name(term), []):
                if target not in candidates:
                    candidates.append(target)
        if not candidates:
            orphan_entries.append(entry.canonical_company_name)
            continue
        if len(candidates) > 1:
            ambiguous_matches[entry.canonical_company_name] = candidates
            continue
        target = candidates[0]
        matched_targets.append(target)
        if normalize_company_name(entry.canonical_company_name) == normalize_company_name(target):
            exact_matches[entry.canonical_company_name] = target
        else:
            alias_matches[entry.canonical_company_name] = target

    matched_set = set(matched_targets)
    ready = [entry.canonical_company_name for entry in registry.automation_ready_entries(validation)]
    manual_only = [
        entry.canonical_company_name
        for entry in registry.companies
        if entry.discovery_mode == "manual_only" or entry.source_policy_status == "manual_only"
    ]
    needs_review = [
        entry.canonical_company_name
        for entry in registry.companies
        if entry.source_policy_status == "needs_review" or entry.discovery_mode == "unknown"
    ]
    disabled = [
        entry.canonical_company_name
        for entry in registry.companies
        if not entry.enabled or entry.source_policy_status == "disabled"
    ]
    return CompanySourceReconciliation(
        total_target_companies=len(target_names),
        registry_companies=len(registry.companies),
        matched_target_companies=sorted(matched_set),
        exact_matches=exact_matches,
        alias_matches=alias_matches,
        ambiguous_matches=ambiguous_matches,
        uncovered_target_companies=[target for target in target_names if target not in matched_set],
        orphan_registry_entries=orphan_entries,
        automation_ready_companies=ready,
        manual_only_companies=manual_only,
        needs_review_companies=needs_review,
        disabled_companies=disabled,
    )


def normalize_company_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip()


def _entry_from_mapping(item: Mapping[str, Any], index: int) -> CompanyCareerSource:
    known = {key: item.get(key) for key in ENTRY_FIELDS if key in item}
    extra = {str(key): value for key, value in item.items() if key not in ENTRY_FIELDS}
    name = _string(known.get("canonical_company_name", ""))
    if not name:
        name = f"<entry {index}>"
    legacy_provider = _string(known.get("ats_provider", ""))
    discovery_provider = _string(known.get("discovery_provider", legacy_provider or "unknown")) or "unknown"
    return CompanyCareerSource(
        canonical_company_name=name,
        aliases=_string_list(known.get("aliases", []), field_name=f"{name}.aliases"),
        official_careers_url=_string(known.get("official_careers_url", "")),
        careers_domain=_hostname_string(known.get("careers_domain", "")),
        discovery_provider=discovery_provider,
        application_ats_provider=_string(known.get("application_ats_provider", "unknown")) or "unknown",
        provider_evidence_url=_string(known.get("provider_evidence_url", "")),
        discovery_mode=_string(known.get("discovery_mode", "unknown")) or "unknown",
        source_identifier=_string(known.get("source_identifier", "")),
        source_policy_status=_string(known.get("source_policy_status", "needs_review")) or "needs_review",
        source_policy_notes=_string(known.get("source_policy_notes", "")),
        source_policy_reviewed_at=_string(known.get("source_policy_reviewed_at", "")),
        priority=_string(known.get("priority", "watch")) or "watch",
        enabled=_strict_bool(known.get("enabled", False), field_name=f"{name}.enabled"),
        parent_company=_string(known.get("parent_company", "")),
        shared_source_with=_string(known.get("shared_source_with", "")),
        location_filters=_string_list(known.get("location_filters", []), field_name=f"{name}.location_filters"),
        domain_filters=_string_list(known.get("domain_filters", []), field_name=f"{name}.domain_filters"),
        notes=_string(known.get("notes", "")),
        extra_fields=extra,
    )


def _validate_aliases(
    entry: CompanyCareerSource,
    result: CompanySourceValidationResult,
    alias_seen: Dict[str, str],
) -> None:
    company_norm = normalize_company_name(entry.canonical_company_name)
    local_aliases: set[str] = set()
    for alias in entry.aliases:
        alias_norm = normalize_company_name(alias)
        if not alias_norm:
            _add(result, "error", "empty_alias", entry.canonical_company_name, "aliases", "Aliases must not be empty.")
            continue
        if alias_norm == company_norm:
            _add(result, "error", "redundant_self_alias", entry.canonical_company_name, "aliases", f"Alias '{alias}' duplicates the canonical company name.")
        if alias_norm in local_aliases:
            _add(result, "error", "duplicate_alias_within_company", entry.canonical_company_name, "aliases", f"Alias '{alias}' is duplicated within the company entry.")
        local_aliases.add(alias_norm)
        alias_seen.setdefault(alias_norm, entry.canonical_company_name)


def _validate_url_and_domain(
    entry: CompanyCareerSource,
    result: CompanySourceValidationResult,
    url_seen: Dict[str, str],
    domain_seen: Dict[str, str],
) -> None:
    company = entry.canonical_company_name
    parsed = None
    if entry.official_careers_url:
        parsed = urlparse(entry.official_careers_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not host:
            _add(result, "error", "invalid_official_careers_url", company, "official_careers_url", "Official careers URL must be http:// or https://.")
        if parsed.username or parsed.password:
            _add(result, "error", "url_contains_credentials", company, "official_careers_url", "Official careers URL must not contain credentials.")
        if parsed.fragment:
            _add(result, "error", "url_contains_fragment", company, "official_careers_url", "Official careers URL must not contain a fragment.")
        if host in AGGREGATOR_DOMAINS or any(host.endswith(f".{domain}") for domain in AGGREGATOR_DOMAINS):
            _add(result, "error", "aggregator_url_as_official_source", company, "official_careers_url", "Aggregator URLs cannot be official company career sources.")
        normalized_url = _normalized_url(entry.official_careers_url)
        if normalized_url in url_seen and not _documents_shared_source(entry):
            _add(result, "warning", "duplicate_official_careers_url", company, "official_careers_url", f"Official URL duplicates {url_seen[normalized_url]}; document parent/business-unit relationship if intentional.")
        else:
            url_seen[normalized_url] = company
    else:
        _add(result, "warning", "missing_official_careers_url", company, "official_careers_url", "Official careers URL is not yet known.")

    if entry.careers_domain:
        if "://" in entry.careers_domain or "/" in entry.careers_domain or not HOSTNAME_RE.fullmatch(entry.careers_domain):
            _add(result, "error", "invalid_careers_domain", company, "careers_domain", "Careers domain must be a hostname, not a URL.")
        elif entry.careers_domain in domain_seen and not _documents_shared_source(entry):
            _add(result, "warning", "duplicate_careers_domain", company, "careers_domain", f"Careers domain also appears for {domain_seen[entry.careers_domain]}.")
        else:
            domain_seen[entry.careers_domain] = company
        if parsed and parsed.hostname:
            host = parsed.hostname.lower()
            domain = entry.careers_domain.lower()
            if host != domain and not host.endswith(f".{domain}") and not _documents_domain_difference(entry):
                _add(result, "warning", "careers_domain_url_mismatch", company, "careers_domain", "Careers domain does not match the official URL host; document the relationship if intentional.")
    elif entry.official_careers_url:
        _add(result, "warning", "missing_careers_domain", company, "careers_domain", "Careers domain is recommended for reconciliation and future adapters.")

    if entry.provider_evidence_url:
        parsed_evidence = urlparse(entry.provider_evidence_url)
        evidence_host = (parsed_evidence.hostname or "").lower()
        if parsed_evidence.scheme not in {"http", "https"} or not evidence_host:
            _add(result, "error", "invalid_provider_evidence_url", company, "provider_evidence_url", "Provider evidence URL must be http:// or https://.")
        if parsed_evidence.username or parsed_evidence.password:
            _add(result, "error", "provider_evidence_url_contains_credentials", company, "provider_evidence_url", "Provider evidence URL must not contain credentials.")
        if parsed_evidence.fragment:
            _add(result, "error", "provider_evidence_url_contains_fragment", company, "provider_evidence_url", "Provider evidence URL must not contain a fragment.")


def _validate_mode_policy(entry: CompanyCareerSource, result: CompanySourceValidationResult) -> None:
    company = entry.canonical_company_name
    if entry.discovery_mode not in DISCOVERY_MODES:
        _add(result, "error", "invalid_discovery_mode", company, "discovery_mode", f"Discovery mode must be one of: {', '.join(sorted(DISCOVERY_MODES))}.")
    if entry.discovery_provider not in DISCOVERY_PROVIDERS:
        _add(result, "error", "invalid_discovery_provider", company, "discovery_provider", f"Discovery provider must be one of: {', '.join(sorted(DISCOVERY_PROVIDERS))}.")
    if entry.application_ats_provider not in APPLICATION_ATS_PROVIDERS:
        _add(result, "error", "invalid_application_ats_provider", company, "application_ats_provider", f"Application ATS provider must be one of: {', '.join(sorted(APPLICATION_ATS_PROVIDERS))}.")
    if entry.source_policy_status not in SOURCE_POLICY_STATUSES:
        _add(result, "error", "invalid_source_policy_status", company, "source_policy_status", f"Source policy status must be one of: {', '.join(sorted(SOURCE_POLICY_STATUSES))}.")
    if entry.priority not in PRIORITIES:
        _add(result, "error", "invalid_priority", company, "priority", f"Priority must be one of: {', '.join(sorted(PRIORITIES))}.")
    if (
        entry.discovery_provider != "unknown" or entry.application_ats_provider != "unknown"
    ) and not entry.provider_evidence_url:
        _add(result, "error", "provider_classification_missing_evidence", company, "provider_evidence_url", "Non-unknown provider classifications require a public evidence URL.")

    if entry.discovery_mode == "structured_api":
        if entry.discovery_provider == "unknown":
            _add(result, "error", "structured_source_missing_provider", company, "discovery_provider", "Structured API sources require a discovery provider.")
        if not entry.source_identifier:
            _add(result, "error", "structured_source_missing_identifier", company, "source_identifier", "Structured API sources require a source identifier.")
        if entry.source_policy_status != "approved_structured_public":
            _add(result, "error", "structured_source_policy_not_approved", company, "source_policy_status", "Structured API sources must use approved_structured_public policy.")
    if entry.source_policy_status in {"approved_structured_public", "approved_public_page"} and entry.discovery_provider == "unknown":
        _add(result, "error", "approved_source_missing_discovery_provider", company, "discovery_provider", "Approved sources require a verified discovery provider.")
    if entry.source_policy_status in {"approved_structured_public", "approved_public_page"} and not entry.provider_evidence_url:
        _add(result, "error", "approved_source_missing_provider_evidence", company, "provider_evidence_url", "Approved sources require a public provider evidence URL.")
    if entry.source_policy_status == "approved_structured_public" and entry.discovery_mode != "structured_api":
        _add(result, "error", "approved_structured_policy_mode_mismatch", company, "discovery_mode", "approved_structured_public requires structured_api mode.")
    if entry.source_policy_status == "approved_public_page" and entry.discovery_mode != "public_career_page":
        _add(result, "error", "approved_public_page_policy_mode_mismatch", company, "discovery_mode", "approved_public_page requires public_career_page mode.")
    if entry.discovery_mode == "unknown" and entry.source_policy_status in {"approved_structured_public", "approved_public_page"}:
        _add(result, "error", "unknown_mode_marked_approved", company, "discovery_mode", "Unknown discovery mode cannot be marked approved.")
    if entry.discovery_mode == "manual_only" and entry.enabled:
        _add(result, "warning", "manual_only_enabled", company, "enabled", "Manual-only source is active for review but not automation-ready.")


def _validate_review_date(
    entry: CompanyCareerSource,
    result: CompanySourceValidationResult,
    current_date: date,
) -> None:
    if not entry.source_policy_reviewed_at:
        if entry.source_policy_status in {"approved_structured_public", "approved_public_page"}:
            _add(result, "error", "approved_source_missing_review_date", entry.canonical_company_name, "source_policy_reviewed_at", "Approved sources require an ISO YYYY-MM-DD review date.")
        return
    try:
        reviewed = datetime.strptime(entry.source_policy_reviewed_at, "%Y-%m-%d").date()
    except ValueError:
        _add(result, "error", "invalid_source_policy_reviewed_at", entry.canonical_company_name, "source_policy_reviewed_at", "Policy review date must use YYYY-MM-DD.")
        return
    if entry.source_policy_status in {"approved_structured_public", "approved_public_page"}:
        age_days = (current_date - reviewed).days
        if age_days > STALE_REVIEW_DAYS:
            _add(result, "warning", "stale_source_policy_review", entry.canonical_company_name, "source_policy_reviewed_at", f"Approved source policy review is older than {STALE_REVIEW_DAYS} days.")


def _add(
    result: CompanySourceValidationResult,
    severity: str,
    code: str,
    company: str,
    field_name: str,
    message: str,
) -> None:
    result.issues.append(
        CompanySourceValidationIssue(
            severity=severity,
            code=code,
            company=company,
            field=field_name,
            message=message,
        )
    )


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _hostname_string(value: Any) -> str:
    return _string(value).lower().rstrip(".")


def _string_list(value: Any, field_name: str) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes, Mapping)):
        return [str(item).strip() for item in value if str(item).strip()]
    raise CompanySourceRegistryError(f"{field_name} must be a list of strings.")


def _strict_bool(value: Any, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    raise CompanySourceRegistryError(f"{field_name} must be a YAML boolean true/false.")


def _normalized_url(value: str) -> str:
    parsed = urlparse(value.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/") or "/"
    query = parsed.query
    return f"{scheme}://{host}{path}" + (f"?{query}" if query else "")


def _documents_shared_source(entry: CompanyCareerSource) -> bool:
    text = f"{entry.notes} {entry.source_policy_notes}".lower()
    return any(term in text for term in ["shared source", "parent", "business unit", "same careers domain"])


def _documents_domain_difference(entry: CompanyCareerSource) -> bool:
    text = f"{entry.notes} {entry.source_policy_notes}".lower()
    return any(term in text for term in ["domain differs", "parent", "business unit", "redirect"])
