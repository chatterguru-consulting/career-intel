#!/usr/bin/env python3
"""Private-data release gate for Career Intel (Slice E0.3 / FR-0.2).

Scans target directories and files (including ZIP/DOCX archives) against an
external private-string list kept outside the repository and fails closed on
any match or configuration error. Matching ignores case, Unicode normalization
form, full-width and other compatibility forms, and accents, so "José Pérez"
written composed, decomposed, or as "JOSE PEREZ" is caught.

Exit codes:
    0 - Clean: no private-data matches or safety violations found.
    1 - Gate failed: one or more matches or unsafe entries found.
    2 - Configuration/input error (e.g., missing private list or target path).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

PRIVATE_LIST_ENV = "CAREER_INTEL_PRIVATE_STRINGS"
DEFAULT_MIN_RULE_LENGTH = 4
DEFAULT_MAX_ARCHIVE_BYTES = 50 * 1024 * 1024  # 50 MiB total decompressed per archive
DEFAULT_MAX_ARCHIVE_MEMBERS = 5000

DEFAULT_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_tmp",
        ".pytest_cache",
        ".venv",
        "venv",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
    }
)

ARCHIVE_EXTENSIONS = frozenset({".zip", ".docx", ".xlsx", ".pptx", ".careerbundle"})
# Formats whose text is normally compressed or encoded in a way this gate cannot
# read (e.g. PDF Flate streams, gzip/xz/7z payloads). They fail the gate unless
# explicitly allowed, so private text can never pass through them unseen.
OPAQUE_EXTENSIONS = frozenset(
    {".pdf", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".lz", ".lzma"}
)
# XML members of Office files split visible text across formatting runs
# ("Alex</w:t>...<w:t>Rivera"), so they are also scanned with tags removed.
_MARKUP_MEMBER_SUFFIXES = (".xml", ".rels", ".html", ".htm", ".svg")
_TAG_RE = re.compile(r"<[^>]*>")
MAX_NESTED_ARCHIVE_DEPTH = 3
_ZIP_MAGIC = b"PK\x03\x04"

_PHONE_CHARS_RE = re.compile(r"^[\d\s().+-]+$")
_NON_DIGIT_RE = re.compile(r"\D+")
_PHONE_SPAN_RE = re.compile(r"(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}")


class PrivateListError(ValueError):
    """Raised when the external private-string list is missing or invalid."""


@dataclass(frozen=True)
class PrivateRule:
    """One normalized private-data rule loaded from an external list."""

    index: int
    raw: str
    folded: str
    phone_digits: str | None = None


@dataclass(frozen=True)
class ScanFinding:
    """A single gate violation discovered during scanning."""

    location: str
    line: int
    kind: str  # substring | phone | binary_match | markup_text | symlink | archive_error | unscanned_format | read_error
    rule_index: int | None = None
    detail: str = ""
    matched_rule: str | None = None

    def to_dict(self, *, show_match: bool = False) -> dict[str, object]:
        payload: dict[str, object] = {
            "location": self.location,
            "line": self.line,
            "kind": self.kind,
        }
        if self.rule_index is not None:
            payload["rule_index"] = self.rule_index
        if self.detail:
            payload["detail"] = self.detail
        if show_match and self.matched_rule is not None:
            payload["matched_rule"] = self.matched_rule
        return payload

    def format_line(self, *, show_match: bool = False) -> str:
        loc = f"{self.location}:{self.line}" if self.line > 0 else self.location
        parts = [f"kind={self.kind}"]
        if self.rule_index is not None:
            parts.insert(0, f"rule #{self.rule_index}")
        if show_match and self.matched_rule is not None:
            parts.append(f"match={self.matched_rule!r}")
        elif self.rule_index is not None:
            parts.append("redacted")
        if self.detail:
            parts.append(self.detail)
        return f"- {loc} [{', '.join(parts)}]"


@dataclass(frozen=True)
class ScanReport:
    """Summary of a private-data release gate scan."""

    scanned_files: int
    scanned_archive_members: int
    rule_count: int
    findings: tuple[ScanFinding, ...]

    @property
    def passed(self) -> bool:
        return len(self.findings) == 0


def _fold_char(ch: str) -> str:
    """Fold one character: decompose, case-fold, decompose again, then drop combining marks.

    Case-folding before the marks are dropped keeps letters that fold *from* a mark (Greek
    ypogegrammeni folds to iota), and there is no final recomposition, which could join a
    character to its neighbour across the edge of a match (Hangul jamo, some Indic signs).
    """
    decomposed = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", ch).casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


class _FoldTable(dict):
    """str.translate table filled on first sight of each code point, then looked up in C."""

    def __missing__(self, code_point: int) -> str:
        folded = _fold_char(chr(code_point))
        self[code_point] = folded
        return folded


# Grows with the distinct characters seen; bounded by the size of Unicode (~1.1M entries).
_FOLD_TABLE = _FoldTable()
_BULK_FOLD_MIN_CHARS = 4096


def _fold(text: str) -> str:
    """Fold text for matching: case, Unicode form, compatibility forms and accents.

    The same name can be stored composed ("é" as one code point, NFC) or decomposed ("e" plus a
    combining accent, NFD), in full-width or ligature forms, upper-cased, or with its accents
    dropped. Rules and scanned text are folded the same way, character by character, so all of
    these match, and anything a plain case-fold matched still matches.
    """
    if text.isascii():
        return text.lower()
    if len(text) < _BULK_FOLD_MIN_CHARS:
        return text.translate(_FOLD_TABLE)
    # Long text (decoded binary, large files): str.translate is slow over wide strings, so only
    # the runs of characters whose fold differs are rewritten. Same result, several times faster.
    changing = {}
    for ch in set(text):
        folded = _FOLD_TABLE[ord(ch)]
        if folded != ch:
            changing[ch] = folded
    if not changing:
        return text
    runs = re.compile("[" + "".join(re.escape(ch) for ch in sorted(changing)) + "]+")
    return runs.sub(lambda m: "".join(changing[ch] for ch in m.group()), text)


def _normalize_phone_digits(raw: str) -> str | None:
    if not _PHONE_CHARS_RE.match(raw):
        return None
    digits = _NON_DIGIT_RE.sub("", raw)
    if len(digits) == 10:
        return digits
    if len(digits) == 11 and digits.startswith("1"):
        return digits[1:]
    return None


def parse_private_rules(
    lines: Iterable[str],
    *,
    min_length: int = DEFAULT_MIN_RULE_LENGTH,
) -> tuple[PrivateRule, ...]:
    """Parse private rules from lines of text (comments and blank lines skipped)."""
    if min_length < 1:
        raise PrivateListError("min_length must be at least 1.")

    rules: list[PrivateRule] = []
    seen_folded: set[str] = set()
    for line_no, raw_line in enumerate(lines, start=1):
        value = raw_line.strip()
        if not value or value.startswith("#"):
            continue
        if len(value) < min_length:
            raise PrivateListError(
                f"Private-list entry on line {line_no} is shorter than "
                f"minimum length {min_length} (redacted)."
            )
        folded = _fold(value).strip()
        # Pointed Hebrew and similar scripts lose many code points to folding, so the full
        # minimum is not applied again; one folded character would match nearly every file.
        if len(folded) < min(min_length, 2):
            raise PrivateListError(
                f"Private-list entry on line {line_no} is too short once accents and case are "
                "folded (redacted)."
            )
        if folded in seen_folded:
            continue
        seen_folded.add(folded)
        rules.append(
            PrivateRule(
                index=len(rules) + 1,
                raw=value,
                folded=folded,
                # From the folded value, so a full-width duplicate keeps the plain digits.
                phone_digits=_normalize_phone_digits(folded),
            )
        )
    return tuple(rules)


def load_private_rules(
    private_list_path: Path,
    *,
    min_length: int = DEFAULT_MIN_RULE_LENGTH,
) -> tuple[PrivateRule, ...]:
    """Load private rules from an external UTF-8 file."""
    if not private_list_path.exists():
        raise PrivateListError(f"Private-string list not found: {private_list_path}")
    if not private_list_path.is_file():
        raise PrivateListError(f"Private-string list is not a regular file: {private_list_path}")
    try:
        content = private_list_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PrivateListError(f"Could not read private-string list: {exc}") from exc
    return parse_private_rules(content.splitlines(), min_length=min_length)


def _display_location(path: Path, base_root: Path | None) -> str:
    if base_root is not None:
        try:
            return path.relative_to(base_root).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def _scan_text(
    text: str,
    location: str,
    rules: Sequence[PrivateRule],
) -> list[ScanFinding]:
    findings: list[ScanFinding] = []
    phone_rules = [rule for rule in rules if rule.phone_digits is not None]

    for line_no, line in enumerate(text.splitlines(), start=1):
        folded = _fold(line)
        matched_rule_indices: set[int] = set()
        for rule in rules:
            if rule.folded in folded:
                matched_rule_indices.add(rule.index)
                findings.append(
                    ScanFinding(
                        location=location,
                        line=line_no,
                        kind="substring",
                        rule_index=rule.index,
                        matched_rule=rule.raw,
                    )
                )
        if phone_rules:
            candidate_digits: set[str] = set()
            # Both lines: folding turns full-width digits into plain ones, but it also turns "²"
            # or "⅓" into a digit that can join a number and shift its 10-digit window.
            for span in (*_PHONE_SPAN_RE.findall(line), *_PHONE_SPAN_RE.findall(folded)):
                digits = _NON_DIGIT_RE.sub("", span)
                if len(digits) >= 10:
                    candidate_digits.add(digits[-10:])
            if candidate_digits:
                for rule in phone_rules:
                    if (
                        rule.index not in matched_rule_indices
                        and rule.phone_digits in candidate_digits
                    ):
                        findings.append(
                            ScanFinding(
                                location=location,
                                line=line_no,
                                kind="phone",
                                rule_index=rule.index,
                                matched_rule=rule.raw,
                            )
                        )
    return findings


def _scan_binary(
    data: bytes,
    location: str,
    rules: Sequence[PrivateRule],
) -> list[ScanFinding]:
    findings: list[ScanFinding] = []
    # Check folded UTF-8 and both even/odd aligned UTF-16-LE sequences.
    haystacks = (
        _fold(data.decode("utf-8", errors="ignore")),
        _fold(data.decode("utf-16-le", errors="ignore")),
        _fold(data[1:].decode("utf-16-le", errors="ignore")),
    )
    for rule in rules:
        if any(rule.folded in haystack for haystack in haystacks):
            findings.append(
                ScanFinding(
                    location=location,
                    line=0,
                    kind="binary_match",
                    rule_index=rule.index,
                    matched_rule=rule.raw,
                )
            )
    return findings


def _scan_bytes(
    data: bytes,
    location: str,
    rules: Sequence[PrivateRule],
) -> list[ScanFinding]:
    if b"\x00" in data:
        return _scan_binary(data, location, rules)
    text = data.decode("utf-8", errors="replace")
    return _scan_text(text, location, rules)


def _is_archive_candidate(path: Path) -> bool:
    if path.suffix.lower() in ARCHIVE_EXTENSIONS:
        return True
    try:
        return zipfile.is_zipfile(path)
    except OSError:
        return False


def _opaque_finding(location: str) -> ScanFinding:
    return ScanFinding(
        location=location,
        line=0,
        kind="unscanned_format",
        detail=(
            "compressed or encoded format cannot be scanned; convert to text, "
            "scan the inputs it was built from, or pass --allow-unscanned-formats"
        ),
    )


def _scan_markup_text(
    data: bytes,
    location: str,
    rules: Sequence[PrivateRule],
    already_matched: set[int],
) -> list[ScanFinding]:
    """Scan markup with tags removed, so text split across runs is still found."""
    text = data.decode("utf-8", errors="ignore")
    if "<" not in text:
        return []
    stripped = _TAG_RE.sub("", text)
    findings: list[ScanFinding] = []
    for finding in _scan_text(stripped, location, rules):
        if finding.rule_index not in already_matched:
            already_matched.add(finding.rule_index)
            findings.append(
                ScanFinding(
                    location=location,
                    line=0,
                    kind="markup_text",
                    rule_index=finding.rule_index,
                    matched_rule=finding.matched_rule,
                )
            )
    return findings


def _scan_zip_source(
    source: Path | io.BytesIO,
    location: str,
    rules: Sequence[PrivateRule],
    *,
    budget: list[int],
    max_archive_members: int,
    depth: int,
    allow_unscanned_formats: bool,
) -> tuple[list[ScanFinding], int]:
    findings: list[ScanFinding] = []
    members_scanned = 0
    try:
        with zipfile.ZipFile(source, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_archive_members:
                findings.append(
                    ScanFinding(
                        location=location,
                        line=0,
                        kind="archive_error",
                        detail=f"archive exceeds max member limit ({len(infos)} > {max_archive_members})",
                    )
                )
                return findings, members_scanned
            for info in infos:
                if info.is_dir():
                    continue
                member_location = f"{location}!{info.filename}"
                if info.file_size > budget[0]:
                    findings.append(
                        ScanFinding(
                            location=member_location,
                            line=0,
                            kind="archive_error",
                            detail="archive decompressed size exceeds limit",
                        )
                    )
                    return findings, members_scanned
                raw_member = zf.read(info)
                budget[0] -= len(raw_member)
                if budget[0] < 0:
                    findings.append(
                        ScanFinding(
                            location=member_location,
                            line=0,
                            kind="archive_error",
                            detail="archive decompressed size exceeds limit",
                        )
                    )
                    return findings, members_scanned
                members_scanned += 1
                suffix = Path(info.filename).suffix.lower()
                if raw_member.startswith(_ZIP_MAGIC):
                    if depth >= MAX_NESTED_ARCHIVE_DEPTH:
                        findings.append(
                            ScanFinding(
                                location=member_location,
                                line=0,
                                kind="archive_error",
                                detail=f"archives nested deeper than {MAX_NESTED_ARCHIVE_DEPTH} levels",
                            )
                        )
                        continue
                    nested_findings, nested_count = _scan_zip_source(
                        io.BytesIO(raw_member),
                        member_location,
                        rules,
                        budget=budget,
                        max_archive_members=max_archive_members,
                        depth=depth + 1,
                        allow_unscanned_formats=allow_unscanned_formats,
                    )
                    findings.extend(nested_findings)
                    members_scanned += nested_count
                    continue
                if suffix in OPAQUE_EXTENSIONS and not allow_unscanned_formats:
                    findings.append(_opaque_finding(member_location))
                    continue
                member_findings = _scan_bytes(raw_member, member_location, rules)
                findings.extend(member_findings)
                if suffix in _MARKUP_MEMBER_SUFFIXES:
                    matched = {f.rule_index for f in member_findings if f.rule_index}
                    findings.extend(
                        _scan_markup_text(raw_member, member_location, rules, matched)
                    )
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
        findings.append(
            ScanFinding(
                location=location,
                line=0,
                kind="archive_error",
                detail=f"unreadable archive: {exc}",
            )
        )
    return findings, members_scanned


def _scan_archive(
    path: Path,
    location: str,
    rules: Sequence[PrivateRule],
    *,
    max_archive_bytes: int,
    max_archive_members: int,
    allow_unscanned_formats: bool = False,
) -> tuple[list[ScanFinding], int]:
    return _scan_zip_source(
        path,
        location,
        rules,
        budget=[max_archive_bytes],
        max_archive_members=max_archive_members,
        depth=1,
        allow_unscanned_formats=allow_unscanned_formats,
    )


def scan_targets(
    targets: Sequence[Path],
    rules: Sequence[PrivateRule],
    *,
    excluded_dirs: Iterable[str] = DEFAULT_EXCLUDED_DIRS,
    scan_archives: bool = True,
    ignore_symlinks: bool = False,
    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
    max_archive_members: int = DEFAULT_MAX_ARCHIVE_MEMBERS,
    allow_unscanned_formats: bool = False,
) -> ScanReport:
    """Scan all target files and directories against private rules."""
    if not targets:
        raise ValueError("At least one target path is required.")

    excluded = set(excluded_dirs)
    findings: list[ScanFinding] = []
    scanned_files = 0
    scanned_archive_members = 0

    def _handle_file(file_path: Path, base_root: Path | None) -> None:
        nonlocal scanned_files, scanned_archive_members
        loc = _display_location(file_path, base_root)
        if file_path.is_symlink():
            if not ignore_symlinks:
                findings.append(
                    ScanFinding(
                        location=loc,
                        line=0,
                        kind="symlink",
                        detail="symlinks are not permitted in public release inputs",
                    )
                )
            return

        scanned_files += 1
        if (
            file_path.suffix.lower() in OPAQUE_EXTENSIONS
            and not allow_unscanned_formats
        ):
            findings.append(_opaque_finding(loc))
            return
        if scan_archives and _is_archive_candidate(file_path):
            arch_findings, member_count = _scan_archive(
                file_path,
                loc,
                rules,
                max_archive_bytes=max_archive_bytes,
                max_archive_members=max_archive_members,
                allow_unscanned_formats=allow_unscanned_formats,
            )
            findings.extend(arch_findings)
            scanned_archive_members += member_count
            return

        try:
            raw = file_path.read_bytes()
        except OSError as exc:
            findings.append(
                ScanFinding(
                    location=loc,
                    line=0,
                    kind="read_error",
                    detail=f"could not read file: {exc}",
                )
            )
            return

        findings.extend(_scan_bytes(raw, loc, rules))

    for target in targets:
        if not target.exists() and not target.is_symlink():
            raise FileNotFoundError(f"Scan target does not exist: {target}")
        if target.is_symlink():
            if not ignore_symlinks:
                findings.append(
                    ScanFinding(
                        location=target.as_posix(),
                        line=0,
                        kind="symlink",
                        detail="symlinks are not permitted in public release inputs",
                    )
                )
            continue
        if target.is_file():
            _handle_file(target, target.parent)
            continue
        if target.is_dir():
            for root_str, dirnames, filenames in os.walk(target, followlinks=False):
                root_path = Path(root_str)
                kept_dirs: list[str] = []
                for dirname in sorted(dirnames):
                    if dirname in excluded:
                        continue
                    candidate_dir = root_path / dirname
                    if candidate_dir.is_symlink():
                        if not ignore_symlinks:
                            findings.append(
                                ScanFinding(
                                    location=_display_location(candidate_dir, target),
                                    line=0,
                                    kind="symlink",
                                    detail="symlinks are not permitted in public release inputs",
                                )
                            )
                        continue
                    kept_dirs.append(dirname)
                dirnames[:] = kept_dirs

                for filename in sorted(filenames):
                    _handle_file(root_path / filename, target)

    return ScanReport(
        scanned_files=scanned_files,
        scanned_archive_members=scanned_archive_members,
        rule_count=len(rules),
        findings=tuple(findings),
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_public_safe",
        description=(
            "Fail-closed private-data release gate. Scans release inputs against "
            "an external private-string list."
        ),
    )
    parser.add_argument(
        "targets",
        nargs="+",
        help="File(s) or directory(ies) to scan.",
    )
    parser.add_argument(
        "--private-list",
        type=Path,
        default=None,
        help=(
            f"Path to an external UTF-8 file of private strings (one per line). "
            f"Defaults to ${PRIVATE_LIST_ENV}."
        ),
    )
    parser.add_argument(
        "--allow-empty-private-list",
        action="store_true",
        help="Allow running without a private list (for explicit dry-runs only; fails closed by default).",
    )
    parser.add_argument(
        "--min-length",
        type=int,
        default=DEFAULT_MIN_RULE_LENGTH,
        help=f"Minimum character length for private-list rules (default: {DEFAULT_MIN_RULE_LENGTH}).",
    )
    parser.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        help="Additional directory basename to skip while walking directories (repeatable).",
    )
    parser.add_argument(
        "--no-archives",
        action="store_true",
        help="Do not inspect ZIP/DOCX/bundle archives.",
    )
    parser.add_argument(
        "--allow-unscanned-formats",
        action="store_true",
        help=(
            "Do not fail on formats the gate cannot read (PDF, gzip, xz, 7z, ...). "
            "Use only after scanning the inputs those files were built from."
        ),
    )
    parser.add_argument(
        "--ignore-symlinks",
        action="store_true",
        help="Ignore symlinks instead of flagging them as violations.",
    )
    parser.add_argument(
        "--show-match",
        action="store_true",
        help="Include matched private rule text in output (off by default to protect logs).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit machine-readable JSON output.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    private_list_path: Path | None = args.private_list
    if private_list_path is None:
        env_val = os.environ.get(PRIVATE_LIST_ENV, "").strip()
        if env_val:
            private_list_path = Path(env_val)

    rules: tuple[PrivateRule, ...] = ()
    if private_list_path is None:
        if not args.allow_empty_private_list:
            sys.stderr.write(
                f"ERROR: No private-string list configured. Pass --private-list <path> "
                f"or set {PRIVATE_LIST_ENV} (fail-closed).\n"
            )
            return 2
    else:
        try:
            rules = load_private_rules(private_list_path, min_length=args.min_length)
        except PrivateListError as exc:
            sys.stderr.write(f"ERROR: {exc}\n")
            return 2
        if not rules and not args.allow_empty_private_list:
            sys.stderr.write(
                "ERROR: Private-string list contains zero active entries (fail-closed).\n"
            )
            return 2

    target_paths = [Path(t) for t in args.targets]
    excluded = set(DEFAULT_EXCLUDED_DIRS) | set(args.exclude_dir)

    try:
        report = scan_targets(
            target_paths,
            rules,
            excluded_dirs=excluded,
            scan_archives=not args.no_archives,
            ignore_symlinks=args.ignore_symlinks,
            allow_unscanned_formats=args.allow_unscanned_formats,
        )
    except (FileNotFoundError, ValueError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2

    if args.json_output:
        payload = {
            "passed": report.passed,
            "scanned_files": report.scanned_files,
            "scanned_archive_members": report.scanned_archive_members,
            "rule_count": report.rule_count,
            "finding_count": len(report.findings),
            "findings": [f.to_dict(show_match=args.show_match) for f in report.findings],
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    elif report.passed:
        sys.stdout.write(
            f"PASS: 0 violations across {report.scanned_files} file(s) "
            f"({report.scanned_archive_members} archive member(s), "
            f"{report.rule_count} rule(s)).\n"
        )
    else:
        sys.stdout.write(
            f"FAIL: {len(report.findings)} private-data gate violation(s) found "
            f"across {report.scanned_files} file(s):\n"
        )
        for finding in report.findings:
            sys.stdout.write(finding.format_line(show_match=args.show_match) + "\n")

    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
