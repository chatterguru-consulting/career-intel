from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from pathlib import Path

import pytest

from career_intel.discovery import DiscoveryQueue, candidate_to_dict
from career_intel.discovery_preview import (
    DiscoveryPreviewError,
    build_discovery_candidate_preview,
)
from career_intel.discovery_preview_save import (
    DiscoveryPreviewSaveError,
    save_discovery_preview_candidates,
)
from career_intel.official_job_intake import (
    MAX_COMPANY_CHARS,
    MAX_PUBLIC_CONTENT_CHARS,
    OfficialJobIntake,
    OfficialJobIntakeError,
    canonical_official_job_url,
    normalize_official_job,
    preview_official_job,
)

CAPTURED_AT = datetime(2026, 7, 25, 14, 30, tzinfo=timezone.utc)


def _intake(**overrides) -> OfficialJobIntake:
    values = {
        "official_job_url": (
            "https://careers.example.com/jobs/principal-radar-123"
            "?gh_jid=123&utm_source=fake"
        ),
        "company": "Example Defense Systems",
        "title": "Principal Radar Systems Engineer",
        "public_content": (
            "Fake public-safe role leading radar, RF, signal processing, tracking, "
            "modeling, and systems engineering."
        ),
        "location": "Reston, Virginia",
        "compensation_text": "$195,000 - $255,000 plus fake equity",
    }
    values.update(overrides)
    return OfficialJobIntake(**values)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_preview_requires_public_confirmation_without_writes(tmp_path):
    before = _snapshot(tmp_path)

    with pytest.raises(OfficialJobIntakeError, match="Confirm"):
        preview_official_job(
            tmp_path,
            _intake(),
            confirmed_public=False,
            assessed_at=CAPTURED_AT,
        )

    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "url",
    [
        "http://careers.example.com/jobs/123",
        "https://user:secret@careers.example.com/jobs/123",
        "https://careers.example.com:8443/jobs/123",
        "https://careers.example.com/jobs/123#details",
        "https://careers.example.com/",
        "https://careers.example.com/careers",
        "https://careers.example.com/%252e%252e/private",
        "https://careers.example.com/jobs%252Fprivate",
        "https://careers.example.com/jobs/%00bad",
        "https://careers.example.com/jobs/%zz",
        "https://careers.example.com/jobs/123?job_id=%00bad",
        "https://career s.example.com/jobs/123",
        "https://127.0.0.1/jobs/123",
        "https://localhost/jobs/123",
        "not a URL",
    ],
)
def test_official_url_rejects_unsafe_or_non_job_specific_values(url):
    with pytest.raises(OfficialJobIntakeError):
        canonical_official_job_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/123",
        "https://jobs.indeed.com/viewjob?id=123",
        "https://www.clearancejobs.com/jobs/123",
        "https://jobs.glassdoor.com/job/123",
        "https://www.ziprecruiter.com/jobs/example-123",
        "https://jobs.google.com/jobs/results/123",
    ],
)
def test_official_url_rejects_aggregator_hosts(url):
    with pytest.raises(OfficialJobIntakeError, match="aggregator"):
        canonical_official_job_url(url)


def test_official_url_normalizes_host_port_tracking_and_trailing_slash():
    assert canonical_official_job_url(
        "HTTPS://CAREERS.EXAMPLE.COM:443/jobs/principal-radar-123/"
        "?utm_source=fake&gh_jid=123&gclid=tracking"
    ) == (
        "https://careers.example.com/jobs/principal-radar-123?gh_jid=123"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://careers.example.com/?job_id=fake-123",
        "https://careers.example.com/jobs?gh_jid=fake-123",
    ],
)
def test_official_url_accepts_recognized_job_specific_query(url):
    assert canonical_official_job_url(url).startswith("https://careers.example.com/")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"company": ""}, "Company is required"),
        ({"title": ""}, "Job title is required"),
        ({"public_content": ""}, "Pasted public job text is required"),
        ({"company": "x" * (MAX_COMPANY_CHARS + 1)}, "Company must be at most"),
        (
            {"public_content": "x" * (MAX_PUBLIC_CONTENT_CHARS + 1)},
            "Pasted public job text must be at most",
        ),
        ({"public_content": "public\u0000text"}, "unsafe characters"),
    ],
)
def test_normalization_requires_bounded_public_inputs(overrides, message):
    with pytest.raises(OfficialJobIntakeError, match=message):
        normalize_official_job(
            _intake(**overrides),
            captured_at=CAPTURED_AT,
        )


def test_normalization_is_stable_and_preserves_manual_public_provenance():
    intake = _intake(
        company="<script>hidden</script>  Example   Defense Systems ",
        title=" Principal  Radar &amp; Systems Engineer ",
        location=" Reston,\n Virginia ",
        public_content=(
            "Role &amp; scope &lt;script&gt;do-not-keep&lt;/script&gt;"
            "<p>Fake radar &amp; RF work.</p><ul><li>Lead systems analysis</li></ul>"
        ),
    )

    first = normalize_official_job(intake, captured_at=CAPTURED_AT)
    second = normalize_official_job(
        _intake(
            official_job_url=(
                "https://careers.example.com/jobs/principal-radar-123?gh_jid=123"
            ),
            public_content=intake.public_content,
        ),
        captured_at=datetime(2026, 7, 26, tzinfo=timezone.utc),
    )

    assert first.candidate_id == second.candidate_id
    assert first.canonical_source_url == (
        "https://careers.example.com/jobs/principal-radar-123?gh_jid=123"
    )
    assert first.source_name == "Manual official job URL"
    assert first.source_external_id == ""
    assert first.source_type == "manual_input"
    assert first.source_policy == "manual_public"
    assert first.adapter_name == "manual_official_job_intake"
    assert first.company == "Example Defense Systems"
    assert first.title == "Principal Radar & Systems Engineer"
    assert first.location == "Reston, Virginia"
    assert first.work_model == "Unknown"
    assert first.opportunity_type == "unknown"
    assert first.extra_fields["manual_intake_network_access"] is False
    assert first.extra_fields["manual_official_host"] == "careers.example.com"
    assert first.extra_fields["manual_url_fingerprint"].startswith("sha256:")
    assert "Fake radar & RF work." in first.public_content
    assert "Lead systems analysis" in first.public_content
    assert "do-not-keep" not in first.public_content
    assert "<script" not in first.public_content


def test_normalization_does_not_recreate_deeply_encoded_literal_tags():
    encoded = "<script>fake-alert</script><p>Keep fake radar text.</p>"
    for _ in range(4):
        encoded = escape(encoded)

    candidate = normalize_official_job(
        _intake(public_content=encoded),
        captured_at=CAPTURED_AT,
    )

    assert "<script" not in candidate.public_content.casefold()
    assert "</script" not in candidate.public_content.casefold()
    assert "fake-alert" not in candidate.public_content
    assert "Keep fake radar text." in candidate.public_content


def test_preview_reuses_fit_and_listing_confidence_without_network_or_writes(
    tmp_path, monkeypatch
):
    def unexpected_network(*args, **kwargs):
        pytest.fail("official URL intake must not make a network request")

    import urllib.request

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(scanner_module, "create_discovery_adapter", unexpected_network)
    monkeypatch.setattr(urllib.request, "urlopen", unexpected_network)
    before = _snapshot(tmp_path)

    result = preview_official_job(
        tmp_path,
        _intake(),
        confirmed_public=True,
        assessed_at=CAPTURED_AT,
    )

    assert result.mode == "dry-run"
    assert result.preview_kind == "manual_official_url"
    assert result.fetched_count == 0
    assert result.normalized_count == 1
    assert result.potential_new_count == 1
    assert result.already_known_count == 0
    assert result.sources[0].coverage_complete is True
    assert result.sources[0].coverage_reason == "single_user_supplied_posting"
    row = result.candidates[0]
    assert row.fit_score is not None
    assert row.fit_band in {
        "strong_match",
        "possible_match",
        "stretch_match",
        "low_priority",
    }
    assert row.listing_confidence == "needs_verification"
    assert "Verified public job link" not in row.listing_evidence
    assert "Public job description available" in row.listing_evidence
    assert "Stable provider job identity" not in row.listing_evidence
    assert "Official structured public source" not in row.listing_evidence
    assert row.listing_warning_codes == ("posting_date_unavailable",)
    assert _snapshot(tmp_path) == before


def test_shared_preview_rejects_a_substituted_verified_url(tmp_path):
    candidate = normalize_official_job(_intake(), captured_at=CAPTURED_AT)

    with pytest.raises(DiscoveryPreviewError, match="does not match"):
        build_discovery_candidate_preview(
            tmp_path,
            candidate,
            disposition="potential_new",
            candidate_source_url=(
                "https://careers.example.com/jobs/different-fake-job"
            ),
            assessed_at=CAPTURED_AT,
        )


def test_confirmed_save_persists_exact_full_manual_payload_without_fetching(
    tmp_path, monkeypatch
):
    long_public_content = (
        "Fake public-safe radar role. " + "tracking and signal processing. " * 200
    )

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda *args, **kwargs: pytest.fail("manual save must not create an adapter"),
    )
    preview = preview_official_job(
        tmp_path,
        _intake(public_content=long_public_content),
        confirmed_public=True,
        assessed_at=CAPTURED_AT,
    )
    candidate_id = preview.candidates[0].candidate_id

    save_result = save_discovery_preview_candidates(
        tmp_path,
        preview,
        [candidate_id],
        confirmed=True,
    )

    assert (save_result.saved_count, save_result.skipped_count) == (1, 0)
    saved = DiscoveryQueue(tmp_path).get_candidate(candidate_id)
    assert len(preview.candidates[0].public_preview) == 3000
    assert saved.public_content == preview.candidate_payloads[0].public_content
    assert saved.canonical_source_url == preview.candidates[0].source_url
    assert saved.extra_fields["manual_intake_network_access"] is False


def test_known_url_cannot_overwrite_terminal_state_or_human_notes(tmp_path):
    first = preview_official_job(
        tmp_path,
        _intake(),
        confirmed_public=True,
        assessed_at=CAPTURED_AT,
    )
    existing = first.candidate_payloads[0]
    existing.human_notes = "Private fake human note that must be preserved."
    queue = DiscoveryQueue(tmp_path)
    queue.add_candidate(existing)
    queue.reject_candidate(existing.candidate_id, "Fake reviewed decision.")
    before = candidate_to_dict(queue.get_candidate(existing.candidate_id))

    repeated = preview_official_job(
        tmp_path,
        _intake(
            title="A changed title must not replace the saved record",
            public_content="Changed fake public-safe posting text.",
        ),
        confirmed_public=True,
        assessed_at=datetime(2026, 7, 26, tzinfo=timezone.utc),
    )

    assert repeated.candidates[0].disposition == "already_known"
    assert repeated.already_known_count == 1
    assert any("Already known" in notice for notice in repeated.analysis_notices)
    with pytest.raises(DiscoveryPreviewSaveError, match="Only potential-new"):
        save_discovery_preview_candidates(
            tmp_path,
            repeated,
            [existing.candidate_id],
            confirmed=True,
        )
    assert candidate_to_dict(queue.get_candidate(existing.candidate_id)) == before


def test_malformed_queue_blocks_preview_without_exposing_pasted_text_or_writing(
    tmp_path,
):
    inbox = tmp_path / "data" / "discovery" / "inbox"
    inbox.mkdir(parents=True)
    malformed = inbox / "cand-malformed.json"
    malformed.write_text("{", encoding="utf-8")
    private_marker = "do-not-echo-this-pasted-body"
    before = _snapshot(tmp_path)

    with pytest.raises(OfficialJobIntakeError) as raised:
        preview_official_job(
            tmp_path,
            _intake(public_content=private_marker),
            confirmed_public=True,
            assessed_at=CAPTURED_AT,
        )

    assert "Review Inbox could not be checked" in str(raised.value)
    assert private_marker not in str(raised.value)
    assert str(tmp_path) not in str(raised.value)
    assert _snapshot(tmp_path) == before
