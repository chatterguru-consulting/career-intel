"""Loopback-only desktop app launcher and OS user-data path resolver (Slice E6.3)."""

from __future__ import annotations

import argparse
import os
import platform
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# Absolute import: PyInstaller runs this file as the entry script, not as a package module.
from career_intel.resources import resource_root

APP_DIR_NAME = "ChatterguruCareerIntel"
LINUX_APP_DIR_NAME = "chatterguru-career-intel"
DATA_DIR_ENV = "CAREER_INTEL_DATA_DIR"
LOOPBACK_HOST = "127.0.0.1"
ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


class DesktopLauncherError(RuntimeError):
    """Raised when desktop launcher configuration or startup fails safely."""


@dataclass(frozen=True)
class DesktopLaunchConfig:
    """Resolved runtime paths and loopback server settings for the desktop app."""

    app_script: Path
    user_data_dir: Path
    workspaces_dir: Path
    host: str
    port: int

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


def _require_loopback_host(host: str) -> str:
    cleaned = str(host or "").strip().lower()
    if cleaned not in ALLOWED_LOOPBACK_HOSTS:
        raise DesktopLauncherError(
            f"Desktop app must bind only to loopback (127.0.0.1), refusing host {host!r}."
        )
    return cleaned


def resolve_user_data_dir(
    *,
    system: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Resolve the OS-native per-user data directory (never inside the app install dir)."""
    environ = os.environ if env is None else env
    override = str(environ.get(DATA_DIR_ENV, "")).strip()
    if override:
        override_path = Path(override).expanduser()
        if override_path.is_symlink():
            raise DesktopLauncherError(
                f"Refusing symlinked {DATA_DIR_ENV} directory: {override_path}"
            )
        return override_path

    user_home = Path.home() if home is None else Path(home)
    os_name = (platform.system() if system is None else system).strip().lower()

    if os_name == "windows":
        local_app_data = str(environ.get("LOCALAPPDATA", "")).strip()
        if local_app_data:
            return Path(local_app_data) / APP_DIR_NAME
        return user_home / "AppData" / "Local" / APP_DIR_NAME

    if os_name == "darwin":
        return user_home / "Library" / "Application Support" / APP_DIR_NAME

    xdg_data = str(environ.get("XDG_DATA_HOME", "")).strip()
    if xdg_data:
        return Path(xdg_data) / LINUX_APP_DIR_NAME
    return user_home / ".local" / "share" / LINUX_APP_DIR_NAME


def resolve_workspaces_dir(
    *,
    system: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the user's isolated workspaces container folder."""
    return resolve_user_data_dir(system=system, env=env, home=home) / "workspaces"


def resolve_resource_root(
    *,
    frozen: bool | None = None,
    meipass: str | Path | None = None,
) -> Path:
    """Resolve bundled resources under PyInstaller (_MEIPASS) or source checkout."""
    return resource_root(frozen=frozen, meipass=meipass)


def resolve_streamlit_app_script(
    *,
    frozen: bool | None = None,
    meipass: str | Path | None = None,
) -> Path:
    """Locate src/career_intel/ui/app.py in either frozen bundle or source tree."""
    root = resolve_resource_root(frozen=frozen, meipass=meipass)
    for candidate in (
        root / "career_intel" / "ui" / "app.py",
        root / "src" / "career_intel" / "ui" / "app.py",
        Path(__file__).resolve().parent / "ui" / "app.py",
    ):
        if candidate.is_file():
            return candidate
    raise DesktopLauncherError(f"Could not locate Streamlit UI entrypoint under {root}.")


def find_free_loopback_port(host: str = LOOPBACK_HOST) -> int:
    """Allocate an available ephemeral TCP port bound strictly to loopback."""
    safe_host = _require_loopback_host(host)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((safe_host, 0))
        sock.listen(1)
        return int(sock.getsockname()[1])


def build_streamlit_cli_args(
    *,
    app_script: Path,
    workspaces_dir: Path,
    port: int,
    host: str = LOOPBACK_HOST,
) -> tuple[str, ...]:
    """Build the ``streamlit run ...`` arguments for a loopback-only server."""
    safe_host = _require_loopback_host(host)
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise DesktopLauncherError(f"Port must be an integer between 1 and 65535 (got {port!r}).")

    ws_str = str(Path(workspaces_dir))
    return (
        "run",
        str(Path(app_script)),
        "--server.address",
        safe_host,
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        # A PyInstaller build is not a site-packages install, so Streamlit would
        # otherwise assume development mode and refuse --server.port.
        "--global.developmentMode",
        "false",
        "--browser.gatherUsageStats",
        "false",
        "--theme.base",
        "light",
        "--",
        "--root",
        ws_str,
        "--workspaces-dir",
        ws_str,
    )


def build_streamlit_launch_command(
    *,
    app_script: Path,
    workspaces_dir: Path,
    port: int,
    host: str = LOOPBACK_HOST,
    python_executable: str | None = None,
) -> tuple[str, ...]:
    """Build the ``python -m streamlit run ...`` command for a source checkout."""
    cli_args = build_streamlit_cli_args(
        app_script=app_script, workspaces_dir=workspaces_dir, port=port, host=host
    )
    return (python_executable or sys.executable, "-m", "streamlit", *cli_args)


def wait_for_loopback_server(
    port: int,
    *,
    host: str = LOOPBACK_HOST,
    timeout_seconds: float = 15.0,
    poll_interval: float = 0.2,
) -> bool:
    """Poll loopback TCP port until accepting connections or timeout expires."""
    safe_host = _require_loopback_host(host)
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((safe_host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(poll_interval)
    return False


def prepare_launch_config(
    *,
    workspaces_dir: Path | None = None,
    port: int | None = None,
    host: str = LOOPBACK_HOST,
) -> DesktopLaunchConfig:
    """Prepare directories, free loopback port, and UI entrypoint path."""
    safe_host = _require_loopback_host(host)
    user_data_dir = resolve_user_data_dir()
    resolved_ws = (
        Path(workspaces_dir).expanduser().resolve()
        if workspaces_dir is not None
        else resolve_workspaces_dir()
    )
    resolved_ws.mkdir(parents=True, exist_ok=True)
    app_script = resolve_streamlit_app_script()
    chosen_port = find_free_loopback_port(safe_host) if port is None else port
    return DesktopLaunchConfig(
        app_script=app_script,
        user_data_dir=user_data_dir,
        workspaces_dir=resolved_ws,
        host=safe_host,
        port=chosen_port,
    )


def launch_desktop_app(
    *,
    workspaces_dir: Path | None = None,
    port: int | None = None,
    open_browser: bool = True,
) -> int:
    """Launch the local Streamlit UI on 127.0.0.1 and clean up on exit."""
    config = prepare_launch_config(workspaces_dir=workspaces_dir, port=port)
    if getattr(sys, "frozen", False):
        # In a PyInstaller build sys.executable is this app, not Python, so
        # "-m streamlit" cannot work: run Streamlit inside this process instead.
        return _run_streamlit_in_process(config, open_browser=open_browser)
    cmd = build_streamlit_launch_command(
        app_script=config.app_script,
        workspaces_dir=config.workspaces_dir,
        port=config.port,
        host=config.host,
    )
    proc = subprocess.Popen(cmd)
    try:
        if open_browser and wait_for_loopback_server(config.port, host=config.host):
            webbrowser.open(config.url)
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return 0


def _open_browser_when_ready(config: DesktopLaunchConfig) -> None:
    if wait_for_loopback_server(config.port, host=config.host):
        webbrowser.open(config.url)


def _run_streamlit_in_process(config: DesktopLaunchConfig, *, open_browser: bool) -> int:
    from streamlit.web import cli as streamlit_cli

    cli_args = build_streamlit_cli_args(
        app_script=config.app_script,
        workspaces_dir=config.workspaces_dir,
        port=config.port,
        host=config.host,
    )
    if open_browser:
        threading.Thread(
            target=_open_browser_when_ready, args=(config,), daemon=True
        ).start()
    try:
        streamlit_cli.main(args=list(cli_args), prog_name="streamlit", standalone_mode=True)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="career-intel-desktop",
        description="Launch Career Intel locally on 127.0.0.1 using your OS user-data folder.",
    )
    parser.add_argument(
        "--workspaces-dir",
        type=Path,
        default=None,
        help="Override workspaces directory (defaults to OS user-data folder).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Optional explicit loopback port (defaults to an automatic free port).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the system web browser automatically.",
    )
    args = parser.parse_args(argv)
    return launch_desktop_app(
        workspaces_dir=args.workspaces_dir,
        port=args.port,
        open_browser=not args.no_browser,
    )


if __name__ == "__main__":
    raise SystemExit(main())
