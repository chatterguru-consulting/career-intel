"""Deterministic ghost-job and posting freshness flags with plain-language reasons (Slice E7.1).

Evaluates public posting dates, observation history, and evergreen/pipeline
language without guessing missing dates or making external network calls.
Every emitted flag is guaranteed to carry a non-empty plain-language reason
and recorded supporting evidence.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .discovery import DiscoveryCandidate
from .discovery_weekly import ChangeObservation, SnapshotEntry
from .listing_confidence import assess_listing_confidence
from .public_job_index import PublicJobPosting

VALID_FRESHNESS_BANDS = frozenset({"fresh", "watch", "ghost_risk", "unknown"})
VALID_FLAG_SEVERITIES = frozenset({"info", "watch", "ghost_risk"})
VALID_FLAG_IDS = frozenset(
    {
        "possible_repost",
        "long_open",
        "unchanged_recurring",
        "stale_source_date",
        "evergreen_pipeline",
    }
)

_EVERGREEN_CODES = frozenset(
    {
        "evergreen_posting",
        "future_opportunity",
        "general_application",
        "candidate_pipeline",
    }
)
_HIGH_RISK_EVERGREEN_CODES = frozenset(
    {
        "evergreen_posting",
        "general_application",
        "candidate_pipeline",
    }
)
_EVERGREEN_LABELS = {
    "evergreen_posting": "evergreen or continuous-recruitment wording",
    "future_opportunity": "future-opportunity rather than immediate-opening wording",
    "general_application": "general application or talent-community wording",
    "candidate_pipeline": "candidate-pipeline wording",
}


class JobSignalError(ValueError):
    """Raised when a freshness flag or threshold violates safety invariants."""


@dataclass(frozen=True)
class FreshnessThresholds:
    """Configurable day and observation thresholds for freshness evaluation."""

    long_open_watch_days: int = 60
    long_open_risk_days: int = 90
    stale_source_watch_days: int = 60
    stale_source_risk_days: int = 120
    unchanged_min_observations: int = 4
    unchanged_min_span_days: int = 45
    unchanged_risk_span_days: int = 90

    def __post_init__(self) -> None:
        if self.long_open_watch_days < 1 or self.long_open_risk_days < self.long_open_watch_days:
            raise JobSignalError(
                "long_open thresholds must satisfy 1 <= watch_days <= risk_days."
            )
        if (
            self.stale_source_watch_days < 1
            or self.stale_source_risk_days < self.stale_source_watch_days
        ):
            raise JobSignalError(
                "stale_source thresholds must satisfy 1 <= watch_days <= risk_days."
            )
        if self.unchanged_min_observations < 2:
            raise JobSignalError("unchanged_min_observations must be at least 2.")
        if (
            self.unchanged_min_span_days < 1
            or self.unchanged_risk_span_days < self.unchanged_min_span_days
        ):
            raise JobSignalError(
                "unchanged span thresholds must satisfy 1 <= min_span_days <= risk_span_days."
            )


@dataclass(frozen=True)
class PostingObservation:
    """One recorded point-in-time observation of a public job posting."""

    observed_at: str
    fingerprint: str = ""
    present: bool = True
    external_id: str = ""
    classification: str = ""
    source_updated_at: str = ""


@dataclass(frozen=True)
class FreshnessFlag:
    """One freshness or ghost-job signal with mandatory reason and evidence."""

    flag_id: str
    severity: str  # info | watch | ghost_risk
    label: str
    reason: str
    evidence: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.flag_id not in VALID_FLAG_IDS:
            raise JobSignalError(
                f"Unsupported flag_id {self.flag_id!r}. Allowed: {sorted(VALID_FLAG_IDS)}."
            )
        if self.severity not in VALID_FLAG_SEVERITIES:
            raise JobSignalError(
                f"Unsupported severity {self.severity!r}. Allowed: {sorted(VALID_FLAG_SEVERITIES)}."
            )
        if not isinstance(self.label, str) or not self.label.strip():
            raise JobSignalError("FreshnessFlag.label must be a non-empty string.")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise JobSignalError(
                "FreshnessFlag.reason must be a non-empty plain-language explanation."
            )
        if (
            not isinstance(self.evidence, tuple)
            or not self.evidence
            or any(not isinstance(item, str) or not item.strip() for item in self.evidence)
        ):
            raise JobSignalError(
                "FreshnessFlag.evidence must be a non-empty tuple of non-empty strings."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "flag_id": self.flag_id,
            "severity": self.severity,
            "label": self.label,
            "reason": self.reason,
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True)
class FreshnessSignalReport:
    """Aggregated freshness assessment for a single job posting."""

    freshness_band: str  # fresh | watch | ghost_risk | unknown
    open_age_days: int | None
    source_age_days: int | None
    observation_count: int
    repost_count: int
    flags: tuple[FreshnessFlag, ...]
    summary: str
    # True when open_age_days comes from our own first-seen/first-observed scan
    # time rather than an employer posting date: the role is at least that old.
    open_age_is_lower_bound: bool = False

    def __post_init__(self) -> None:
        if self.freshness_band not in VALID_FRESHNESS_BANDS:
            raise JobSignalError(
                f"Unsupported freshness_band {self.freshness_band!r}."
            )
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise JobSignalError("FreshnessSignalReport.summary must be non-empty.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "freshness_band": self.freshness_band,
            "open_age_days": self.open_age_days,
            "source_age_days": self.source_age_days,
            "observation_count": self.observation_count,
            "repost_count": self.repost_count,
            "flags": [flag.to_dict() for flag in self.flags],
            "summary": self.summary,
            "open_age_is_lower_bound": self.open_age_is_lower_bound,
        }


def _utc_now(assessed_at: datetime | None) -> datetime:
    dt = assessed_at or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _age_days(timestamp: datetime | None, now: datetime) -> int | None:
    if timestamp is None:
        return None
    delta = (now.date() - timestamp.date()).days
    if delta < 0:
        return None
    return delta


def _chronological_observations(
    observations: Sequence[PostingObservation],
) -> list[tuple[datetime | None, int, PostingObservation]]:
    indexed = [
        (_parse_iso_timestamp(obs.observed_at), idx, obs)
        for idx, obs in enumerate(observations)
    ]
    indexed.sort(
        key=lambda item: (
            item[0] is None,
            item[0] or datetime.max.replace(tzinfo=timezone.utc),
            item[1],
        )
    )
    return indexed


def _evaluate_possible_repost(
    ordered_obs: list[tuple[datetime | None, int, PostingObservation]],
    change_observations: Sequence[ChangeObservation],
) -> tuple[FreshnessFlag | None, int]:
    evidence: list[str] = []

    # The same repost is often recorded several ways at once: a weekly
    # ChangeObservation, the snapshot entry's last_classification, and a new
    # provider job ID. Count each family separately (deduplicated within it)
    # and take the largest, so one event can never look like two.
    change_keys: set[str] = set()
    for change in change_observations:
        if str(change.classification or "").strip().lower() == "possible_repost":
            change_keys.add(str(change.candidate_id or "").strip() or f"change-{len(change_keys)}")
            detail = str(change.reason or "").strip() or "Weekly change scan classified listing as possible_repost."
            evidence.append(detail)

    classified_keys: set[str] = set()
    saw_present = False
    saw_absent_after_present = False
    reappearance_dates: list[str] = []
    for parsed_dt, _, obs in ordered_obs:
        cls = str(obs.classification or "").strip().lower()
        date_note = parsed_dt.date().isoformat() if parsed_dt else "undated scan"
        if cls == "possible_repost":
            # Repeated scans of one repost share its job ID; without an ID we
            # cannot tell reposts apart, so they count as one.
            classified_keys.add(str(obs.external_id or "").strip() or "unidentified")
            evidence.append(f"Observation on {date_note} was classified as possible_repost.")
        if obs.present:
            if saw_absent_after_present:
                reappearance_dates.append(date_note)
                saw_absent_after_present = False
            saw_present = True
        else:
            if saw_present:
                saw_absent_after_present = True

    if reappearance_dates:
        evidence.append(
            f"Listing disappeared and reappeared on {', '.join(reappearance_dates)}."
        )

    distinct_ext_ids = sorted(
        {
            str(obs.external_id or "").strip()
            for _, _, obs in ordered_obs
            if str(obs.external_id or "").strip()
        }
    )
    if len(distinct_ext_ids) >= 2:
        evidence.append(
            f"Matched {len(distinct_ext_ids)} distinct provider job IDs ({', '.join(distinct_ext_ids[:4])})."
        )

    repost_events = max(
        len(change_keys),
        len(classified_keys),
        len(reappearance_dates),
        max(0, len(distinct_ext_ids) - 1),
    )

    if repost_events == 0:
        return None, 0

    severity = "ghost_risk" if repost_events >= 2 else "watch"
    if repost_events == 1:
        reason = "This role appears to have been reposted after closing or under a new requisition ID."
    else:
        reason = (
            f"This role shows {repost_events} repost signals (repeated reappearances or multiple requisition IDs)."
        )
    return (
        FreshnessFlag(
            flag_id="possible_repost",
            severity=severity,
            label="Possible repost",
            reason=reason,
            evidence=tuple(dict.fromkeys(evidence)),
        ),
        repost_events,
    )


def _evaluate_long_open(
    open_age_days: int | None,
    origin_label: str,
    origin_date: str,
    thresholds: FreshnessThresholds,
) -> FreshnessFlag | None:
    if open_age_days is None or open_age_days < thresholds.long_open_watch_days:
        return None
    severity = (
        "ghost_risk" if open_age_days >= thresholds.long_open_risk_days else "watch"
    )
    return FreshnessFlag(
        flag_id="long_open",
        severity=severity,
        label="Long-open posting",
        reason=(
            f"This posting has been open for at least {open_age_days} days "
            f"(threshold: {thresholds.long_open_watch_days} days); confirm it is still actively hiring."
        ),
        evidence=(f"Earliest recorded {origin_label} date: {origin_date} ({open_age_days} days ago).",),
    )


def _evaluate_unchanged_recurring(
    ordered_obs: list[tuple[datetime | None, int, PostingObservation]],
    thresholds: FreshnessThresholds,
) -> FreshnessFlag | None:
    active_obs = [(dt, obs) for dt, _, obs in ordered_obs if obs.present]
    if len(active_obs) < thresholds.unchanged_min_observations:
        return None

    # Measure the longest trailing streak of active observations with unchanged content.
    streak: list[tuple[datetime | None, PostingObservation]] = []
    anchor_key = ""
    for dt, obs in reversed(active_obs):
        cls = str(obs.classification or "").strip().lower()
        if cls == "updated":
            break
        key = str(obs.fingerprint or "").strip() or str(obs.source_updated_at or "").strip()
        if not key:
            break
        if not anchor_key:
            anchor_key = key
            streak.append((dt, obs))
        elif key == anchor_key:
            streak.append((dt, obs))
        else:
            break

    if len(streak) < thresholds.unchanged_min_observations:
        return None

    dated = [dt for dt, _ in streak if dt is not None]
    if len(dated) < 2:
        return None
    span_days = (max(dated).date() - min(dated).date()).days
    if span_days < thresholds.unchanged_min_span_days:
        return None

    severity = (
        "ghost_risk" if span_days >= thresholds.unchanged_risk_span_days else "watch"
    )
    return FreshnessFlag(
        flag_id="unchanged_recurring",
        severity=severity,
        label="Unchanged across repeated scans",
        reason=(
            f"Listing appeared unchanged across {len(streak)} scans over {span_days} days "
            "with no recorded content or date updates."
        ),
        evidence=(
            f"{len(streak)} consecutive unchanged observations from "
            f"{min(dated).date().isoformat()} to {max(dated).date().isoformat()} ({span_days} days).",
        ),
    )


def _evaluate_stale_source_date(
    source_age_days: int | None,
    source_updated_at: str,
    thresholds: FreshnessThresholds,
) -> FreshnessFlag | None:
    if source_age_days is None or source_age_days < thresholds.stale_source_watch_days:
        return None
    severity = (
        "ghost_risk" if source_age_days >= thresholds.stale_source_risk_days else "watch"
    )
    return FreshnessFlag(
        flag_id="stale_source_date",
        severity=severity,
        label="Stale source update date",
        # Providers fill this field differently (an update date on some, the
        # published or start date on others), so the wording names neither.
        reason=(
            f"The newest date the employer's listing reports is {source_age_days} days old "
            f"(threshold: {thresholds.stale_source_watch_days} days); confirm it is still current."
        ),
        evidence=(f"Listing source date: {source_updated_at} ({source_age_days} days ago).",),
    )


def _evaluate_evergreen_pipeline(
    *,
    title: str,
    company: str,
    text: str,
    candidate: DiscoveryCandidate | None = None,
) -> FreshnessFlag | None:
    probe = candidate or DiscoveryCandidate(
        candidate_id="probe",
        source_name="probe",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        source_external_id="probe",
        canonical_source_url="https://jobs.example/probe",
        company=company or "Employer",
        title=title or "",
        location="",
        work_model="",
        opportunity_type="W-2 job",
        short_excerpt="",
        public_content=text or "",
        public_content_available=bool(str(text or "").strip()),
    )
    confidence = assess_listing_confidence(probe)
    matched_codes = [
        code for code in confidence.warning_codes if code in _EVERGREEN_CODES
    ]
    if not matched_codes:
        return None

    severity = (
        "ghost_risk"
        if any(code in _HIGH_RISK_EVERGREEN_CODES for code in matched_codes)
        else "watch"
    )
    descriptions = [_EVERGREEN_LABELS[code] for code in matched_codes]
    reason = (
        "Posting language indicates an ongoing talent pipeline or future requisition "
        f"rather than a confirmed immediate opening ({', '.join(descriptions)})."
    )
    evidence = tuple(f"Matched public listing signal: {code}." for code in matched_codes)
    return FreshnessFlag(
        flag_id="evergreen_pipeline",
        severity=severity,
        label="Evergreen or pipeline posting",
        reason=reason,
        evidence=evidence,
    )


def _derive_freshness_band(
    flags: tuple[FreshnessFlag, ...],
    *,
    has_employer_date: bool,
) -> str:
    if any(flag.severity == "ghost_risk" for flag in flags):
        return "ghost_risk"
    # long_open and stale_source_date both measure age, and on many providers
    # they come from the same date; together they count as one watch signal.
    watch_ids = {flag.flag_id for flag in flags if flag.severity == "watch"}
    if {"long_open", "stale_source_date"} <= watch_ids:
        watch_ids.discard("stale_source_date")
    watch_count = len(watch_ids)
    if watch_count >= 2:
        return "ghost_risk"
    if watch_count == 1:
        return "watch"
    # Our own scan times (first seen, observations) only bound the age from
    # below: a role open for 200 days looks brand new on its first scan. Only
    # an employer-provided date can make a posting "fresh".
    return "fresh" if has_employer_date else "unknown"


def _build_summary(
    band: str,
    flags: tuple[FreshnessFlag, ...],
    *,
    employer_age_days: int | None,
    employer_date_is_posted: bool,
    first_seen_age_days: int | None,
) -> str:
    if flags:
        lead = flags[0].reason
        if len(flags) == 1:
            return lead
        return f"{lead} ({len(flags)} freshness signals recorded.)"
    if band == "unknown":
        if first_seen_age_days is not None:
            return (
                f"First seen in our scans {first_seen_age_days} days ago; the employer's posting "
                "date is unknown, so freshness cannot be confirmed."
            )
        return "Posting age and history are unavailable; freshness could not be verified."
    if employer_date_is_posted:
        return (
            f"Listing appears fresh ({employer_age_days} days old) with no ghost-job or staleness signals."
        )
    # Only an update/source date is known: it says the listing was touched
    # recently, not that the role is new.
    seen = (
        f"; first seen in our scans {first_seen_age_days} days ago"
        if first_seen_age_days is not None
        else ""
    )
    return (
        f"The employer's listing date is {employer_age_days} days old{seen}; "
        "no ghost-job or staleness signals."
    )


def assess_posting_freshness(
    *,
    title: str = "",
    company: str = "",
    text: str = "",
    posted_at: str = "",
    source_updated_at: str = "",
    first_seen_at: str = "",
    last_seen_at: str = "",
    observations: Sequence[PostingObservation] = (),
    change_observations: Sequence[ChangeObservation] = (),
    assessed_at: datetime | None = None,
    thresholds: FreshnessThresholds | None = None,
    candidate: DiscoveryCandidate | None = None,
) -> FreshnessSignalReport:
    """Evaluate ghost-job and posting freshness flags from recorded public data."""
    cfg = thresholds or FreshnessThresholds()
    now = _utc_now(assessed_at)
    ordered_obs = _chronological_observations(observations)

    # Determine earliest trustworthy open date without guessing missing dates.
    date_candidates: list[tuple[datetime, str, str]] = []
    parsed_posted = _parse_iso_timestamp(posted_at)
    if parsed_posted is not None and _age_days(parsed_posted, now) is not None:
        date_candidates.append((parsed_posted, "posted", parsed_posted.date().isoformat()))

    parsed_first_seen = _parse_iso_timestamp(first_seen_at)
    if parsed_first_seen is not None and _age_days(parsed_first_seen, now) is not None:
        date_candidates.append((parsed_first_seen, "first-seen", parsed_first_seen.date().isoformat()))

    for parsed_dt, _, obs in ordered_obs:
        if obs.present and parsed_dt is not None and _age_days(parsed_dt, now) is not None:
            date_candidates.append((parsed_dt, "first-observed", parsed_dt.date().isoformat()))
            break

    open_age_days: int | None = None
    origin_label = ""
    origin_date = ""
    if date_candidates:
        earliest_dt, origin_label, origin_date = min(date_candidates, key=lambda item: item[0])
        open_age_days = _age_days(earliest_dt, now)

    parsed_source_updated = _parse_iso_timestamp(source_updated_at)
    source_age_days = _age_days(parsed_source_updated, now)
    source_date_str = (
        parsed_source_updated.date().isoformat() if parsed_source_updated is not None else ""
    )

    flags: list[FreshnessFlag] = []

    repost_flag, repost_count = _evaluate_possible_repost(ordered_obs, change_observations)
    if repost_flag is not None:
        flags.append(repost_flag)

    long_open_flag = _evaluate_long_open(open_age_days, origin_label, origin_date, cfg)
    if long_open_flag is not None:
        flags.append(long_open_flag)

    unchanged_flag = _evaluate_unchanged_recurring(ordered_obs, cfg)
    if unchanged_flag is not None:
        flags.append(unchanged_flag)

    stale_flag = _evaluate_stale_source_date(source_age_days, source_date_str, cfg)
    if (
        stale_flag is not None
        and parsed_posted is not None
        and parsed_source_updated is not None
        and parsed_posted.date() == parsed_source_updated.date()
    ):
        # The provider's source date is the posting date itself; long_open
        # already reports it, so one date must not raise two flags.
        stale_flag = None
    if stale_flag is not None:
        flags.append(stale_flag)

    evergreen_flag = _evaluate_evergreen_pipeline(
        title=title, company=company, text=text, candidate=candidate
    )
    if evergreen_flag is not None:
        flags.append(evergreen_flag)

    flag_tuple = tuple(flags)
    posted_age_days = _age_days(parsed_posted, now)
    employer_age_days = posted_age_days if posted_age_days is not None else source_age_days
    open_age_is_lower_bound = open_age_days is not None and origin_label != "posted"
    band = _derive_freshness_band(
        flag_tuple,
        has_employer_date=employer_age_days is not None,
    )
    summary = _build_summary(
        band,
        flag_tuple,
        employer_age_days=employer_age_days,
        employer_date_is_posted=posted_age_days is not None,
        first_seen_age_days=open_age_days if open_age_is_lower_bound else None,
    )

    return FreshnessSignalReport(
        freshness_band=band,
        open_age_days=open_age_days,
        source_age_days=source_age_days,
        observation_count=len(ordered_obs),
        repost_count=repost_count,
        flags=flag_tuple,
        summary=summary,
        open_age_is_lower_bound=open_age_is_lower_bound,
    )


def observations_from_snapshot_entries(
    entries: Sequence[SnapshotEntry],
) -> tuple[PostingObservation, ...]:
    """Convert weekly discovery SnapshotEntry records into PostingObservations."""
    converted: list[PostingObservation] = []
    for entry in entries:
        observed_at = str(entry.last_seen_at or entry.first_seen_at or "").strip()
        converted.append(
            PostingObservation(
                observed_at=observed_at,
                fingerprint=str(entry.fingerprint or "").strip(),
                present=bool(entry.present),
                external_id=str(entry.source_external_id or "").strip(),
                classification=str(entry.last_classification or "").strip(),
            )
        )
    return tuple(converted)


def _extract_provider_posted_at(candidate: DiscoveryCandidate) -> str:
    for key in (
        "greenhouse_first_published",
        "ashby_published_at",
        "lever_created_at",
        "successfactors_date_posted",
    ):
        value = candidate.extra_fields.get(key)
        if isinstance(value, str) and _parse_iso_timestamp(value) is not None:
            return value.strip()
    return ""


def assess_candidate_freshness(
    candidate: DiscoveryCandidate,
    *,
    observations: Sequence[PostingObservation] = (),
    snapshot_entries: Sequence[SnapshotEntry] = (),
    change_observations: Sequence[ChangeObservation] = (),
    assessed_at: datetime | None = None,
    thresholds: FreshnessThresholds | None = None,
) -> FreshnessSignalReport:
    """Assess freshness and ghost-job signals for a normalized DiscoveryCandidate."""
    combined_obs = list(observations)
    if snapshot_entries:
        combined_obs.extend(observations_from_snapshot_entries(snapshot_entries))

    first_seen = ""
    if snapshot_entries:
        # Only this role's own snapshot entries say when it was first seen; an
        # earlier requisition it may be a repost of is a different posting.
        first_seen_dates = [
            str(entry.first_seen_at or "").strip()
            for entry in snapshot_entries
            if entry.candidate_id == candidate.candidate_id
            and _parse_iso_timestamp(entry.first_seen_at) is not None
        ]
        if first_seen_dates:
            first_seen = min(
                first_seen_dates,
                key=lambda s: _parse_iso_timestamp(s) or datetime.max.replace(tzinfo=timezone.utc),
            )
    # candidate.discovered_at is when we fetched the listing, not when the
    # employer opened it, so it is never used as an age.

    return assess_posting_freshness(
        title=candidate.title,
        company=candidate.company,
        text=" ".join(
            part for part in (candidate.short_excerpt, candidate.public_content) if part
        ),
        posted_at=_extract_provider_posted_at(candidate),
        source_updated_at=candidate.source_updated_at,
        first_seen_at=first_seen,
        observations=combined_obs,
        change_observations=change_observations,
        assessed_at=assessed_at,
        thresholds=thresholds,
        candidate=candidate,
    )


def assess_public_posting_freshness(
    posting: PublicJobPosting,
    *,
    observations: Sequence[PostingObservation] = (),
    assessed_at: datetime | None = None,
    thresholds: FreshnessThresholds | None = None,
) -> FreshnessSignalReport:
    """Assess freshness and ghost-job signals for a PublicJobPosting."""
    return assess_posting_freshness(
        title=posting.title,
        company=posting.company,
        text=posting.short_excerpt,
        # PublicJobPosting.posted_at is filled from the provider's
        # source_updated_at (see public_job_index), i.e. an update date, not
        # the date the role opened. Treat it only as a source date so it can
        # neither claim an open age nor count twice.
        source_updated_at=posting.posted_at,
        observations=observations,
        assessed_at=assessed_at,
        thresholds=thresholds,
    )
