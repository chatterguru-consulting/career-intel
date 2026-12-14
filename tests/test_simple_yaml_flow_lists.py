"""Inline ``[a, b]`` lists in the minimal YAML reader honour quoted commas."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from career_intel.simple_yaml import load_simple_yaml, parse_scalar

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("[a, b, c]", ["a", "b", "c"]),
        ("[]", []),
        ('["Keep A, B, and C generic."]', ["Keep A, B, and C generic."]),
        ("['Keep A, B, and C generic.']", ["Keep A, B, and C generic."]),
        ('["One, two", plain, \'three, four\']', ["One, two", "plain", "three, four"]),
        ('["say \\"hi\\", then go"]', ['say "hi", then go']),
        ("['it''s, fine']", ["it's, fine"]),
        ('["a",   "b"  ]', ["a", "b"]),
    ],
)
def test_flow_list_items(raw, expected):
    assert parse_scalar(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        '["Keep A, B, and C."]',
        "['x, y', z]",
        '["say \\"hi\\", then go", other]',
        "['it''s, fine', b]",
    ],
)
def test_quoted_items_match_real_yaml(raw):
    assert parse_scalar(raw) == yaml.safe_load(raw)


def test_unbalanced_quote_falls_back_to_the_old_split():
    # An unquoted item that merely starts with an apostrophe keeps working.
    assert parse_scalar("['90s radar, modern tools]") == ["90s radar", "modern tools"]
    # A stray apostrophe that "closes" mid-item is not YAML either: old split.
    assert parse_scalar("['90s radar, it's ok]") == ["90s radar", "it's ok"]
    # The fallback keeps the raw text, including a backslash before the end.
    assert parse_scalar('["a\\"]') == ["a\\"]


def test_trailing_comma_after_quoted_item_matches_yaml():
    assert parse_scalar('["a",]') == ["a"] == yaml.safe_load('["a",]')
    # Unquoted lists keep the old reader's empty last item.
    assert parse_scalar("[a, b,]") == ["a", "b", ""]


def test_demo_resume_angle_note_reads_as_one_item(tmp_path):
    src = REPO_ROOT / "examples" / "demo_workspace" / "config" / "resume_angles.yaml"
    copy = tmp_path / "resume_angles.yaml"
    shutil.copy2(src, copy)
    angles = load_simple_yaml(copy)["angles"]
    notes = [note for angle in angles.values() for note in angle.get("weak_evidence_notes", [])]
    assert "Keep phased-array, calibration, and radar performance-tooling descriptions generic and verified." in notes
    assert "calibration" not in notes
    for angle in angles.values():
        for note in angle.get("weak_evidence_notes", []):
            assert note[:1].isupper(), note
