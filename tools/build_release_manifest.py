"""Cross-platform desktop release manifest, SHA-256 checksums, and download cards (Slice E6.4).

Generates deterministic ``release_manifest.json``, ``SHA256SUMS.txt``, and
``download_cards.json`` for Windows, macOS, and Linux desktop release
artifacts, and verifies existing artifacts against a published manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unicodedata
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlparse

RELEASE_MANIFEST_SCHEMA_VERSION = "1"
VALID_PLATFORMS = frozenset({"windows", "macos", "linux"})
VALID_ARCHES = frozenset({"x64", "x86", "arm64", "universal"})
OUTPUT_FILENAMES = frozenset({"release_manifest.json", "SHA256SUMS.txt", "download_cards.json"})
_ARM64_RE = re.compile(r"(?<![a-z0-9])(?:arm64|aarch64)(?![a-z0-9])")
_UNIVERSAL_RE = re.compile(r"(?<![a-z0-9])universal2?(?![a-z0-9])")
_X64_RE = re.compile(r"(?<![a-z0-9])(?:x64|x86[_-]64|amd64|win64)(?![a-z0-9])")
# "win32" is a platform tag ("win32-x64", "win32-ia32"), not an architecture.
_X86_RE = re.compile(r"(?<![a-z0-9])(?:x86|i[3-6]86|ia32)(?![a-z0-9])")
PRIVATE_LIST_ENV = "CAREER_INTEL_PRIVATE_STRINGS"
# Release bundles are far larger than the gate's 50 MiB default; still bounded.
RELEASE_MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
RELEASE_MAX_ARCHIVE_MEMBERS = 100_000
# ZIP members the gate can only see as raw bytes (compressed or encoded payloads).
UNREADABLE_MEMBER_SUFFIXES: tuple[str, ...] = (
    ".exe", ".msi", ".dmg", ".pkg", ".appimage", ".pyz", ".bin",
)
MAX_NESTED_LISTING_DEPTH = 4
# Per-member cap: larger members are refused, so neither the listing nor the gate holds
# an unbounded member in memory.
MAX_MEMBER_BYTES = 256 * 1024 * 1024
_PROBE_CHUNK_BYTES = 1024 * 1024
_ZIP_MAGIC = b"PK" + bytes([3, 4])
_ZIP_END_MAGIC = b"PK" + bytes([5, 6])
# PyInstaller's CArchive cookie, appended to every frozen executable.
_PYINSTALLER_COOKIE = b"MEI" + bytes([0x0C, 0x0B, 0x0A, 0x0B, 0x0E])
_EXECUTABLE_MAGICS: tuple[bytes, ...] = (
    b"MZ",  # Windows PE
    bytes([0x7F]) + b"ELF",  # Linux ELF
    bytes.fromhex("feedface"), bytes.fromhex("cefaedfe"),  # Mach-O 32-bit
    bytes.fromhex("feedfacf"), bytes.fromhex("cffaedfe"),  # Mach-O 64-bit
    bytes.fromhex("cafebabe"), bytes.fromhex("bebafeca"),  # Mach-O universal
)
# Shared libraries are ordinary in app bundles; they count only with the cookie.
_LIBRARY_NAME_RE = re.compile(r"\.(?:dll|pyd|dylib|so(?:\.\d+)*)$")
_ZERO_WIDTH_CHARS = frozenset(chr(c) for c in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD))
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_PLATFORM_WORDS = {
    "windows": "windows",
    "win": "windows",
    "win32": "windows",
    "win64": "windows",
    "macos": "macos",
    "mac": "macos",
    "darwin": "macos",
    "osx": "macos",
    "linux": "linux",
}
_VERSION_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:-[A-Za-z0-9._-]+)?$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,160}$")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_PLATFORM_LABELS = {
    "windows": "Windows (10/11)",
    "macos": "macOS (13+)",
    "linux": "Linux",
}
_EXT_TO_PLATFORM_FORMAT: tuple[tuple[str, str, str], ...] = (
    (".appimage", "linux", "AppImage"),
    (".tar.gz", "linux", "tar.gz"),
    (".dmg", "macos", "DMG"),
    (".pkg", "macos", "PKG"),
    (".exe", "windows", "Installer (.exe)"),
    (".msi", "windows", "Installer (.msi)"),
)


class ReleaseManifestError(ValueError):
    """Raised when a release artifact, version, URL, or checksum fails validation."""


@dataclass(frozen=True)
class ReleaseArtifact:
    """One verifiable desktop release artifact."""

    filename: str
    platform: str
    arch: str
    package_format: str
    size_bytes: int
    sha256: str
    signed: bool = False
    notarized: bool = False
    download_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "platform": self.platform,
            "arch": self.arch,
            "package_format": self.package_format,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "signed": self.signed,
            "notarized": self.notarized,
            "download_url": self.download_url,
        }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _infer_arch(lower: str) -> str:
    """Return the one architecture a lower-cased filename names (x64 when it names none)."""
    found: set[str] = set()
    if _ARM64_RE.search(lower):
        found.add("arm64")
    if _UNIVERSAL_RE.search(lower):
        found.add("universal")
    if _X64_RE.search(lower):
        found.add("x64")
    # Remove x86_64 / x86-64 first so they are not also read as 32-bit x86.
    if _X86_RE.search(_X64_RE.sub(" ", lower)):
        found.add("x86")
    if len(found) > 1:
        raise ReleaseManifestError(
            f"Filename names more than one architecture ({', '.join(sorted(found))}): {lower!r}"
        )
    return found.pop() if found else "x64"


def _platform_words(lower: str) -> set[str]:
    tokens = set(_TOKEN_SPLIT_RE.split(lower))
    return {platform for word, platform in _PLATFORM_WORDS.items() if word in tokens}


def infer_platform_and_format(filename: str) -> tuple[str, str, str]:
    """Infer (platform, arch, package_format) deterministically from filename.

    ZIP files must name their platform (``windows``/``win``, ``macos``/``mac``/
    ``darwin``/``osx``, or ``linux``): an unlabelled ZIP is refused rather than
    published as a Windows build. A platform word that contradicts the extension
    (``...-linux.exe``) is refused too.
    """
    lower = filename.lower()
    arch = _infer_arch(lower)
    named = _platform_words(lower)
    if len(named) > 1:
        raise ReleaseManifestError(
            f"Filename names more than one platform ({', '.join(sorted(named))}): {filename!r}"
        )
    for ext, platform, fmt in _EXT_TO_PLATFORM_FORMAT:
        if lower.endswith(ext):
            if named and named != {platform}:
                raise ReleaseManifestError(
                    f"Filename {filename!r} names {named.pop()} but {ext} is a {platform} format."
                )
            return platform, arch, fmt
    if lower.endswith(".zip"):
        if not named:
            raise ReleaseManifestError(
                f"ZIP artifact {filename!r} must name its platform "
                "(windows/win, macos/mac/darwin/osx, or linux)."
            )
        platform = named.pop()
        fmt = {"macos": "ZIP (.app)", "linux": "ZIP", "windows": "Portable ZIP"}[platform]
        return platform, arch, fmt
    raise ReleaseManifestError(
        f"Cannot infer target platform from filename {filename!r}; use .zip, .exe, .msi, .dmg, .pkg, .AppImage, or .tar.gz."
    )


def _validate_release_version(version: str) -> str:
    cleaned = str(version or "").strip()
    if not _VERSION_RE.match(cleaned):
        raise ReleaseManifestError(
            f"Invalid semantic release version {version!r} (expected e.g. '0.1.0' or 'v1.0.0')."
        )
    return cleaned


def _validate_base_url(base_url: str) -> str:
    cleaned = str(base_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ReleaseManifestError(f"Release base_url must use https://, got {base_url!r}.")
    return cleaned


def _validate_artifact_path(path: Path) -> None:
    if path.is_symlink():
        raise ReleaseManifestError(f"Refusing symlinked release artifact: {path}")
    if not path.is_file():
        raise ReleaseManifestError(f"Release artifact not found: {path}")
    name = path.name
    if not _SAFE_FILENAME_RE.match(name) or path.stem.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise ReleaseManifestError(f"Unsafe release artifact filename: {name!r}")


def build_release_manifest(
    *,
    version: str,
    artifacts: Sequence[Path],
    base_url: str = "",
    signed_filenames: Sequence[str] = (),
    notarized_filenames: Sequence[str] = (),
    generated_at: str = "",
    private_list: Path | None = None,
    allow_unscanned: Sequence[str] = (),
    no_private_scan: bool = False,
) -> dict[str, Any]:
    """Build a deterministic release manifest across Windows, macOS, and Linux files.

    The private-data scan is mandatory: pass ``private_list`` (or set
    ``CAREER_INTEL_PRIVATE_STRINGS``), or ``no_private_scan=True`` for a dry run.
    ``tools/check_public_safe.py`` reads ZIP members; installers and ``.tar.gz``
    files cannot be read, so each must be named in ``allow_unscanned`` after the
    build inputs it was made from have been scanned. The manifest records whether
    the scan ran (never the private strings themselves).
    """
    ver = _validate_release_version(version)
    url_prefix = _validate_base_url(base_url)
    signed_set = _plain_names(signed_filenames, "--signed")
    notarized_set = _plain_names(notarized_filenames, "--notarized")

    if not artifacts:
        raise ReleaseManifestError("At least one release artifact file is required.")

    records: list[ReleaseArtifact] = []
    seen_names: set[str] = set()
    for raw_path in artifacts:
        path = Path(raw_path)
        _validate_artifact_path(path)
        folded_name = path.name.casefold()
        if folded_name in seen_names:
            raise ReleaseManifestError(f"Duplicate artifact filename: {path.name}")
        seen_names.add(folded_name)
        platform, arch, fmt = infer_platform_and_format(path.name)
        records.append(
            ReleaseArtifact(
                filename=path.name,
                platform=platform,
                arch=arch,
                package_format=fmt,
                size_bytes=path.stat().st_size,
                sha256=sha256_file(path),
                signed=path.name in signed_set,
                notarized=path.name in notarized_set,
                download_url=f"{url_prefix}/{path.name}" if url_prefix else "",
            )
        )

    artifact_names = {r.filename for r in records}
    unknown = sorted((signed_set | notarized_set) - artifact_names)
    if unknown:
        raise ReleaseManifestError(
            f"--signed/--notarized name file(s) that are not release artifacts: {', '.join(unknown)}"
        )
    not_mac = sorted(r.filename for r in records if r.notarized and r.platform != "macos")
    if not_mac:
        raise ReleaseManifestError(f"Only macOS artifacts can be notarized: {', '.join(not_mac)}")

    private_scan = _run_private_scan(
        [Path(p) for p in artifacts],
        private_list=private_list,
        allow_unscanned=allow_unscanned,
        no_private_scan=no_private_scan,
    )

    records.sort(key=lambda r: (r.platform, r.arch, r.filename.casefold()))
    platforms_present = sorted({r.platform for r in records})

    return {
        "schema_version": RELEASE_MANIFEST_SCHEMA_VERSION,
        "version": ver,
        "generated_at": generated_at or "1970-01-01T00:00:00Z",
        "platforms": platforms_present,
        "artifact_count": len(records),
        "private_scan": private_scan,
        "artifacts": [r.to_dict() for r in records],
    }


def _plain_names(values: Sequence[str], option: str) -> set[str]:
    """Return artifact file names given to an option, refusing paths and empty names."""
    names: set[str] = set()
    for raw in values:
        name = str(raw).strip()
        if not name or "/" in name or "\\" in name:
            raise ReleaseManifestError(
                f"{option} takes a bare artifact file name, not a path or empty value: {raw!r}"
            )
        names.add(name)
    return names


def _normalize_member_name(name: str) -> str:
    """Fold a ZIP member name the way Windows/macOS would see it before extension checks."""
    folded = unicodedata.normalize("NFKC", name)
    folded = "".join(ch for ch in folded if ch not in _ZERO_WIDTH_CHARS)
    if folded.lower().endswith("::$data"):
        folded = folded[: -len("::$data")]
    parts = [part.rstrip(" .") for part in folded.split("/")]
    return "/".join(parts).lower()


@dataclass
class _MemberProbe:
    head: bytes = b""
    has_cookie: bool = False
    has_zip_end: bool = False
    too_large: bool = False


def _probe_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> _MemberProbe:
    """Stream one member in bounded chunks: header, PyInstaller cookie, embedded ZIP end."""
    probe = _MemberProbe()
    if info.file_size > MAX_MEMBER_BYTES:
        probe.too_large = True
        return probe
    tail = b""
    total = 0
    keep = max(len(_PYINSTALLER_COOKIE), len(_ZIP_END_MAGIC)) - 1
    with zf.open(info) as handle:
        while True:
            chunk = handle.read(_PROBE_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_MEMBER_BYTES:  # the header's size can lie
                probe.too_large = True
                return probe
            if len(probe.head) < 4:
                probe.head = (probe.head + chunk)[:4]
            window = tail + chunk
            if _PYINSTALLER_COOKIE in window:
                probe.has_cookie = True
            if _ZIP_END_MAGIC in window:
                probe.has_zip_end = True
            tail = window[-keep:]
    return probe


def _content_unreadable(normalized: str, probe: _MemberProbe) -> bool:
    if probe.has_cookie:
        return True  # PyInstaller archive (compressed Python code and data)
    is_zip = probe.head == _ZIP_MAGIC
    if probe.has_zip_end and not is_zip:
        return True  # ZIP data hidden behind a prefix; the gate only opens PK-led members
    if probe.head.startswith(_EXECUTABLE_MAGICS):
        return not _LIBRARY_NAME_RE.search(normalized.rsplit("/", 1)[-1])
    return False


def _list_zip_problems(
    source: Path | io.BytesIO, location: str, depth: int = 0
) -> tuple[list[str], list[str]]:
    """Return (unreadable, oversized) members of a ZIP, nested ZIPs included.

    Unreadable: installers, app images, zipapps and opaque blobs by (normalized) name;
    programs by content (PE/ELF/Mach-O header, or a PyInstaller archive cookie);
    prefixed embedded ZIPs; and directory entries that carry data. The gate would only
    see their compressed bytes. Shared libraries count only when they hold the cookie.
    Oversized members (over ``MAX_MEMBER_BYTES``) are refused even when acknowledged.
    """
    unreadable: list[str] = []
    oversized: list[str] = []
    try:
        with zipfile.ZipFile(source, "r") as zf:
            for info in zf.infolist():
                member = f"{location}!{info.filename}"
                if info.is_dir():
                    if info.file_size or info.compress_size:
                        unreadable.append(member)
                    continue
                normalized = _normalize_member_name(info.filename)
                probe = _probe_member(zf, info)
                if probe.too_large:
                    oversized.append(member)
                    continue
                if normalized.endswith(UNREADABLE_MEMBER_SUFFIXES) or _content_unreadable(
                    normalized, probe
                ):
                    unreadable.append(member)
                    continue
                if probe.head == _ZIP_MAGIC and depth + 1 < MAX_NESTED_LISTING_DEPTH:
                    nested = io.BytesIO(zf.read(info))
                    more_unreadable, more_oversized = _list_zip_problems(
                        nested, member, depth + 1
                    )
                    unreadable.extend(more_unreadable)
                    oversized.extend(more_oversized)
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, NotImplementedError, EOFError):
        pass  # the gate reports unreadable archives itself
    return unreadable, oversized


def _run_private_scan(
    artifacts: Sequence[Path],
    *,
    private_list: Path | None,
    allow_unscanned: Sequence[str],
    no_private_scan: bool,
) -> dict[str, Any]:
    """Run the mandatory artifact scan and return the manifest's ``private_scan`` record."""
    allow_set = _plain_names(allow_unscanned, "--allow-unscanned")
    names = {Path(p).name for p in artifacts}

    if no_private_scan:
        if private_list is not None or allow_set:
            raise ReleaseManifestError(
                "--no-private-scan cannot be combined with --private-list or --allow-unscanned."
            )
        return {"ran": False, "result": "skipped", "unscanned_allowed": []}

    if private_list is None:
        env_val = os.environ.get(PRIVATE_LIST_ENV, "").strip()
        if env_val:
            private_list = Path(env_val)
    if private_list is None:
        if allow_set:
            raise ReleaseManifestError("--allow-unscanned requires a private list.")
        raise ReleaseManifestError(
            f"A private-data scan is required: pass --private-list or set {PRIVATE_LIST_ENV} "
            "(use --no-private-scan only for dry runs)."
        )

    unknown = sorted(allow_set - names)
    if unknown:
        raise ReleaseManifestError(
            f"--allow-unscanned names file(s) that are not release artifacts: {', '.join(unknown)}"
        )

    zip_problems: dict[str, tuple[list[str], list[str]]] = {}
    try:
        for raw in artifacts:
            path = Path(raw)
            if path.name.lower().endswith(".zip"):
                zip_problems[path.name] = _list_zip_problems(path, path.name)
    except MemoryError as exc:
        raise ReleaseManifestError("Out of memory while listing ZIP members.") from exc
    oversized = [m for _, big in zip_problems.values() for m in big]

    unreadable: list[str] = []
    for raw in artifacts:
        path = Path(raw)
        if path.name in allow_set:
            continue
        if not path.name.lower().endswith(".zip"):
            unreadable.append(path.name)
        else:
            unreadable.extend(zip_problems[path.name][0])
    if oversized:
        shown = ", ".join(oversized[:20]) + (" ..." if len(oversized) > 20 else "")
        raise ReleaseManifestError(
            f"ZIP member(s) exceed the {MAX_MEMBER_BYTES // (1024 * 1024)} MiB per-member "
            f"scan limit: {shown}."
        )
    if unreadable:
        shown = ", ".join(unreadable[:20]) + (" ..." if len(unreadable) > 20 else "")
        raise ReleaseManifestError(
            f"The private-data gate cannot read inside: {shown}. Scan the build inputs they "
            "were made from, then acknowledge each artifact with --allow-unscanned FILENAME."
        )

    strict = [Path(p) for p in artifacts if Path(p).name not in allow_set]
    lenient = [Path(p) for p in artifacts if Path(p).name in allow_set]
    if strict:
        scan_artifacts_for_private_data(strict, Path(private_list))
    if lenient:
        scan_artifacts_for_private_data(lenient, Path(private_list), allow_unscanned_formats=True)
    return {"ran": True, "result": "passed", "unscanned_allowed": sorted(allow_set)}


def render_sha256sums(manifest: dict[str, Any]) -> str:
    """Render standard ``SHA256SUMS.txt`` lines sorted by filename."""
    rows = sorted(manifest.get("artifacts", ()), key=lambda a: str(a["filename"]).casefold())
    return "".join(f"{row['sha256']}  {row['filename']}\n" for row in rows)


def _card_label(platform: str, items: Sequence[dict[str, Any]]) -> str:
    """Card label; Linux names the architectures and formats actually shipped."""
    label = _PLATFORM_LABELS[platform]
    if platform != "linux" or not items:
        return label
    kinds = sorted({f"{item['arch']} {item['package_format']}" for item in items})
    return f"{label} ({', '.join(kinds)})"


def build_download_cards_payload(manifest: dict[str, Any]) -> dict[str, Any]:
    """Build showcase-ready download card metadata grouped by platform."""
    cards: list[dict[str, Any]] = []
    for platform in ("windows", "macos", "linux"):
        items = [a for a in manifest.get("artifacts", ()) if a["platform"] == platform]
        cards.append(
            {
                "platform": platform,
                "label": _card_label(platform, items),
                "available": bool(items),
                "artifacts": [
                    {
                        "filename": item["filename"],
                        "arch": item["arch"],
                        "package_format": item["package_format"],
                        "size_mb": round(item["size_bytes"] / (1024 * 1024), 2),
                        "sha256": item["sha256"],
                        "signed": item["signed"],
                        "notarized": item["notarized"],
                        "download_url": item["download_url"],
                    }
                    for item in items
                ],
            }
        )
    return {
        "schema_version": RELEASE_MANIFEST_SCHEMA_VERSION,
        "version": manifest["version"],
        "cards": cards,
    }


def _load_gate(gate_script: Path | None = None) -> ModuleType:
    gate = gate_script or (Path(__file__).resolve().parent / "check_public_safe.py")
    if not gate.is_file():
        raise ReleaseManifestError(f"Missing E0.3 gate script: {gate}")
    name = "_career_intel_release_gate"
    spec = importlib.util.spec_from_file_location(name, gate)
    if spec is None or spec.loader is None:
        raise ReleaseManifestError(f"Cannot load E0.3 gate script: {gate}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def scan_artifacts_for_private_data(
    artifacts: Sequence[Path],
    private_list: Path,
    *,
    allow_unscanned_formats: bool = False,
    gate_script: Path | None = None,
) -> None:
    """Scan release artifacts in-process with the E0.3 gate's own scan functions.

    Uses release-sized archive limits (``RELEASE_MAX_ARCHIVE_BYTES`` decompressed and
    ``RELEASE_MAX_ARCHIVE_MEMBERS`` per archive) instead of the gate's 50 MiB default,
    which real app bundles exceed. ``allow_unscanned_formats`` tolerates members the
    gate cannot read; callers pass it only for artifacts acknowledged one by one.
    Errors never echo the private strings or the private-list path.
    """
    gate = _load_gate(gate_script)
    try:
        rules = gate.load_private_rules(Path(private_list))
    except gate.PrivateListError as exc:
        raise ReleaseManifestError(
            "The private-string list could not be loaded (path and contents not shown)."
        ) from exc
    if not rules:
        raise ReleaseManifestError("The private-string list has no active entries (fail-closed).")
    try:
        report = gate.scan_targets(
            [Path(p) for p in artifacts],
            rules,
            max_archive_bytes=RELEASE_MAX_ARCHIVE_BYTES,
            max_archive_members=RELEASE_MAX_ARCHIVE_MEMBERS,
            allow_unscanned_formats=allow_unscanned_formats,
        )
    except MemoryError as exc:
        raise ReleaseManifestError("Out of memory while scanning release artifacts.") from exc
    if not report.passed:
        detail = "\n".join(f.format_line(show_match=False) for f in report.findings)
        raise ReleaseManifestError(
            f"E0.3 private-data release gate FAILED for release artifacts.\n{detail}"
        )


def _entry_field(entry: Any, index: int, key: str) -> Any:
    if not isinstance(entry, dict):
        raise ReleaseManifestError(f"Manifest artifact entry #{index} is not an object.")
    if key not in entry:
        raise ReleaseManifestError(f"Manifest artifact entry #{index} is missing {key!r}.")
    return entry[key]


def verify_release_manifest(
    manifest: dict[str, Any], artifacts_dir: Path, *, allow_dry_run: bool = False
) -> tuple[str, ...]:
    """Verify ``artifacts_dir`` holds exactly the manifest's artifacts, matching size + SHA-256.

    The folder (minus the generated release outputs) must contain no file the manifest
    does not list, ``artifact_count`` must match, and names must be unique ignoring case.
    """
    scan = manifest.get("private_scan")
    scan_passed = isinstance(scan, dict) and scan.get("ran") is True and scan.get("result") == "passed"
    if not scan_passed and not allow_dry_run:
        raise ReleaseManifestError(
            "Manifest does not record a passed private-data scan (private_scan.ran/result); "
            "pass --allow-dry-run only to check a dry-run build."
        )
    base_dir = Path(artifacts_dir)
    if base_dir.is_symlink() or not base_dir.is_dir():
        raise ReleaseManifestError(f"Artifacts directory is missing or symlinked: {base_dir}")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ReleaseManifestError("Release manifest contains no artifacts to verify.")
    count = manifest.get("artifact_count")
    if not isinstance(count, int) or isinstance(count, bool) or count != len(artifacts):
        raise ReleaseManifestError(
            f"Manifest artifact_count {count!r} does not match its {len(artifacts)} artifact entries."
        )

    expected: dict[str, tuple[str, int, str]] = {}
    for index, entry in enumerate(artifacts, start=1):
        filename = str(_entry_field(entry, index, "filename"))
        raw_size = _entry_field(entry, index, "size_bytes")
        sha = str(_entry_field(entry, index, "sha256")).lower()
        if not _SAFE_FILENAME_RE.match(filename) or filename in OUTPUT_FILENAMES:
            raise ReleaseManifestError(f"Unsafe filename in manifest: {filename!r}")
        if not isinstance(raw_size, int) or isinstance(raw_size, bool) or raw_size < 0:
            raise ReleaseManifestError(
                f"Manifest artifact entry #{index} has an invalid size_bytes: {raw_size!r}"
            )
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ReleaseManifestError(
                f"Manifest artifact entry #{index} has an invalid sha256 value."
            )
        folded = filename.casefold()
        if folded in expected:
            raise ReleaseManifestError(f"Duplicate artifact filename in manifest: {filename}")
        expected[folded] = (filename, raw_size, sha)

    present = {
        child.name for child in base_dir.iterdir() if child.name not in OUTPUT_FILENAMES
    }
    listed = {name for name, _, _ in expected.values()}
    extra = sorted(present - listed)
    if extra:
        raise ReleaseManifestError(
            f"Artifacts directory holds file(s) not in the manifest: {', '.join(extra)}"
        )
    missing = sorted(listed - present)
    if missing:
        raise ReleaseManifestError(f"Release artifact(s) missing: {', '.join(missing)}")

    verified: list[str] = []
    for filename, size, sha in expected.values():
        path = base_dir / filename
        _validate_artifact_path(path)
        actual_size = path.stat().st_size
        if actual_size != size:
            raise ReleaseManifestError(
                f"Size mismatch for {filename}: expected {size}, got {actual_size}."
            )
        actual_hash = sha256_file(path)
        if actual_hash != sha:
            raise ReleaseManifestError(
                f"SHA-256 mismatch for {filename}: expected {sha}, got {actual_hash}."
            )
        verified.append(filename)
    return tuple(verified)


def verify_release_outputs(output_dir: Path, manifest: dict[str, Any]) -> None:
    """Require SHA256SUMS.txt and download_cards.json beside the manifest, matching it."""
    out = Path(output_dir)
    sums_path = out / "SHA256SUMS.txt"
    cards_path = out / "download_cards.json"
    for path in (sums_path, cards_path):
        if path.is_symlink() or not path.is_file():
            raise ReleaseManifestError(f"Required release output missing: {path}")
    sums = sums_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if sums != render_sha256sums(manifest):
        raise ReleaseManifestError(f"{sums_path.name} does not agree with the manifest.")
    try:
        cards = json.loads(cards_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ReleaseManifestError(f"Cannot parse {cards_path.name}: {exc}") from exc
    if cards != build_download_cards_payload(manifest):
        raise ReleaseManifestError(f"{cards_path.name} does not agree with the manifest.")


def _atomic_write_text(path: Path, text: str) -> None:
    if path.is_symlink():
        raise ReleaseManifestError(f"Refusing to overwrite symlink: {path}")
    if path.parent.exists() and path.parent.is_symlink():
        raise ReleaseManifestError(f"Refusing to write beneath symlinked directory: {path.parent}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".rel_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def write_release_outputs(
    output_dir: Path,
    manifest: dict[str, Any],
) -> tuple[Path, Path, Path]:
    """Atomically write release_manifest.json, SHA256SUMS.txt, and download_cards.json."""
    out = Path(output_dir)
    manifest_path = out / "release_manifest.json"
    sums_path = out / "SHA256SUMS.txt"
    cards_path = out / "download_cards.json"

    _atomic_write_text(manifest_path, json.dumps(manifest, indent=2) + "\n")
    _atomic_write_text(sums_path, render_sha256sums(manifest))
    _atomic_write_text(
        cards_path, json.dumps(build_download_cards_payload(manifest), indent=2) + "\n"
    )
    return manifest_path, sums_path, cards_path


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate and verify cross-platform release manifests."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="Write release_manifest.json, SHA256SUMS.txt, download_cards.json")
    build.add_argument("--version", required=True, help="Release version (e.g. v0.1.0)")
    build.add_argument("--output-dir", required=True, help="Directory to write manifest outputs")
    build.add_argument("--base-url", default="", help="Optional HTTPS base URL for download links")
    build.add_argument(
        "--signed",
        action="append",
        default=[],
        metavar="FILENAME",
        help="Artifact file name that is code-signed (repeatable).",
    )
    build.add_argument(
        "--notarized",
        action="append",
        default=[],
        metavar="FILENAME",
        help="macOS artifact file name that is notarized and stapled (repeatable).",
    )
    build.add_argument(
        "--private-list",
        type=Path,
        default=None,
        help=(
            "External private-string list (or set CAREER_INTEL_PRIVATE_STRINGS); every "
            "artifact is scanned with tools/check_public_safe.py first. Required."
        ),
    )
    build.add_argument(
        "--allow-unscanned",
        action="append",
        default=[],
        metavar="FILENAME",
        help=(
            "Acknowledge one artifact the gate cannot fully read (installer, .tar.gz, or a "
            "ZIP holding unreadable members) after scanning its build inputs (repeatable)."
        ),
    )
    build.add_argument(
        "--no-private-scan",
        action="store_true",
        help="Dry run only: skip the private-data scan (recorded in the manifest).",
    )
    build.add_argument("artifacts", nargs="+", help="Artifact files to include")

    verify = sub.add_parser("verify", help="Verify a folder of artifacts against a manifest")
    verify.add_argument("--manifest", required=True, type=Path, help="Path to release_manifest.json")
    verify.add_argument(
        "--artifacts-dir",
        type=Path,
        default=None,
        help="Folder holding the artifacts (default: the manifest's folder)",
    )
    verify.add_argument(
        "--allow-dry-run",
        action="store_true",
        help="Accept a manifest built with --no-private-scan (not for publishing).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    # Older invocations had no subcommand; treat them as "build".
    if args_list and args_list[0] not in {"build", "verify", "-h", "--help"}:
        args_list.insert(0, "build")
    args = build_arg_parser().parse_args(args_list)

    try:
        if args.command == "verify":
            manifest_path = Path(args.manifest)
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ReleaseManifestError(f"Cannot read manifest {manifest_path}: {exc}") from exc
            if not isinstance(manifest, dict):
                raise ReleaseManifestError(f"Manifest is not a JSON object: {manifest_path}")
            artifacts_dir = args.artifacts_dir or manifest_path.parent
            verified = verify_release_manifest(
                manifest, artifacts_dir, allow_dry_run=args.allow_dry_run
            )
            verify_release_outputs(manifest_path.parent, manifest)
            print(f"Verified {len(verified)} artifact(s) in {artifacts_dir}")
            return 0

        manifest = build_release_manifest(
            version=args.version,
            artifacts=[Path(p) for p in args.artifacts],
            base_url=args.base_url,
            signed_filenames=args.signed,
            notarized_filenames=args.notarized,
            private_list=args.private_list,
            allow_unscanned=args.allow_unscanned,
            no_private_scan=args.no_private_scan,
        )
        manifest_path, sums_path, cards_path = write_release_outputs(
            Path(args.output_dir), manifest
        )
    except ReleaseManifestError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1
    print(f"Wrote {manifest_path}, {sums_path}, and {cards_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
