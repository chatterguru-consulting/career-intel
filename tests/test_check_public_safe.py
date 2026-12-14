"""Tests for the private-data release gate (tools/check_public_safe.py, Slice E0.3)."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = REPO_ROOT / "tools" / "check_public_safe.py"
DEMO_WORKSPACE = REPO_ROOT / "examples" / "demo_workspace"


def _load_gate_module():
    spec = importlib.util.spec_from_file_location("check_public_safe", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_public_safe"] = module
    spec.loader.exec_module(module)
    return module


gate = _load_gate_module()


def _write_fake_private_list(tmp_path: Path, entries: list[str]) -> Path:
    list_path = tmp_path / "private_strings.txt"
    body = "# Synthetic test-only private strings\n\n" + "\n".join(entries) + "\n"
    list_path.write_text(body, encoding="utf-8")
    return list_path


def test_clean_demo_workspace_passes_gate(tmp_path, capsys):
    private_list = _write_fake_private_list(
        tmp_path,
        [
            "FictionalPrivateFounder",
            "secret.founder@private.example",
            "(555) 019-7744",
            "Willowbrook Estates",
            "247500",
        ],
    )
    exit_code = gate.main(["--private-list", str(private_list), str(DEMO_WORKSPACE)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "PASS: 0 violations" in captured.out
    assert captured.err == ""


def test_planted_substring_fails_and_redacts_secret_by_default(tmp_path, capsys):
    secret_token = "TopSecretToken9981"
    private_list = _write_fake_private_list(tmp_path, [secret_token])

    target_dir = tmp_path / "bundle"
    target_dir.mkdir()
    (target_dir / "clean.md").write_text("Completely public text.\n", encoding="utf-8")
    (target_dir / "leaked.md").write_text(
        "Line 1 ok\nLine 2 leaks topsecrettoken9981 here\n", encoding="utf-8"
    )

    exit_code = gate.main(["--private-list", str(private_list), str(target_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "leaked.md:2" in captured.out
    assert "rule #1" in captured.out
    assert "redacted" in captured.out
    assert secret_token not in captured.out
    assert secret_token.casefold() not in captured.out.casefold()


def test_show_match_and_json_output(tmp_path, capsys):
    secret_token = "SyntheticSecret42"
    private_list = _write_fake_private_list(tmp_path, [secret_token])
    sample = tmp_path / "doc.txt"
    sample.write_text(f"Contains {secret_token}\n", encoding="utf-8")

    exit_code = gate.main(
        ["--private-list", str(private_list), "--json", str(sample)]
    )
    redacted_payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert redacted_payload["passed"] is False
    assert redacted_payload["finding_count"] == 1
    assert "matched_rule" not in redacted_payload["findings"][0]

    exit_code = gate.main(
        ["--private-list", str(private_list), "--json", "--show-match", str(sample)]
    )
    shown_payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert shown_payload["findings"][0]["matched_rule"] == secret_token


def test_reformatted_phone_number_match_fails(tmp_path, capsys):
    private_list = _write_fake_private_list(tmp_path, ["(555) 014-8899"])
    sample = tmp_path / "contact.txt"
    sample.write_text("Reach me at +1 555.014.8899 anytime.\n", encoding="utf-8")

    exit_code = gate.main(["--private-list", str(private_list), "--json", str(sample)])
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["findings"][0]["kind"] == "phone"
    assert payload["findings"][0]["line"] == 1


def test_planted_secret_inside_docx_archive_fails(tmp_path, capsys):
    secret_token = "HiddenDocxSecret77"
    private_list = _write_fake_private_list(tmp_path, [secret_token])

    docx_path = tmp_path / "candidate.docx"
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            f"<w:document><w:p>Bio mentions {secret_token}</w:p></w:document>",
        )

    exit_code = gate.main(["--private-list", str(private_list), "--json", str(docx_path)])
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["scanned_archive_members"] == 1
    assert payload["findings"][0]["location"].endswith("candidate.docx!word/document.xml")
    assert payload["findings"][0]["kind"] == "substring"


def test_corrupt_archive_fails_closed(tmp_path, capsys):
    private_list = _write_fake_private_list(tmp_path, ["SyntheticSecret42"])
    bad_docx = tmp_path / "broken.docx"
    bad_docx.write_bytes(b"not a valid zip payload at all")

    exit_code = gate.main(["--private-list", str(private_list), "--json", str(bad_docx)])
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["findings"][0]["kind"] == "archive_error"


def test_binary_payload_utf16_secret_is_caught(tmp_path, capsys):
    secret_token = "BinaryLeak8831"
    private_list = _write_fake_private_list(tmp_path, [secret_token])
    bin_file = tmp_path / "blob.bin"
    bin_file.write_bytes(b"\x00\x01header\x00" + secret_token.encode("utf-16-le") + b"\x00\x02")

    exit_code = gate.main(["--private-list", str(private_list), "--json", str(bin_file)])
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["findings"][0]["kind"] == "binary_match"


def test_fails_closed_when_private_list_missing_or_empty(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(gate.PRIVATE_LIST_ENV, raising=False)
    target = tmp_path / "ok.txt"
    target.write_text("public\n", encoding="utf-8")

    assert gate.main([str(target)]) == 2
    assert "fail-closed" in capsys.readouterr().err.casefold()

    empty_list = tmp_path / "empty.txt"
    empty_list.write_text("# comment only\n   \n", encoding="utf-8")
    assert gate.main(["--private-list", str(empty_list), str(target)]) == 2
    assert "zero active entries" in capsys.readouterr().err.casefold()

    assert gate.main(["--allow-empty-private-list", str(target)]) == 0


def test_short_private_rule_rejected_without_echoing_value(tmp_path, capsys):
    bad_list = _write_fake_private_list(tmp_path, ["xyz"])
    target = tmp_path / "ok.txt"
    target.write_text("public\n", encoding="utf-8")

    exit_code = gate.main(["--private-list", str(bad_list), str(target)])
    err = capsys.readouterr().err
    assert exit_code == 2
    assert "shorter than minimum length" in err
    assert "xyz" not in err


def test_env_var_private_list_and_excluded_dirs(tmp_path, monkeypatch, capsys):
    secret_token = "EnvVarSecret551"
    private_list = _write_fake_private_list(tmp_path, [secret_token])
    monkeypatch.setenv(gate.PRIVATE_LIST_ENV, str(private_list))

    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_text(secret_token, encoding="utf-8")
    (root / "README.md").write_text("Public README\n", encoding="utf-8")

    exit_code = gate.main([str(root)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "PASS: 0 violations" in captured.out


def test_symlink_is_flagged_by_default(tmp_path, monkeypatch):
    rules = gate.parse_private_rules(["SyntheticSecret42"])
    target_dir = tmp_path / "tree"
    target_dir.mkdir()
    sneaky = target_dir / "link.txt"
    sneaky.write_text("public\n", encoding="utf-8")

    original_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == sneaky:
            return True
        return original_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    report = gate.scan_targets([target_dir], rules)
    assert not report.passed
    assert report.findings[0].kind == "symlink"

    ignored_report = gate.scan_targets([target_dir], rules, ignore_symlinks=True)
    assert ignored_report.passed


def test_cli_runs_as_standalone_script(tmp_path):
    private_list = _write_fake_private_list(tmp_path, ["SyntheticStandaloneToken"])
    proc = subprocess.run(
        [sys.executable, str(TOOL_PATH), "--private-list", str(private_list), str(DEMO_WORKSPACE)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "PASS: 0 violations" in proc.stdout


def test_name_split_across_docx_formatting_runs_is_caught(tmp_path, capsys):
    private_list = _write_fake_private_list(tmp_path, ["FictionalPrivateFounder"])
    docx = tmp_path / "release" / "resume.docx"
    docx.parent.mkdir()
    document_xml = (
        '<?xml version="1.0"?><w:document><w:body><w:p>'
        "<w:r><w:t>Fictional</w:t></w:r><w:r><w:rPr><w:b/></w:rPr>"
        "<w:t>Private</w:t></w:r><w:r><w:t>Founder</w:t></w:r>"
        "</w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("word/document.xml", document_xml)

    exit_code = gate.main(["--private-list", str(private_list), str(docx.parent)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "kind=markup_text" in out
    assert "FictionalPrivateFounder" not in out


def test_secret_inside_nested_archive_is_caught(tmp_path, capsys):
    private_list = _write_fake_private_list(tmp_path, ["NestedSecretValue"])
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("notes.txt", "contains NestedSecretValue here")
    outer = tmp_path / "release" / "bundle.zip"
    outer.parent.mkdir()
    with zipfile.ZipFile(outer, "w") as zf:
        zf.writestr("inner/archive.zip", inner.getvalue())

    exit_code = gate.main(["--private-list", str(private_list), str(outer.parent)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "bundle.zip!inner/archive.zip!notes.txt" in out


def test_deeply_nested_archives_fail_closed(tmp_path):
    rules = gate.parse_private_rules(["NeverPresentValue"])
    payload = b"plain text"
    for level in range(gate.MAX_NESTED_ARCHIVE_DEPTH + 1):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr(f"level{level}.zip" if level else "leaf.txt", payload)
        payload = buffer.getvalue()
    target = tmp_path / "deep.zip"
    target.write_bytes(payload)

    report = gate.scan_targets([target], rules)
    assert not report.passed
    assert any("nested deeper" in f.detail for f in report.findings)


def test_unreadable_formats_fail_unless_explicitly_allowed(tmp_path, capsys):
    private_list = _write_fake_private_list(tmp_path, ["NeverPresentValue"])
    release = tmp_path / "release"
    release.mkdir()
    (release / "resume.pdf").write_bytes(b"%PDF-1.7 compressed stream")
    with zipfile.ZipFile(release / "bundle.zip", "w") as zf:
        zf.writestr("docs/export.tar.gz", b"\x1f\x8b compressed")

    exit_code = gate.main(["--private-list", str(private_list), str(release)])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert out.count("kind=unscanned_format") == 2

    exit_code = gate.main(
        ["--private-list", str(private_list), "--allow-unscanned-formats", str(release)]
    )
    assert exit_code == 0


# --- Unicode folding: the same name stored in different forms must still match. ---

_NFC_NAME = "Jos\u00e9 P\u00e9rez"  # composed accents
_NFD_NAME = "Jose\u0301 Pe\u0301rez"  # e + combining acute accent


@pytest.mark.parametrize(
    ("rule", "leaked"),
    [
        (_NFC_NAME, _NFD_NAME),
        (_NFD_NAME, _NFC_NAME),
        (_NFC_NAME, "JOSE PEREZ"),  # accents dropped and upper-cased
        ("Jose Perez", _NFC_NAME),  # plain rule, accented text
        ("Willowbrook", "\uff37\uff49\uff4c\uff4c\uff4f\uff57brook"),  # full-width letters
        ("Strasse Lane", "Stra\u00dfe Lane"),  # sharp s folds to ss (plain casefold already did; regression guard)
    ],
)
def test_unicode_forms_of_a_private_string_are_caught(tmp_path, rule, leaked):
    private_list = _write_fake_private_list(tmp_path, [rule])
    target = tmp_path / "out.json"
    target.write_text(json.dumps({"note": f"Contact {leaked} today"}, ensure_ascii=False), encoding="utf-8")
    assert gate.main(["--private-list", str(private_list), str(target)]) == 1


def test_unicode_forms_are_caught_in_utf16_binary(tmp_path):
    private_list = _write_fake_private_list(tmp_path, [_NFC_NAME])
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"\x00\x01" + f"x {_NFD_NAME} y".encode("utf-16-le"))
    assert gate.main(["--private-list", str(private_list), str(binary)]) == 1


def test_unicode_forms_are_caught_in_split_docx_runs(tmp_path):
    private_list = _write_fake_private_list(tmp_path, [_NFC_NAME])
    docx = tmp_path / "doc.docx"
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr(
            "word/document.xml",
            "<w:document><w:t>Jose\u0301 </w:t><w:t>Pe\u0301rez</w:t></w:document>",
        )
    assert gate.main(["--private-list", str(private_list), str(docx)]) == 1


def test_folding_does_not_flag_unrelated_text(tmp_path):
    private_list = _write_fake_private_list(tmp_path, [_NFC_NAME])
    target = tmp_path / "clean.txt"
    target.write_text("Jos\u00e9 Martinez and Ana P\u00e9rez work here.\n", encoding="utf-8")
    assert gate.main(["--private-list", str(private_list), str(target)]) == 0


def test_rule_that_folds_to_nothing_is_rejected_but_short_folds_are_kept():
    with pytest.raises(gate.PrivateListError, match="too short once accents and case are folded"):
        gate.parse_private_rules(["\u0301\u0301\u0301\u0301"], min_length=4)
    with pytest.raises(gate.PrivateListError, match="too short once accents and case are folded"):
        gate.parse_private_rules(["e\u0301\u0301\u0301"], min_length=4)
    # Hebrew with vowel points: 6 code points fold to 3 letters; the list must still load.
    rules = gate.parse_private_rules(["\u05d3\u05bc\u05b8\u05d5\u05b4\u05d3"], min_length=4)
    assert rules[0].folded == "\u05d3\u05d5\u05d3"


def _gate_exit(tmp_path, rule: str, text: str) -> int:
    private_list = _write_fake_private_list(tmp_path, [rule])
    target = tmp_path / "t.txt"
    target.write_text(text + "\n", encoding="utf-8")
    return gate.main(["--private-list", str(private_list), str(target)])


def test_full_width_duplicate_phone_rule_still_matches_plain_digits(tmp_path):
    private_list = _write_fake_private_list(
        tmp_path, ["\uff15\uff15\uff15-123-4567", "555-123-4567"]
    )
    target = tmp_path / "t.txt"
    target.write_text("call (555) 123 4567\n", encoding="utf-8")
    assert gate.main(["--private-list", str(private_list), str(target)]) == 1
    target.write_text("call \uff08\uff15\uff15\uff15\uff09 123 4567\n", encoding="utf-8")
    assert gate.main(["--private-list", str(private_list), str(target)]) == 1


def test_letters_that_fold_from_marks_and_jamo_at_match_edges(tmp_path):
    import unicodedata

    # Greek alpha with iota subscript folds to alpha + iota, like the plain capital rule.
    assert _gate_exit(tmp_path, "\u0398\u03a1\u0391\u0399\u039a\u0397", "\u0398\u03c1\u1fb3\u03ba\u03b7") == 1
    # Decomposed Hangul: a match must not be lost because the next syllable joins the last jamo.
    rule = unicodedata.normalize("NFD", "\ub0a8\uad81\ubbfc\uc218")
    text = unicodedata.normalize("NFD", "\ub0a8\uad81\ubbfc\uc219")
    assert _gate_exit(tmp_path, rule, text) == 1


def test_folding_keeps_binary_scans_fast(tmp_path):
    import os
    import time

    private_list = _write_fake_private_list(tmp_path, [_NFC_NAME])
    blob = tmp_path / "noise.bin"
    blob.write_bytes(b"\x00" + os.urandom(2 * 1024 * 1024))
    start = time.perf_counter()
    assert gate.main(["--private-list", str(private_list), str(blob)]) == 0
    assert time.perf_counter() - start < 15.0



@pytest.mark.parametrize("prefix", ["\u00b2", "\u2153"])
def test_phone_next_to_a_superscript_or_fraction_is_still_caught(tmp_path, prefix):
    assert _gate_exit(tmp_path, "555-123-4567", f"ref {prefix}5551234567") == 1
