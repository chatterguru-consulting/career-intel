"""Shared discovery-adapter models and errors."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Mapping, Protocol

from ..discovery import DiscoveryCandidate


MAX_TIMEOUT_SECONDS = 60.0
DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_RESULTS = 250
MAX_RESULTS_ALLOWED = 1000
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 100
DEFAULT_MAX_PAGES = 20
ADAPTER_USER_AGENT = "ChatterGuruCareerIntel/0.1 (+https://www.chatterguru.com/index.html)"


class DiscoveryAdapterError(RuntimeError):
    """Controlled adapter/configuration error."""


class DiscoveryProviderError(RuntimeError):
    """Controlled provider/network/data error."""


class DiscoveryCoverageCause(str, Enum):
    """The bounded, provider-neutral explanation for discovery coverage."""

    COMPLETE = "complete"
    MAX_RESULTS = "max_results"
    MAX_PAGES = "max_pages"
    INDEX_LOOKAHEAD = "index_lookahead"
    DETAIL_ERRORS = "detail_errors"
    UNSTABLE_TOTAL = "unstable_total"
    UNUSABLE_RECORDS = "unusable_records"
    NOT_REPORTED = "not_reported"
    PROVIDER_ERROR = "provider_error"
    POLICY_ERROR = "policy_error"
    STATE_UNAVAILABLE = "state_unavailable"
    CACHED_RESULT = "cached_result"
    CACHED_AFTER_PROVIDER_ERROR = "cached_after_provider_error"
    CACHE_ERROR = "cache_error"
    MANUAL_SINGLE_POSTING = "single_user_supplied_posting"


@dataclass(frozen=True)
class DiscoveryCoverage:
    """Validated completeness evidence carried from adapters to consumers.

    Complete coverage is the sole condition that permits weekly closure inference
    or baseline advancement.  The string values remain the persisted/UI form.
    """

    complete: bool
    cause: DiscoveryCoverageCause

    def __post_init__(self) -> None:
        if not isinstance(self.complete, bool):
            raise DiscoveryAdapterError("Discovery coverage complete must be a boolean.")
        if not isinstance(self.cause, DiscoveryCoverageCause):
            raise DiscoveryAdapterError("Discovery coverage cause must be a valid typed value.")
        if self.complete != (self.cause is DiscoveryCoverageCause.COMPLETE):
            raise DiscoveryAdapterError(
                "Complete discovery coverage must use cause=complete, and incomplete coverage must use another cause."
            )

    @classmethod
    def from_legacy(
        cls, complete: bool, cause: DiscoveryCoverageCause | str
    ) -> "DiscoveryCoverage":
        try:
            typed_cause = (
                cause
                if isinstance(cause, DiscoveryCoverageCause)
                else DiscoveryCoverageCause(str(cause))
            )
        except ValueError as exc:
            raise DiscoveryAdapterError("Discovery coverage cause is not recognized.") from exc
        return cls(complete=complete, cause=typed_cause)

    @property
    def reason(self) -> str:
        """Stable human-readable serialization value for CLI, UI, and state."""
        return self.cause.value


@dataclass
class DiscoveryOptions:
    max_results: int = DEFAULT_MAX_RESULTS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    dry_run: bool = True
    page_size: int = DEFAULT_PAGE_SIZE
    max_pages: int = DEFAULT_MAX_PAGES

    def __post_init__(self) -> None:
        self.max_results = int(self.max_results)
        self.page_size = int(self.page_size)
        self.max_pages = int(self.max_pages)
        self.timeout_seconds = float(self.timeout_seconds)
        self.max_response_bytes = int(self.max_response_bytes)
        if not 1 <= self.max_results <= MAX_RESULTS_ALLOWED:
            raise DiscoveryAdapterError(f"max_results must be between 1 and {MAX_RESULTS_ALLOWED}.")
        if not 1 <= self.page_size <= MAX_PAGE_SIZE:
            raise DiscoveryAdapterError(f"page_size must be between 1 and {MAX_PAGE_SIZE}.")
        if not 1 <= self.max_pages <= DEFAULT_MAX_PAGES:
            raise DiscoveryAdapterError(f"max_pages must be between 1 and {DEFAULT_MAX_PAGES}.")
        if not 0 < self.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise DiscoveryAdapterError(f"timeout_seconds must be > 0 and <= {int(MAX_TIMEOUT_SECONDS)}.")
        if self.max_response_bytes <= 0 or self.max_response_bytes > DEFAULT_MAX_RESPONSE_BYTES:
            raise DiscoveryAdapterError(f"max_response_bytes must be > 0 and <= {DEFAULT_MAX_RESPONSE_BYTES}.")


@dataclass
class DiscoveryRunResult:
    company: str
    provider: str
    mode: str
    fetched_count: int = 0
    normalized_count: int = 0
    written_count: int = 0
    already_known_count: int = 0
    warnings: List[str] = field(default_factory=list)
    candidates: List[DiscoveryCandidate] = field(default_factory=list)
    written_candidate_ids: List[str] = field(default_factory=list)
    already_known_candidate_ids: List[str] = field(default_factory=list)
    failed_write_candidate_ids: List[str] = field(default_factory=list)
    coverage_complete: bool | None = None
    coverage_reason: DiscoveryCoverageCause | str | None = None
    coverage: DiscoveryCoverage | None = None

    def __post_init__(self) -> None:
        if self.coverage is None:
            self.coverage = DiscoveryCoverage.from_legacy(
                False if self.coverage_complete is None else self.coverage_complete,
                DiscoveryCoverageCause.NOT_REPORTED
                if self.coverage_reason is None
                else self.coverage_reason,
            )
        elif not isinstance(self.coverage, DiscoveryCoverage):
            raise DiscoveryAdapterError("Discovery coverage must use DiscoveryCoverage.")
        elif self.coverage_complete is not None or self.coverage_reason is not None:
            legacy = DiscoveryCoverage.from_legacy(
                False if self.coverage_complete is None else self.coverage_complete,
                DiscoveryCoverageCause.NOT_REPORTED
                if self.coverage_reason is None
                else self.coverage_reason,
            )
            if legacy != self.coverage:
                raise DiscoveryAdapterError("Discovery coverage fields disagree.")
        self.coverage_complete = self.coverage.complete
        self.coverage_reason = self.coverage.cause

    @property
    def warning_count(self) -> int:
        return len(self.warnings)

    @property
    def failed_write_count(self) -> int:
        return len(self.failed_write_candidate_ids)

    @property
    def would_add_count(self) -> int:
        return max(0, self.normalized_count - self.already_known_count - self.failed_write_count)


class JsonHttpTransport(Protocol):
    def get_json(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_response_bytes: int,
        headers: Mapping[str, str],
    ) -> object:
        ...


class DiscoveryAdapter(Protocol):
    provider_name: str
    adapter_version: str

    def discover(self, source, options: DiscoveryOptions) -> DiscoveryRunResult:
        ...
