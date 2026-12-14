from pathlib import Path

import pytest

from career_intel.dashboard import load_dashboard
from career_intel.discovery import DiscoveryCandidate, DiscoveryQueue
from career_intel.discovery_feedback import (
    ABSENT_FEEDBACK_REVISION,
    get_discovery_feedback,
)
from career_intel.review_actions import (
    ReviewActionError,
    apply_queue_action,
    available_queue_actions,
    duplicate_target_choices,
    record_feedback,
)


def _candidate(candidate_id: str, **overrides) -> DiscoveryCandidate:
    values = {
        "candidate_id": candidate_id,
        "source_external_id": candidate_id,
        "source_name": "Fake Public Careers",
        "source_type": "structured_public_api",
        "lead_source_name": "Fake Public Careers",
        "lead_source_url": f"https://jobs.example/{candidate_id}",
        "canonical_source_name": "Fake Public Careers",
        "canonical_source_url": f"https://jobs.example/{candidate_id}",
        "adapter_name": "fake_review_adapter",
        "adapter_version": "1",
        "discovered_at": "2026-07-20T12:00:00Z",
        "retrieved_at": "2026-07-20T12:00:00Z",
        "source_policy": "approved_structured_public",
        "title": "Principal Radar Systems Engineer",
        "company": "Example Defense Systems",
        "location": "Remote / Washington DC Metro",
        "work_model": "Remote",
        "compensation_text": "$250,000 - $290,000",
        "clearance_text": "Secret clearance eligibility",
        "opportunity_type": "W-2 job",
        "short_excerpt": "Fake public-safe radar and RF opportunity.",
        "public_content": "Fake public-safe radar, RF, DSP, and systems engineering opportunity.",
        "public_content_available": True,
        "conflict_review_status": "needs review",
        "human_notes": "Private fake candidate note.",
        "created_at": "2026-07-20T12:00:00Z",
        "updated_at": "2026-07-20T12:00:00Z",
    }
    values.update(overrides)
    candidate = DiscoveryCandidate(**values)
    candidate.extra_fields["fake_future_field"] = "preserve me"
    return candidate


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_available_actions_follow_existing_lifecycle_table():
    assert available_queue_actions("new") == (
        "accept_promote",
        "defer",
        "reject",
        "duplicate",
    )
    assert available_queue_actions("deferred") == (
        "accept_promote",
        "reject",
        "duplicate",
        "requeue",
    )
    assert available_queue_actions("rejected") == ("requeue",)
    assert available_queue_actions("duplicate") == ("requeue",)
    assert available_queue_actions("accepted") == ()


def test_feedback_is_separate_and_preserves_candidate_and_existing_private_note(
    tmp_path,
):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-feedback-001"))

    first = record_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="good_match",
        opportunity_lane="both",
        reason_tags=["technical_leadership", "strong_domain_fit"],
        notes="Private fake feedback note.",
        confirmed=True,
        expected_status="new",
        expected_updated_at=candidate.updated_at,
    )
    second = record_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="maybe",
        opportunity_lane="personal_career",
        reason_tags=["clearance_mismatch"],
        notes="",
        confirmed=True,
        expected_status="new",
        expected_updated_at=candidate.updated_at,
    )

    current = queue.get_candidate(candidate.candidate_id)
    feedback = get_discovery_feedback(tmp_path, candidate.candidate_id)
    assert first.reason_tags == ("strong_domain_fit", "technical_leadership")
    assert second.judgment == "maybe"
    assert current.discovery_status == "new"
    assert current.human_notes == "Private fake candidate note."
    assert current.extra_fields["fake_future_field"] == "preserve me"
    assert feedback.notes == "Private fake feedback note."
    assert feedback.opportunity_lane == "personal_career"


def test_stale_feedback_creation_cannot_replace_a_new_sidecar(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-feedback-stale-create"))
    stale_row = load_dashboard(tmp_path).opportunities[0]
    assert stale_row.feedback_revision == ABSENT_FEEDBACK_REVISION

    record_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["strong_domain_fit"],
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
        expected_feedback_revision=ABSENT_FEEDBACK_REVISION,
    )
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError, match="Feedback changed after the page loaded"):
        record_feedback(
            tmp_path,
            candidate.candidate_id,
            judgment="not_relevant",
            opportunity_lane="personal_career",
            reason_tags=["wrong_discipline"],
            confirmed=True,
            expected_status=stale_row.queue_status,
            expected_updated_at=stale_row.candidate_updated_at,
            expected_feedback_revision=stale_row.feedback_revision,
        )

    assert _files(tmp_path) == before
    assert get_discovery_feedback(tmp_path, candidate.candidate_id).judgment == "good_match"


def test_stale_feedback_update_cannot_replace_a_newer_sidecar(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-feedback-stale-update"))
    record_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["strong_domain_fit"],
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
        expected_feedback_revision=ABSENT_FEEDBACK_REVISION,
    )
    stale_row = load_dashboard(tmp_path).opportunities[0]
    assert stale_row.feedback_revision.startswith("sha256:")

    record_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="maybe",
        opportunity_lane="both",
        reason_tags=["clearance_mismatch"],
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
        expected_feedback_revision=stale_row.feedback_revision,
    )
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError, match="Feedback changed after the page loaded"):
        record_feedback(
            tmp_path,
            candidate.candidate_id,
            judgment="not_relevant",
            opportunity_lane="personal_career",
            reason_tags=["wrong_seniority"],
            confirmed=True,
            expected_status=stale_row.queue_status,
            expected_updated_at=stale_row.candidate_updated_at,
            expected_feedback_revision=stale_row.feedback_revision,
        )

    assert _files(tmp_path) == before
    feedback = get_discovery_feedback(tmp_path, candidate.candidate_id)
    assert feedback.judgment == "maybe"
    assert feedback.opportunity_lane == "both"


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"confirmed": False}, "Confirm the feedback"),
        ({"confirmed": True, "reason_tags": []}, "at least one reason"),
        (
            {"confirmed": True, "reason_tags": ["not_a_controlled_reason"]},
            "Unsupported feedback reason",
        ),
        (
            {"confirmed": True, "judgment": "excellent"},
            "Choose Good match",
        ),
        (
            {"confirmed": True, "opportunity_lane": "uncontrolled_lane"},
            "Choose Personal career",
        ),
        (
            {"confirmed": True, "reason_tags": None},
            "at least one reason",
        ),
        (
            {
                "confirmed": True,
                "expected_updated_at": "2026-07-20T13:00:00Z",
            },
            "changed after the page loaded",
        ),
    ],
)
def test_feedback_validation_failures_write_nothing(tmp_path, kwargs, expected):
    candidate = DiscoveryQueue(tmp_path).add_candidate(
        _candidate("cand-feedback-invalid")
    )
    before = _files(tmp_path)
    values = {
        "judgment": "good_match",
        "opportunity_lane": "personal_career",
        "reason_tags": ["strong_domain_fit"],
        "confirmed": True,
        "expected_status": "new",
        "expected_updated_at": candidate.updated_at,
    }
    values.update(kwargs)

    with pytest.raises(ReviewActionError, match=expected):
        record_feedback(tmp_path, candidate.candidate_id, **values)

    assert _files(tmp_path) == before
    assert not (tmp_path / "data" / "discovery" / "feedback").exists()


def test_defer_requeue_and_reject_do_not_create_feedback(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-lifecycle-001"))

    deferred = apply_queue_action(
        tmp_path,
        candidate.candidate_id,
        action="defer",
        reason="Review after compensation is confirmed.",
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
    )
    deferred_candidate = queue.get_candidate(candidate.candidate_id)
    assert deferred.new_status == "deferred"
    assert deferred_candidate.status_reason == "Review after compensation is confirmed."

    requeued = apply_queue_action(
        tmp_path,
        candidate.candidate_id,
        action="requeue",
        reason="Compensation is now public.",
        confirmed=True,
        expected_status=deferred_candidate.discovery_status,
        expected_updated_at=deferred_candidate.updated_at,
    )
    requeued_candidate = queue.get_candidate(candidate.candidate_id)
    assert requeued.new_status == "needs_review"

    rejected = apply_queue_action(
        tmp_path,
        candidate.candidate_id,
        action="reject",
        reason="The role is outside the target discipline.",
        confirmed=True,
        expected_status=requeued_candidate.discovery_status,
        expected_updated_at=requeued_candidate.updated_at,
    )
    assert rejected.new_status == "rejected"
    assert queue.get_candidate(candidate.candidate_id).status_reason == (
        "The role is outside the target discipline."
    )
    assert not (tmp_path / "data" / "discovery" / "feedback").exists()


def test_duplicate_choices_are_deterministic_and_action_never_requires_typed_id(
    tmp_path,
):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-duplicate-source"))
    matching = queue.add_candidate(
        _candidate(
            "cand-duplicate-target",
            source_external_id=candidate.source_external_id,
            title="Earlier Principal Radar Systems Engineer",
        )
    )
    other = queue.add_candidate(
        _candidate(
            "cand-other-target",
            source_external_id="different",
            company="Alpha Example Systems",
            title="Systems Architect",
        )
    )

    choices = duplicate_target_choices(tmp_path, candidate.candidate_id)
    assert [choice.candidate_id for choice in choices] == [
        matching.candidate_id,
        other.candidate_id,
    ]
    assert candidate.candidate_id not in {choice.candidate_id for choice in choices}
    assert choices[0].hint
    assert "Private fake" not in repr(choices)

    result = apply_queue_action(
        tmp_path,
        candidate.candidate_id,
        action="duplicate",
        duplicate_of=choices[0].candidate_id,
        reason="Same public provider identity.",
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
    )

    current = queue.get_candidate(candidate.candidate_id)
    assert result.new_status == "duplicate"
    assert result.duplicate_of == matching.candidate_id
    assert current.duplicate_of == matching.candidate_id
    assert not (tmp_path / "data" / "discovery" / "feedback").exists()


def test_duplicate_action_requires_explicit_target_when_choices_exist(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-duplicate-unselected"))
    queue.add_candidate(_candidate("cand-duplicate-available"))
    assert duplicate_target_choices(tmp_path, candidate.candidate_id)
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError, match="Choose the opportunity"):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="duplicate",
            duplicate_of="",
            reason="Fake duplicate decision without a selected target.",
            confirmed=True,
            expected_status=candidate.discovery_status,
            expected_updated_at=candidate.updated_at,
        )

    assert _files(tmp_path) == before
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "new"


@pytest.mark.parametrize(
    "duplicate_of", ["", "cand-duplicate-self", "cand-does-not-exist"]
)
def test_invalid_duplicate_targets_leave_candidate_unchanged(tmp_path, duplicate_of):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-duplicate-self"))
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="duplicate",
            duplicate_of=duplicate_of,
            reason="Fake duplicate decision.",
            confirmed=True,
            expected_status=candidate.discovery_status,
            expected_updated_at=candidate.updated_at,
        )

    assert _files(tmp_path) == before
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "new"


def test_accept_and_promote_requires_review_resolution_and_records_reason(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(
        _candidate("cand-promote-001", opportunity_type="unknown")
    )
    record_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["strong_domain_fit"],
        notes="Private fake feedback note.",
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
    )
    feedback_path = (
        tmp_path / "data" / "discovery" / "feedback" / f"{candidate.candidate_id}.json"
    )
    feedback_before = feedback_path.read_bytes()
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError, match="Resolve Conflict Review"):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="accept_promote",
            reason="Strong fit worth scoring.",
            confirmed=True,
            expected_status=candidate.discovery_status,
            expected_updated_at=candidate.updated_at,
        )
    assert _files(tmp_path) == before
    assert not (tmp_path / "data" / "raw").exists()

    result = apply_queue_action(
        tmp_path,
        candidate.candidate_id,
        action="accept_promote",
        reason="Strong fit worth scoring.",
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
        conflict_review_status="no conflict",
        opportunity_type="W-2 job",
    )

    accepted = queue.get_candidate(candidate.candidate_id)
    assert result.new_status == "accepted"
    assert result.output_path.startswith("data/raw/job_posts/")
    assert (tmp_path / result.output_path).exists()
    assert accepted.conflict_review_status == "no conflict"
    assert accepted.opportunity_type == "W-2 job"
    assert accepted.status_reason == "Strong fit worth scoring."
    assert accepted.human_notes == "Private fake candidate note."
    assert accepted.extra_fields["fake_future_field"] == "preserve me"
    assert feedback_path.read_bytes() == feedback_before


def test_interrupted_promotion_rejects_changed_review_overrides(
    tmp_path,
    monkeypatch,
):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(
        _candidate(
            "cand-promote-recovery",
            opportunity_type="unknown",
            conflict_review_status="needs review",
        )
    )
    original_write = DiscoveryQueue._write_and_remove_old

    def fail_state_update(self, updated, old_path):
        raise OSError("fake interrupted queue move")

    monkeypatch.setattr(DiscoveryQueue, "_write_and_remove_old", fail_state_update)
    with pytest.raises(ReviewActionError, match="candidate state update failed"):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="accept_promote",
            reason="Strong fake fit worth scoring.",
            confirmed=True,
            expected_status=candidate.discovery_status,
            expected_updated_at=candidate.updated_at,
            conflict_review_status="no conflict",
            opportunity_type="W-2 job",
        )
    monkeypatch.setattr(DiscoveryQueue, "_write_and_remove_old", original_write)

    captures = list((tmp_path / "data" / "raw" / "job_posts").glob("*.md"))
    assert len(captures) == 1
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "new"
    before_retry = _files(tmp_path)

    with pytest.raises(ReviewActionError, match="Existing promoted capture conflicts"):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="accept_promote",
            reason="Changed fake business route.",
            confirmed=True,
            expected_status=candidate.discovery_status,
            expected_updated_at=candidate.updated_at,
            conflict_review_status="clear",
            opportunity_type="prime subcontracting lead",
        )

    assert _files(tmp_path) == before_retry
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "new"

    recovered = apply_queue_action(
        tmp_path,
        candidate.candidate_id,
        action="accept_promote",
        reason="Retry with the review values already captured.",
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
        conflict_review_status="no conflict",
        opportunity_type="W-2 job",
    )
    assert recovered.new_status == "accepted"
    assert recovered.route == "career"
    assert recovered.output_path.startswith("data/raw/job_posts/")


def test_unconfirmed_or_stale_queue_action_writes_nothing(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-stale-action"))
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError, match="Confirm the queue decision"):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="reject",
            reason="Fake reason.",
            confirmed=False,
            expected_status="new",
            expected_updated_at=candidate.updated_at,
        )
    with pytest.raises(ReviewActionError, match="Explain the reason"):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="reject",
            reason="",
            confirmed=True,
            expected_status="new",
            expected_updated_at=candidate.updated_at,
        )
    with pytest.raises(ReviewActionError, match="changed after the page loaded"):
        apply_queue_action(
            tmp_path,
            candidate.candidate_id,
            action="reject",
            reason="Fake reason.",
            confirmed=True,
            expected_status="deferred",
            expected_updated_at=candidate.updated_at,
        )

    assert _files(tmp_path) == before
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "new"


def test_malformed_candidate_state_is_controlled_and_not_repaired(tmp_path):
    path = tmp_path / "data" / "discovery" / "inbox" / "cand-malformed.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError, match="Malformed discovery candidate JSON"):
        apply_queue_action(
            tmp_path,
            "cand-malformed",
            action="reject",
            reason="Fake reason.",
            confirmed=True,
        )

    assert _files(tmp_path) == before


def test_malformed_relevance_config_blocks_feedback_without_partial_write(tmp_path):
    candidate = DiscoveryQueue(tmp_path).add_candidate(_candidate("cand-bad-config"))
    config = tmp_path / "config" / "discovery_relevance.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("version: [", encoding="utf-8")
    before = _files(tmp_path)

    with pytest.raises(ReviewActionError):
        record_feedback(
            tmp_path,
            candidate.candidate_id,
            judgment="good_match",
            opportunity_lane="personal_career",
            reason_tags=["strong_domain_fit"],
            confirmed=True,
            expected_status=candidate.discovery_status,
            expected_updated_at=candidate.updated_at,
        )

    assert _files(tmp_path) == before
    assert not (tmp_path / "data" / "discovery" / "feedback").exists()


def test_dashboard_exposes_feedback_summary_and_revision_without_private_notes(
    tmp_path,
):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("cand-dashboard-review"))
    record_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["strong_domain_fit"],
        notes="Private fake feedback note.",
        confirmed=True,
        expected_status=candidate.discovery_status,
        expected_updated_at=candidate.updated_at,
    )

    model = load_dashboard(tmp_path)
    row = model.opportunities[0]
    assert row.candidate_updated_at == candidate.updated_at
    assert row.conflict_review_status == "needs review"
    assert row.feedback_judgment == "good_match"
    assert row.feedback_revision.startswith("sha256:")
    assert row.feedback_reason_tags == ("strong_domain_fit",)
    assert "Private fake" not in repr(model)
    assert not hasattr(row, "feedback_notes")
    assert not hasattr(row, "human_notes")
