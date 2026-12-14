"""Tests for cross-platform release manifest generator and SHA-256 verifier (Slice E6.4)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_release_module():
    spec = importlib.util.spec_from_file_location(
        "build_release_manifest", REPO_ROOT / "tools" / "build_release_manifest.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_cross_platform_manifest_checksums_download_cards_and_verification(tmp_path):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    dist.mkdir()

    win_zip = dist / "career-intel-0.1.0-windows-x64.zip"
    mac_dmg = dist / "career-intel-0.1.0-macos-arm64.dmg"
    linux_img = dist / "career-intel-0.1.0-linux-x64.AppImage"
    win_zip.write_bytes(b"PK\x03\x04windows-bundle-payload")
    mac_dmg.write_bytes(b"macos-dmg-payload")
    linux_img.write_bytes(b"linux-appimage-payload")

    manifest_a = mod.build_release_manifest(
        version="v0.1.0",
        artifacts=[linux_img, win_zip, mac_dmg],
        base_url="https://downloads.example.com/releases/v0.1.0",
        signed_filenames=[win_zip.name, mac_dmg.name],
        notarized_filenames=[mac_dmg.name],
        no_private_scan=True,
    )
    manifest_b = mod.build_release_manifest(
        version="v0.1.0",
        artifacts=[win_zip, mac_dmg, linux_img],
        base_url="https://downloads.example.com/releases/v0.1.0",
        signed_filenames=[win_zip.name, mac_dmg.name],
        notarized_filenames=[mac_dmg.name],
        no_private_scan=True,
    )
    assert manifest_a == manifest_b
    assert manifest_a["platforms"] == ["linux", "macos", "windows"]
    assert manifest_a["artifact_count"] == 3

    out_dir = tmp_path / "out"
    manifest_path, sums_path, cards_path = mod.write_release_outputs(out_dir, manifest_a)
    assert manifest_path.is_file()
    assert sums_path.is_file()
    assert cards_path.is_file()

    cards = json.loads(cards_path.read_text(encoding="utf-8"))
    assert [c["platform"] for c in cards["cards"]] == ["windows", "macos", "linux"]
    assert all(c["available"] is True for c in cards["cards"])

    # Verification succeeds for untouched artifacts.
    verified = mod.verify_release_manifest(manifest_a, dist, allow_dry_run=True)
    assert len(verified) == 3

    # Tampering with an artifact fails SHA-256 verification.
    win_zip.write_bytes(b"PK\x03\x04TAMPERED-bundle-payloa")
    with pytest.raises(mod.ReleaseManifestError, match="SHA-256 mismatch"):
        mod.verify_release_manifest(manifest_a, dist, allow_dry_run=True)


def test_release_manifest_rejects_bad_version_http_url_and_unknown_extension(tmp_path):
    mod = _load_release_module()
    sample = tmp_path / "career-intel-windows.zip"
    sample.write_bytes(b"zip")
    bad_ext = tmp_path / "career-intel.weird"
    bad_ext.write_bytes(b"bad")

    with pytest.raises(mod.ReleaseManifestError, match="Invalid semantic release version"):
        mod.build_release_manifest(
            version="not-a-version", artifacts=[sample], no_private_scan=True
        )
    with pytest.raises(mod.ReleaseManifestError, match="https://"):
        mod.build_release_manifest(
            version="0.1.0",
            artifacts=[sample],
            base_url="http://insecure.example.com",
            no_private_scan=True,
        )
    with pytest.raises(mod.ReleaseManifestError, match="Cannot infer target platform"):
        mod.build_release_manifest(version="0.1.0", artifacts=[bad_ext], no_private_scan=True)

    # Cross-platform release guide exists.
    assert (REPO_ROOT / "docs" / "CROSS_PLATFORM_RELEASES.md").is_file()


def _artifact(folder: Path, name: str, payload: bytes = b"payload") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(payload)
    return path


def _built(mod, dist: Path, names: list[str]):
    paths = [_artifact(dist, n, n.encode("utf-8")) for n in names]
    return mod.build_release_manifest(version="0.1.0", artifacts=paths, no_private_scan=True)


def test_verify_rejects_extra_files_count_mismatch_and_duplicates(tmp_path):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    manifest = _built(mod, dist, ["app-windows-x64.zip", "app-linux-x64.AppImage"])
    # Generated outputs living beside the artifacts are allowed.
    mod.write_release_outputs(dist, manifest)
    assert len(mod.verify_release_manifest(manifest, dist, allow_dry_run=True)) == 2

    stray = _artifact(dist, "private-notes.txt", b"not for release")
    with pytest.raises(mod.ReleaseManifestError, match="not in the manifest: private-notes.txt"):
        mod.verify_release_manifest(manifest, dist, allow_dry_run=True)
    stray.unlink()

    wrong_count = dict(manifest, artifact_count=3)
    with pytest.raises(mod.ReleaseManifestError, match="artifact_count"):
        mod.verify_release_manifest(wrong_count, dist, allow_dry_run=True)

    dup_entry = dict(manifest["artifacts"][0])
    dup_entry["filename"] = dup_entry["filename"].upper()
    duplicated = dict(manifest, artifacts=[*manifest["artifacts"], dup_entry], artifact_count=3)
    with pytest.raises(mod.ReleaseManifestError, match="Duplicate artifact filename"):
        mod.verify_release_manifest(duplicated, dist, allow_dry_run=True)

    (dist / "app-linux-x64.AppImage").unlink()
    with pytest.raises(mod.ReleaseManifestError, match="missing: app-linux-x64.AppImage"):
        mod.verify_release_manifest(manifest, dist, allow_dry_run=True)


def test_verify_reports_missing_size_bytes_clearly(tmp_path):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    manifest = _built(mod, dist, ["app-windows-x64.zip"])
    entry = dict(manifest["artifacts"][0])
    del entry["size_bytes"]
    broken = dict(manifest, artifacts=[entry])
    with pytest.raises(mod.ReleaseManifestError, match="missing 'size_bytes'"):
        mod.verify_release_manifest(broken, dist, allow_dry_run=True)
    entry["size_bytes"] = "12"
    with pytest.raises(mod.ReleaseManifestError, match="invalid size_bytes"):
        mod.verify_release_manifest(dict(manifest, artifacts=[entry]), dist, allow_dry_run=True)


def test_build_rejects_case_insensitive_duplicate_names(tmp_path):
    mod = _load_release_module()
    first = _artifact(tmp_path / "a", "App-Windows-x64.zip")
    second = _artifact(tmp_path / "b", "app-windows-x64.ZIP")
    with pytest.raises(mod.ReleaseManifestError, match="Duplicate artifact filename"):
        mod.build_release_manifest(
            version="0.1.0", artifacts=[first, second], no_private_scan=True
        )


@pytest.mark.parametrize(
    ("name", "platform", "arch"),
    [
        ("app-windows-x86.zip", "windows", "x86"),
        ("app-win32-ia32.zip", "windows", "x86"),
        ("app-win32-x64.zip", "windows", "x64"),
        ("app-win32-arm64.exe", "windows", "arm64"),
        ("app-win32.zip", "windows", "x64"),
        ("app-setup-i686.exe", "windows", "x86"),
        ("app-windows-x64.zip", "windows", "x64"),
        ("app-linux-x86_64.tar.gz", "linux", "x64"),
        ("app-linux-amd64.AppImage", "linux", "x64"),
        ("app-linux-aarch64.AppImage", "linux", "arm64"),
        ("app-macos-arm64.dmg", "macos", "arm64"),
        ("app-darwin-universal.zip", "macos", "universal"),
        ("app-setup.msi", "windows", "x64"),
    ],
)
def test_architecture_and_platform_detection(name, platform, arch):
    mod = _load_release_module()
    inferred_platform, inferred_arch, _ = mod.infer_platform_and_format(name)
    assert (inferred_platform, inferred_arch) == (platform, arch)


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("career-intel-0.1.0.zip", "must name its platform"),
        ("private-notes.zip", "must name its platform"),
        ("app-linux-x64.exe", "names linux"),
        ("app-windows-linux.zip", "more than one platform"),
        ("app-windows-x86-x64.zip", "more than one architecture"),
    ],
)
def test_unlabelled_or_contradictory_names_are_refused(name, message):
    mod = _load_release_module()
    with pytest.raises(mod.ReleaseManifestError, match=message):
        mod.infer_platform_and_format(name)


def test_private_list_scans_zip_members_and_fails_closed(tmp_path):
    import zipfile

    mod = _load_release_module()
    dist = tmp_path / "dist"
    dist.mkdir()
    leaky = dist / "app-windows-x64.zip"
    with zipfile.ZipFile(leaky, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("notes/contact.txt", "Reach Devon Park at the usual desk.\n")
    clean = _artifact(dist, "app-linux-x64.AppImage", b"clean appimage payload")
    private_list = tmp_path / "private_terms.txt"
    private_list.write_text("Devon Park\n", encoding="utf-8")
    out = tmp_path / "out"

    rc = mod.main(
        ["build", "--version", "0.1.0", "--output-dir", str(out), "--private-list",
         str(private_list), "--allow-unscanned", clean.name, str(leaky), str(clean)]
    )
    assert rc == 1
    assert not out.exists()
    with pytest.raises(mod.ReleaseManifestError, match="private-data release gate FAILED"):
        mod.build_release_manifest(version="0.1.0", artifacts=[leaky], private_list=private_list)

    manifest = mod.build_release_manifest(
        version="0.1.0", artifacts=[clean], private_list=private_list, allow_unscanned=[clean.name]
    )
    assert manifest["artifact_count"] == 1
    assert manifest["private_scan"] == {
        "ran": True,
        "result": "passed",
        "unscanned_allowed": [clean.name],
    }
    assert "Devon" not in json.dumps(manifest)


def test_cli_build_signed_notarized_and_verify(tmp_path, capsys):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    win = _artifact(dist, "app-windows-x64.zip", b"PK-ish windows")
    mac = _artifact(dist, "app-macos-arm64.dmg", b"mac dmg")

    rc = mod.main(
        ["build", "--version", "v0.2.0", "--output-dir", str(dist),
         "--no-private-scan", "--signed", win.name, "--signed", mac.name,
         "--notarized", mac.name, str(win), str(mac)]
    )
    assert rc == 0
    manifest = json.loads((dist / "release_manifest.json").read_text(encoding="utf-8"))
    flags = {a["filename"]: (a["signed"], a["notarized"]) for a in manifest["artifacts"]}
    assert flags == {win.name: (True, False), mac.name: (True, True)}

    assert mod.main(["verify", "--allow-dry-run", "--manifest", str(dist / "release_manifest.json")]) == 0
    assert "Verified 2 artifact(s)" in capsys.readouterr().out
    mac.write_bytes(b"tampered")
    assert mod.main(["verify", "--allow-dry-run", "--manifest", str(dist / "release_manifest.json")]) == 1

    # Legacy invocation without a subcommand still builds.
    assert mod.main(
        ["--version", "0.2.0", "--output-dir", str(tmp_path / "o"), "--no-private-scan", str(win)]
    ) == 0

    # Flags must name real artifacts, and only macOS artifacts can be notarized.
    assert mod.main(
        ["build", "--version", "0.2.0", "--output-dir", str(tmp_path / "x"),
         "--no-private-scan", "--signed", "typo.zip", str(win)]
    ) == 1
    assert mod.main(
        ["build", "--version", "0.2.0", "--output-dir", str(tmp_path / "y"),
         "--no-private-scan", "--notarized", win.name, str(win)]
    ) == 1
    assert not (tmp_path / "x").exists() and not (tmp_path / "y").exists()


def _zip_with(path: Path, members: dict[str, str]) -> Path:
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return path


@pytest.fixture
def private_terms(tmp_path, monkeypatch):
    monkeypatch.delenv("CAREER_INTEL_PRIVATE_STRINGS", raising=False)
    path = tmp_path / "private_terms.txt"
    path.write_text("Devon Park\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "name",
    [
        "app-macos-arm64.dmg",
        "app-macos-universal.pkg",
        "app-setup-x64.msi",
        "app-setup-x64.exe",
        "app-linux-x64.AppImage",
        "app-linux-x64.tar.gz",
    ],
)
def test_unreadable_installers_need_per_file_acknowledgement(tmp_path, private_terms, name):
    mod = _load_release_module()
    installer = _artifact(tmp_path / "dist", name, b"compressed installer payload")
    with pytest.raises(mod.ReleaseManifestError, match="cannot read inside"):
        mod.build_release_manifest(
            version="0.1.0", artifacts=[installer], private_list=private_terms
        )
    manifest = mod.build_release_manifest(
        version="0.1.0",
        artifacts=[installer],
        private_list=private_terms,
        allow_unscanned=[name],
    )
    assert manifest["private_scan"]["unscanned_allowed"] == [name]


def test_allow_unscanned_is_per_file_for_zip_members(tmp_path, private_terms):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    zip_a = _zip_with(dist / "app-windows-x64.zip", {"guide.pdf": "%PDF-1.7 binary"})
    zip_b = _zip_with(dist / "app-linux-x64.zip", {"guide.pdf": "%PDF-1.7 binary"})

    # Acknowledging A does not relax B: B's unreadable member still fails the scan.
    with pytest.raises(mod.ReleaseManifestError, match="gate FAILED"):
        mod.build_release_manifest(
            version="0.1.0",
            artifacts=[zip_a, zip_b],
            private_list=private_terms,
            allow_unscanned=[zip_a.name],
        )
    manifest = mod.build_release_manifest(
        version="0.1.0",
        artifacts=[zip_a, zip_b],
        private_list=private_terms,
        allow_unscanned=[zip_a.name, zip_b.name],
    )
    assert manifest["private_scan"]["unscanned_allowed"] == sorted([zip_a.name, zip_b.name])

    # Readable members of an acknowledged ZIP are still scanned.
    leaky = _zip_with(
        dist / "app-macos-arm64.zip",
        {"guide.pdf": "%PDF-1.7 binary", "notes.txt": "Ask Devon Park.\n"},
    )
    with pytest.raises(mod.ReleaseManifestError, match="gate FAILED"):
        mod.build_release_manifest(
            version="0.1.0",
            artifacts=[leaky],
            private_list=private_terms,
            allow_unscanned=[leaky.name],
        )


def test_allow_unscanned_must_name_artifact_and_needs_private_list(tmp_path, private_terms):
    mod = _load_release_module()
    zip_a = _zip_with(tmp_path / "dist" / "app-windows-x64.zip", {"readme.txt": "hello\n"})
    with pytest.raises(mod.ReleaseManifestError, match="not release artifacts: typo.dmg"):
        mod.build_release_manifest(
            version="0.1.0",
            artifacts=[zip_a],
            private_list=private_terms,
            allow_unscanned=["typo.dmg"],
        )
    with pytest.raises(mod.ReleaseManifestError, match="requires a private list"):
        mod.build_release_manifest(
            version="0.1.0", artifacts=[zip_a], allow_unscanned=[zip_a.name]
        )
    out = tmp_path / "out"
    assert mod.main(
        ["build", "--version", "0.1.0", "--output-dir", str(out),
         "--allow-unscanned", zip_a.name, str(zip_a)]
    ) == 1
    assert mod.main(
        ["build", "--version", "0.1.0", "--output-dir", str(out), "--no-private-scan",
         "--allow-unscanned", zip_a.name, str(zip_a)]
    ) == 1
    assert not out.exists()


def test_private_scan_is_mandatory_and_recorded(tmp_path, private_terms, monkeypatch):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    clean = _zip_with(dist / "app-windows-x64.zip", {"readme.txt": "hello\n"})
    leaky = _zip_with(dist / "app-linux-x64.zip", {"notes.txt": "Ask Devon Park.\n"})

    with pytest.raises(mod.ReleaseManifestError, match="private-data scan is required"):
        mod.build_release_manifest(version="0.1.0", artifacts=[clean])
    assert mod.main(["build", "--version", "0.1.0", "--output-dir", str(tmp_path / "o"), str(clean)]) == 1
    assert not (tmp_path / "o").exists()

    with pytest.raises(mod.ReleaseManifestError, match="cannot be combined"):
        mod.build_release_manifest(
            version="0.1.0", artifacts=[clean], private_list=private_terms, no_private_scan=True
        )

    dry = mod.build_release_manifest(version="0.1.0", artifacts=[clean], no_private_scan=True)
    assert dry["private_scan"] == {"ran": False, "result": "skipped", "unscanned_allowed": []}

    # The gate's environment variable counts as the private list.
    monkeypatch.setenv("CAREER_INTEL_PRIVATE_STRINGS", str(private_terms))
    with pytest.raises(mod.ReleaseManifestError, match="gate FAILED"):
        mod.build_release_manifest(version="0.1.0", artifacts=[leaky])
    scanned = mod.build_release_manifest(version="0.1.0", artifacts=[clean])
    assert scanned["private_scan"] == {"ran": True, "result": "passed", "unscanned_allowed": []}


def test_verify_requires_matching_sums_and_cards(tmp_path):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    manifest = _built(mod, dist, ["app-windows-x64.zip", "app-linux-x64.AppImage"])
    mod.write_release_outputs(dist, manifest)
    manifest_arg = ["verify", "--allow-dry-run", "--manifest", str(dist / "release_manifest.json")]
    assert mod.main(manifest_arg) == 0

    sums = dist / "SHA256SUMS.txt"
    original_sums = sums.read_text(encoding="utf-8")
    sums.write_text(original_sums.replace(manifest["artifacts"][0]["sha256"], "0" * 64), encoding="utf-8")
    with pytest.raises(mod.ReleaseManifestError, match="SHA256SUMS.txt does not agree"):
        mod.verify_release_outputs(dist, manifest)
    assert mod.main(manifest_arg) == 1
    sums.unlink()
    with pytest.raises(mod.ReleaseManifestError, match="Required release output missing"):
        mod.verify_release_outputs(dist, manifest)
    sums.write_text(original_sums, encoding="utf-8")

    cards = dist / "download_cards.json"
    payload = json.loads(cards.read_text(encoding="utf-8"))
    payload["cards"][0]["artifacts"][0]["download_url"] = "https://downloads.example.com/other"
    cards.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(mod.ReleaseManifestError, match="download_cards.json does not agree"):
        mod.verify_release_outputs(dist, manifest)
    cards.unlink()
    assert mod.main(manifest_arg) == 1


def test_linux_card_label_comes_from_artifacts(tmp_path):
    mod = _load_release_module()
    manifest = _built(
        mod, tmp_path / "dist", ["app-linux-x64.AppImage", "app-linux-aarch64.tar.gz"]
    )
    cards = {c["platform"]: c for c in mod.build_download_cards_payload(manifest)["cards"]}
    assert cards["linux"]["label"] == "Linux (arm64 tar.gz, x64 AppImage)"
    assert cards["macos"]["label"] == "macOS (13+)"


@pytest.mark.parametrize(
    "member",
    [
        "app/career-intel.exe",
        "app/Setup.MSI",
        "payload/App.dmg",
        "payload/App.pkg",
        "app/x.AppImage",
        "app/lib.pyz",
        "app/data.bin",
    ],
)
def test_installer_members_inside_zip_need_acknowledgement(tmp_path, private_terms, member):
    import zlib

    mod = _load_release_module()
    payload = zlib.compress(b"owner: Devon Park\n" * 50, 9).decode("latin-1")
    bundle = _zip_with(tmp_path / "dist" / "app-windows-x64.zip", {member: "MZ" + payload})
    with pytest.raises(mod.ReleaseManifestError, match="cannot read inside") as excinfo:
        mod.build_release_manifest(version="0.1.0", artifacts=[bundle], private_list=private_terms)
    assert f"app-windows-x64.zip!{member}" in str(excinfo.value)
    manifest = mod.build_release_manifest(
        version="0.1.0", artifacts=[bundle], private_list=private_terms, allow_unscanned=[bundle.name]
    )
    assert manifest["private_scan"]["unscanned_allowed"] == [bundle.name]


def test_installer_member_inside_nested_zip_needs_acknowledgement(tmp_path, private_terms):
    import io
    import zipfile

    mod = _load_release_module()
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bin/helper.EXE", "MZ compressed")
    outer = tmp_path / "dist" / "app-linux-x64.zip"
    outer.parent.mkdir(parents=True)
    with zipfile.ZipFile(outer, "w") as zf:
        zf.writestr("vendor/tools.zip", inner.getvalue())
    with pytest.raises(mod.ReleaseManifestError, match="tools.zip!bin/helper.EXE"):
        mod.build_release_manifest(version="0.1.0", artifacts=[outer], private_list=private_terms)


def test_bundle_over_50_mib_unpacked_is_scanned_not_refused(tmp_path, private_terms):
    import zipfile

    mod = _load_release_module()
    bundle = tmp_path / "dist" / "app-windows-x64.zip"
    bundle.parent.mkdir(parents=True)
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("app/padding.dat", b"\0" * (60 * 1024 * 1024))
        zf.writestr("app/readme.txt", "hello\n")
    assert bundle.stat().st_size < 1024 * 1024
    manifest = mod.build_release_manifest(
        version="0.1.0", artifacts=[bundle], private_list=private_terms
    )
    assert manifest["private_scan"]["result"] == "passed"

    with zipfile.ZipFile(bundle, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("app/notes.txt", "Ask Devon Park.\n")
    with pytest.raises(mod.ReleaseManifestError, match="gate FAILED"):
        mod.build_release_manifest(version="0.1.0", artifacts=[bundle], private_list=private_terms)


def test_verify_requires_passed_private_scan_unless_dry_run_allowed(tmp_path, private_terms):
    mod = _load_release_module()
    dist = tmp_path / "dist"
    clean = _zip_with(dist / "app-windows-x64.zip", {"readme.txt": "hello\n"})
    dry = mod.build_release_manifest(version="0.1.0", artifacts=[clean], no_private_scan=True)
    mod.write_release_outputs(dist, dry)
    manifest_path = str(dist / "release_manifest.json")
    with pytest.raises(mod.ReleaseManifestError, match="passed private-data scan"):
        mod.verify_release_manifest(dry, dist)
    assert mod.main(["verify", "--manifest", manifest_path]) == 1
    assert mod.main(["verify", "--allow-dry-run", "--manifest", manifest_path]) == 0
    with pytest.raises(mod.ReleaseManifestError, match="passed private-data scan"):
        mod.verify_release_manifest({k: v for k, v in dry.items() if k != "private_scan"}, dist)

    scanned = mod.build_release_manifest(
        version="0.1.0", artifacts=[clean], private_list=private_terms
    )
    mod.write_release_outputs(dist, scanned)
    assert mod.main(["verify", "--manifest", manifest_path]) == 0


@pytest.mark.parametrize("option", ["--allow-unscanned", "--signed", "--notarized"])
@pytest.mark.parametrize("value", ["dist/app-macos-arm64.dmg", "dist\\app-macos-arm64.dmg", " "])
def test_file_name_options_refuse_paths(tmp_path, private_terms, option, value):
    mod = _load_release_module()
    dmg = _artifact(tmp_path / "dist", "app-macos-arm64.dmg", b"dmg")
    kwargs = {
        "--allow-unscanned": {"allow_unscanned": [value]},
        "--signed": {"signed_filenames": [value], "allow_unscanned": [dmg.name]},
        "--notarized": {"notarized_filenames": [value], "allow_unscanned": [dmg.name]},
    }[option]
    with pytest.raises(mod.ReleaseManifestError, match="bare artifact file name"):
        mod.build_release_manifest(
            version="0.1.0", artifacts=[dmg], private_list=private_terms, **kwargs
        )


@pytest.mark.parametrize("env_value", ["", "   "])
def test_empty_or_blank_env_var_does_not_count_as_private_list(tmp_path, monkeypatch, env_value):
    mod = _load_release_module()
    clean = _zip_with(tmp_path / "dist" / "app-windows-x64.zip", {"readme.txt": "hello\n"})
    monkeypatch.setenv("CAREER_INTEL_PRIVATE_STRINGS", env_value)
    with pytest.raises(mod.ReleaseManifestError, match="private-data scan is required"):
        mod.build_release_manifest(version="0.1.0", artifacts=[clean])
    out = tmp_path / "out"
    assert mod.main(["build", "--version", "0.1.0", "--output-dir", str(out), str(clean)]) == 1
    assert not out.exists()


def test_outputs_and_errors_never_contain_private_strings_or_list_path(tmp_path, monkeypatch, capsys):
    mod = _load_release_module()
    monkeypatch.delenv("CAREER_INTEL_PRIVATE_STRINGS", raising=False)
    list_dir = tmp_path / "Quillfeather Vance lists"
    list_dir.mkdir()
    terms = list_dir / "terms.txt"
    terms.write_text("Quillfeather Vance\nDevon Park\n", encoding="utf-8")
    dist = tmp_path / "dist"
    clean = _zip_with(dist / "app-windows-x64.zip", {"readme.txt": "hello\n"})
    dmg = _artifact(dist, "app-macos-arm64.dmg", b"dmg bytes")
    out = tmp_path / "out"
    assert mod.main(
        ["build", "--version", "0.1.0", "--output-dir", str(out), "--private-list", str(terms),
         "--allow-unscanned", dmg.name, str(clean), str(dmg)]
    ) == 0
    for name in ("release_manifest.json", "SHA256SUMS.txt", "download_cards.json"):
        text = (out / name).read_text(encoding="utf-8")
        assert "Quillfeather" not in text and "Devon" not in text and "terms.txt" not in text

    leaky = _zip_with(dist / "app-linux-x64.zip", {"notes.txt": "Ask Quillfeather Vance.\n"})
    capsys.readouterr()
    assert mod.main(
        ["build", "--version", "0.1.0", "--output-dir", str(tmp_path / "o2"),
         "--private-list", str(terms), str(leaky)]
    ) == 1
    missing = list_dir / "missing.txt"
    assert mod.main(
        ["build", "--version", "0.1.0", "--output-dir", str(tmp_path / "o3"),
         "--private-list", str(missing), str(clean)]
    ) == 1
    captured = capsys.readouterr()
    assert "Quillfeather" not in captured.out + captured.err


def _zip_bytes_members(path: Path, members: dict[str, bytes]) -> Path:
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


_COMPRESSED_PRIVATE = __import__("zlib").compress(b"owner: Devon Park\n" * 50, 9)


@pytest.mark.parametrize(
    ("zip_name", "member", "header"),
    [
        ("app-linux-x64.zip", "CareerIntel/CareerIntel", bytes([0x7F]) + b"ELF"),
        ("app-macos-arm64.zip", "CareerIntel.app/Contents/MacOS/CareerIntel", bytes.fromhex("cffaedfe")),
        ("app-macos-universal.zip", "CareerIntel.app/Contents/MacOS/CareerIntel", bytes.fromhex("cafebabe")),
        ("app-windows-x64.zip", "CareerIntel/launcher", b"MZ"),
    ],
)
def test_extensionless_programs_in_zip_need_acknowledgement(
    tmp_path, private_terms, zip_name, member, header
):
    mod = _load_release_module()
    bundle = _zip_bytes_members(tmp_path / "dist" / zip_name, {member: header + _COMPRESSED_PRIVATE})
    with pytest.raises(mod.ReleaseManifestError, match="cannot read inside") as excinfo:
        mod.build_release_manifest(version="0.1.0", artifacts=[bundle], private_list=private_terms)
    assert f"{zip_name}!{member}" in str(excinfo.value)
    manifest = mod.build_release_manifest(
        version="0.1.0", artifacts=[bundle], private_list=private_terms, allow_unscanned=[zip_name]
    )
    assert manifest["private_scan"]["unscanned_allowed"] == [zip_name]


def test_pyinstaller_cookie_and_library_rules(tmp_path, private_terms):
    mod = _load_release_module()
    cookie = b"MEI" + bytes([0x0C, 0x0B, 0x0A, 0x0B, 0x0E])
    dist = tmp_path / "dist"
    # A plain shared library is allowed; one carrying the PyInstaller cookie is not.
    lib_ok = _zip_bytes_members(
        dist / "app-linux-x64.zip", {"_internal/libfoo.so.1": bytes([0x7F]) + b"ELF plain library"}
    )
    mod.build_release_manifest(version="0.1.0", artifacts=[lib_ok], private_list=private_terms)
    lib_bad = _zip_bytes_members(
        dist / "app-windows-x64.zip",
        {"_internal/base.dll": b"MZ" + _COMPRESSED_PRIVATE + b"x" * 5000 + cookie + b"tail"},
    )
    with pytest.raises(mod.ReleaseManifestError, match="cannot read inside"):
        mod.build_release_manifest(version="0.1.0", artifacts=[lib_bad], private_list=private_terms)
    # The cookie alone (no executable header, any name) marks a PyInstaller archive.
    blob = _zip_bytes_members(
        dist / "app-macos-arm64.zip", {"data/readme.txt": _COMPRESSED_PRIVATE + cookie}
    )
    with pytest.raises(mod.ReleaseManifestError, match="cannot read inside"):
        mod.build_release_manifest(version="0.1.0", artifacts=[blob], private_list=private_terms)


@pytest.mark.parametrize(
    "member", ["app.exe ", "app.exe.", "app.exe\u200b", "app.exe::$DATA", "app\uff0eexe"]
)
def test_member_names_are_normalized_before_extension_check(tmp_path, private_terms, member):
    mod = _load_release_module()
    bundle = _zip_bytes_members(tmp_path / "dist" / "app-windows-x64.zip", {member: b"payload"})
    with pytest.raises(mod.ReleaseManifestError, match="cannot read inside"):
        mod.build_release_manifest(version="0.1.0", artifacts=[bundle], private_list=private_terms)


def test_directory_entry_with_data_and_prefixed_zip_are_unreadable(tmp_path, private_terms):
    import io
    import zipfile

    mod = _load_release_module()
    dist = tmp_path / "dist"
    with_dir = dist / "app-windows-x64.zip"
    dist.mkdir()
    with zipfile.ZipFile(with_dir, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("hidden/"), _COMPRESSED_PRIVATE)
    with pytest.raises(mod.ReleaseManifestError, match="hidden/"):
        mod.build_release_manifest(version="0.1.0", artifacts=[with_dir], private_list=private_terms)

    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("notes.txt", "Ask Devon Park.\n")
    prefixed = _zip_bytes_members(dist / "app-linux-x64.zip", {"bundle.dat": b"JUNK" + inner.getvalue()})
    with pytest.raises(mod.ReleaseManifestError, match="bundle.dat"):
        mod.build_release_manifest(version="0.1.0", artifacts=[prefixed], private_list=private_terms)


def test_member_over_size_cap_is_refused_even_when_acknowledged(tmp_path, private_terms, monkeypatch):
    mod = _load_release_module()
    monkeypatch.setattr(mod, "MAX_MEMBER_BYTES", 1024)
    bundle = _zip_bytes_members(
        tmp_path / "dist" / "app-windows-x64.zip", {"big.txt": b" " * 4096}
    )
    with pytest.raises(mod.ReleaseManifestError, match="per-member scan limit"):
        mod.build_release_manifest(
            version="0.1.0", artifacts=[bundle], private_list=private_terms,
            allow_unscanned=[bundle.name],
        )


def test_memory_error_is_reported_as_release_error(tmp_path, private_terms, monkeypatch):
    mod = _load_release_module()
    bundle = _zip_bytes_members(tmp_path / "dist" / "app-windows-x64.zip", {"a.txt": b"hello"})

    def boom(*_args, **_kwargs):
        raise MemoryError

    monkeypatch.setattr(mod, "_list_zip_problems", boom)
    with pytest.raises(mod.ReleaseManifestError, match="Out of memory"):
        mod.build_release_manifest(version="0.1.0", artifacts=[bundle], private_list=private_terms)
