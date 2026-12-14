import json
from datetime import datetime, timezone

import pytest

from career_intel.cli import main
from career_intel.discovery import DiscoveryCandidate, DiscoveryQueue, save_candidate
from career_intel.discovery_feedback import (
    DiscoveryFeedbackError,
    DiscoveryFeedbackRecord,
    build_discovery_calibration,
    build_discovery_feedback_progress,
    build_discovery_feedback_sample,
    feedback_record_path,
    save_feedback_record,
    set_discovery_feedback,
    validate_feedback_records,
    write_discovery_calibration_report,
    write_discovery_feedback_sample_report,
)


def _candidate(**overrides) -> DiscoveryCandidate:
    values = {
        "candidate_id": "cand-feedback-default",
        "source_external_id": "feedback-001",
        "source_name": "Fake Public Provider",
        "source_type": "structured_public_api",
        "lead_source_name": "Fake public careers",
        "lead_source_url": "https://jobs.example/feedback-001",
        "canonical_source_name": "Fake public careers",
        "canonical_source_url": "https://jobs.example/feedback-001",
        "adapter_name": "fake_adapter",
        "adapter_version": "1",
        "discovered_at": "2026-07-14T10:00:00Z",
        "source_updated_at": "2026-07-14T09:00:00Z",
        "retrieved_at": "2026-07-14T10:00:00Z",
        "source_policy": "approved_structured_public",
        "title": "Principal Radar RF Systems Engineer",
        "company": "Example Defense Systems",
        "location": "Rockville, Maryland",
        "work_model": "Onsite",
        "compensation_text": "$250,000 - $280,000",
        "clearance_text": "Secret clearance required",
        "opportunity_type": "W-2 job",
        "short_excerpt": "Fake public-safe radar and RF systems engineering role.",
        "public_content": "Radar, RF, SATCOM, DSP, tracking, modeling, simulation, MBSE, and systems engineering.",
        "public_content_available": True,
        "conflict_review_status": "needs review",
        "discovery_status": "new",
        "created_at": "2026-07-14T10:00:00Z",
        "updated_at": "2026-07-14T10:00:00Z",
    }
    values.update(overrides)
    return DiscoveryCandidate(**values)


def _add(queue: DiscoveryQueue, **overrides) -> DiscoveryCandidate:
    return queue.add_candidate(_candidate(**overrides))


def _add_sample_candidate(queue: DiscoveryQueue, candidate_id: str, **overrides) -> DiscoveryCandidate:
    values = {
        "candidate_id": candidate_id,
        "source_external_id": candidate_id,
        "lead_source_url": f"https://jobs.example/{candidate_id}",
        "canonical_source_url": f"https://jobs.example/{candidate_id}",
    }
    values.update(overrides)
    return _add(queue, **values)


def _save_in_state(root, status: str, candidate_id: str) -> DiscoveryCandidate:
    candidate = _candidate(
        candidate_id=candidate_id,
        source_external_id=candidate_id,
        canonical_source_url=f"https://jobs.example/{candidate_id}",
        lead_source_url=f"https://jobs.example/{candidate_id}",
        discovery_status=status,
        duplicate_of="cand-existing" if status == "duplicate" else "",
    )
    directory = "duplicates" if status == "duplicate" else "inbox" if status in {"new", "needs_review"} else status
    save_candidate(candidate, root / "data" / "discovery" / directory / f"{candidate_id}.json")
    return candidate


def test_feedback_create_update_preserves_created_at_dedupes_reasons_and_snapshots_relevance(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = _add(queue, candidate_id="cand-feedback-create")
    first_now = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
    second_now = datetime(2026, 7, 15, 13, 0, tzinfo=timezone.utc)

    first = set_discovery_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["technical_leadership", "strong_domain_fit", "strong_domain_fit"],
        notes="Private local note.",
        now=first_now,
    )
    second = set_discovery_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="maybe",
        opportunity_lane="both",
        reason_tags=["remote_or_dmv", "remote_or_dmv", "strong_domain_fit"],
        now=second_now,
    )

    assert first.created_at == "2026-07-15T12:00:00Z"
    assert second.created_at == "2026-07-15T12:00:00Z"
    assert second.updated_at == "2026-07-15T13:00:00Z"
    assert second.notes == "Private local note."
    assert second.reason_tags == ["strong_domain_fit", "remote_or_local"]
    assert second.predicted_band_at_review == "strong_match"
    assert second.relevance_score_at_review > 0
    assert feedback_record_path(tmp_path, candidate.candidate_id).exists()
    assert not feedback_record_path(tmp_path, candidate.candidate_id).with_suffix(".json.tmp").exists()


def test_feedback_rejects_invalid_controlled_values_and_unsafe_candidate_ids(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = _add(queue, candidate_id="cand-feedback-invalid")

    with pytest.raises(DiscoveryFeedbackError, match="Invalid judgment"):
        set_discovery_feedback(tmp_path, candidate.candidate_id, judgment="great", opportunity_lane="personal_career")
    with pytest.raises(DiscoveryFeedbackError, match="Invalid opportunity_lane"):
        set_discovery_feedback(tmp_path, candidate.candidate_id, judgment="maybe", opportunity_lane="sales")
    with pytest.raises(DiscoveryFeedbackError, match="Invalid reason tag"):
        set_discovery_feedback(
            tmp_path,
            candidate.candidate_id,
            judgment="maybe",
            opportunity_lane="both",
            reason_tags=["secret_private_reason"],
        )
    with pytest.raises(DiscoveryFeedbackError, match="unsafe_candidate_id"):
        set_discovery_feedback(tmp_path, "../outside", judgment="maybe", opportunity_lane="both")

    assert not (tmp_path / "outside.json").exists()


@pytest.mark.parametrize("status", ["new", "needs_review", "accepted", "rejected", "deferred", "duplicate", "stale"])
def test_feedback_finds_candidates_across_lifecycle_states_without_mutating_candidate_json(tmp_path, status):
    candidate = _save_in_state(tmp_path, status, f"cand-feedback-{status}")
    before = {
        path: path.read_text(encoding="utf-8")
        for path in (tmp_path / "data" / "discovery").glob("**/*.json")
    }

    record = set_discovery_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="maybe",
        opportunity_lane="both",
        reason_tags=["other"],
    )
    after_candidates = {
        path: path.read_text(encoding="utf-8")
        for path in (tmp_path / "data" / "discovery").glob("**/*.json")
        if "feedback" not in path.parts
    }

    assert record.candidate_id == candidate.candidate_id
    assert before == after_candidates


def test_feedback_validation_reports_malformed_mismatch_orphan_and_bad_values(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = _add(queue, candidate_id="cand-feedback-valid")
    set_discovery_feedback(tmp_path, candidate.candidate_id, judgment="good_match", opportunity_lane="personal_career")
    feedback_dir = tmp_path / "data" / "discovery" / "feedback"
    (feedback_dir / "cand-malformed.json").write_text("{bad json", encoding="utf-8")
    (feedback_dir / "cand-mismatch-file.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "candidate_id": "cand-mismatch-record",
                "judgment": "maybe",
                "opportunity_lane": "both",
                "reason_tags": ["other"],
                "notes": "",
                "predicted_band_at_review": "possible_match",
                "relevance_score_at_review": 42,
                "created_at": "2026-07-15T12:00:00Z",
                "updated_at": "2026-07-15T12:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    (feedback_dir / "cand-invalid-values.json").write_text(
        json.dumps(
            {
                "schema_version": "99",
                "candidate_id": "cand-invalid-values",
                "judgment": "bad",
                "opportunity_lane": "bad",
                "reason_tags": ["bad_reason"],
                "notes": "",
                "predicted_band_at_review": "possible_match",
                "relevance_score_at_review": "not numeric",
                "created_at": "not-a-date",
                "updated_at": "",
            }
        ),
        encoding="utf-8",
    )
    (feedback_dir / "cand-missing-band.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "candidate_id": "cand-missing-band",
                "judgment": "maybe",
                "opportunity_lane": "both",
                "reason_tags": ["other"],
                "notes": "",
                "predicted_band_at_review": "",
                "relevance_score_at_review": 42,
                "created_at": "2026-07-15T12:00:00Z",
                "updated_at": "2026-07-15T12:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    (feedback_dir / "cand-invalid-band.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "candidate_id": "cand-invalid-band",
                "judgment": "maybe",
                "opportunity_lane": "both",
                "reason_tags": ["other"],
                "notes": "",
                "predicted_band_at_review": "excellent_match",
                "relevance_score_at_review": 42,
                "created_at": "2026-07-15T12:00:00Z",
                "updated_at": "2026-07-15T12:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    (feedback_dir / "cand-nonfinite-score.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "candidate_id": "cand-nonfinite-score",
                "judgment": "maybe",
                "opportunity_lane": "both",
                "reason_tags": ["other"],
                "notes": "",
                "predicted_band_at_review": "possible_match",
                "relevance_score_at_review": "NaN",
                "created_at": "2026-07-15T12:00:00Z",
                "updated_at": "2026-07-15T12:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    save_feedback_record(
        tmp_path,
        DiscoveryFeedbackRecord(
            candidate_id="cand-orphan",
            judgment="maybe",
            opportunity_lane="both",
            reason_tags=["other"],
            predicted_band_at_review="possible_match",
            relevance_score_at_review=40,
            created_at="2026-07-15T12:00:00Z",
            updated_at="2026-07-15T12:00:00Z",
        ),
    )

    results = validate_feedback_records(tmp_path)
    issue_codes = {issue.code for result in results for issue in result.issues}

    assert "malformed_feedback_file" in issue_codes
    assert "feedback_filename_mismatch" in issue_codes
    assert "unsupported_feedback_schema_version" in issue_codes
    assert "invalid_feedback_judgment" in issue_codes
    assert "invalid_opportunity_lane" in issue_codes
    assert "invalid_feedback_reason_tag" in issue_codes
    assert "missing_predicted_band_at_review" in issue_codes
    assert "invalid_predicted_band_at_review" in issue_codes
    assert "invalid_relevance_score_at_review" in issue_codes
    assert "invalid_created_at" in issue_codes
    assert "missing_updated_at" in issue_codes
    assert "orphan_feedback_record" in issue_codes


def test_feedback_cli_set_show_list_validate_and_calibrate_report(tmp_path, capsys):
    queue = DiscoveryQueue(tmp_path)
    candidate = _add(queue, candidate_id="cand-feedback-cli")

    assert (
        main(
            [
                "discovery",
                "--root",
                str(tmp_path),
                "feedback",
                "set",
                candidate.candidate_id,
                "--judgment",
                "good_match",
                "--lane",
                "personal_career",
                "--reason",
                "strong_domain_fit",
                "--reason",
                "technical_leadership",
                "--notes",
                "Local-only feedback note.",
            ]
        )
        == 0
    )
    assert "Saved feedback" in capsys.readouterr().out

    assert main(["discovery", "--root", str(tmp_path), "feedback", "show", candidate.candidate_id]) == 0
    show_output = capsys.readouterr().out
    assert "judgment: good_match" in show_output
    assert "Local-only feedback note." in show_output

    assert main(["discovery", "--root", str(tmp_path), "feedback", "list"]) == 0
    assert "Candidate ID | Judgment | Lane" in capsys.readouterr().out

    assert main(["discovery", "--root", str(tmp_path), "feedback", "validate"]) == 0
    assert "feedback_ok" in capsys.readouterr().out

    assert (
        main(
            [
                "discovery",
                "--root",
                str(tmp_path),
                "calibrate",
                "--output",
                "reports/discovery_calibration.md",
            ]
        )
        == 0
    )
    calibrate_output = capsys.readouterr().out
    report_path = tmp_path / "reports" / "discovery_calibration.md"
    assert "Discovery Feedback Calibration" in calibrate_output
    assert "Wrote" in calibrate_output
    assert "# Discovery Feedback Calibration" in report_path.read_text(encoding="utf-8")

    assert main(["discovery", "--root", str(tmp_path), "calibrate", "--output", "data/discovery/feedback/bad.md"]) == 2
    assert "under reports/" in capsys.readouterr().err


def test_calibration_metrics_are_deterministic_and_use_current_relevance_not_stored_snapshot(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    strong_good = _add(queue, candidate_id="cand-tp", source_external_id="tp")
    strong_bad = _add(queue, candidate_id="cand-fp", source_external_id="fp", canonical_source_url="https://jobs.example/fp")
    low_good = _add(
        queue,
        candidate_id="cand-fn",
        source_external_id="fn",
        canonical_source_url="https://jobs.example/fn",
        title="Office Manager",
        location="Remote",
        work_model="Remote",
        compensation_text="",
        clearance_text="",
        short_excerpt="Administrative office coordination.",
        public_content="Facilities, administrative support, calendars, finance, and office coordination.",
    )
    low_bad = _add(
        queue,
        candidate_id="cand-tn",
        source_external_id="tn",
        canonical_source_url="https://jobs.example/tn",
        title="Finance Analyst",
        location="Helsinki, Finland",
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        short_excerpt="Finance and accounting role.",
        public_content="Finance, accounting, legal, HR, facilities, and budgeting.",
    )
    maybe = _add(queue, candidate_id="cand-maybe", source_external_id="maybe", canonical_source_url="https://jobs.example/maybe")

    set_discovery_feedback(
        tmp_path,
        strong_good.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["strong_domain_fit"],
    )
    set_discovery_feedback(
        tmp_path,
        strong_bad.candidate_id,
        judgment="not_relevant",
        opportunity_lane="personal_career",
        reason_tags=["incidental_keyword_match"],
    )
    set_discovery_feedback(
        tmp_path,
        low_good.candidate_id,
        judgment="good_match",
        opportunity_lane="both",
        reason_tags=["strong_transferable_fit"],
    )
    set_discovery_feedback(
        tmp_path,
        low_bad.candidate_id,
        judgment="not_relevant",
        opportunity_lane="chatterguru",
        reason_tags=["wrong_discipline"],
    )
    set_discovery_feedback(
        tmp_path,
        maybe.candidate_id,
        judgment="maybe",
        opportunity_lane="both",
        reason_tags=["technical_leadership"],
    )

    # Stored snapshots should not drive calibration. Current relevance does.
    stored = json.loads(feedback_record_path(tmp_path, low_good.candidate_id).read_text(encoding="utf-8"))
    stored["predicted_band_at_review"] = "strong_match"
    stored["relevance_score_at_review"] = 99
    feedback_record_path(tmp_path, low_good.candidate_id).write_text(json.dumps(stored), encoding="utf-8")

    result = build_discovery_calibration(tmp_path)
    outcomes = {row.candidate_id: row.outcome for row in result.rows}

    assert outcomes == {
        "cand-tp": "true_positive",
        "cand-fp": "false_positive",
        "cand-fn": "false_negative",
        "cand-tn": "true_negative",
        "cand-maybe": "maybe_excluded",
    }
    assert result.agreement_count == 2
    assert result.disagreement_count == 2
    assert result.false_positive_count == 1
    assert result.false_negative_count == 1
    assert result.maybe_excluded_count == 1
    assert result.precision == pytest.approx(0.5)
    assert result.recall == pytest.approx(0.5)
    assert result.counts_by_judgment == {"good_match": 2, "maybe": 1, "not_relevant": 2}
    assert result.counts_by_lane == {"both": 2, "consulting": 1, "personal_career": 2}
    assert result.reason_tag_counts["incidental_keyword_match"] == 1
    assert [row.candidate_id for row in result.disagreement_rows] == ["cand-fn", "cand-fp"]


def test_calibration_precision_and_recall_are_na_when_denominators_are_zero(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = _add(queue, candidate_id="cand-maybe-only")
    set_discovery_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="maybe",
        opportunity_lane="both",
        reason_tags=["other"],
    )

    result = build_discovery_calibration(tmp_path)

    assert result.precision is None
    assert result.recall is None


def test_calibration_report_rejects_unsafe_paths(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = _add(queue, candidate_id="cand-report-safe")
    set_discovery_feedback(tmp_path, candidate.candidate_id, judgment="maybe", opportunity_lane="both")
    result = build_discovery_calibration(tmp_path)

    path = write_discovery_calibration_report(result, tmp_path / "reports" / "discovery_calibration.md", tmp_path)

    assert path == tmp_path / "reports" / "discovery_calibration.md"
    with pytest.raises(DiscoveryFeedbackError, match="under reports/"):
        write_discovery_calibration_report(result, tmp_path / "config" / "bad.md", tmp_path)
    with pytest.raises(DiscoveryFeedbackError, match="under reports/"):
        write_discovery_calibration_report(result, tmp_path / "reports" / "bad.txt", tmp_path)


def test_feedback_sample_is_deterministic_and_balanced_across_bands_and_companies(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    _add_sample_candidate(queue, "cand-strong-alpha", company="Alpha Defense")
    _add_sample_candidate(queue, "cand-strong-beta", company="Beta Defense")
    _add_sample_candidate(
        queue,
        "cand-possible-gamma",
        company="Gamma Space",
        title="Senior SATCOM Systems Engineer",
        location="",
        work_model="Unknown",
        compensation_text="",
        clearance_text="",
        public_content="SATCOM, RF, space ground systems, MBSE, and systems engineering role.",
    )
    _add_sample_candidate(
        queue,
        "cand-stretch-delta",
        company="Delta Systems",
        title="Chief Engineer Radar Systems",
        location="San Diego, California",
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        short_excerpt="",
        public_content="Radar systems engineering.",
    )
    _add_sample_candidate(
        queue,
        "cand-low-epsilon",
        company="Epsilon Commercial",
        title="Finance Analyst",
        location="Helsinki, Finland",
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        short_excerpt="Finance role.",
        public_content="Finance, accounting, legal, HR, facilities, and budgeting.",
    )

    first = build_discovery_feedback_sample(tmp_path, limit=5)
    second = build_discovery_feedback_sample(tmp_path, limit=5)

    assert [row.candidate_id for row in first.rows] == [row.candidate_id for row in second.rows]
    assert [row.band for row in first.rows[:4]] == ["strong_match", "possible_match", "stretch_match", "low_priority"]
    assert len({row.company for row in first.rows[:4]}) == 4
    assert first.eligible_count == 5
    assert first.pending_count == 5


def test_feedback_sample_excludes_reviewed_by_default_and_can_include_them(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    reviewed = _add_sample_candidate(queue, "cand-reviewed-alpha", company="Alpha Defense")
    pending = _add_sample_candidate(queue, "cand-pending-beta", company="Beta Defense")
    set_discovery_feedback(
        tmp_path,
        reviewed.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["strong_domain_fit"],
    )

    default = build_discovery_feedback_sample(tmp_path, limit=10)
    included = build_discovery_feedback_sample(tmp_path, limit=10, include_reviewed=True)

    assert [row.candidate_id for row in default.rows] == [pending.candidate_id]
    assert default.reviewed_count == 1
    assert default.pending_count == 1
    included_rows = {row.candidate_id: row for row in included.rows}
    assert included_rows[reviewed.candidate_id].reviewed is True
    assert included_rows[pending.candidate_id].reviewed is False


def test_feedback_sample_band_filters_limit_validation_and_safe_output(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    _add_sample_candidate(queue, "cand-band-strong", company="Alpha Defense")
    _add_sample_candidate(
        queue,
        "cand-band-low",
        title="Finance Analyst",
        company="Beta Finance",
        location="Helsinki, Finland",
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        public_content="Finance and accounting.",
    )

    strong_only = build_discovery_feedback_sample(tmp_path, limit=5, bands=["strong_match", "strong_match"])
    assert [row.band for row in strong_only.rows] == ["strong_match"]

    with pytest.raises(DiscoveryFeedbackError, match="Invalid review band"):
        build_discovery_feedback_sample(tmp_path, bands=["great_match"])
    with pytest.raises(DiscoveryFeedbackError, match="at least 1"):
        build_discovery_feedback_sample(tmp_path, limit=0)

    output_path = write_discovery_feedback_sample_report(
        strong_only,
        tmp_path / "reports" / "discovery_feedback_sample.md",
        tmp_path,
    )
    assert output_path == tmp_path / "reports" / "discovery_feedback_sample.md"
    assert "# Discovery Feedback Sample" in output_path.read_text(encoding="utf-8")
    with pytest.raises(DiscoveryFeedbackError, match="under reports/"):
        write_discovery_feedback_sample_report(strong_only, tmp_path / "data" / "discovery" / "bad.md", tmp_path)
    with pytest.raises(DiscoveryFeedbackError, match="under reports/"):
        write_discovery_feedback_sample_report(strong_only, tmp_path / "reports" / "bad.txt", tmp_path)


def test_feedback_sample_empty_all_reviewed_sparse_and_one_company_cases(tmp_path):
    assert build_discovery_feedback_sample(tmp_path).rows == []

    queue = DiscoveryQueue(tmp_path)
    one = _add_sample_candidate(queue, "cand-one-company-a", company="One Company")
    two = _add_sample_candidate(queue, "cand-one-company-b", company="One Company")
    for candidate in [one, two]:
        set_discovery_feedback(
            tmp_path,
            candidate.candidate_id,
            judgment="maybe",
            opportunity_lane="both",
            reason_tags=["other"],
        )

    default = build_discovery_feedback_sample(tmp_path, limit=10)
    included = build_discovery_feedback_sample(tmp_path, limit=10, include_reviewed=True)

    assert default.rows == []
    assert default.pending_count == 0
    assert default.reviewed_count == 2
    assert [row.candidate_id for row in included.rows] == ["cand-one-company-a", "cand-one-company-b"]


def test_feedback_progress_counts_and_warnings_for_malformed_and_orphan_feedback(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    reviewed = _add_sample_candidate(queue, "cand-progress-reviewed", company="Alpha Defense")
    _add_sample_candidate(
        queue,
        "cand-progress-pending",
        company="Beta Finance",
        title="Finance Analyst",
        location="Helsinki, Finland",
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        public_content="Finance and accounting.",
    )
    set_discovery_feedback(
        tmp_path,
        reviewed.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
        reason_tags=["strong_domain_fit"],
    )
    feedback_dir = tmp_path / "data" / "discovery" / "feedback"
    (feedback_dir / "cand-progress-malformed.json").write_text("{bad json", encoding="utf-8")
    save_feedback_record(
        tmp_path,
        DiscoveryFeedbackRecord(
            candidate_id="cand-progress-orphan",
            judgment="maybe",
            opportunity_lane="both",
            reason_tags=["other"],
            predicted_band_at_review="possible_match",
            relevance_score_at_review=50,
            created_at="2026-07-15T12:00:00Z",
            updated_at="2026-07-15T12:00:00Z",
        ),
    )

    progress = build_discovery_feedback_progress(tmp_path)
    sample = build_discovery_feedback_sample(tmp_path, limit=10)

    assert progress.inbox_count == 2
    assert progress.reviewed_count == 1
    assert progress.pending_count == 1
    assert progress.total_feedback_records == 3
    assert progress.valid_feedback_records == 2
    assert progress.invalid_feedback_records == 1
    assert progress.orphan_feedback_records == 1
    assert any("malformed_feedback_file" in warning for warning in progress.warnings)
    assert any("orphan_feedback_record" in warning for warning in progress.warnings)
    assert any(item.label == "strong_match" and item.reviewed == 1 for item in progress.band_counts)
    assert any(item.label == "low_priority" and item.pending == 1 for item in progress.band_counts)
    assert any(item.label == "Alpha Defense" and item.reviewed == 1 for item in progress.company_counts)
    assert any("malformed_feedback_file" in warning for warning in sample.warnings)


def test_feedback_sample_and_progress_cli_are_read_only_and_controlled(tmp_path, capsys):
    queue = DiscoveryQueue(tmp_path)
    candidate = _add_sample_candidate(queue, "cand-cli-sample", company="Alpha Defense")
    before = {
        path: path.read_text(encoding="utf-8")
        for path in (tmp_path / "data" / "discovery").glob("**/*.json")
    }

    assert main(["discovery", "--root", str(tmp_path), "feedback", "sample", "--limit", "5"]) == 0
    sample_output = capsys.readouterr().out
    assert "Discovery Feedback Sample" in sample_output
    assert candidate.candidate_id in sample_output

    assert (
        main(
            [
                "discovery",
                "--root",
                str(tmp_path),
                "feedback",
                "sample",
                "--band",
                "strong_match",
                "--output",
                "reports/discovery_feedback_sample.md",
            ]
        )
        == 0
    )
    assert "Wrote" in capsys.readouterr().out
    assert (tmp_path / "reports" / "discovery_feedback_sample.md").exists()

    assert main(["discovery", "--root", str(tmp_path), "feedback", "progress"]) == 0
    progress_output = capsys.readouterr().out
    assert "Discovery Feedback Progress" in progress_output
    assert "Band | Total | Reviewed | Pending" in progress_output

    after = {
        path: path.read_text(encoding="utf-8")
        for path in (tmp_path / "data" / "discovery").glob("**/*.json")
    }
    assert before == after

    assert main(["discovery", "--root", str(tmp_path), "feedback", "sample", "--band", "bad_band"]) == 2
    assert "Invalid review band" in capsys.readouterr().err
    assert main(["discovery", "--root", str(tmp_path), "feedback", "sample", "--limit", "0"]) == 2
    assert "Sample limit" in capsys.readouterr().err
    assert (
        main(
            [
                "discovery",
                "--root",
                str(tmp_path),
                "feedback",
                "sample",
                "--output",
                "data/discovery/bad.md",
            ]
        )
        == 2
    )
    assert "under reports/" in capsys.readouterr().err
