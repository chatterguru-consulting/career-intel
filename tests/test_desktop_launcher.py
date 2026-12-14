"""Tests for desktop loopback launcher, OS user-data paths, and gated build packager (Slice E6.3)."""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest

from career_intel.desktop_launcher import (
    APP_DIR_NAME,
    DATA_DIR_ENV,
    LINUX_APP_DIR_NAME,
    DesktopLauncherError,
    build_streamlit_launch_command,
    find_free_loopback_port,
    resolve_resource_root,
    resolve_streamlit_app_script,
    resolve_user_data_dir,
    resolve_workspaces_dir,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_TOOL_PATH = REPO_ROOT / "tools" / "build_desktop_bundle.py"


def _load_build_module():
    spec = importlib.util.spec_from_file_location("build_desktop_bundle", BUILD_TOOL_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_desktop_bundle"] = module
    spec.loader.exec_module(module)
    return module


builder = _load_build_module()


def test_resolve_user_data_dir_across_operating_systems(tmp_path):
    fake_home = tmp_path / "home"

    win_dir = resolve_user_data_dir(
        system="Windows",
        env={"LOCALAPPDATA": str(tmp_path / "LocalAppData")},
        home=fake_home,
    )
    assert win_dir == tmp_path / "LocalAppData" / APP_DIR_NAME

    mac_dir = resolve_user_data_dir(system="Darwin", env={}, home=fake_home)
    assert mac_dir == fake_home / "Library" / "Application Support" / APP_DIR_NAME

    linux_xdg = resolve_user_data_dir(
        system="Linux",
        env={"XDG_DATA_HOME": str(tmp_path / "xdg")},
        home=fake_home,
    )
    assert linux_xdg == tmp_path / "xdg" / LINUX_APP_DIR_NAME

    linux_default = resolve_user_data_dir(system="Linux", env={}, home=fake_home)
    assert linux_default == fake_home / ".local" / "share" / LINUX_APP_DIR_NAME

    override_dir = tmp_path / "custom_data"
    assert (
        resolve_workspaces_dir(
            system="Windows",
            env={DATA_DIR_ENV: str(override_dir)},
            home=fake_home,
        )
        == override_dir / "workspaces"
    )


def test_frozen_meipass_and_source_resource_resolution(tmp_path):
    fake_bundle = tmp_path / "meipass"
    app_file = fake_bundle / "career_intel" / "ui" / "app.py"
    app_file.parent.mkdir(parents=True)
    app_file.write_text("# frozen app\n", encoding="utf-8")

    assert resolve_resource_root(frozen=True, meipass=fake_bundle) == fake_bundle
    assert resolve_streamlit_app_script(frozen=True, meipass=fake_bundle) == app_file

    source_app = resolve_streamlit_app_script(frozen=False)
    assert source_app.is_file()
    assert source_app.name == "app.py"


def test_loopback_port_and_launch_command_reject_external_bind(tmp_path):
    port = find_free_loopback_port("127.0.0.1")
    assert 1 <= port <= 65535

    with pytest.raises(DesktopLauncherError, match="loopback"):
        find_free_loopback_port("0.0.0.0")

    with pytest.raises(DesktopLauncherError, match="loopback"):
        build_streamlit_launch_command(
            app_script=tmp_path / "app.py",
            workspaces_dir=tmp_path / "ws",
            port=8501,
            host="0.0.0.0",
        )

    cmd = build_streamlit_launch_command(
        app_script=tmp_path / "app.py",
        workspaces_dir=tmp_path / "ws",
        port=port,
        python_executable="python",
    )
    assert "--server.address" in cmd
    assert cmd[cmd.index("--server.address") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--theme.base") + 1] == "light"
    assert cmd[cmd.index("--browser.gatherUsageStats") + 1] == "false"
    assert "--workspaces-dir" in cmd


def test_stage_public_source_tree_excludes_owner_files_and_runs_e03_gate(tmp_path):
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "tools").mkdir(parents=True)
    # Copy real E0.3 release gate script into fake_repo.
    (fake_repo / "tools" / "check_public_safe.py").write_text(
        (REPO_ROOT / "tools" / "check_public_safe.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (fake_repo / "src" / "career_intel").mkdir(parents=True)
    (fake_repo / "src" / "career_intel" / "__init__.py").write_text(
        '__version__ = "0.1.0"\n', encoding="utf-8"
    )
    (fake_repo / "examples" / "starter_packs").mkdir(parents=True)
    (fake_repo / "examples" / "starter_packs" / "README.md").write_text(
        "# Starter Packs\n", encoding="utf-8"
    )
    # Owner private files that must NEVER be staged into a public desktop bundle:
    (fake_repo / "PROFILE.md").write_text("# PrivateOwnerSecret9912\n", encoding="utf-8")
    (fake_repo / "resumes" / "source").mkdir(parents=True)
    (fake_repo / "resumes" / "source" / "MASTER_RESUME.md").write_text(
        "PrivateOwnerSecret9912\n", encoding="utf-8"
    )
    (fake_repo / "config").mkdir(parents=True)
    (fake_repo / "config" / "scoring.yaml").write_text(
        "w2_current_baseline: 999999\n", encoding="utf-8"
    )

    private_list = tmp_path / "private_strings.txt"
    private_list.write_text("PrivateOwnerSecret9912\n", encoding="utf-8")

    out_dir = tmp_path / "dist_out"
    exit_code = builder.main(
        [
            "--repo-root",
            str(fake_repo),
            "--output-dir",
            str(out_dir),
            "--private-list",
            str(private_list),
            "--stage-only",
        ]
    )
    assert exit_code == 0

    staged = out_dir / "staged_public_tree"
    assert (staged / "src" / "career_intel" / "__init__.py").is_file()
    assert not (staged / "PROFILE.md").exists()
    assert not (staged / "resumes").exists()
    assert not (staged / "config").exists()

    zip_path = out_dir / "career-intel-public-snapshot.zip"
    sums_path = out_dir / "SHA256SUMS.txt"
    assert zip_path.is_file()
    assert sums_path.is_file()
    assert f"{builder.sha256_file(zip_path)}  {zip_path.name}" in sums_path.read_text(
        encoding="utf-8"
    )
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert "src/career_intel/__init__.py" in zf.namelist()
        assert "PROFILE.md" not in zf.namelist()

    # Now plant the private string inside staged src/ and confirm E0.3 gate fails closed!
    (fake_repo / "src" / "career_intel" / "leak.py").write_text(
        'LEAK = "PrivateOwnerSecret9912"\n', encoding="utf-8"
    )
    with pytest.raises(builder.DesktopBuildError, match="Private-data release gate failed"):
        builder.main(
            [
                "--repo-root",
                str(fake_repo),
                "--output-dir",
                str(tmp_path / "dist_fail"),
                "--private-list",
                str(private_list),
                "--stage-only",
            ]
        )


def _fake_frozen_bundle(tmp_path, monkeypatch) -> Path:
    bundle = tmp_path / "_internal"
    (bundle / "career_intel" / "ui").mkdir(parents=True)
    (bundle / "career_intel" / "ui" / "app.py").write_text("# ui\n", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    return bundle


def test_frozen_app_runs_streamlit_in_process_not_via_python(tmp_path, monkeypatch):
    import subprocess

    from streamlit.web import cli as streamlit_cli

    from career_intel import desktop_launcher

    bundle = _fake_frozen_bundle(tmp_path, monkeypatch)
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path / "user_data"))

    def no_subprocess(*args, **kwargs):
        raise AssertionError("a frozen build has no Python to run '-m streamlit' with")

    seen: dict[str, object] = {}

    def fake_streamlit_main(*, args, prog_name, standalone_mode):
        seen["args"] = args
        raise SystemExit(0)

    monkeypatch.setattr(subprocess, "Popen", no_subprocess)
    monkeypatch.setattr(streamlit_cli, "main", fake_streamlit_main)

    assert desktop_launcher.launch_desktop_app(port=8599, open_browser=False) == 0
    args = seen["args"]
    assert args[0] == "run"
    assert args[1] == str(bundle / "career_intel" / "ui" / "app.py")
    assert args[args.index("--server.address") + 1] == "127.0.0.1"
    assert args[args.index("--global.developmentMode") + 1] == "false"
    assert args[args.index("--workspaces-dir") + 1] == str(tmp_path / "user_data" / "workspaces")


def test_frozen_build_finds_starter_packs_and_directories_inside_the_bundle(
    tmp_path, monkeypatch
):
    from career_intel.company_directory import default_directories_root
    from career_intel.starter_packs import default_starter_packs_root

    bundle = _fake_frozen_bundle(tmp_path, monkeypatch)
    assert default_starter_packs_root() == bundle / "examples" / "starter_packs"
    assert default_directories_root() == bundle / "directories"


def test_source_launch_command_disables_streamlit_development_mode(tmp_path):
    cmd = build_streamlit_launch_command(
        app_script=tmp_path / "app.py",
        workspaces_dir=tmp_path / "ws",
        port=8501,
        python_executable="python",
    )
    assert cmd[:4] == ("python", "-m", "streamlit", "run")
    assert cmd[cmd.index("--global.developmentMode") + 1] == "false"


@pytest.mark.parametrize(
    "system,machine,expected",
    [
        ("Windows", "AMD64", "windows-x64"),
        ("Darwin", "arm64", "macos-arm64"),
        ("Linux", "x86_64", "linux-x64"),
        ("Linux", "aarch64", "linux-arm64"),
    ],
)
def test_release_zip_is_named_for_the_platform_it_was_built_on(system, machine, expected):
    assert builder.platform_tag(system, machine) == expected


def test_pyinstaller_command_collects_the_ui_package_modules(tmp_path):
    cmd = builder.build_pyinstaller_command(
        staged_root=tmp_path, dist_dir=tmp_path / "dist", work_dir=tmp_path / "work"
    )
    assert cmd[cmd.index("--collect-submodules") + 1] == "career_intel"
