from pathlib import Path

from career_intel.dashboard import (
    HELP_GLOSSARY,
    OPPORTUNITY_SORTS,
    OpportunityView,
    filter_opportunities,
    load_dashboard,
    load_latest_weekly_run,
    plain_label,
)
from career_intel.discovery import (
    DISCOVERY_STATUSES,
    DiscoveryCandidate,
    DiscoveryQueue,
)
from career_intel.discovery_feedback import (
    ABSENT_FEEDBACK_REVISION,
    set_discovery_feedback,
)
from career_intel.discovery_weekly import (
    CHANGE_CLASSIFICATIONS,
    WEEKLY_STATE_SCHEMA_VERSION,
    DiscoveryStateStore,
    WeeklyRunRecord,
)


def _candidate(
    candidate_id: str,
    *,
    title: str = "Principal Radar Systems Engineer",
    company: str = "Example Defense Systems",
    location: str = "Remote - United States",
    work_model: str = "Remote",
    opportunity_type: str = "W-2 job",
    content: str = "Fake public-safe radar, RF, and systems engineering opportunity.",
    compensation: str = "$250,000 - $290,000",
) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id=candidate_id,
        source_external_id=candidate_id,
        source_name="Fake/Public",
        source_type="structured_public_api",
        lead_source_name=f"{company} careers",
        lead_source_url=f"https://jobs.example/{candidate_id}",
        canonical_source_name=f"{company} careers",
        canonical_source_url=f"https://jobs.example/{candidate_id}",
        adapter_name="fake_dashboard_adapter",
        adapter_version="1",
        source_policy="approved_structured_public",
        title=title,
        company=company,
        location=location,
        work_model=work_model,
        compensation_text=compensation,
        clearance_text="Secret clearance eligibility",
        opportunity_type=opportunity_type,
        short_excerpt=content,
        public_content=content,
        public_content_available=True,
        conflict_review_status="needs review",
        human_notes="Private fake note that the dashboard must not expose.",
        discovery_status="new",
    )


def _weekly_record(
    generated_at: str,
    *,
    company: str = "Example Defense Systems",
    classification: str = "new",
    title: str = "Principal Radar Systems Engineer",
) -> WeeklyRunRecord:
    changes = {name: 0 for name in CHANGE_CLASSIFICATIONS}
    changes[classification] = 1
    return WeeklyRunRecord(
        schema_version=WEEKLY_STATE_SCHEMA_VERSION,
        generated_at=generated_at,
        mode="write",
        selected_count=1,
        completed_count=1,
        failed_count=0,
        incomplete_count=0,
        change_counts=changes,
        queue_counts={"added": 1, "already_known": 0, "failed_writes": 0},
        queue_backlog={status: 0 for status in DISCOVERY_STATUSES},
        source_records=[
            {
                "company": company,
                "provider": "Fake",
                "source_identifier": "example",
                "status": "success",
                "coverage_complete": True,
                "coverage_reason": "complete",
                "baseline_status": "advanced",
                "baseline_advanced": True,
                "change_counts": changes,
                "queue_added": 1,
                "queue_known": 0,
                "queue_failed": 0,
                "warning_count": 0,
                "error_category": "",
                "observations": [
                    {
                        "classification": classification,
                        "company": company,
                        "candidate_id": "fake-001",
                        "title": title,
                        "location": "Remote - United States",
                        "canonical_url": "https://jobs.example/fake-001",
                        "reason": "Fake public posting identity changed relative to the saved baseline.",
                        "previous_candidate_id": "",
                    }
                ],
            }
        ],
    )


def _filesystem_snapshot(root: Path):
    return (
        tuple(sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_dir())),
        {
            str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        },
    )


def test_empty_repository_state_is_clear_and_creates_no_workflow_files(tmp_path):
    model = load_dashboard(tmp_path)

    assert model.opportunity_count == 0
    assert all(count == 0 for count in model.backlog_counts.values())
    assert all(count == 0 for count in model.shortlist_counts.values())
    assert model.latest_weekly is None
    assert "Add public opportunities" in model.next_steps[0]
    assert not (tmp_path / "data" / "discovery").exists()


def test_queue_shortlist_and_feedback_lane_are_aggregated_without_private_notes(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    radar = queue.add_candidate(_candidate("radar-001"))
    recruiter = queue.add_candidate(
        _candidate(
            "recruiter-001",
            title="Technical Recruiter",
            company="Example Space Company",
            content="Fake public-safe recruiting opportunity.",
        )
    )
    queue.defer_candidate(recruiter.candidate_id, "Fake human decision for test coverage.")
    set_discovery_feedback(
        tmp_path,
        radar.candidate_id,
        judgment="good_match",
        opportunity_lane="both",
        notes="Private fake feedback note that must not be displayed.",
    )

    model = load_dashboard(tmp_path)
    by_id = {row.candidate_id: row for row in model.opportunities}

    assert model.backlog_counts["new"] == 1
    assert model.backlog_counts["deferred"] == 1
    assert model.shortlist_counts["strong_match"] == 1
    assert by_id[radar.candidate_id].opportunity_lane == "both"
    assert by_id[radar.candidate_id].feedback_revision.startswith("sha256:")
    assert by_id[recruiter.candidate_id].feedback_revision == ABSENT_FEEDBACK_REVISION
    assert by_id[radar.candidate_id].relevance_score is not None
    assert by_id[radar.candidate_id].relevance_reasons
    assert by_id[radar.candidate_id].compensation_status == "posted"
    assert by_id[radar.candidate_id].annual_compensation_floor == 250_000
    assert by_id[radar.candidate_id].annual_compensation_midpoint == 270_000
    assert by_id[radar.candidate_id].annual_compensation_ceiling == 290_000
    assert "Private fake" not in repr(model)
    assert not hasattr(by_id[radar.candidate_id], "human_notes")
    assert not hasattr(by_id[radar.candidate_id], "feedback_notes")


def test_opportunity_filters_and_sorts_are_deterministic(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "career_preferences.yaml").write_text(
        "locations:\n  very_short: [Oakridge]\n", encoding="utf-8"
    )
    queue = DiscoveryQueue(tmp_path)
    queue.add_candidate(
        _candidate(
            "alpha-001",
            company="Alpha Systems",
            location="Oakridge, Maryland",
            work_model="Hybrid",
        )
    )
    queue.add_candidate(
        _candidate(
            "beta-001",
            title="Systems Analyst",
            company="Beta Systems",
            location="Dallas, Texas",
            work_model="On-site",
            content="Fake public-safe general analysis opportunity.",
        )
    )

    model = load_dashboard(tmp_path)
    filtered = filter_opportunities(
        model.opportunities,
        companies=["Alpha Systems"],
        queue_statuses=["new"],
        relevance_bands=["strong_match"],
        location_query="oakridge",
        work_models=["hybrid"],
        opportunity_lanes=["personal_career"],
        sort_by="company_asc",
    )

    assert [row.candidate_id for row in filtered] == ["alpha-001"]
    assert [row.candidate_id for row in load_dashboard(tmp_path).opportunities] == [
        row.candidate_id for row in model.opportunities
    ]
    for sort_by in OPPORTUNITY_SORTS:
        first = [row.candidate_id for row in filter_opportunities(model.opportunities, sort_by=sort_by)]
        second = [row.candidate_id for row in filter_opportunities(model.opportunities, sort_by=sort_by)]
        assert first == second


def test_opportunity_salary_sorts_use_posted_values_and_put_unknown_last(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    queue.add_candidate(
        _candidate(
            "high-ceiling-001",
            company="High Ceiling Systems",
            compensation="$210,000 - $310,000 plus equity",
        )
    )
    queue.add_candidate(
        _candidate(
            "high-floor-001",
            company="High Floor Systems",
            compensation="$250,000 - $280,000 plus annual bonus",
        )
    )
    queue.add_candidate(
        _candidate(
            "hourly-001",
            company="Hourly Systems",
            compensation="$175 - $250 per hour",
        )
    )
    queue.add_candidate(
        _candidate(
            "unknown-001",
            company="Unknown Pay Systems",
            compensation="Compensation not disclosed",
        )
    )

    rows = load_dashboard(tmp_path).opportunities

    assert [
        row.candidate_id
        for row in filter_opportunities(rows, sort_by="annual_ceiling_desc")
    ] == [
        "high-ceiling-001",
        "high-floor-001",
        "hourly-001",
        "unknown-001",
    ]
    assert [
        row.candidate_id
        for row in filter_opportunities(rows, sort_by="annual_floor_desc")
    ] == [
        "high-floor-001",
        "high-ceiling-001",
        "hourly-001",
        "unknown-001",
    ]
    assert [
        row.candidate_id
        for row in filter_opportunities(rows, sort_by="hourly_ceiling_desc")
    ] == [
        "hourly-001",
        "high-ceiling-001",
        "high-floor-001",
        "unknown-001",
    ]
    by_id = {row.candidate_id: row for row in rows}
    assert by_id["high-ceiling-001"].compensation_has_equity is True
    assert by_id["high-floor-001"].compensation_has_bonus is True
    assert by_id["unknown-001"].annual_compensation_ceiling is None


def test_opportunity_salary_and_evidence_review_sorts_keep_unknowns_last():
    def row(
        candidate_id,
        *,
        annual_ceiling=None,
        analysis_available=True,
        required_count=0,
        unresolved_count=0,
        relevance_score=80,
    ):
        return OpportunityView(
            candidate_id=candidate_id,
            title=f"Fake Role {candidate_id}",
            company="Example Space Systems",
            location="Remote",
            work_model="Remote",
            relevance_band="strong_match",
            relevance_score=relevance_score,
            queue_status="new",
            source_url=f"https://jobs.example/{candidate_id}",
            source_name="Fake public source",
            opportunity_lane="personal_career",
            opportunity_type="W-2 job",
            compensation="Fake posted public compensation",
            clearance="Not stated",
            public_preview="Fake public-safe role.",
            annual_compensation_ceiling=annual_ceiling,
            qualification_analysis_available=analysis_available,
            qualification_required_count=required_count,
            qualification_unresolved_required_count=unresolved_count,
        )

    rows = (
        row("zero-gap", annual_ceiling=200_000, required_count=3),
        row(
            "one-gap-more-evidence",
            annual_ceiling=260_000,
            required_count=5,
            unresolved_count=1,
        ),
        row(
            "one-gap-less-evidence",
            annual_ceiling=400_000,
            required_count=2,
            unresolved_count=1,
        ),
        row(
            "no-explicit-requirements",
            annual_ceiling=400_000,
            required_count=0,
            relevance_score=99,
        ),
        row(
            "analysis-unavailable",
            annual_ceiling=400_000,
            analysis_available=False,
            relevance_score=98,
        ),
        row("known-evidence-unknown-pay", required_count=1),
    )
    before = tuple(rows)

    assert [
        item.candidate_id
        for item in filter_opportunities(
            rows,
            sort_by="required_evidence_review",
        )
    ] == [
        "zero-gap",
        "known-evidence-unknown-pay",
        "one-gap-more-evidence",
        "one-gap-less-evidence",
        "no-explicit-requirements",
        "analysis-unavailable",
    ]
    assert [
        item.candidate_id
        for item in filter_opportunities(
            rows,
            sort_by="annual_ceiling_evidence_desc",
        )
    ] == [
        "one-gap-less-evidence",
        "no-explicit-requirements",
        "analysis-unavailable",
        "one-gap-more-evidence",
        "zero-gap",
        "known-evidence-unknown-pay",
    ]
    assert tuple(rows) == before


def test_dashboard_exposes_read_only_qualification_evidence(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(
        _candidate(
            "qualification-001",
            content=(
                "Required Qualifications:\n"
                "- Systems engineering and MBSE.\n"
                "- 10 years using a specialized fake tool.\n"
                "- Kubernetes administration.\n"
                "Preferred Qualifications:\n"
                "- Python experience preferred."
            ),
        )
    )
    before = _filesystem_snapshot(tmp_path)

    model = load_dashboard(tmp_path)

    row = next(
        item
        for item in model.opportunities
        if item.candidate_id == candidate.candidate_id
    )
    assert row.qualification_analysis_available is True
    assert row.qualification_required_count == 3
    assert row.qualification_preferred_count == 1
    assert row.qualification_unresolved_required_count == 2
    by_statement = {
        item.statement: item
        for item in row.qualification_requirements
    }
    assert by_statement["Systems engineering and MBSE."].evidence_state == (
        "evidence_found"
    )
    assert by_statement[
        "10 years using a specialized fake tool."
    ].evidence_state == "verification_required"
    assert by_statement["Kubernetes administration."].evidence_state == (
        "no_configured_evidence"
    )
    assert _filesystem_snapshot(tmp_path) == before


def test_dashboard_catalog_failure_is_controlled_and_keeps_rows_visible(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("qualification-failure-001"))
    config = tmp_path / "config"
    config.mkdir()
    (config / "qualification_evidence.yaml").write_text("{", encoding="utf-8")
    before = _filesystem_snapshot(tmp_path)

    model = load_dashboard(tmp_path)

    row = next(
        item
        for item in model.opportunities
        if item.candidate_id == candidate.candidate_id
    )
    assert row.qualification_analysis_available is False
    assert any(
        notice.severity == "error"
        and "Qualification evidence could not be loaded" in notice.message
        for notice in model.notices
    )
    assert str(tmp_path) not in " ".join(
        notice.message for notice in model.notices
    )
    assert _filesystem_snapshot(tmp_path) == before


def test_latest_valid_weekly_run_is_selected_and_observations_are_available(tmp_path):
    store = DiscoveryStateStore(tmp_path)
    store.save_run_record(_weekly_record("2026-07-10T12:00:00Z", title="Older Fake Role"))
    store.save_run_record(_weekly_record("2026-07-17T12:00:00Z", classification="updated"))

    weekly, notices = load_latest_weekly_run(tmp_path)

    assert notices == []
    assert weekly is not None
    assert weekly.generated_at == "2026-07-17T12:00:00Z"
    assert weekly.complete_count == 1
    assert weekly.change_counts["updated"] == 1
    assert weekly.source_health[0].coverage_complete is True
    assert weekly.observations[0].classification == "updated"
    assert weekly.observations[0].title == "Principal Radar Systems Engineer"


def test_malformed_weekly_state_is_reported_without_crashing_or_writing(tmp_path):
    logs = tmp_path / "data" / "discovery" / "logs"
    logs.mkdir(parents=True)
    malformed = logs / "weekly-20260717T120000Z.json"
    malformed.write_text("{", encoding="utf-8")
    before = _filesystem_snapshot(tmp_path)

    model = load_dashboard(tmp_path)

    assert model.latest_weekly is None
    assert any(notice.severity == "error" and malformed.name in notice.message for notice in model.notices)
    assert _filesystem_snapshot(tmp_path) == before


def test_dashboard_loading_is_read_only_for_populated_fake_state(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate("read-only-001"))
    set_discovery_feedback(
        tmp_path,
        candidate.candidate_id,
        judgment="good_match",
        opportunity_lane="personal_career",
    )
    DiscoveryStateStore(tmp_path).save_run_record(_weekly_record("2026-07-17T12:00:00Z"))
    before = _filesystem_snapshot(tmp_path)

    load_dashboard(tmp_path)

    assert _filesystem_snapshot(tmp_path) == before


def test_plain_language_labels_hide_internal_formatting():
    assert plain_label("candidate_id") == "Internal record ID"
    assert plain_label("possibly_closed") == "Possibly closed"
    assert plain_label("strong_match") == "Strong match"
    assert "_" not in plain_label("unexpected_future_value")


def test_help_keeps_listing_confidence_separate_from_hiring_prediction():
    definitions = {item.term: item.definition for item in HELP_GLOSSARY}

    assert "Listing confidence" in definitions
    assert "not a prediction" in definitions["Listing confidence"]


def test_dashboard_does_not_expose_credential_bearing_source_url(tmp_path):
    candidate = _candidate("unsafe-url-001")
    candidate.canonical_source_url = "https://username:password@jobs.example/unsafe-url-001"
    candidate.lead_source_url = ""
    DiscoveryQueue(tmp_path).add_candidate(candidate)

    model = load_dashboard(tmp_path)

    assert model.opportunities[0].source_url == ""


def test_malformed_saved_observation_url_does_not_break_weekly_view(tmp_path):
    record = _weekly_record("2026-07-17T12:00:00Z")
    record.source_records[0]["observations"][0]["canonical_url"] = "https://[invalid"
    DiscoveryStateStore(tmp_path).save_run_record(record)

    weekly, notices = load_latest_weekly_run(tmp_path)

    assert notices == []
    assert weekly is not None
    assert weekly.observations[0].canonical_url == ""


def test_dashboard_input_fingerprint_tracks_queue_feedback_and_config_changes(tmp_path):
    from datetime import date

    from career_intel.dashboard import dashboard_input_fingerprint

    today = date(2026, 12, 2)
    empty = dashboard_input_fingerprint(tmp_path, today=today)
    assert empty == ("2026-12-02", ())

    inbox = tmp_path / "data" / "discovery" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "a.json").write_text("{}", encoding="utf-8")
    with_candidate = dashboard_input_fingerprint(tmp_path, today=today)
    assert with_candidate != empty
    assert dashboard_input_fingerprint(tmp_path, today=today) == with_candidate

    feedback = tmp_path / "data" / "discovery" / "feedback"
    feedback.mkdir(parents=True)
    (feedback / "a.json").write_text("{}", encoding="utf-8")
    with_feedback = dashboard_input_fingerprint(tmp_path, today=today)
    assert with_feedback != with_candidate

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "scoring.yaml").write_text("targets: {}\n", encoding="utf-8")
    with_config = dashboard_input_fingerprint(tmp_path, today=today)
    assert with_config != with_feedback

    (inbox / "a.json").write_text('{"changed": true}', encoding="utf-8")
    assert dashboard_input_fingerprint(tmp_path, today=today) != with_config

    # Unrelated local files, such as private profile inputs, do not invalidate it.
    (tmp_path / "data" / "profile").mkdir(parents=True)
    current = dashboard_input_fingerprint(tmp_path, today=today)
    (tmp_path / "data" / "profile" / "notes.md").write_text("x", encoding="utf-8")
    assert dashboard_input_fingerprint(tmp_path, today=today) == current

    # Posting-age wording depends on the date, so a new day refreshes the model.
    assert dashboard_input_fingerprint(tmp_path, today=date(2026, 12, 3)) != current
