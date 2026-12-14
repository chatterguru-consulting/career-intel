"""Confirmed local persistence for exact in-memory discovery previews."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .discovery import (
    INTAKE_STATUSES,
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    candidate_from_dict,
    candidate_to_dict,
    validate_candidate,
)
from .discovery_preview import DiscoveryPreviewResult
from .discovery_scanner import DiscoveryQueueIndex
from .text_helpers import (
    controlled_message,
)


class DiscoveryPreviewSaveError(RuntimeError):
    """Controlled save error suitable for the local UI."""


@dataclass(frozen=True)
class DiscoveryPreviewSaveItem:
    candidate_id: str
    title: str
    company: str
    status: str
    message: str


@dataclass(frozen=True)
class DiscoveryPreviewSaveResult:
    preview_result_id: str
    requested_count: int
    saved_count: int
    skipped_count: int
    failed_count: int
    items: tuple[DiscoveryPreviewSaveItem, ...]


def save_discovery_preview_candidates(
    root: Path,
    preview: DiscoveryPreviewResult,
    selected_candidate_ids: Sequence[str],
    *,
    confirmed: bool = False,
    queue: DiscoveryQueue | None = None,
) -> DiscoveryPreviewSaveResult:
    """Save selected exact preview candidates without contacting a provider."""
    resolved_root = Path(root).resolve()
    if not resolved_root.is_dir():
        raise DiscoveryPreviewSaveError("The selected repository root does not exist.")
    if confirmed is not True:
        raise DiscoveryPreviewSaveError(
            "Confirm that the selected jobs may be saved to the local Review Inbox."
        )
    if not isinstance(preview, DiscoveryPreviewResult) or preview.mode != "dry-run":
        raise DiscoveryPreviewSaveError("The completed discovery preview is invalid.")

    selected = _validated_selection(selected_candidate_ids)
    preview_views = {item.candidate_id: item for item in preview.candidates}
    payloads = _validated_payloads(preview)
    unknown = sorted(set(selected) - set(preview_views), key=str.casefold)
    if unknown:
        raise DiscoveryPreviewSaveError(
            "One or more selected jobs are not part of the current preview."
        )
    unavailable = sorted(
        (
            candidate_id
            for candidate_id in selected
            if preview_views[candidate_id].disposition != "potential_new"
            or candidate_id not in payloads
        ),
        key=str.casefold,
    )
    if unavailable:
        raise DiscoveryPreviewSaveError(
            "Only potential-new jobs from the current preview can be saved."
        )

    ordered_ids = tuple(
        item.candidate_id for item in preview.candidates if item.candidate_id in selected
    )
    if any(
        validate_candidate(payloads[candidate_id]).error_count
        or payloads[candidate_id].discovery_status not in INTAKE_STATUSES
        for candidate_id in ordered_ids
    ):
        raise DiscoveryPreviewSaveError(
            "One or more selected jobs are not valid Review Inbox candidates."
        )
    active_queue = queue or DiscoveryQueue(resolved_root)
    try:
        queue_index = DiscoveryQueueIndex.from_queue(active_queue)
    except (DiscoveryQueueError, OSError, ValueError) as exc:
        raise DiscoveryPreviewSaveError(
            "The Review Inbox could not be checked before saving: "
            + _controlled_message(exc, resolved_root)
        ) from exc

    items: list[DiscoveryPreviewSaveItem] = []
    for candidate_id in ordered_ids:
        payload = payloads[candidate_id]
        known_reason = queue_index.known_reason(payload)
        if known_reason:
            items.append(_save_item(payload, "skipped", "Already known: " + known_reason + "."))
            continue
        candidate = _clone_candidate(payload)
        try:
            active_queue.add_candidate(candidate)
        except (DiscoveryQueueError, OSError, ValueError) as exc:
            items.append(
                _save_item(
                    payload,
                    "failed",
                    "Could not save: " + _controlled_message(exc, resolved_root),
                )
            )
            continue
        queue_index.observe(candidate)
        items.append(_save_item(candidate, "saved", "Saved to the Review Inbox."))

    return DiscoveryPreviewSaveResult(
        preview_result_id=preview.result_id,
        requested_count=len(ordered_ids),
        saved_count=sum(item.status == "saved" for item in items),
        skipped_count=sum(item.status == "skipped" for item in items),
        failed_count=sum(item.status == "failed" for item in items),
        items=tuple(items),
    )


def _validated_selection(values: Sequence[str]) -> tuple[str, ...]:
    selected = tuple(str(value or "").strip() for value in values if str(value or "").strip())
    if not selected:
        raise DiscoveryPreviewSaveError("Select at least one potential-new job to save.")
    if len(selected) != len(set(selected)):
        raise DiscoveryPreviewSaveError("Each selected job may appear only once.")
    return selected


def _validated_payloads(
    preview: DiscoveryPreviewResult,
) -> dict[str, DiscoveryCandidate]:
    payloads: dict[str, DiscoveryCandidate] = {}
    for candidate in preview.candidate_payloads:
        candidate_id = str(candidate.candidate_id or "").strip()
        if not candidate_id or candidate_id in payloads:
            raise DiscoveryPreviewSaveError(
                "The completed preview contains invalid or duplicate candidate payloads."
            )
        payloads[candidate_id] = candidate
    return payloads


def _clone_candidate(candidate: DiscoveryCandidate) -> DiscoveryCandidate:
    return candidate_from_dict(candidate_to_dict(candidate))


def _save_item(
    candidate: DiscoveryCandidate,
    status: str,
    message: str,
) -> DiscoveryPreviewSaveItem:
    return DiscoveryPreviewSaveItem(
        candidate_id=str(candidate.candidate_id),
        title=_display_text(candidate.title, "Unknown job"),
        company=_display_text(candidate.company, "Unknown company"),
        status=status,
        message=_display_text(message, "Controlled save result."),
    )


def _controlled_message(exc: object, root: Path) -> str:
    return controlled_message(
        exc, fallback="Controlled save error.", root=root
    )


def _display_text(value: object, fallback: str) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()[:500]
    return text or fallback
