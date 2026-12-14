"""Round-trip and adversarial security tests for .careerbundle.zip (Slice E1.4)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from career_intel.bundle import (
    MANIFEST_FILENAME,
    CareerBundleError,
    export_profile_json,
    export_workspace_bundle,
    import_profile_json,
    import_workspace_bundle,
    inspect_workspace_bundle,
)
from career_intel.dashboard import load_dashboard
from career_intel.starter_packs import initialize_workspace_from_pack
from career_intel.workspace_profile import (
    GeographyProfile,
    WorkspaceProfile,
    load_workspace_profile,
    save_workspace_profile,
)


def _zip_from_members(members: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            zf.writestr(info, data)
    return buf.getvalue()


def test_deterministic_export_and_confirmed_import_round_trip(tmp_path):
    src = tmp_path / "src_ws"
    initialize_workspace_from_pack("software_data", src, confirmed=True)
    save_workspace_profile(
        WorkspaceProfile(
            display_name="Morgan Chen",
            geography=GeographyProfile(
                region_label="Austin Metro",
                home_zones=("Austin",),
                target_states=("TX",),
            ),
        ),
        src / "profile.yaml",
    )
    # Plant a secret file outside the allowlist — must NEVER be bundled.
    (src / ".env").write_text("OPENAI_API_KEY=sk-fake01234567890123456789\n", encoding="utf-8")

    bundle_path = tmp_path / "morgan.careerbundle.zip"
    first = export_workspace_bundle(src, bundle_path)
    second = export_workspace_bundle(src)
    assert first.bundle_bytes == second.bundle_bytes
    assert first.sha256 == second.sha256
    assert all(".env" not in entry.rel_path for entry in first.files)

    inspection = inspect_workspace_bundle(bundle_path)
    assert inspection.has_manifest is True
    assert any(e.rel_path == "profile.yaml" for e in inspection.files)

    dest = tmp_path / "restored_ws"
    with pytest.raises(CareerBundleError, match="confirmed=True"):
        import_workspace_bundle(bundle_path, dest, confirmed=False)
    assert not dest.exists()

    result = import_workspace_bundle(bundle_path, dest, confirmed=True)
    assert "profile.yaml" in result.files_written
    assert not (dest / ".env").exists()

    restored_profile = load_workspace_profile(dest)
    assert restored_profile.display_name == "Morgan Chen"
    assert restored_profile.geography.home_zones == ("Austin",)
    assert load_dashboard(dest).opportunity_count == 1


def test_export_refuses_api_key_embedded_in_portable_config(tmp_path):
    ws = tmp_path / "leaking_ws"
    ws.mkdir()
    (ws / "PROFILE.md").write_text(
        "# Leak Test\nkey: sk-ant-abcdefghijklmnopqrstuvwxyz123456\n",
        encoding="utf-8",
    )
    with pytest.raises(CareerBundleError, match="secret/API-key material"):
        export_workspace_bundle(ws)


@pytest.mark.parametrize(
    "bad_name,expected_msg",
    [
        ("../escape.yaml", "unsafe traversal"),
        ("config/../../evil.yaml", "unsafe traversal"),
        ("/etc/passwd", "absolute"),
        ("C:/Windows/win.ini", "absolute"),
        ("config/CON.yaml", "Windows reserved"),
        ("scripts/run.bat", "outside the portable workspace allowlist"),
        (".env", "secret/key"),
    ],
)
def test_import_rejects_traversal_reserved_and_disallowed_paths(bad_name, expected_msg):
    raw_zip = _zip_from_members([(bad_name, b"payload", 0o100644)])
    with pytest.raises(CareerBundleError, match=expected_msg):
        inspect_workspace_bundle(raw_zip)


def test_import_rejects_raw_backslash_zip_header():
    from career_intel.bundle import _validate_rel_posix_path

    with pytest.raises(CareerBundleError, match="backslash"):
        _validate_rel_posix_path("config\\scoring.yaml")


def test_import_rejects_zip_symlinks_oversized_and_tampered_manifest(tmp_path):
    # Symlink entry inside ZIP
    symlink_zip = _zip_from_members([("PROFILE.md", b"/etc/passwd", 0o120777)])
    with pytest.raises(CareerBundleError, match="symlink"):
        inspect_workspace_bundle(symlink_zip)

    # Oversized archive rejected before extracting
    big_zip = _zip_from_members([("PROFILE.md", b"A" * 2048, 0o100644)])
    with pytest.raises(CareerBundleError, match="size limit|decompressed size"):
        inspect_workspace_bundle(big_zip, max_total_bytes=1024, max_single_file_bytes=1024)

    # Tampered manifest digest rejected
    tampered_manifest = json.dumps(
        {
            "schema_version": "1",
            "format": "careerbundle",
            "file_count": 1,
            "files": [{"path": "PROFILE.md", "size": 5, "sha256": "0" * 64}],
        }
    ).encode("utf-8")
    tampered_zip = _zip_from_members(
        [
            (MANIFEST_FILENAME, tampered_manifest, 0o100644),
            ("PROFILE.md", b"hello", 0o100644),
        ]
    )
    with pytest.raises(CareerBundleError, match="integrity check failed"):
        inspect_workspace_bundle(tampered_zip)

    # Non-empty destination refused
    valid_zip = _zip_from_members([("PROFILE.md", b"# OK\n", 0o100644)])
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "existing.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(CareerBundleError, match="non-empty"):
        import_workspace_bundle(valid_zip, occupied, confirmed=True)


def test_web_tier_profile_json_bridge_round_trip(tmp_path):
    save_workspace_profile(
        WorkspaceProfile(
            display_name="Priya Nair",
            domains=("Clinical Operations", "Health Informatics"),
            geography=GeographyProfile(
                region_label="Seattle Metro",
                home_zones=("Seattle", "Bellevue"),
                target_states=("WA",),
            ),
        ),
        tmp_path / "profile.yaml",
    )
    raw = export_profile_json(tmp_path)
    restored = import_profile_json(raw)
    assert restored.display_name == "Priya Nair"
    assert restored.geography.home_zones == ("Seattle", "Bellevue")
    assert restored.domains == ("Clinical Operations", "Health Informatics")

    with pytest.raises(CareerBundleError, match="Invalid profile JSON"):
        import_profile_json("{not valid json")


def _bundle_with_manifest(members: dict[str, bytes]) -> bytes:
    import hashlib

    manifest = {
        "schema_version": "1",
        "format": "careerbundle",
        "file_count": len(members),
        "files": [
            {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in sorted(members.items())
        ],
    }
    return _zip_from_members(
        [(MANIFEST_FILENAME, json.dumps(manifest).encode("utf-8"), 0o100644)]
        + [(name, data, 0o100644) for name, data in sorted(members.items())]
    )


def _small_workspace(root: Path) -> Path:
    root.mkdir()
    (root / "PROFILE.md").write_text("# Sample\n", encoding="utf-8")
    posts = root / "data" / "raw" / "job_posts"
    posts.mkdir(parents=True)
    # Ordinary job posts whose names merely contain words like "password" or "token".
    (posts / "1password_platform_engineer.md").write_text("Role\n", encoding="utf-8")
    (posts / "token_economy_analyst.md").write_text("Role\n", encoding="utf-8")
    (root / "config").mkdir()
    (root / "config" / "secrets.yaml").write_text("x: 1\n", encoding="utf-8")
    return root


def test_export_keeps_ordinary_job_posts_and_reports_skipped_secret_stores(tmp_path):
    ws = _small_workspace(tmp_path / "ws")
    result = export_workspace_bundle(ws)
    paths = {e.rel_path for e in result.files}
    assert "data/raw/job_posts/1password_platform_engineer.md" in paths
    assert "data/raw/job_posts/token_economy_analyst.md" in paths
    assert "config/secrets.yaml" not in paths
    assert result.skipped == ("config/secrets.yaml",)


def test_export_bytes_do_not_depend_on_the_operating_system(tmp_path):
    ws = _small_workspace(tmp_path / "ws")
    result = export_workspace_bundle(ws)
    with zipfile.ZipFile(io.BytesIO(result.bundle_bytes)) as zf:
        assert {info.create_system for info in zf.infolist()} == {3}


@pytest.mark.parametrize(
    "bad_name",
    [
        "resumes/source/notes:stream.md",
        "resumes/source/notes.md.",
        "resumes/source/notes .md ",
        "resumes/source/a?b.md",
        "resumes/source/nul.backup.md",
    ],
)
def test_import_rejects_names_windows_cannot_store(bad_name):
    raw_zip = _bundle_with_manifest({bad_name: b"x"})
    with pytest.raises(CareerBundleError, match="Windows"):
        inspect_workspace_bundle(raw_zip)


def test_import_rejects_case_only_duplicate_members():
    raw_zip = _bundle_with_manifest(
        {"resumes/source/Notes.md": b"a", "resumes/source/notes.md": b"b"}
    )
    with pytest.raises(CareerBundleError, match="duplicate"):
        inspect_workspace_bundle(raw_zip)


def test_import_requires_the_manifest():
    raw_zip = _zip_from_members([("PROFILE.md", b"# OK\n", 0o100644)])
    with pytest.raises(CareerBundleError, match="no bundle_manifest.json"):
        inspect_workspace_bundle(raw_zip)


def test_import_rejects_invalid_or_oversized_profile_yaml():
    bad = _bundle_with_manifest({"profile.yaml": b"schema_version: '99'\n"})
    with pytest.raises(CareerBundleError, match="not a valid profile"):
        inspect_workspace_bundle(bad)
    huge = _bundle_with_manifest({"profile.yaml": b"#" * (300 * 1024)})
    with pytest.raises(CareerBundleError, match="profile.yaml exceeds"):
        inspect_workspace_bundle(huge)
    with pytest.raises(CareerBundleError, match="exceeds maximum size"):
        import_profile_json(" " * (300 * 1024))


def test_failed_import_leaves_no_partial_workspace(tmp_path, monkeypatch):
    from career_intel import bundle as bundle_mod

    ws = _small_workspace(tmp_path / "ws")
    bundle_path = tmp_path / "ws.careerbundle.zip"
    export_workspace_bundle(ws, bundle_path)

    real_write = bundle_mod._atomic_write_bytes
    calls = {"n": 0}

    def flaky_write(path, data):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        real_write(path, data)

    monkeypatch.setattr(bundle_mod, "_atomic_write_bytes", flaky_write)
    dest = tmp_path / "restored"
    with pytest.raises(OSError, match="disk full"):
        import_workspace_bundle(str(bundle_path), dest, confirmed=True)
    assert not dest.exists()
    # No half-written workspace and no leftover staging folder.
    assert {p.name for p in tmp_path.iterdir()} == {"ws", "ws.careerbundle.zip"}

    monkeypatch.setattr(bundle_mod, "_atomic_write_bytes", real_write)
    result = import_workspace_bundle(str(bundle_path), dest, confirmed=True)
    assert (dest / "data" / "raw" / "job_posts" / "1password_platform_engineer.md").exists()
    assert "config/secrets.yaml" not in result.files_written
