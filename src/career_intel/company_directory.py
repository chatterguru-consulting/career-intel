"""Curated multi-industry public company directory loader, validator, and offline filter (Slice E3.1)."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import yaml

from .company_sources import AGGREGATOR_DOMAINS
from .resources import resource_root
from .adapters.ashby import ASHBY_JOB_HOST
from .adapters.lever import LEVER_JOB_HOST

DIRECTORY_SCHEMA_VERSION = "1"

VALID_SIZE_BANDS = frozenset(
    {"startup", "midsize", "growth", "enterprise", "research_lab"}
)
VALID_REMOTE_POSTURES = frozenset(
    {"remote_first", "hybrid", "onsite_primary", "mixed"}
)
VALID_DISCOVERY_PROVIDERS = frozenset(
    {
        "greenhouse",
        "lever",
        "ashby",
        "workday",
        "icims",
        "successfactors",
        "smartrecruiters",
        "custom_careers_page",
        "unknown",
    }
)
# Providers Career Intel has a discovery adapter for. SmartRecruiters is a valid
# label but has no adapter yet, so it does not count as structured.
STRUCTURED_ATS_PROVIDERS = frozenset(
    {"greenhouse", "lever", "ashby", "workday", "icims", "successfactors"}
)

# The company-source registry's aggregator list is the canonical one; directory
# packs block the same hosts plus a few job boards the registry never meets.
BLOCKED_AGGREGATOR_DOMAINS = frozenset(
    {domain.removeprefix("www.") for domain in AGGREGATOR_DOMAINS}
    | {"monster.com", "simplyhired.com", "dice.com", "careerbuilder.com"}
)

# Public board pages that evidence a provider classification in the source registry.
_PUBLIC_BOARD_HOSTS = {
    "greenhouse": "job-boards.greenhouse.io",
    "lever": LEVER_JOB_HOST,
    "ashby": ASHBY_JOB_HOST,
}

_PACK_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class CompanyDirectoryError(ValueError):
    """Raised when a curated company directory pack is unreadable or malformed."""


@dataclass(frozen=True)
class DirectoryCompany:
    """One curated employer entry in a multi-industry public directory pack."""

    pack_id: str
    canonical_company_name: str
    official_careers_url: str
    careers_domain: str
    mission_summary: str
    size_band: str
    remote_posture: str
    hub_metros: tuple[str, ...]
    industry_tags: tuple[str, ...]
    discovery_provider: str = "custom_careers_page"
    source_identifier: str = ""
    aliases: tuple[str, ...] = ()
    verification_status: str = "catalog_seeded"

    @property
    def has_structured_ats(self) -> bool:
        """True only when there is an adapter for the provider and a board to point it at."""
        return self.discovery_provider in STRUCTURED_ATS_PROVIDERS and bool(self.source_identifier)


@dataclass(frozen=True)
class DirectoryPack:
    """One modular industry pack loaded from directories/<pack_id>.yaml."""

    schema_version: str
    pack_id: str
    display_name: str
    description: str
    upkeep_owner: str
    companies: tuple[DirectoryCompany, ...]
    source_path: Path | None = None


@dataclass(frozen=True)
class DirectoryValidationIssue:
    severity: str  # error | warning
    code: str
    pack_id: str
    company: str
    field: str
    message: str


@dataclass(frozen=True)
class DirectoryValidationResult:
    issues: tuple[DirectoryValidationIssue, ...]

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")

    @property
    def valid(self) -> bool:
        return self.error_count == 0


def default_directories_root() -> Path:
    """Locate the bundled curated directories/ folder."""
    return resource_root() / "directories"


def _is_blocked_aggregator_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    for blocked in BLOCKED_AGGREGATOR_DOMAINS:
        if host == blocked or host.endswith("." + blocked):
            return True
    return False


def _is_private_or_local_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        return (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
        )
    except ValueError:
        return False


def _validate_https_careers_url(url: str) -> tuple[str, str]:
    """Return (hostname, error_message) for an official HTTPS careers URL."""
    cleaned = str(url or "").strip()
    if not cleaned:
        return "", "official_careers_url is required."
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        return "", "official_careers_url must use https://."
    if parsed.username or parsed.password:
        return "", "official_careers_url must not embed credentials."
    host = (parsed.hostname or "").strip().lower()
    if not host or "." not in host:
        return "", f"official_careers_url has invalid hostname: {host!r}."
    if _is_private_or_local_host(host):
        return host, f"official_careers_url must not point to local/private host: {host!r}."
    if _is_blocked_aggregator_host(host):
        return host, f"Aggregator domains are forbidden in curated directories: {host!r}."
    return host, ""


def _clean_str_tuple(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        folded = text.casefold()
        if folded not in seen:
            seen.add(folded)
            result.append(text)
    return tuple(result)


def load_directory_pack(path: Path) -> DirectoryPack:
    """Load one curated industry directory pack YAML file."""
    file_path = Path(path)
    if file_path.is_symlink() or not file_path.is_file():
        raise CompanyDirectoryError(f"Directory pack is missing or symlinked: {file_path}")
    try:
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CompanyDirectoryError(f"Could not parse directory pack {file_path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise CompanyDirectoryError(f"Directory pack must be a YAML mapping: {file_path}")

    pack_id = str(raw.get("pack_id", "")).strip()
    raw_companies = raw.get("companies")
    companies: list[DirectoryCompany] = []
    if isinstance(raw_companies, list):
        for entry in raw_companies:
            if not isinstance(entry, Mapping):
                continue
            url = str(entry.get("official_careers_url", "")).strip()
            parsed_host = (urlparse(url).hostname or "").strip().lower()
            companies.append(
                DirectoryCompany(
                    pack_id=pack_id,
                    canonical_company_name=str(entry.get("canonical_company_name", "")).strip(),
                    official_careers_url=url,
                    careers_domain=str(entry.get("careers_domain", "")).strip().lower() or parsed_host,
                    mission_summary=str(entry.get("mission_summary", "")).strip(),
                    size_band=str(entry.get("size_band", "")).strip(),
                    remote_posture=str(entry.get("remote_posture", "")).strip(),
                    hub_metros=_clean_str_tuple(entry.get("hub_metros")),
                    industry_tags=_clean_str_tuple(entry.get("industry_tags")),
                    discovery_provider=str(
                        entry.get("discovery_provider", "custom_careers_page")
                    ).strip(),
                    source_identifier=str(entry.get("source_identifier", "")).strip(),
                    aliases=_clean_str_tuple(entry.get("aliases")),
                    verification_status=str(
                        entry.get("verification_status", "catalog_seeded")
                    ).strip(),
                )
            )

    return DirectoryPack(
        schema_version=str(raw.get("schema_version", "")).strip(),
        pack_id=pack_id,
        display_name=str(raw.get("display_name", "")).strip(),
        description=str(raw.get("description", "")).strip(),
        upkeep_owner=str(raw.get("upkeep_owner", "")).strip(),
        companies=tuple(companies),
        source_path=file_path,
    )


def validate_directory_pack(pack: DirectoryPack) -> DirectoryValidationResult:
    """Validate schema, official HTTPS URLs, and anti-aggregator guardrails for one pack."""
    issues: list[DirectoryValidationIssue] = []

    def _err(code: str, company: str, field: str, message: str) -> None:
        issues.append(
            DirectoryValidationIssue("error", code, pack.pack_id, company, field, message)
        )

    if pack.schema_version != DIRECTORY_SCHEMA_VERSION:
        _err(
            "unsupported_schema_version",
            "",
            "schema_version",
            f"schema_version must be {DIRECTORY_SCHEMA_VERSION!r}.",
        )
    if not _PACK_ID_RE.match(pack.pack_id):
        _err("invalid_pack_id", "", "pack_id", f"Invalid pack_id: {pack.pack_id!r}.")
    if pack.source_path is not None and pack.source_path.stem != pack.pack_id:
        _err(
            "pack_id_filename_mismatch",
            "",
            "pack_id",
            f"pack_id {pack.pack_id!r} must match filename stem {pack.source_path.stem!r}.",
        )
    if not pack.display_name:
        _err("missing_display_name", "", "display_name", "display_name is required.")
    if not pack.description:
        _err("missing_description", "", "description", "description is required.")
    if not pack.upkeep_owner:
        _err("missing_upkeep_owner", "", "upkeep_owner", "upkeep_owner is required.")
    if not pack.companies:
        _err("empty_companies", "", "companies", "Directory pack must contain at least one company.")

    seen_names: set[str] = set()
    for company in pack.companies:
        name = company.canonical_company_name
        if not name:
            _err("missing_company_name", "", "canonical_company_name", "canonical_company_name is required.")
            continue
        folded = name.casefold()
        if folded in seen_names:
            _err("duplicate_company_name", name, "canonical_company_name", f"Duplicate company: {name}.")
        seen_names.add(folded)

        host, url_err = _validate_https_careers_url(company.official_careers_url)
        if url_err:
            _err("invalid_careers_url", name, "official_careers_url", url_err)
        elif company.careers_domain and company.careers_domain != host:
            _err(
                "careers_domain_mismatch",
                name,
                "careers_domain",
                f"careers_domain {company.careers_domain!r} does not match URL host {host!r}.",
            )

        if not company.mission_summary:
            _err("missing_mission_summary", name, "mission_summary", "mission_summary is required.")
        if company.size_band not in VALID_SIZE_BANDS:
            _err(
                "invalid_size_band",
                name,
                "size_band",
                f"size_band must be one of {sorted(VALID_SIZE_BANDS)}.",
            )
        if company.remote_posture not in VALID_REMOTE_POSTURES:
            _err(
                "invalid_remote_posture",
                name,
                "remote_posture",
                f"remote_posture must be one of {sorted(VALID_REMOTE_POSTURES)}.",
            )
        if not company.hub_metros:
            _err("missing_hub_metros", name, "hub_metros", "At least one hub_metro is required.")
        if not company.industry_tags:
            _err("missing_industry_tags", name, "industry_tags", "At least one industry_tag is required.")
        if company.discovery_provider not in VALID_DISCOVERY_PROVIDERS:
            _err(
                "invalid_discovery_provider",
                name,
                "discovery_provider",
                f"Unsupported discovery_provider: {company.discovery_provider!r}.",
            )
        if company.discovery_provider in STRUCTURED_ATS_PROVIDERS and not company.source_identifier:
            _err(
                "missing_source_identifier",
                name,
                "source_identifier",
                f"discovery_provider {company.discovery_provider!r} needs a source_identifier; "
                "use custom_careers_page when the board is not known.",
            )
        if company.source_identifier and not _SOURCE_ID_RE.match(company.source_identifier):
            _err(
                "invalid_source_identifier",
                name,
                "source_identifier",
                f"Invalid source_identifier: {company.source_identifier!r}.",
            )

    return DirectoryValidationResult(issues=tuple(issues))


def load_all_directory_packs(
    directories_root: Path | None = None,
) -> tuple[DirectoryPack, ...]:
    """Load all curated industry packs from directories/ offline."""
    root = Path(directories_root) if directories_root is not None else default_directories_root()
    if not root.is_dir():
        return ()
    packs: list[DirectoryPack] = []
    for path in sorted(root.glob("*.yaml"), key=lambda p: p.name):
        if path.is_symlink():
            continue
        packs.append(load_directory_pack(path))
    return tuple(packs)


def validate_all_directory_packs(
    packs: Sequence[DirectoryPack],
) -> DirectoryValidationResult:
    """Validate every pack plus cross-pack canonical company name uniqueness."""
    issues: list[DirectoryValidationIssue] = []
    seen_global: dict[str, str] = {}
    for pack in packs:
        pack_res = validate_directory_pack(pack)
        issues.extend(pack_res.issues)
        for company in pack.companies:
            folded = company.canonical_company_name.casefold()
            if not folded:
                continue
            if folded in seen_global and seen_global[folded] != pack.pack_id:
                issues.append(
                    DirectoryValidationIssue(
                        severity="error",
                        code="cross_pack_duplicate_company",
                        pack_id=pack.pack_id,
                        company=company.canonical_company_name,
                        field="canonical_company_name",
                        message=(
                            f"Company {company.canonical_company_name!r} appears in both "
                            f"{seen_global[folded]!r} and {pack.pack_id!r}."
                        ),
                    )
                )
            else:
                seen_global[folded] = pack.pack_id
    return DirectoryValidationResult(issues=tuple(issues))


def filter_directory_companies(
    packs_or_companies: Sequence[DirectoryPack] | Sequence[DirectoryCompany],
    *,
    pack_ids: Iterable[str] | None = None,
    size_bands: Iterable[str] | None = None,
    remote_postures: Iterable[str] | None = None,
    hub_query: str = "",
    text_query: str = "",
    ats_ready_only: bool = False,
) -> tuple[DirectoryCompany, ...]:
    """Deterministically filter curated employers offline with zero network calls."""
    companies: list[DirectoryCompany] = []
    for item in packs_or_companies:
        if isinstance(item, DirectoryPack):
            companies.extend(item.companies)
        else:
            companies.append(item)

    allowed_packs = {str(p).strip() for p in pack_ids} if pack_ids is not None else None
    allowed_sizes = {str(s).strip() for s in size_bands} if size_bands is not None else None
    allowed_remote = {str(r).strip() for r in remote_postures} if remote_postures is not None else None
    hub_needle = str(hub_query or "").strip().casefold()
    terms = [t for t in re.split(r"\s+", str(text_query or "").strip().casefold()) if t]

    matched: list[DirectoryCompany] = []
    for company in companies:
        if allowed_packs is not None and company.pack_id not in allowed_packs:
            continue
        if allowed_sizes is not None and company.size_band not in allowed_sizes:
            continue
        if allowed_remote is not None and company.remote_posture not in allowed_remote:
            continue
        if ats_ready_only and not company.has_structured_ats:
            continue
        if hub_needle:
            hub_haystack = " ".join(company.hub_metros).casefold()
            if hub_needle not in hub_haystack:
                continue
        if terms:
            haystack = " ".join(
                [
                    company.canonical_company_name,
                    *company.aliases,
                    company.mission_summary,
                    *company.industry_tags,
                    *company.hub_metros,
                    company.pack_id,
                ]
            ).casefold()
            if not all(term in haystack for term in terms):
                continue
        matched.append(company)

    matched.sort(key=lambda c: (c.canonical_company_name.casefold(), c.pack_id))
    return tuple(matched)


def _public_board_url(company: DirectoryCompany) -> str:
    """Public job-board page that shows which ATS an employer uses, when it can be derived."""
    if not company.source_identifier:
        return ""
    host = _PUBLIC_BOARD_HOSTS.get(company.discovery_provider)
    return f"https://{host}/{company.source_identifier}" if host else ""


def to_watchlist_registry_draft(
    company: DirectoryCompany, *, origin_note: str = ""
) -> dict[str, object]:
    """Draft a needs_review company_career_sources entry for explicit human confirmation.

    The draft passes ``validate_company_source_registry``: a provider is named only
    when its public board page can be given as evidence, and the mode stays
    ``unknown`` until a person reviews the source and approves it. ``origin_note``
    says where the entry came from; it defaults to the company's directory pack.
    """
    origin = origin_note.strip().rstrip(".;") or (
        f"Drafted from curated directory pack '{company.pack_id}'"
    )
    evidence_url = _public_board_url(company)
    provider = company.discovery_provider if evidence_url else "unknown"
    proposal = (
        f" Proposed after review: structured_api via {provider} board "
        f"{company.source_identifier!r}."
        if evidence_url
        else ""
    )
    return {
        "canonical_company_name": company.canonical_company_name,
        "aliases": list(company.aliases),
        "official_careers_url": company.official_careers_url,
        "careers_domain": company.careers_domain,
        "discovery_provider": provider,
        "application_ats_provider": provider,
        "provider_evidence_url": evidence_url,
        "discovery_mode": "unknown",
        "source_identifier": company.source_identifier,
        "source_policy_status": "needs_review",
        "source_policy_notes": (
            f"{origin}; verify live URL and "
            f"provider terms before enabling automated scans.{proposal}"
        ),
        "source_policy_reviewed_at": "",
        "priority": "medium",
        "enabled": False,
        # Location hints describe where *this user* wants to work, so they come from the
        # user's workspace, not from the employer's office list.
        "location_filters": [],
        "domain_filters": list(company.industry_tags[:4]),
        "notes": company.mission_summary,
    }
