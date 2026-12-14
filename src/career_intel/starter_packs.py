"""Public-safe starter domain pack discovery and safe workspace initialization (Slice E2.1)."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import yaml

from .resources import resource_root

STARTER_PACK_SCHEMA_VERSION = "1"

_PACK_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_PREFERRED_PACK_ORDER = (
    "software_data",
    "aerospace_rf_hardware",
    "healthcare_clinical",
    "operations_business",
    "blank_custom",
)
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


class StarterPackError(ValueError):
    """Raised when a starter pack is missing, malformed, or cannot be safely initialized."""


@dataclass(frozen=True)
class StarterPackSummary:
    """Metadata summary for one public-safe starter domain pack."""

    pack_id: str
    display_name: str
    summary: str
    audience: str
    sample_persona: str
    has_sample_opportunities: bool
    path: Path


@dataclass(frozen=True)
class StarterPackInitResult:
    """Summary of a confirmed workspace initialization from a starter pack."""

    pack: StarterPackSummary
    destination: Path
    files_written: tuple[str, ...]


def default_starter_packs_root() -> Path:
    """Locate the bundled examples/starter_packs directory."""
    return resource_root() / "examples" / "starter_packs"


def _load_pack_manifest(pack_dir: Path) -> StarterPackSummary:
    manifest_path = pack_dir / "pack.yaml"
    if pack_dir.is_symlink() or manifest_path.is_symlink():
        raise StarterPackError(f"Refusing to load symlinked starter pack: {pack_dir.name}")
    if not manifest_path.is_file():
        raise StarterPackError(f"Starter pack manifest missing: {manifest_path}")
    try:
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise StarterPackError(f"Could not read starter pack manifest {manifest_path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise StarterPackError(f"Starter pack manifest must be a YAML mapping: {manifest_path}")

    version = str(raw.get("schema_version", "")).strip()
    if version != STARTER_PACK_SCHEMA_VERSION:
        raise StarterPackError(
            f"Unsupported starter pack schema_version {version!r} in {pack_dir.name}."
        )

    pack_id = str(raw.get("pack_id", "")).strip()
    if not _PACK_ID_RE.match(pack_id) or pack_id != pack_dir.name:
        raise StarterPackError(
            f"Starter pack pack_id {pack_id!r} must match directory name {pack_dir.name!r}."
        )

    display_name = str(raw.get("display_name", "")).strip()
    summary = str(raw.get("summary", "")).strip()
    audience = str(raw.get("audience", "")).strip()
    sample_persona = str(raw.get("sample_persona", "")).strip()
    has_samples = raw.get("has_sample_opportunities")

    if not display_name or not summary or not audience:
        raise StarterPackError(
            f"Starter pack {pack_id!r} requires non-empty display_name, summary, and audience."
        )
    if not isinstance(has_samples, bool):
        raise StarterPackError(
            f"Starter pack {pack_id!r} requires boolean has_sample_opportunities."
        )

    return StarterPackSummary(
        pack_id=pack_id,
        display_name=display_name,
        summary=summary,
        audience=audience,
        sample_persona=sample_persona,
        has_sample_opportunities=has_samples,
        path=pack_dir,
    )


def _pack_sort_key(pack: StarterPackSummary) -> tuple[int, str]:
    try:
        idx = _PREFERRED_PACK_ORDER.index(pack.pack_id)
    except ValueError:
        idx = len(_PREFERRED_PACK_ORDER)
    return (idx, pack.pack_id)


def list_starter_packs(
    packs_root: Path | None = None,
) -> tuple[StarterPackSummary, ...]:
    """Discover and validate all available starter domain packs."""
    root = Path(packs_root) if packs_root is not None else default_starter_packs_root()
    if not root.is_dir():
        return ()

    packs: list[StarterPackSummary] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_dir():
            continue
        if not (entry / "pack.yaml").exists():
            continue
        packs.append(_load_pack_manifest(entry))
    packs.sort(key=_pack_sort_key)
    return tuple(packs)


def get_starter_pack(
    pack_id: str,
    packs_root: Path | None = None,
) -> StarterPackSummary:
    """Return one validated starter pack by pack_id."""
    cleaned = pack_id.strip()
    if not _PACK_ID_RE.match(cleaned):
        raise StarterPackError(f"Invalid starter pack id: {pack_id!r}")
    for pack in list_starter_packs(packs_root):
        if pack.pack_id == cleaned:
            return pack
    raise StarterPackError(f"Unknown starter pack: {cleaned!r}")


def _validate_safe_destination(destination: Path) -> None:
    if destination.is_symlink():
        raise StarterPackError(f"Refusing to initialize symlink destination: {destination}")
    if destination.parent.exists() and destination.parent.is_symlink():
        raise StarterPackError(
            f"Refusing to initialize beneath symlinked parent: {destination.parent}"
        )
    for part in destination.parts:
        stem = Path(part).stem.upper()
        if stem in _WINDOWS_RESERVED_NAMES or part.upper() in _WINDOWS_RESERVED_NAMES:
            raise StarterPackError(f"Destination contains Windows reserved name: {part!r}")
    if destination.exists():
        if not destination.is_dir():
            raise StarterPackError(f"Destination exists and is not a directory: {destination}")
        if any(destination.iterdir()):
            raise StarterPackError(
                f"Refusing to overwrite non-empty workspace directory: {destination}"
            )


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".starter_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def initialize_workspace_from_pack(
    pack_id: str,
    destination: Path,
    *,
    confirmed: bool = False,
    packs_root: Path | None = None,
) -> StarterPackInitResult:
    """Copy a validated starter domain pack into a fresh workspace directory.

    Requires ``confirmed=True`` and refuses to overwrite non-empty directories
    or write through symlinks.
    """
    if not confirmed:
        raise StarterPackError(
            "Workspace initialization requires explicit confirmation (confirmed=True)."
        )

    pack = get_starter_pack(pack_id, packs_root=packs_root)
    dest = Path(destination)
    _validate_safe_destination(dest)
    dest.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    for root_str, dirnames, filenames in os.walk(pack.path, followlinks=False):
        current_root = Path(root_str)
        dirnames[:] = sorted(
            d for d in dirnames if not (current_root / d).is_symlink()
        )
        for filename in sorted(filenames):
            src_file = current_root / filename
            if src_file.is_symlink():
                raise StarterPackError(f"Refusing to copy symlink from starter pack: {src_file}")
            rel = src_file.relative_to(pack.path)
            if rel.as_posix() == "pack.yaml":
                continue
            target_file = dest / rel
            _atomic_write_bytes(target_file, src_file.read_bytes())
            written.append(rel.as_posix())

    return StarterPackInitResult(
        pack=pack,
        destination=dest,
        files_written=tuple(sorted(written)),
    )
