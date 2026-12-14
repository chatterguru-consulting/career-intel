"""Guards for the dashboard first-load speedups: same results, less repeated work."""

import json
from pathlib import Path

import yaml

from career_intel import career_preferences, discovery, discovery_relevance
from career_intel.discovery import DiscoveryQueue
from career_intel.simple_yaml import safe_load_yaml

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "public_safe_discovery_candidates"


def _import_fake_candidates(root, count):
    base = json.loads((EXAMPLE / "fake_w2_radar_candidate.json").read_text(encoding="utf-8"))
    queue = DiscoveryQueue(root)
    for index in range(count):
        payload = dict(
            base,
            source_external_id=f"FAKE-PERF-{index}",
            canonical_source_url=f"https://careers.example.com/jobs/fake-perf-{index}",
            lead_source_url=f"https://careers.example.com/jobs/fake-perf-{index}",
            discovery_status="new" if index % 2 else "needs_review",
        )
        path = root / f"fake-{index}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        queue.import_candidate(path)
        path.unlink()
    return queue


def test_list_candidates_reads_each_queue_file_once(tmp_path, monkeypatch):
    queue = _import_fake_candidates(tmp_path, 4)
    reads = []
    original = discovery.load_candidate

    def counting_load(path):
        reads.append(Path(path).name)
        return original(path)

    monkeypatch.setattr(discovery, "load_candidate", counting_load)
    candidates = queue.list_candidates()

    assert len(candidates) == 4
    assert {c.discovery_status for c in candidates} == {"new", "needs_review"}
    assert sorted(reads) == sorted(set(reads)) and len(reads) == 4
    assert [c.candidate_id for c in queue.list_candidates(status="new")] == [
        c.candidate_id for c in candidates if c.discovery_status == "new"
    ]


def test_loaded_relevance_config_is_reused_without_re_merging(tmp_path, monkeypatch):
    queue = _import_fake_candidates(tmp_path, 2)
    candidate = queue.list_candidates()[0]
    config = discovery_relevance.load_discovery_relevance_config(tmp_path / "missing.yaml")
    preferences = career_preferences.load_career_preferences_config(tmp_path / "missing.yaml")
    assert isinstance(config, discovery_relevance.MergedRelevanceConfig)
    assert isinstance(preferences, career_preferences.MergedCareerPreferences)
    expected = discovery_relevance.triage_discovery_candidate(
        candidate, config=dict(config), career_preferences=dict(preferences)
    )

    merges = []
    monkeypatch.setattr(discovery_relevance, "_deep_merge", lambda *a: merges.append(a))
    monkeypatch.setattr(career_preferences, "_deep_merge", lambda *a: merges.append(a))
    result = discovery_relevance.triage_discovery_candidate(
        candidate, config=config, career_preferences=preferences
    )

    assert merges == []
    assert result == expected


def test_plain_config_mappings_are_still_merged_over_defaults(tmp_path):
    queue = _import_fake_candidates(tmp_path, 1)
    candidate = queue.list_candidates()[0]
    # A partial plain dict keeps working: missing keys come from the defaults.
    result = discovery_relevance.triage_discovery_candidate(
        candidate, config={"default_limit": 5}, career_preferences={}
    )
    assert result.band


def test_safe_load_yaml_matches_pyyaml_safe_load_on_repo_configs():
    config_dir = Path(__file__).resolve().parents[1] / "config"
    for path in sorted(config_dir.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        assert safe_load_yaml(text) == yaml.safe_load(text), path.name
