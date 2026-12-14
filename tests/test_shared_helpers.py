"""Shared helpers that replaced identical private copies across modules."""

from career_intel import career_preferences, resume_tailoring, score, simple_yaml, text_helpers
from career_intel.adapters import ashby, greenhouse, lever, workday


def test_config_readers_share_one_simple_yaml_implementation(tmp_path):
    path = tmp_path / "fake.yaml"
    path.write_text(
        "# comment\ntargets:\n  floor: 200000\n  ratio: 0.5\n  remote: true\n"
        "  tags: [radar, \"rf\"]\n  name: 'Example'\n",
        encoding="utf-8",
    )
    expected = {
        "targets": {
            "floor": 200000,
            "ratio": 0.5,
            "remote": True,
            "tags": ["radar", "rf"],
            "name": "Example",
        }
    }
    assert simple_yaml.load_simple_yaml(path) == expected
    for module in (score, career_preferences, resume_tailoring):
        assert module._load_simple_yaml is simple_yaml.load_simple_yaml


def test_deep_merge_copies_and_overrides_nested_values():
    base = {"a": {"b": 1, "c": [1]}, "d": 2}
    merged = simple_yaml.deep_merge(base, {"a": {"b": 3}})
    assert merged == {"a": {"b": 3, "c": [1]}, "d": 2}
    merged["a"]["c"].append(2)
    assert base["a"]["c"] == [1]


def test_adapters_share_text_helpers():
    assert text_helpers.collapse_text("a \t b\r\n\r\n\r\n\nc ") == "a b\n\nc"
    assert text_helpers.truncate("abcdef", 3) == ("abc", True)
    assert text_helpers.truncate("ab", 3) == ("ab", False)
    assert text_helpers.bounded_text(None, 5) == ""
    assert text_helpers.search_text("Reston, VA!") == "reston va"
    assert text_helpers.term_in_search_text("reston va", "near reston  va area")
    assert not text_helpers.term_in_search_text("va", "nova")
    assert text_helpers.matches_source_hint("remote us", ["Remote"])
    assert text_helpers.unsafe_url_path("/jobs/../x")
    assert not text_helpers.unsafe_url_path("/jobs/123")
    assert text_helpers.now_iso().endswith("Z")
    for module in (ashby, greenhouse, lever, workday):
        assert module._now_iso is text_helpers.now_iso


def test_near_duplicate_helpers_match_the_copies_they_replaced():
    from datetime import datetime, timedelta, timezone

    # Old whitespace _norm copies: " ".join(str(v or "").strip().casefold().split())
    for value in ("  Reston  VA ", "\tSAN\nDiego", "", None, "ÉCOLE  x"):
        assert text_helpers.norm_space(value) == " ".join(str(value or "").strip().casefold().split())
    # Old alphanumeric _norm copies in discovery and discovery_relevance.
    assert text_helpers.alnum_words("Senior R&D / RF-Engineer!") == "senior r d rf engineer"

    aware = datetime(2026, 12, 2, 15, 4, 5, 999, tzinfo=timezone(timedelta(hours=-5)))
    assert text_helpers.utc_iso_seconds(aware) == "2026-12-02T20:04:05Z"
    assert text_helpers.utc_iso_seconds(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02T03:04:05Z"

    assert text_helpers.interleave([1, 2, 3], ["a"]) == [1, "a", 2, 3]
    assert text_helpers.interleave([], ["a", "b"]) == ["a", "b"]
    assert text_helpers.unique_lower(["Radar", "radar", "RF"]) == ["Radar", "RF"]
    assert text_helpers.list_value(None) == []
    assert text_helpers.list_value([" a ", "", 3]) == ["a", "3"]
    assert text_helpers.list_value(("x", " ")) == ["x"]
    assert text_helpers.list_value(" one ") == ["one"]
    assert text_helpers.truncate(None, 3) == ("", False)


def test_controlled_message_is_one_bounded_line_without_the_repository_path():
    root = "C:/fake/workspace"
    message = text_helpers.controlled_message(
        RuntimeError(f"bad\r\nfile {root}/data/x.json"), fallback="Fallback.", root=root
    )
    assert message == "bad  file <repository>/data/x.json"
    assert text_helpers.controlled_message(RuntimeError(""), fallback="Fallback.") == "Fallback."
    assert len(text_helpers.controlled_message("x" * 900, fallback="F")) == 500
    # A relative "." root must not replace every period in the message.
    assert text_helpers.controlled_message("a.b", fallback="F", root=".") == "a.b"
