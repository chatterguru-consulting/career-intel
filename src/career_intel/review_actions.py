"""Framework-independent, explicitly confirmed dashboard review actions.

This module is the narrow mutation boundary for the local UI. It delegates
queue lifecycle changes and feedback persistence to the existing domain
services and never shells out to the CLI.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence

from .discovery import (
    ALLOWED_TRANSITIONS,
    INTAKE_STATUSES,
    PROMOTION_SAFE_CONFLICTS,
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    duplicate_reason,
    route_for_candidate,
)
from .discovery_feedback import (
    FEEDBACK_JUDGMENTS,
    OPPORTUNITY_LANES,
    REASON_TAGS,
    DiscoveryFeedbackError,
    set_discovery_feedback,
)
from .discovery_relevance import DiscoveryRelevanceConfigError
from .lanes import (
    CANONICAL_OPPORTUNITY_LANES,
    normalize_opportunity_lane,
    normalize_reason_tag,
)
from .text_helpers import (
    controlled_message,
)


QUEUE_ACTION_ORDER = ("accept_promote", "defer", "reject", "duplicate", "requeue")
QUEUE_ACTION_TARGETS = {
    "accept_promote": "accepted",
    "defer": "deferred",
    "reject": "rejected",
    "duplicate": "duplicate",
    "requeue": "needs_review",
}
FEEDBACK_JUDGMENT_ORDER = ("good_match", "maybe", "not_relevant")
OPPORTUNITY_LANE_ORDER = CANONICAL_OPPORTUNITY_LANES
PROMOTION_CONFLICT_OPTIONS = ("clear", "no conflict", "not applicable")
PROMOTION_OPPORTUNITY_TYPES = (
    "W-2 job",
    "1099 contract",
    "networking/recruiter target",
    "prime subcontracting lead",
    "SBIR/STTR",
    "SAM.gov opportunity",
    "RFI/RFP",
)
MAX_DECISION_REASON_LENGTH = 1000
MAX_FEEDBACK_NOTE_LENGTH = 4000


class ReviewActionError(RuntimeError):
    """Controlled local review failure suitable for a user-facing message."""


@dataclass(frozen=True)
class FeedbackActionResult:
    candidate_id: str
    judgment: str
    opportunity_lane: str
    reason_tags: tuple[str, ...]
    updated_at: str


@dataclass(frozen=True)
class QueueActionResult:
    candidate_id: str
    action: str
    new_status: str
    message: str
    output_path: str = ""
    route: str = ""
    duplicate_of: str = ""


@dataclass(frozen=True)
class DuplicateTargetChoice:
    candidate_id: str
    display_label: str
    queue_status: str
    hint: str = ""


def available_queue_actions(status: str) -> tuple[str, ...]:
    """Return actions permitted by the existing lifecycle transition table."""
    current = str(status or "").strip()
    if current not in ALLOWED_TRANSITIONS:
        raise ReviewActionError(f"Unknown review status: {current or 'missing'}")
    allowed_targets = ALLOWED_TRANSITIONS[current]
    return tuple(
        action
        for action in QUEUE_ACTION_ORDER
        if QUEUE_ACTION_TARGETS[action] in allowed_targets
        and not (action == "requeue" and current in INTAKE_STATUSES)
    )


def duplicate_target_choices(
    root: Path, candidate_id: str
) -> tuple[DuplicateTargetChoice, ...]:
    """Return deterministic queue-backed duplicate targets without private notes."""
    root = Path(root).resolve()
    queue = DiscoveryQueue(root)
    try:
        candidate = queue.get_candidate(candidate_id)
        choices = [
            _duplicate_choice(candidate, other)
            for other in queue.list_candidates()
            if other.candidate_id != candidate.candidate_id
        ]
    except (DiscoveryQueueError, OSError, UnicodeError, ValueError) as exc:
        raise ReviewActionError(_controlled_message(exc, root)) from exc
    return tuple(
        sorted(
            choices,
            key=lambda item: (
                not bool(item.hint),
                item.display_label.casefold(),
                item.candidate_id.casefold(),
            ),
        )
    )


def record_feedback(
    root: Path,
    candidate_id: str,
    *,
    judgment: str,
    opportunity_lane: str,
    reason_tags: Sequence[str] | None,
    notes: str = "",
    confirmed: bool,
    expected_status: str = "",
    expected_updated_at: str = "",
    expected_feedback_revision: str | None = None,
) -> FeedbackActionResult:
    """Record explicit shortlist feedback without changing queue lifecycle state."""
    root = Path(root).resolve()
    _require_confirmation(confirmed, "feedback")
    normalized_judgment = str(judgment or "").strip()
    normalized_lane = normalize_opportunity_lane(opportunity_lane)
    normalized_reasons = _ordered_reason_tags(reason_tags)
    if normalized_judgment not in FEEDBACK_JUDGMENTS:
        raise ReviewActionError("Choose Good match, Maybe, or Not relevant.")
    if normalized_lane not in OPPORTUNITY_LANES:
        raise ReviewActionError("Choose Personal career, Consulting, or Both.")
    if not normalized_reasons:
        raise ReviewActionError("Choose at least one reason for this feedback.")
    note_value = str(notes or "").strip()
    if len(note_value) > MAX_FEEDBACK_NOTE_LENGTH:
        raise ReviewActionError(
            f"Feedback notes must be {MAX_FEEDBACK_NOTE_LENGTH} characters or fewer."
        )

    queue = DiscoveryQueue(root)
    try:
        candidate = queue.get_candidate(candidate_id)
        _require_expected_candidate(candidate, expected_status, expected_updated_at)
        record = set_discovery_feedback(
            root,
            candidate.candidate_id,
            judgment=normalized_judgment,
            opportunity_lane=normalized_lane,
            reason_tags=normalized_reasons,
            notes=note_value if note_value else None,
            expected_revision=expected_feedback_revision,
        )
    except (
        DiscoveryFeedbackError,
        DiscoveryQueueError,
        DiscoveryRelevanceConfigError,
        OSError,
        UnicodeError,
        ValueError,
    ) as exc:
        raise ReviewActionError(_controlled_message(exc, root)) from exc
    return FeedbackActionResult(
        candidate_id=record.candidate_id,
        judgment=record.judgment,
        opportunity_lane=record.opportunity_lane,
        reason_tags=tuple(record.reason_tags),
        updated_at=record.updated_at,
    )


def apply_queue_action(
    root: Path,
    candidate_id: str,
    *,
    action: str,
    reason: str,
    confirmed: bool,
    expected_status: str = "",
    expected_updated_at: str = "",
    duplicate_of: str = "",
    conflict_review_status: str = "",
    opportunity_type: str = "",
) -> QueueActionResult:
    """Apply one confirmed human lifecycle decision through existing domain APIs."""
    root = Path(root).resolve()
    normalized_action = str(action or "").strip()
    if normalized_action not in QUEUE_ACTION_TARGETS:
        raise ReviewActionError(
            f"Unknown review action: {normalized_action or 'missing'}"
        )
    _require_confirmation(confirmed, "queue decision")
    normalized_reason = _decision_reason(reason)

    queue = DiscoveryQueue(root)
    try:
        candidate = queue.get_candidate(candidate_id)
        _require_expected_candidate(candidate, expected_status, expected_updated_at)
        allowed = available_queue_actions(candidate.discovery_status)
        if normalized_action not in allowed:
            raise ReviewActionError(
                f"{_action_label(normalized_action)} is not allowed from "
                f"{_status_label(candidate.discovery_status)}."
            )

        if normalized_action == "accept_promote":
            conflict = str(
                conflict_review_status or candidate.conflict_review_status
            ).strip()
            selected_type = str(opportunity_type or candidate.opportunity_type).strip()
            if conflict not in PROMOTION_SAFE_CONFLICTS:
                raise ReviewActionError(
                    "Resolve Conflict Review as Clear, No conflict, or Not applicable before promotion."
                )
            if (
                route_for_candidate(replace(candidate, opportunity_type=selected_type))
                == "unknown"
            ):
                raise ReviewActionError(
                    "Choose a personal-career or ChatterGuru opportunity type before promotion."
                )
            promotion = queue.accept_candidate(
                candidate.candidate_id,
                reason=normalized_reason,
                conflict_review_status=conflict,
                opportunity_type=selected_type,
            )
            return QueueActionResult(
                candidate_id=candidate.candidate_id,
                action=normalized_action,
                new_status="accepted",
                message="Accepted and promoted to the local scoring pipeline.",
                output_path=_relative_output_path(promotion.output_path, root),
                route=promotion.route,
            )

        if normalized_action == "defer":
            updated = queue.defer_candidate(candidate.candidate_id, normalized_reason)
        elif normalized_action == "reject":
            updated = queue.reject_candidate(candidate.candidate_id, normalized_reason)
        elif normalized_action == "requeue":
            updated = queue.requeue_candidate(candidate.candidate_id, normalized_reason)
        else:
            target_id = str(duplicate_of or "").strip()
            if not target_id:
                raise ReviewActionError(
                    "Choose the opportunity this record duplicates."
                )
            updated = queue.mark_duplicate(
                candidate.candidate_id,
                target_id,
                normalized_reason,
            )
            return QueueActionResult(
                candidate_id=updated.candidate_id,
                action=normalized_action,
                new_status=updated.discovery_status,
                message="Marked as a duplicate.",
                duplicate_of=updated.duplicate_of,
            )
    except ReviewActionError:
        raise
    except (DiscoveryQueueError, OSError, UnicodeError, ValueError) as exc:
        raise ReviewActionError(_controlled_message(exc, root)) from exc

    return QueueActionResult(
        candidate_id=updated.candidate_id,
        action=normalized_action,
        new_status=updated.discovery_status,
        message=f"Moved to {_status_label(updated.discovery_status)}.",
    )


def _duplicate_choice(
    candidate: DiscoveryCandidate,
    other: DiscoveryCandidate,
) -> DuplicateTargetChoice:
    identity = other.company or other.customer or other.prime or "Unknown organization"
    location = f" - {other.location}" if other.location else ""
    return DuplicateTargetChoice(
        candidate_id=other.candidate_id,
        display_label=f"{other.title or 'Unknown opportunity'} | {identity}{location} "
        f"({_status_label(other.discovery_status)})",
        queue_status=other.discovery_status,
        hint=duplicate_reason(candidate, other),
    )


def _ordered_reason_tags(reason_tags: Sequence[str] | None) -> list[str]:
    clean = {
        normalize_reason_tag(str(value or "").strip())
        for value in (reason_tags or ())
        if str(value or "").strip()
    }
    unsupported = sorted(clean - set(REASON_TAGS))
    if unsupported:
        raise ReviewActionError(f"Unsupported feedback reason: {unsupported[0]}")
    return [reason for reason in REASON_TAGS if reason in clean]


def _require_confirmation(confirmed: bool, action_name: str) -> None:
    if confirmed is not True:
        raise ReviewActionError(f"Confirm the {action_name} before saving.")


def _require_expected_candidate(
    candidate: DiscoveryCandidate,
    expected_status: str,
    expected_updated_at: str,
) -> None:
    if expected_status and candidate.discovery_status != expected_status:
        raise ReviewActionError(
            "This opportunity changed after the page loaded. Refresh and review its current status."
        )
    if expected_updated_at and candidate.updated_at != expected_updated_at:
        raise ReviewActionError(
            "This opportunity changed after the page loaded. Refresh before saving a decision."
        )


def _decision_reason(reason: str) -> str:
    value = " ".join(str(reason or "").split())
    if not value:
        raise ReviewActionError("Explain the reason for this lifecycle decision.")
    if len(value) > MAX_DECISION_REASON_LENGTH:
        raise ReviewActionError(
            f"Decision reasons must be {MAX_DECISION_REASON_LENGTH} characters or fewer."
        )
    return value


def _relative_output_path(path: Path, root: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(root.resolve())).replace("\\", "/")
    except (OSError, ValueError):
        return Path(path).name


def _controlled_message(exc: Exception, root: Path) -> str:
    return controlled_message(
        exc, fallback="Controlled local review error.", root=root
    )


def _action_label(action: str) -> str:
    return {
        "accept_promote": "Accept & promote",
        "defer": "Defer",
        "reject": "Reject",
        "duplicate": "Mark duplicate",
        "requeue": "Requeue",
    }.get(action, action.replace("_", " ").title())


def _status_label(status: str) -> str:
    return str(status or "unknown").replace("_", " ").title()


__all__ = [
    "DuplicateTargetChoice",
    "FEEDBACK_JUDGMENT_ORDER",
    "FeedbackActionResult",
    "MAX_DECISION_REASON_LENGTH",
    "MAX_FEEDBACK_NOTE_LENGTH",
    "OPPORTUNITY_LANE_ORDER",
    "PROMOTION_CONFLICT_OPTIONS",
    "PROMOTION_OPPORTUNITY_TYPES",
    "QUEUE_ACTION_ORDER",
    "QueueActionResult",
    "ReviewActionError",
    "apply_queue_action",
    "available_queue_actions",
    "duplicate_target_choices",
    "record_feedback",
]
