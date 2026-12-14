from pathlib import Path

import pytest

from career_intel.discovery import (
    DiscoveryCandidate,
    DiscoveryQueue,
    DiscoveryQueueError,
    ensure_candidate_id,
)
from career_intel.discovery_preview import (
    DiscoveryCandidatePreview,
    DiscoveryPreviewResult,
)
from career_intel.discovery_preview_save import (
    DiscoveryPreviewSaveError,
    save_discovery_preview_candidates,
)


def _candidate(external_id: str, *, content: str | None = None) -> DiscoveryCandidate:
    candidate = DiscoveryCandidate(
        source_external_id=external_id,
        source_name="Fake ATS",
        source_type="structured_public_api",
        lead_source_name="Example Defense / Fake ATS",
        lead_source_url="https://jobs.example/example-defense",
        canonical_source_name="Example Defense / Fake ATS",
        canonical_source_url=f"https://jobs.example/example-defense/{external_id}",
        adapter_name="fake_preview_adapter",
        adapter_version="1",
        discovered_at="2026-07-22T12:00:00Z",
        retrieved_at="2026-07-22T12:00:00Z",
        source_policy="approved_structured_public",
        title=f"Radar Systems Engineer {external_id}",
        company="Example Defense",
        location="Rockville, Maryland",
        work_model="Hybrid",
        opportunity_type="W-2 job",
        short_excerpt="Fake public-safe radar role.",
        public_content=content or "Fake public-safe radar and RF opportunity.",
        public_content_available=True,
        conflict_review_status="needs review",
        extra_fields={"fake_provider_field": f"exact-{external_id}"},
    )
    ensure_candidate_id(candidate)
    return candidate


def _preview(
    *candidates: DiscoveryCandidate,
    known_ids: set[str] | None = None,
) -> DiscoveryPreviewResult:
    known_ids = known_ids or set()
    views = tuple(
        DiscoveryCandidatePreview(
            candidate_id=candidate.candidate_id,
            disposition=(
                "already_known" if candidate.candidate_id in known_ids else "potential_new"
            ),
            title=candidate.title,
            company=candidate.company,
            location=candidate.location,
            work_model=candidate.work_model,
            compensation="Not stated",
            source_url=candidate.canonical_source_url,
            public_preview=candidate.public_content[:3000],
        )
        for candidate in candidates
    )
    return DiscoveryPreviewResult(
        result_id="fake-preview-1",
        generated_at="2026-07-22T12:00:00Z",
        mode="dry-run",
        selected_count=1,
        completed_count=1,
        failed_count=0,
        fetched_count=len(candidates),
        normalized_count=len(candidates),
        potential_new_count=len(candidates) - len(known_ids),
        already_known_count=len(known_ids),
        warning_count=0,
        max_results=25,
        timeout_seconds=15,
        sources=(),
        candidates=views,
        candidate_payloads=tuple(candidates),
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_save_requires_confirmation_and_selection_without_writes(tmp_path):
    candidate = _candidate("one")
    preview = _preview(candidate)
    before = _snapshot(tmp_path)

    with pytest.raises(DiscoveryPreviewSaveError, match="Confirm"):
        save_discovery_preview_candidates(
            tmp_path, preview, [candidate.candidate_id], confirmed=False
        )
    with pytest.raises(DiscoveryPreviewSaveError, match="Select at least one"):
        save_discovery_preview_candidates(tmp_path, preview, [], confirmed=True)

    assert _snapshot(tmp_path) == before


def test_save_persists_only_selected_exact_payload_without_network(tmp_path, monkeypatch):
    long_content = "exact-public-content-" + "x" * 4000
    selected = _candidate("selected", content=long_content)
    unselected = _candidate("unselected")
    preview = _preview(unselected, selected)

    import career_intel.discovery_scanner as scanner_module

    monkeypatch.setattr(
        scanner_module,
        "create_discovery_adapter",
        lambda *args, **kwargs: pytest.fail("saving must not create a network adapter"),
    )

    result = save_discovery_preview_candidates(
        tmp_path,
        preview,
        [selected.candidate_id],
        confirmed=True,
    )

    assert (result.saved_count, result.skipped_count, result.failed_count) == (1, 0, 0)
    saved = DiscoveryQueue(tmp_path).get_candidate(selected.candidate_id)
    assert saved.public_content == long_content
    assert saved.extra_fields == {"fake_provider_field": "exact-selected"}
    with pytest.raises(DiscoveryQueueError, match="not found"):
        DiscoveryQueue(tmp_path).get_candidate(unselected.candidate_id)
    assert selected.created_at == ""
    assert selected.updated_at == ""


@pytest.mark.parametrize(
    "selection",
    [
        ["cand-not-in-preview"],
        ["duplicate-placeholder", "duplicate-placeholder"],
    ],
)
def test_save_rejects_unknown_or_duplicate_selection_without_writes(
    tmp_path, selection
):
    candidate = _candidate("one")
    preview = _preview(candidate)
    before = _snapshot(tmp_path)

    with pytest.raises(DiscoveryPreviewSaveError):
        save_discovery_preview_candidates(
            tmp_path, preview, selection, confirmed=True
        )

    assert _snapshot(tmp_path) == before


def test_save_rejects_already_known_preview_selection(tmp_path):
    candidate = _candidate("known")
    preview = _preview(candidate, known_ids={candidate.candidate_id})

    with pytest.raises(DiscoveryPreviewSaveError, match="Only potential-new"):
        save_discovery_preview_candidates(
            tmp_path, preview, [candidate.candidate_id], confirmed=True
        )

    assert not (tmp_path / "data").exists()


def test_save_rejects_malformed_payload_before_queue_directories_are_created(tmp_path):
    candidate = _candidate("malformed")
    candidate.title = ""
    preview = _preview(candidate)

    with pytest.raises(DiscoveryPreviewSaveError, match="not valid"):
        save_discovery_preview_candidates(
            tmp_path, preview, [candidate.candidate_id], confirmed=True
        )

    assert not (tmp_path / "data").exists()


def test_save_rechecks_queue_and_skips_stale_tab_candidate(tmp_path):
    candidate = _candidate("stale-tab")
    preview = _preview(candidate)
    DiscoveryQueue(tmp_path).add_candidate(_candidate("stale-tab"))
    before = _snapshot(tmp_path)

    result = save_discovery_preview_candidates(
        tmp_path, preview, [candidate.candidate_id], confirmed=True
    )

    assert (result.saved_count, result.skipped_count, result.failed_count) == (0, 1, 0)
    assert result.items[0].status == "skipped"
    assert _snapshot(tmp_path) == before


def test_save_uses_preview_order_and_reports_partial_failure(tmp_path, monkeypatch):
    first = _candidate("z-first")
    second = _candidate("a-second")
    preview = _preview(first, second)
    queue = DiscoveryQueue(tmp_path)
    original_add = queue.add_candidate

    def fail_second(candidate):
        if candidate.candidate_id == second.candidate_id:
            raise OSError("fake disk failure")
        return original_add(candidate)

    monkeypatch.setattr(queue, "add_candidate", fail_second)

    result = save_discovery_preview_candidates(
        tmp_path,
        preview,
        [second.candidate_id, first.candidate_id],
        confirmed=True,
        queue=queue,
    )

    assert [item.candidate_id for item in result.items] == [
        first.candidate_id,
        second.candidate_id,
    ]
    assert [item.status for item in result.items] == ["saved", "failed"]
    assert (result.saved_count, result.skipped_count, result.failed_count) == (1, 0, 1)
    assert "fake disk failure" in result.items[1].message


def test_save_preserves_unrelated_workflow_files(tmp_path):
    unrelated = tmp_path / "reports" / "existing.md"
    unrelated.parent.mkdir()
    unrelated.write_text("keep me", encoding="utf-8")
    candidate = _candidate("one")
    preview = _preview(candidate)

    save_discovery_preview_candidates(
        tmp_path, preview, [candidate.candidate_id], confirmed=True
    )

    assert unrelated.read_text(encoding="utf-8") == "keep me"
    files = set(_snapshot(tmp_path))
    assert files == {
        "reports/existing.md",
        f"data/discovery/inbox/{candidate.candidate_id}.json",
    }
