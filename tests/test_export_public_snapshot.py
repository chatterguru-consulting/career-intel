"""Tests for fail-closed E0.3-gated clean public repository snapshot exporter (Slice E0.4b)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PRIVATE_TERM = "SYNTHETIC_PRIVATE_STRING_XYZ987"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is required")


def _load_exporter_module():
    spec = importlib.util.spec_from_file_location(
        "export_public_snapshot", REPO_ROOT / "tools" / "export_public_snapshot.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Devon Park",
            "-c",
            "user.email=devon.park@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _commit_all(root: Path, *force_add: str) -> None:
    _git(root, "add", "-A")
    if force_add:
        _git(root, "add", "-f", "--", *force_add)
    _git(root, "commit", "-q", "-m", "fixture")


def _build_synthetic_repo(root: Path, *, plant_secret_in_src: bool = False) -> Path:
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    _write(root, ".gitignore", "__pycache__/\n*.py[cod]\n*.env\n.env\n")
    _write(root, "README.md", "# Public Demo Product\n")
    _write(root, "pyproject.toml", '[project]\nname = "career-intel-demo"\n')
    src_body = (
        f'OWNER_LEAK = "{PRIVATE_TERM}"\n' if plant_secret_in_src else 'APP_MODE = "public_clean"\n'
    )
    _write(root, "src/career_intel/app.py", src_body)
    _write(root, "examples/demo/profile.yaml", 'display_name: "Jordan Alvarez"\n')

    # Owner private files that MUST NEVER be exported (tracked, but outside the allowlist).
    _write(root, "PROFILE.md", f"{PRIVATE_TERM}\n")
    _write(root, "resumes/source/MASTER_RESUME.md", f"{PRIVATE_TERM}\n")
    _write(root, "config/scoring.yaml", "w2_baseline: 999999\n")
    _write(root, "data/pursuits/secret.json", '{"note": "private"}\n')
    _commit_all(root)
    return root


def _private_list(tmp_path: Path, *terms: str) -> Path:
    path = tmp_path / "external_private_terms.txt"
    path.write_text("\n".join(terms or (PRIVATE_TERM,)) + "\n", encoding="utf-8")
    return path


def _export(mod, repo: Path, dest: Path, priv: Path):
    return mod.export_public_snapshot(
        source_root=repo, destination=dest, private_list=priv, confirmed=True
    )


def _no_stage_left(parent: Path) -> bool:
    return not [p for p in parent.iterdir() if p.name.startswith(".public_snapshot_stage_")]


def test_clean_export_excludes_owner_files_and_passes_e0_3_gate(tmp_path):
    mod = _load_exporter_module()
    fake_repo = _build_synthetic_repo(tmp_path / "repo")
    priv_list = _private_list(tmp_path)
    dest = tmp_path / "public_export"

    # Unconfirmed call writes nothing.
    with pytest.raises(mod.PublicSnapshotError, match="Explicit confirmation"):
        mod.export_public_snapshot(
            source_root=fake_repo,
            destination=dest,
            private_list=priv_list,
            confirmed=False,
        )
    assert not dest.exists()

    # A local build cache git ignores does not block the export and is not copied.
    _write(fake_repo, "src/career_intel/__pycache__/app.cpython-313.pyc", "cache")

    result = _export(mod, fake_repo, dest, priv_list)
    assert result.gate_passed is True
    assert result.file_count == 5  # .gitignore, README.md, pyproject.toml, app.py, profile.yaml
    assert (dest / "src" / "career_intel" / "app.py").is_file()
    assert (dest / "examples" / "demo" / "profile.yaml").is_file()
    assert not (dest / "src" / "career_intel" / "__pycache__").exists()
    assert not (dest / "PROFILE.md").exists()
    assert not (dest / "resumes").exists()
    assert not (dest / "config").exists()
    assert not (dest / "data").exists()

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["gate_passed"] is True
    assert manifest["tree_sha256"] == result.tree_sha256


def test_planted_private_string_fails_closed_with_zero_output(tmp_path):
    mod = _load_exporter_module()
    leaky_repo = _build_synthetic_repo(tmp_path / "leaky_repo", plant_secret_in_src=True)
    priv_list = _private_list(tmp_path)
    dest = tmp_path / "blocked_export"

    with pytest.raises(mod.PublicSnapshotError, match="E0.3 private-data release gate FAILED"):
        _export(mod, leaky_repo, dest, priv_list)
    # Destination must NOT exist and no staging folder may be left behind.
    assert not dest.exists()
    assert _no_stage_left(tmp_path)

    # Private-list inside source_root is rejected (FR-0.2).
    inside_list = tmp_path / "leaky_repo" / "private_terms.txt"
    inside_list.write_text(f"{PRIVATE_TERM}\n", encoding="utf-8")
    with pytest.raises(mod.PublicSnapshotError, match="OUTSIDE the source repository"):
        _export(mod, leaky_repo, dest, inside_list)


def test_tracked_venv_files_are_never_exported_unscanned(tmp_path):
    """The exporter skips a superset of the gate's excluded dirs (venv, .venv, ...)."""
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    _write(repo, "src/venv/leak.py", f'X = "{PRIVATE_TERM}"\n')
    _write(repo, "tools/.venv/leak.py", f'X = "{PRIVATE_TERM}"\n')
    _commit_all(repo)
    dest = tmp_path / "out"

    result = _export(mod, repo, dest, _private_list(tmp_path))
    assert not (dest / "src" / "venv").exists()
    assert not (dest / "tools" / ".venv").exists()
    assert set(result.skipped) == {"src/venv/leak.py", "tools/.venv/leak.py"}


def test_staging_scan_uses_no_excluded_dirs(tmp_path):
    """Even a directory the gate's CLI would skip is scanned in the staged copy."""
    mod = _load_exporter_module()
    gate = mod._load_gate_module(REPO_ROOT / "tools" / "check_public_safe.py")
    staging = tmp_path / "stage"
    _write(staging, "venv/leak.txt", f"{PRIVATE_TERM}\n")
    _write(staging, "node_modules/ok.txt", "fine\n")
    rules = gate.parse_private_rules([PRIVATE_TERM])
    with pytest.raises(mod.PublicSnapshotError, match="gate FAILED"):
        mod._scan_staging(gate, staging, rules, expected_files=2)

    clean = tmp_path / "clean"
    _write(clean, ".venv/ok.txt", "fine\n")
    mod._scan_staging(gate, clean, rules, expected_files=1)
    with pytest.raises(mod.PublicSnapshotError, match="scanned 1 of 2"):
        mod._scan_staging(gate, clean, rules, expected_files=2)


def test_untracked_file_under_allowlist_refuses_export(tmp_path):
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    _write(repo, "docs/private_notes.md", "draft notes\n")
    dest = tmp_path / "out"

    with pytest.raises(mod.PublicSnapshotError, match="untracked or git-ignored") as excinfo:
        _export(mod, repo, dest, _private_list(tmp_path))
    assert "docs/private_notes.md" in str(excinfo.value)
    assert not dest.exists()
    assert _no_stage_left(tmp_path)


@pytest.mark.parametrize("name", ["src/prod.env", "src/career_intel/.ENV", "tools/.env.local"])
def test_ignored_secret_like_file_under_allowlist_refuses_export(tmp_path, name):
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    _write(repo, name, "API_TOKEN=fake-test-value\n")
    dest = tmp_path / "out"

    with pytest.raises(mod.PublicSnapshotError, match="secret-like") as excinfo:
        _export(mod, repo, dest, _private_list(tmp_path))
    assert name in str(excinfo.value)
    assert not dest.exists()


@pytest.mark.parametrize(
    "name", ["src/career_intel/.ENV", "web/Prod.Env", "tools/Secrets.yaml", "docs/API_KEYS.txt"]
)
def test_tracked_secret_named_file_refuses_case_insensitively(tmp_path, name):
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    _write(repo, name, "placeholder\n")
    _commit_all(repo, name)
    dest = tmp_path / "out"

    with pytest.raises(mod.PublicSnapshotError, match="looks like a secret store"):
        _export(mod, repo, dest, _private_list(tmp_path))
    assert not dest.exists()


def test_exported_path_matching_private_list_refuses_and_redacts(tmp_path):
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    _write(repo, "docs/quillfeatherz_offer_notes.md", "nothing private in the body\n")
    _commit_all(repo)
    dest = tmp_path / "out"

    with pytest.raises(mod.PublicSnapshotError, match="path redacted") as excinfo:
        _export(mod, repo, dest, _private_list(tmp_path, PRIVATE_TERM, "QuillfeatherZ"))
    assert "quillfeatherz" not in str(excinfo.value).casefold()
    assert not dest.exists()


def test_destination_inside_source_repo_is_refused(tmp_path):
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    with pytest.raises(mod.PublicSnapshotError, match="inside the source repository"):
        _export(mod, repo, repo / "public_out", _private_list(tmp_path))
    assert not (repo / "public_out").exists()


def test_non_git_source_is_refused(tmp_path):
    mod = _load_exporter_module()
    plain = tmp_path / "plain"
    _write(plain, "src/app.py", "x = 1\n")
    with pytest.raises(mod.PublicSnapshotError, match="git"):
        _export(mod, plain, tmp_path / "out", _private_list(tmp_path))


def _make_dir_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    pytest.skip("cannot create a directory link on this platform")


def test_linked_destination_parent_is_refused_before_resolve(tmp_path):
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    real = tmp_path / "real_parent"
    real.mkdir()
    link = tmp_path / "linked_parent"
    _make_dir_link(link, real)

    with pytest.raises(mod.PublicSnapshotError, match="symlink or junction"):
        _export(mod, repo, link / "out", _private_list(tmp_path))
    assert not (real / "out").exists()
    assert _no_stage_left(real)


def test_linked_private_list_parent_is_refused_before_resolve(tmp_path):
    mod = _load_exporter_module()
    repo = _build_synthetic_repo(tmp_path / "repo")
    real = tmp_path / "real_lists"
    real.mkdir()
    (real / "terms.txt").write_text(f"{PRIVATE_TERM}\n", encoding="utf-8")
    link = tmp_path / "linked_lists"
    _make_dir_link(link, real)

    with pytest.raises(mod.PublicSnapshotError, match="symlink or junction"):
        _export(mod, repo, tmp_path / "out", link / "terms.txt")
    assert not (tmp_path / "out").exists()
