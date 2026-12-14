"""Offline company explorer helpers and confirmed watchlist addition (Slice E3.4)."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from .company_detector import is_known_ats_host
from .company_directory import (
    DirectoryCompany,
    to_watchlist_registry_draft,
)
from .company_sources import (
    CompanySourceRegistryError,
    load_company_career_source_registry,
    normalize_company_name,
    validate_company_source_registry,
)
from .workspace_profile import WorkspaceProfile

SIZE_BAND_LABELS: Mapping[str, str] = {
    "startup": "Startup",
    "midsize": "Midsize",
    "growth": "Growth stage",
    "enterprise": "Enterprise",
    "research_lab": "Research lab / FFRDC",
}

REMOTE_POSTURE_LABELS: Mapping[str, str] = {
    "remote_first": "Remote-first",
    "hybrid": "Hybrid",
    "onsite_primary": "Primarily onsite",
    "mixed": "Mixed",
}


class CompanyExplorerError(ValueError):
    """Controlled failure when inspecting or updating a user's company watchlist."""


@dataclass(frozen=True)
class WatchlistAddResult:
    """Result of a confirmed atomic watchlist addition from the curated directory."""

    canonical_company_name: str
    registry_path: Path
    total_companies: int


def existing_watchlist_keys(root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """Return normalized (company_names, careers_domains) already on the local watchlist."""
    registry_path = Path(root) / "config" / "company_career_sources.yaml"
    if not registry_path.is_file() or registry_path.is_symlink():
        return frozenset(), frozenset()
    try:
        registry = load_company_career_source_registry(registry_path)
    except CompanySourceRegistryError:
        return frozenset(), frozenset()

    names: set[str] = set()
    domains: set[str] = set()
    for entry in registry.companies:
        if entry.canonical_company_name:
            names.add(normalize_company_name(entry.canonical_company_name))
        for alias in entry.aliases:
            if alias:
                names.add(normalize_company_name(alias))
        # A job-board provider's host (boards.greenhouse.io, jobs.lever.co, ...) is shared
        # by many employers, so it cannot identify one company on the watchlist.
        if entry.careers_domain and not is_known_ats_host(entry.careers_domain):
            domains.add(entry.careers_domain.strip().lower())
    return frozenset(names), frozenset(domains)


def existing_watchlist_board_keys(root: Path) -> frozenset[tuple[str, str]]:
    """Return normalized (provider, source_identifier) pairs already on the local watchlist.

    Entries drafted without provider evidence carry provider ``unknown``; those are
    recorded under ``unknown`` so a board identifier still matches them.
    """
    registry_path = Path(root) / "config" / "company_career_sources.yaml"
    if not registry_path.is_file() or registry_path.is_symlink():
        return frozenset()
    try:
        registry = load_company_career_source_registry(registry_path)
    except CompanySourceRegistryError:
        return frozenset()

    boards: set[tuple[str, str]] = set()
    for entry in registry.companies:
        identifier = (entry.source_identifier or "").strip().lower()
        if not identifier:
            continue
        for provider in (entry.discovery_provider, entry.application_ats_provider):
            boards.add(((provider or "unknown").strip().lower(), identifier))
    return frozenset(boards)


def is_company_on_watchlist(
    company: DirectoryCompany,
    existing_names: frozenset[str],
    existing_domains: frozenset[str],
    existing_boards: frozenset[tuple[str, str]] = frozenset(),
) -> bool:
    """Return True if a directory company already matches an entry on the watchlist.

    Names, aliases and an employer's own careers domain match. A job-board provider's
    shared host never does; when the company names a board, the (provider,
    source_identifier) pair is compared against ``existing_boards`` instead.
    """
    if normalize_company_name(company.canonical_company_name) in existing_names:
        return True
    for alias in company.aliases:
        if normalize_company_name(alias) in existing_names:
            return True
    domain = (company.careers_domain or "").strip().lower()
    if domain and not is_known_ats_host(domain) and domain in existing_domains:
        return True
    identifier = (company.source_identifier or "").strip().lower()
    if identifier and existing_boards:
        provider = (company.discovery_provider or "unknown").strip().lower()
        if (provider, identifier) in existing_boards or ("unknown", identifier) in existing_boards:
            return True
    return False


def company_matches_workspace_region(
    company: DirectoryCompany,
    profile: WorkspaceProfile,
) -> bool:
    """Match a curated employer against the active workspace's remote/regional geography."""
    hub_text = " | ".join(company.hub_metros)
    hub_folded = hub_text.casefold()
    if company.remote_posture == "remote_first" or "remote" in hub_folded:
        return True

    geo = profile.geography
    if geo.remote_preference == "remote_only":
        return False

    zone_terms = [
        *geo.home_zones,
        *geo.nearby_zones,
        *geo.moderate_zones,
        *geo.long_zones,
        *geo.broad_region_zones,
    ]
    for term in zone_terms:
        cleaned = str(term or "").strip().casefold()
        if cleaned and re.search(rf"(?<!\w){re.escape(cleaned)}(?!\w)", hub_folded):
            return True

    for state_code in geo.target_states:
        code = str(state_code or "").strip().upper()
        if code and re.search(rf"(?<![A-Z]){re.escape(code)}(?![A-Z])", hub_text):
            return True

    return False


def add_directory_company_to_watchlist(
    root: Path,
    company: DirectoryCompany,
    *,
    confirmed: bool = False,
    origin_note: str = "",
) -> WatchlistAddResult:
    """Atomically append a validated needs_review watchlist entry after confirmation.

    ``origin_note`` replaces the default "drafted from curated directory pack" wording
    in the entry's source policy notes, for companies that did not come from a pack.
    """
    if confirmed is not True:
        raise CompanyExplorerError(
            "Confirm before adding a company to your watchlist."
        )

    ws_root = Path(root)
    config_dir = ws_root / "config"
    registry_path = config_dir / "company_career_sources.yaml"

    if ws_root.is_symlink() or config_dir.is_symlink() or registry_path.is_symlink():
        raise CompanyExplorerError(
            "Refusing to modify a symlinked workspace or company source registry."
        )

    existing_names, existing_domains = existing_watchlist_keys(ws_root)
    existing_boards = existing_watchlist_board_keys(ws_root)
    if is_company_on_watchlist(company, existing_names, existing_domains, existing_boards):
        raise CompanyExplorerError(
            f"{company.canonical_company_name} is already on your watchlist."
        )

    original_text = ""
    errors_before: frozenset[tuple[str, str]] = frozenset()
    if registry_path.is_file():
        try:
            original_text = registry_path.read_text(encoding="utf-8")
            raw = yaml.safe_load(original_text)
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise CompanyExplorerError(
                f"Could not read existing company source registry: {exc}"
            ) from exc
        if not isinstance(raw, Mapping):
            raise CompanyExplorerError(
                "Existing company_career_sources.yaml must be a YAML mapping."
            )
        if raw.get("companies") is not None and not isinstance(raw.get("companies"), list):
            raise CompanyExplorerError(
                "Existing company_career_sources.yaml 'companies' must be a list."
            )
        errors_before = _registry_error_keys(registry_path)
        payload: dict[str, Any] = dict(raw)
        payload["companies"] = list(raw.get("companies") or [])
        payload.setdefault("schema_version", "1")
    else:
        payload = {"schema_version": "1", "companies": []}

    draft = to_watchlist_registry_draft(company, origin_note=origin_note)
    payload["companies"].append(draft)
    rendered = _render_registry_with_appended_entry(original_text, payload, draft)

    config_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".company_sources_", suffix=".tmp", dir=str(config_dir)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())

        # Refuse only errors this addition introduces: problems already in the
        # user's registry are theirs to fix and must not block every addition.
        new_errors = _registry_error_keys(tmp_path) - errors_before
        if new_errors:
            raise CompanyExplorerError(
                "Draft entry failed registry validation: "
                + "; ".join(sorted(f"{code} ({name})" for code, name in new_errors))
            )

        os.replace(tmp_path, registry_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return WatchlistAddResult(
        canonical_company_name=company.canonical_company_name,
        registry_path=registry_path,
        total_companies=len(payload["companies"]),
    )


def _registry_error_keys(path: Path) -> frozenset[tuple[str, str]]:
    """Return (code, company) for every validation error in a registry file."""
    try:
        registry = load_company_career_source_registry(path)
    except CompanySourceRegistryError as exc:
        return frozenset({("unreadable_registry", str(exc))})
    validation = validate_company_source_registry(registry)
    return frozenset(
        (issue.code, issue.company)
        for issue in validation.issues
        if issue.severity == "error"
    )


def _render_registry_with_appended_entry(
    original_text: str,
    payload: Mapping[str, Any],
    draft: Mapping[str, Any],
) -> str:
    """Append the new entry as text so the user's comments and layout survive.

    The appended text is accepted only if it parses back to exactly the expected
    registry; otherwise the whole registry is written out again.
    """
    if original_text.strip():
        indent_match = re.search(r"^([ \t]*)- ", original_text, flags=re.MULTILINE)
        companies_is_last_key = re.search(
            r"^companies:[ \t]*(?:#.*)?$(?![\s\S]*^[^\s#-])", original_text, flags=re.MULTILINE
        )
        if indent_match and companies_is_last_key:
            indent = indent_match.group(1)
            block = yaml.safe_dump(
                [dict(draft)], sort_keys=False, default_flow_style=False, width=4096
            )
            indented = "".join(
                f"{indent}{line}" if line.strip() else line
                for line in block.splitlines(keepends=True)
            )
            candidate = original_text.rstrip("\n") + "\n" + indented
            try:
                if yaml.safe_load(candidate) == dict(payload):
                    return candidate
            except yaml.YAMLError:
                pass
    return yaml.safe_dump(
        dict(payload), sort_keys=False, default_flow_style=False, width=4096
    )
