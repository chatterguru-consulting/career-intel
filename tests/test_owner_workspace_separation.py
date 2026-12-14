"""Tests for private owner workspace separation, CAREER_INTEL_WORKSPACE & report parity (Slice E0.2)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from career_intel import cli
from career_intel.starter_packs import initialize_workspace_from_pack
from career_intel.ui import app as ui_app
from career_intel.ui import main as ui_main
from career_intel.workspaces import WORKSPACE_ENV_VAR, resolve_workspace_root

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_migration_module():
    spec = importlib.util.spec_from_file_location(
        "migrate_owner_workspace", REPO_ROOT / "tools" / "migrate_owner_workspace.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_resolve_workspace_root_precedence(tmp_path):
    explicit = tmp_path / "explicit_ws"
    env_ws = tmp_path / "env_ws"
    cwd_ws = tmp_path / "cwd_ws"

    # 1. Explicit --root wins over env var and cwd.
    assert (
        resolve_workspace_root(explicit, env={WORKSPACE_ENV_VAR: str(env_ws)}, cwd=cwd_ws)
        == explicit.resolve()
    )
    # 2. CAREER_INTEL_WORKSPACE env var wins over cwd when explicit is None/blank.
    assert (
        resolve_workspace_root(None, env={WORKSPACE_ENV_VAR: str(env_ws)}, cwd=cwd_ws)
        == env_ws.resolve()
    )
    assert (
        resolve_workspace_root("   ", env={WORKSPACE_ENV_VAR: str(env_ws)}, cwd=cwd_ws)
        == env_ws.resolve()
    )
    # 3. Falls back to cwd when both explicit and env var are unset.
    assert resolve_workspace_root(None, env={}, cwd=cwd_ws) == cwd_ws.resolve()


def test_cli_and_ui_honor_career_intel_workspace_env_var(tmp_path, monkeypatch):
    ws = tmp_path / "private_ws"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    monkeypatch.setenv(WORKSPACE_ENV_VAR, str(ws))

    # CLI main() without --root writes report into CAREER_INTEL_WORKSPACE/reports/weekly_report.md.
    out_report = tmp_path / "out_weekly.md"
    rc = cli.main(["--week", "e02-env-test", "--output", str(out_report)])
    assert rc == 0
    assert out_report.is_file()
    assert "Weekly" in out_report.read_text(encoding="utf-8")

    # CLI discovery list without --root reads from CAREER_INTEL_WORKSPACE.
    assert cli.main(["discovery", "list"]) == 0

    # UI launcher resolves CAREER_INTEL_WORKSPACE when --root is omitted.
    captured_argv: list[str] = []

    def _fake_streamlit():
        captured_argv.extend(sys.argv)
        return 0

    monkeypatch.setattr("career_intel.ui._load_streamlit_main", lambda: _fake_streamlit)
    assert ui_main([]) == 0
    assert "--root" in captured_argv
    root_idx = captured_argv.index("--root") + 1
    assert Path(captured_argv[root_idx]).resolve() == ws.resolve()

    # Streamlit app _root_from_argv() resolves CAREER_INTEL_WORKSPACE when --root is omitted.
    monkeypatch.setattr(sys, "argv", ["app.py"])
    assert ui_app._root_from_argv() == ws.resolve()


def test_migrate_owner_workspace_confirmation_safety_and_report_hash_parity(tmp_path):
    mod = _load_migration_module()
    src_ws = tmp_path / "source_repo"
    initialize_workspace_from_pack("software_data", src_ws, confirmed=True)
    dest_ws = tmp_path / "external_private_ws"

    # Unconfirmed call writes nothing.
    with pytest.raises(mod.WorkspaceMigrationError, match="Explicit confirmation"):
        mod.migrate_owner_workspace(
            source_root=src_ws,
            destination=dest_ws,
            confirmed=False,
        )
    assert not dest_ws.exists()

    # Destination inside source_root (other than ignored owner_workspace/) is refused.
    with pytest.raises(mod.WorkspaceMigrationError, match="outside the source repository"):
        mod.migrate_owner_workspace(
            source_root=src_ws,
            destination=src_ws / "nested_private",
            confirmed=True,
        )

    # Non-empty destination is refused.
    non_empty = tmp_path / "non_empty"
    non_empty.mkdir()
    (non_empty / "existing.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(mod.WorkspaceMigrationError, match="non-empty"):
        mod.migrate_owner_workspace(
            source_root=src_ws,
            destination=non_empty,
            confirmed=True,
        )

    # Confirmed migration succeeds with exact SHA-256 ranked report parity!
    result = mod.migrate_owner_workspace(
        source_root=src_ws,
        destination=dest_ws,
        confirmed=True,
        include_data=True,
        verify_parity=True,
    )
    assert result.parity is not None
    assert result.parity.matched is True
    assert result.parity.source_sha256 == result.parity.destination_sha256
    assert (dest_ws / "PROFILE.md").is_file()
    assert (dest_ws / "config" / "scoring.yaml").is_file()
    assert (dest_ws / "resumes" / "source" / "MASTER_RESUME.md").is_file()

    # If the real private owner workspace is present at REPO_ROOT, prove parity for it too!
    if (REPO_ROOT / "PROFILE.md").is_file() and (REPO_ROOT / "config" / "scoring.yaml").is_file():
        owner_copy = tmp_path / "owner_parity_copy"
        owner_result = mod.migrate_owner_workspace(
            source_root=REPO_ROOT,
            destination=owner_copy,
            confirmed=True,
            include_data=True,
            verify_parity=True,
        )
        assert owner_result.parity is not None
        assert owner_result.parity.matched is True
        assert owner_result.parity.source_sha256 == owner_result.parity.destination_sha256


def _make_junction_or_skip(link: Path, target: Path) -> None:
    import os
    import subprocess

    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            pytest.skip(f"cannot create junction: {proc.stderr.strip()}")
    else:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"cannot create symlink: {exc}")


def test_migration_refuses_linked_directory_inside_owner_tree(tmp_path):
    mod = _load_migration_module()
    src_ws = tmp_path / "src"
    initialize_workspace_from_pack("software_data", src_ws, confirmed=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.txt").write_text("not part of the workspace", encoding="utf-8")
    _make_junction_or_skip(src_ws / "config" / "linked", outside)
    dest_ws = tmp_path / "dest"
    with pytest.raises(mod.WorkspaceMigrationError, match="symlinked or junction"):
        mod.migrate_owner_workspace(source_root=src_ws, destination=dest_ws, confirmed=True)
    assert not dest_ws.exists()
    assert not list(tmp_path.glob(".owner_ws_stage_*"))


def test_migration_rejects_parity_without_data_and_cli_exits_cleanly(tmp_path, capsys):
    mod = _load_migration_module()
    src_ws = tmp_path / "src"
    initialize_workspace_from_pack("software_data", src_ws, confirmed=True)
    dest_ws = tmp_path / "dest"
    with pytest.raises(mod.WorkspaceMigrationError, match="--skip-parity"):
        mod.migrate_owner_workspace(
            source_root=src_ws, destination=dest_ws, confirmed=True, include_data=False
        )
    rc = mod.main(["--source-root", str(src_ws), "--destination", str(dest_ws), "--confirm", "--no-data"])
    assert rc == 2
    assert "Migration refused" in capsys.readouterr().err
    assert not dest_ws.exists()
    result = mod.migrate_owner_workspace(
        source_root=src_ws,
        destination=dest_ws,
        confirmed=True,
        include_data=False,
        verify_parity=False,
    )
    assert not any(name.startswith("data/") for name in result.files_copied)


def test_migration_staging_dir_is_git_ignored():
    lines = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "owner_workspace/" in lines
    assert ".owner_ws_stage_*/" in lines


def test_cli_refuses_missing_workspace_from_env(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "typo_ws"
    monkeypatch.setenv(WORKSPACE_ENV_VAR, str(missing))
    assert cli.main(["--week", "x", "--output", str(tmp_path / "r.md")]) == 2
    assert "not a directory" in capsys.readouterr().err
    assert not missing.exists()
