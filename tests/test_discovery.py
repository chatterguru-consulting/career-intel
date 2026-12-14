import pytest

from career_intel.cli import main
from career_intel.discovery import (
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    candidate_from_dict,
    candidate_to_dict,
    duplicate_reason,
    ensure_candidate_id,
    load_candidate,
    normalize_url,
    safe_markdown_filename,
    save_candidate,
    validate_candidate,
    validate_candidate_file,
)
from career_intel.pilot import validate_opportunity_capture
from career_intel.score import parse_opportunity_file


def _candidate(**overrides):
    values = {
        "source_external_id": "FAKE-001",
        "source_name": "Example Public Careers",
        "source_type": "manual_input",
        "lead_source_name": "Manual public-safe example",
        "lead_source_url": "https://example.com/jobs/fake-radar",
        "canonical_source_name": "Example Public Careers",
        "canonical_source_url": "https://example.com/jobs/fake-radar",
        "adapter_name": "manual_fake_import",
        "adapter_version": "0",
        "discovered_at": "2026-07-12T10:00:00Z",
        "source_updated_at": "2026-07-10T12:00:00Z",
        "retrieved_at": "2026-07-12T10:00:00Z",
        "source_policy": "manual_public",
        "title": "Principal Radar RF SATCOM Systems Engineer",
        "company": "Example Defense Systems",
        "location": "Remote / Washington DC Metro",
        "work_model": "Remote",
        "compensation_text": "$260,000 - $285,000",
        "clearance_text": "Secret",
        "opportunity_type": "W-2 job",
        "short_excerpt": "Fictional radar and RF role.",
        "public_content": "Fictional public-safe radar, RF, SATCOM, DSP, MATLAB, Python, and MBSE role.",
        "public_content_available": True,
        "conflict_review_status": "clear",
        "human_notes": "Fake test notes.",
        "employer_quality_review": "Fictional positive review.",
        "employer_review_source": "Public-safe example",
        "created_at": "2026-07-12T10:00:00Z",
        "updated_at": "2026-07-12T10:00:00Z",
    }
    values.update(overrides)
    return DiscoveryCandidate(**values)


def test_candidate_serialization_roundtrip_preserves_unknown_fields(tmp_path):
    candidate = _candidate(source_external_id="ROUNDTRIP")
    ensure_candidate_id(candidate)
    candidate.extra_fields["deadline"] = "2026-08-01"
    path = tmp_path / "candidate.json"

    save_candidate(candidate, path)
    loaded = candidate_from_dict(candidate_to_dict(_candidate(source_external_id="OTHER")))
    file_loaded = validate_candidate_file(path)

    assert loaded.source_external_id == "OTHER"
    loaded_from_file = load_candidate(path)

    assert file_loaded.status == "ok"
    assert loaded_from_file.extra_fields["deadline"] == "2026-08-01"
    assert candidate_to_dict(loaded_from_file)["deadline"] == "2026-08-01"


def test_stable_candidate_id_uses_source_and_external_id():
    first = _candidate(source_external_id="STABLE-123", title="First Title")
    second = _candidate(source_external_id="STABLE-123", title="Changed Title")

    assert ensure_candidate_id(first) == ensure_candidate_id(second)
    assert first.candidate_id.startswith("cand-")


def test_malformed_candidate_file_returns_structured_error(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not valid json", encoding="utf-8")

    result = validate_candidate_file(path)

    assert result.status == "error"
    assert {issue.code for issue in result.issues} == {"malformed_candidate_file"}


def test_queue_add_list_defer_requeue_and_reject(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate(source_external_id="STATE-001"))

    assert queue.list_candidates(status="new")[0].candidate_id == candidate.candidate_id
    assert (tmp_path / "data" / "discovery" / "inbox" / f"{candidate.candidate_id}.json").exists()

    queue.defer_candidate(candidate.candidate_id, reason="Review next week")
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "deferred"
    assert not (tmp_path / "data" / "discovery" / "inbox" / f"{candidate.candidate_id}.json").exists()

    queue.requeue_candidate(candidate.candidate_id, reason="Back in review")
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "needs_review"

    queue.reject_candidate(candidate.candidate_id, reason="Not relevant")
    rejected = queue.get_candidate(candidate.candidate_id)
    assert rejected.discovery_status == "rejected"
    assert rejected.status_reason == "Not relevant"

    with pytest.raises(DiscoveryQueueError):
        queue.defer_candidate(candidate.candidate_id, reason="Invalid from rejected")


def test_candidate_validation_required_fields_urls_timestamps_status_and_duplicates():
    missing = DiscoveryCandidate(candidate_id="cand-missing", discovery_status="new")
    invalid = _candidate(
        candidate_id="cand-invalid",
        lead_source_url="not-a-url",
        discovered_at="07/12/2026",
        discovery_status="bogus",
    )
    dup_missing = _candidate(candidate_id="cand-dup-missing", discovery_status="duplicate", duplicate_of="")
    self_dup = _candidate(candidate_id="cand-self", discovery_status="duplicate", duplicate_of="cand-self")

    missing_codes = {issue.code for issue in validate_candidate(missing).issues}
    invalid_codes = {issue.code for issue in validate_candidate(invalid).issues}
    dup_missing_codes = {issue.code for issue in validate_candidate(dup_missing).issues}
    self_dup_codes = {issue.code for issue in validate_candidate(self_dup).issues}

    assert {"missing_title", "missing_source_name"} <= missing_codes
    assert {"invalid_lead_source_url", "invalid_discovered_at", "invalid_discovery_status"} <= invalid_codes
    assert "missing_duplicate_of" in dup_missing_codes
    assert "self_duplicate" in self_dup_codes


def test_malicious_candidate_ids_are_rejected_before_queue_paths_are_used(tmp_path, capsys):
    queue = DiscoveryQueue(tmp_path)
    unsafe_ids = [
        "../../outside",
        "..\\outside",
        "/absolute",
        "C:\\outside",
        "cand-with\nnewline",
        "cand/with/slash",
    ]

    for index, unsafe_id in enumerate(unsafe_ids):
        path = tmp_path / f"unsafe-{index}.json"
        save_candidate(_candidate(candidate_id=unsafe_id), path)

        with pytest.raises(DiscoveryQueueError):
            queue.import_candidate(path)

    assert not (tmp_path / "data" / "outside.json").exists()
    assert not (tmp_path / "outside.json").exists()
    assert not list((tmp_path / "data" / "discovery").glob("**/*.json"))

    exit_code = main(["discovery", "--root", str(tmp_path), "show", "../../outside"])
    assert exit_code == 2
    assert "unsafe_candidate_id" in capsys.readouterr().err


@pytest.mark.parametrize("status", ["accepted", "rejected", "duplicate", "stale"])
def test_import_rejects_terminal_or_non_intake_lifecycle_states(tmp_path, status):
    queue = DiscoveryQueue(tmp_path)
    candidate = _candidate(
        candidate_id=f"cand-forged-{status}",
        source_external_id=f"FORGED-{status}",
        discovery_status=status,
        duplicate_of="cand-existing" if status == "duplicate" else "",
    )
    path = tmp_path / f"{status}.json"
    save_candidate(candidate, path)

    with pytest.raises(DiscoveryQueueError) as exc:
        queue.import_candidate(path)

    assert "must enter the review queue as new or needs_review" in str(exc.value)
    assert not list((tmp_path / "data" / "discovery").glob("**/*.json"))


def test_validate_all_and_list_detect_state_directory_mismatches(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    queue.ensure_dirs()
    inbox_mismatch = _candidate(
        candidate_id="cand-inbox-mismatch",
        source_external_id="MISMATCH-INBOX",
        discovery_status="accepted",
    )
    terminal_mismatch = _candidate(
        candidate_id="cand-terminal-mismatch",
        source_external_id="MISMATCH-TERMINAL",
        discovery_status="new",
    )
    save_candidate(inbox_mismatch, tmp_path / "data" / "discovery" / "inbox" / "cand-inbox-mismatch.json")
    save_candidate(terminal_mismatch, tmp_path / "data" / "discovery" / "rejected" / "cand-terminal-mismatch.json")

    results = queue.validate_all()
    mismatch_codes = [
        issue.code
        for result in results
        for issue in result.issues
        if issue.code == "state_directory_mismatch"
    ]

    assert len(mismatch_codes) == 2
    with pytest.raises(DiscoveryQueueError) as inbox_error:
        queue.list_candidates(status="new")
    with pytest.raises(DiscoveryQueueError) as terminal_error:
        queue.list_candidates(status="rejected")
    assert "state_directory_mismatch" in str(inbox_error.value)
    assert "state_directory_mismatch" in str(terminal_error.value)


def test_accept_w2_candidate_promotes_to_parser_compatible_job_markdown(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate(source_external_id="PROMOTE-W2"))

    result = queue.accept_candidate(candidate.candidate_id)
    parsed = parse_opportunity_file(result.output_path, default_type="W-2 job")
    validation = validate_opportunity_capture(parsed)

    assert result.route == "career"
    assert result.output_path.parent == tmp_path / "data" / "raw" / "job_posts"
    assert parsed.title == "Principal Radar RF SATCOM Systems Engineer"
    assert parsed.fields["discovery_candidate_id"] == candidate.candidate_id
    assert validation.error_count == 0
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "accepted"

    second = queue.accept_candidate(candidate.candidate_id)
    assert second.already_promoted is True


def test_accept_business_candidate_promotes_to_contracting_markdown(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(
        _candidate(
            source_external_id="PROMOTE-BD",
            company="",
            customer="Example Public Agency",
            prime="Example Prime Integrator",
            opportunity_type="teaming lead",
            title="Public-Safe RF EW Teaming Lead",
            compensation_text="$175/hr - $250/hr estimated consulting value",
            conflict_review_status="not applicable",
        )
    )

    result = queue.accept_candidate(candidate.candidate_id)
    parsed = parse_opportunity_file(result.output_path, default_type="prime subcontracting lead")

    assert result.route == "business"
    assert result.output_path.parent == tmp_path / "data" / "raw" / "contracting_opportunities"
    assert parsed.company == "Example Public Agency"
    assert parsed.opportunity_type == "prime subcontracting lead"


@pytest.mark.parametrize(
    "overrides, expected_code",
    [
        ({"opportunity_type": "unknown"}, "unknown_promotion_route"),
        ({"conflict_review_status": "needs review"}, "unresolved_conflict_review"),
        ({"company": "", "customer": "", "prime": ""}, "ambiguous_employer_identity"),
    ],
)
def test_accept_blocks_missing_human_review_requirements(tmp_path, overrides, expected_code):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(_candidate(source_external_id=f"BLOCK-{expected_code}", **overrides))

    with pytest.raises(DiscoveryQueueError) as exc:
        queue.accept_candidate(candidate.candidate_id)

    assert expected_code in str(exc.value)
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "new"
    assert not list((tmp_path / "data" / "raw").glob("**/*.md"))


def test_accept_invalid_rendered_capture_does_not_move_candidate(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    candidate = queue.add_candidate(
        _candidate(
            source_external_id="INVALID-RENDER",
            canonical_source_url="",
            lead_source_url="",
        )
    )
    output_dir = tmp_path / "data" / "raw" / "job_posts"
    output_dir.mkdir(parents=True)
    collision = output_dir / safe_markdown_filename(candidate)
    collision.write_text("Different public-safe capture without this candidate ID.", encoding="utf-8")

    with pytest.raises(DiscoveryQueueError) as exc:
        queue.accept_candidate(candidate.candidate_id)

    assert "Refusing to overwrite existing capture" in str(exc.value)
    assert queue.get_candidate(candidate.candidate_id).discovery_status == "new"
    assert "Different public-safe capture" in collision.read_text(encoding="utf-8")


def test_accept_blocks_high_confidence_queue_duplicates_before_writing_markdown(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    first = queue.add_candidate(_candidate(candidate_id="cand-source-one", source_external_id="EXACT-DUP"))
    second = queue.add_candidate(
        _candidate(
            candidate_id="cand-source-two",
            source_external_id="EXACT-DUP",
            canonical_source_url="https://example.com/jobs/distinct-url",
            lead_source_url="https://example.com/jobs/distinct-url",
        )
    )
    canonical_one = queue.add_candidate(
        _candidate(
            candidate_id="cand-url-one",
            source_external_id="CANON-ONE",
            canonical_source_url="https://example.com/jobs/same-canonical",
            lead_source_url="https://example.com/jobs/same-canonical",
        )
    )
    canonical_two = queue.add_candidate(
        _candidate(
            candidate_id="cand-url-two",
            source_external_id="CANON-TWO",
            canonical_source_url="https://EXAMPLE.com/jobs/same-canonical/?utm_source=test#details",
            lead_source_url="https://example.com/jobs/same-canonical?utm_source=test",
        )
    )

    with pytest.raises(DiscoveryQueueError) as source_error:
        queue.accept_candidate(second.candidate_id)
    with pytest.raises(DiscoveryQueueError) as url_error:
        queue.accept_candidate(canonical_two.candidate_id)

    assert "same source name and external ID" in str(source_error.value)
    assert "same normalized canonical source URL" in str(url_error.value)
    assert queue.get_candidate(first.candidate_id).discovery_status == "new"
    assert queue.get_candidate(second.candidate_id).discovery_status == "new"
    assert queue.get_candidate(canonical_one.candidate_id).discovery_status == "new"
    assert queue.get_candidate(canonical_two.candidate_id).discovery_status == "new"
    assert not list((tmp_path / "data" / "raw").glob("**/*.md"))


def test_accept_handles_same_raw_candidate_id_as_idempotent_and_blocks_raw_canonical_duplicate(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    job_dir = tmp_path / "data" / "raw" / "job_posts"
    job_dir.mkdir(parents=True)
    (job_dir / "already_promoted_elsewhere.md").write_text(
        """# Existing Capture

Title: Existing Capture
Company: Example Defense Systems
Location: Remote
Remote: Remote
Opportunity Type: W-2 job
Source URL: https://example.com/jobs/already-promoted
Saved Date: 2026-07-12
Conflict Review: Clear
Discovery Candidate ID: cand-raw-existing

Public-safe existing capture.
""",
        encoding="utf-8",
    )
    (job_dir / "same_canonical_different_candidate.md").write_text(
        """# Existing Canonical Capture

Title: Existing Canonical Capture
Company: Example Defense Systems
Location: Remote
Remote: Remote
Opportunity Type: W-2 job
Source URL: https://example.com/jobs/raw-canonical
Saved Date: 2026-07-12
Conflict Review: No conflict
Discovery Candidate ID: cand-other-raw

Public-safe existing capture.
""",
        encoding="utf-8",
    )
    same_id = queue.add_candidate(
        _candidate(
            candidate_id="cand-raw-existing",
            source_external_id="RAW-IDEMPOTENT",
            canonical_source_url="https://example.com/jobs/already-promoted",
            lead_source_url="https://example.com/jobs/already-promoted",
        )
    )
    same_url = queue.add_candidate(
        _candidate(
            candidate_id="cand-raw-canonical",
            source_external_id="RAW-CANONICAL",
            canonical_source_url="https://EXAMPLE.com/jobs/raw-canonical?utm_source=test",
            lead_source_url="https://example.com/jobs/raw-canonical",
        )
    )

    idempotent = queue.accept_candidate(same_id.candidate_id)
    with pytest.raises(DiscoveryQueueError) as duplicate_error:
        queue.accept_candidate(same_url.candidate_id)

    assert idempotent.already_promoted is True
    assert idempotent.output_path.name == "already_promoted_elsewhere.md"
    assert queue.get_candidate(same_id.candidate_id).discovery_status == "accepted"
    assert queue.get_candidate(same_url.candidate_id).discovery_status == "new"
    assert "same canonical source URL already exists in raw capture" in str(duplicate_error.value)
    assert len(list(job_dir.glob("*.md"))) == 2


def test_duplicate_hints_and_explicit_mark_duplicate(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    first = _candidate(candidate_id="cand-first", source_external_id="DUP-001")
    second = _candidate(candidate_id="cand-second", source_external_id="DUP-001", canonical_source_url="https://example.com/jobs/other")
    url_dup = _candidate(
        candidate_id="cand-url",
        source_external_id="DUP-URL",
        canonical_source_url="https://EXAMPLE.com/jobs/fake-radar/?utm_source=test#section",
    )
    identity_dup = _candidate(
        candidate_id="cand-identity",
        source_external_id="DUP-ID",
        canonical_source_url="",
        lead_source_url="https://example.com/jobs/identity",
    )
    uncertain = _candidate(
        candidate_id="cand-uncertain",
        source_external_id="DUP-UNCERTAIN",
        title="Senior Radar Systems Engineer",
        canonical_source_url="https://example.com/jobs/uncertain",
    )

    for candidate in [first, second, url_dup, identity_dup, uncertain]:
        queue.add_candidate(candidate)

    assert duplicate_reason(first, second) == "same source name and external ID"
    assert normalize_url(url_dup.canonical_source_url) == "https://example.com/jobs/fake-radar"
    reasons = {match.reason for match in queue.duplicate_hints(identity_dup)}
    uncertain_reasons = {match.reason for match in queue.duplicate_hints(uncertain)}

    assert "same source name and external ID" in {match.reason for match in queue.duplicate_hints(second)}
    assert "same normalized canonical source URL" in {match.reason for match in queue.duplicate_hints(url_dup)}
    assert "same normalized company, title, and location" in reasons
    assert "same normalized company, title, and location" not in uncertain_reasons

    duplicate = queue.mark_duplicate("cand-second", duplicate_of="cand-first", reason="Same public source ID")
    assert duplicate.discovery_status == "duplicate"
    assert duplicate.duplicate_of == "cand-first"

    with pytest.raises(DiscoveryQueueError):
        queue.mark_duplicate("cand-first", duplicate_of="cand-first")


def test_discovery_cli_import_list_show_validate_actions_and_report_compatibility(tmp_path, capsys):
    first = _candidate(source_external_id="CLI-001")
    second = _candidate(source_external_id="CLI-002", canonical_source_url="https://example.com/jobs/cli-002")
    third = _candidate(source_external_id="CLI-003", canonical_source_url="https://example.com/jobs/cli-003")
    for candidate in [first, second, third]:
        ensure_candidate_id(candidate)
        save_candidate(candidate, tmp_path / f"{candidate.candidate_id}.json")
        assert main(["discovery", "--root", str(tmp_path), "import", str(tmp_path / f"{candidate.candidate_id}.json")]) == 0

    assert main(["discovery", "--root", str(tmp_path), "list"]) == 0
    list_output = capsys.readouterr().out
    assert "ID | Status | Company | Title | Location | Work Model | Source" in list_output
    assert first.candidate_id in list_output

    assert main(["discovery", "--root", str(tmp_path), "show", first.candidate_id]) == 0
    show_output = capsys.readouterr().out
    assert first.title in show_output
    assert "validation_status: ok" in show_output

    assert main(["discovery", "--root", str(tmp_path), "validate", first.candidate_id]) == 0
    assert "candidate_ok" in capsys.readouterr().out

    assert main(["discovery", "--root", str(tmp_path), "accept", first.candidate_id]) == 0
    assert (tmp_path / "data" / "raw" / "job_posts").exists()

    assert main(["discovery", "--root", str(tmp_path), "defer", second.candidate_id, "--reason", "Review later"]) == 0
    assert main(["discovery", "--root", str(tmp_path), "requeue", second.candidate_id]) == 0
    assert main(["discovery", "--root", str(tmp_path), "reject", second.candidate_id, "--reason", "Not relevant"]) == 0
    assert main(["discovery", "--root", str(tmp_path), "duplicate", third.candidate_id, "--of", first.candidate_id]) == 0

    assert main(["--root", str(tmp_path), "--week", "2026-W27"]) == 0
    assert (tmp_path / "reports" / "weekly_report.md").exists()
