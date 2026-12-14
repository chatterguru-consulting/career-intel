"""Integration, concurrency, and lifecycle tests for Hosted Full Workbench (Slice E6.5)."""

from __future__ import annotations

import concurrent.futures
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

import career_intel.hosted_session as hosted_session_mod
from career_intel.hosted_session import (
    HOSTED_PRIVACY_NOTICE,
    HOSTED_TEMP_ROOT_ENV,
    HostedDashboardCache,
    HostedSessionError,
    HostedSessionManager,
    SessionRateLimiter,
    check_hosted_network_rate_limit,
    enforce_hosted_storage_quota,
    enforce_hosted_workspace_limits,
    reset_global_rate_limiter,
    reset_startup_purge_state,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_strict_expiration_pre_create_eviction_and_failed_delete_reporting(tmp_path, monkeypatch):
    manager = HostedSessionManager(
        base_dir=tmp_path / "hosted",
        ttl_seconds=120,
        max_sessions=2,
    )

    s1 = manager.create_session(now=1000.0)
    s2 = manager.create_session(now=1010.0)
    assert len(manager.active_session_ids()) == 2
    assert (s1.workspaces_dir / "software_data" / "resumes" / "source" / "MASTER_RESUME.md").is_file()
    assert (s1.workspaces_dir / "aerospace_rf_hardware" / "resumes" / "source" / "MASTER_RESUME.md").is_file()

    # Creating a 3rd session MUST evict s1 BEFORE allocating s3 so active count never exceeds max_sessions=2.
    s3 = manager.create_session(now=1020.0)
    assert len(manager.active_session_ids()) == 2
    assert not s1.session_root.exists()
    assert s2.session_root.exists()
    assert s3.session_root.exists()

    # touch_session() MUST reject and delete an expired session rather than refreshing it.
    assert manager.touch_session(s2.session_id, now=1200.0) is None
    assert not s2.session_root.exists()

    # If deletion fails (e.g., OS permission error), cleanup MUST NOT falsely report removal.
    def _failing_rmtree(path):
        raise PermissionError("simulated locked file")

    monkeypatch.setattr(shutil, "rmtree", _failing_rmtree)
    removed = manager.cleanup_expired_sessions(now=2000.0)
    assert s3.session_id not in removed
    assert any(sid == s3.session_id for sid, _ in manager.last_cleanup_failures)
    assert s3.session_root.exists()


def test_concurrent_session_creation_respects_cap_and_quotas(tmp_path):
    manager = HostedSessionManager(
        base_dir=tmp_path / "concurrent",
        ttl_seconds=3600,
        max_sessions=4,
    )

    def _worker(idx: int) -> str:
        handle = manager.create_session(now=1000.0 + idx)
        manager.touch_session(handle.session_id, now=1000.5 + idx)
        return handle.session_id

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_worker, i) for i in range(12)]
        ids = [f.result() for f in futures]

    assert len(set(ids)) == 12
    assert len(manager.active_session_ids()) <= 4

    # Workspace count & storage quota enforcement.
    ws_dir = tmp_path / "quota_sess" / "workspaces"
    for i in range(4):
        (ws_dir / f"ws_{i}").mkdir(parents=True)
    with pytest.raises(HostedSessionError, match="limited to 4 workspaces"):
        enforce_hosted_workspace_limits(ws_dir, max_workspaces=4)

    small_ws = tmp_path / "size_sess" / "workspaces"
    (small_ws / "ws_0").mkdir(parents=True)
    (small_ws / "ws_0" / "big.bin").write_bytes(b"x" * 2048)
    with pytest.raises(HostedSessionError, match="storage limit"):
        enforce_hosted_workspace_limits(small_ws, max_workspaces=4, max_storage_bytes=1024)


def test_hosted_dashboard_cache_and_dual_rate_limiters(tmp_path):
    cache_a = HostedDashboardCache(max_entries=2)
    cache_b = HostedDashboardCache(max_entries=2)
    loads: list[str] = []

    def _loader(root: Path) -> str:
        loads.append(root.name)
        return f"model:{root.name}"

    ws1 = tmp_path / "ws1"
    ws1.mkdir()
    assert cache_a.get_or_load(ws1, ("fp1",), _loader) == "model:ws1"
    assert cache_a.get_or_load(ws1, ("fp1",), _loader) == "model:ws1"
    assert len(loads) == 1
    assert cache_b.get_or_load(ws1, ("fp1",), _loader) == "model:ws1"
    assert len(loads) == 2

    # Per-session + server-wide rate limiters both enforce cleanly without leaking slots on failure.
    reset_global_rate_limiter(max_calls=2, window_seconds=60)
    state_a = {
        "career_intel_hosted_mode": True,
        "career_intel_hosted_rate_limiter": SessionRateLimiter(max_calls=1, window_seconds=60),
    }
    state_b = {
        "career_intel_hosted_mode": True,
        "career_intel_hosted_rate_limiter": SessionRateLimiter(max_calls=5, window_seconds=60),
    }
    assert check_hosted_network_rate_limit(state_a, now=100.0) == (0, 1)
    # Session A hits its per-session cap -> MUST NOT consume global slot.
    with pytest.raises(HostedSessionError, match="session rate limit"):
        check_hosted_network_rate_limit(state_a, now=101.0)
    # Session B still has 1 global slot left, then hits server-wide cap.
    assert check_hosted_network_rate_limit(state_b, now=102.0) == (4, 0)
    with pytest.raises(HostedSessionError, match="server-wide rate limit"):
        check_hosted_network_rate_limit(state_b, now=103.0)
    reset_global_rate_limiter()


def test_hosted_app_workspace_switch_preserves_session_and_reset_deletes_old_dir(tmp_path, monkeypatch):
    hosted_root = tmp_path / "hosted_e2e"
    monkeypatch.setenv(HOSTED_TEMP_ROOT_ENV, str(hosted_root))

    at = AppTest.from_file(str(REPO_ROOT / "streamlit_app.py"), default_timeout=20)
    at.run()
    assert not at.exception
    assert any(HOSTED_PRIVACY_NOTICE == box.value for box in at.info)

    initial_session_id = str(at.session_state["career_intel_hosted_session_id"])
    initial_ws_dir = Path(str(at.session_state["career_intel_hosted_workspaces_dir"]))
    initial_active = Path(str(at.session_state["career_intel_active_workspace"]))
    assert initial_ws_dir.is_dir()
    assert initial_active.parent == initial_ws_dir

    # Switch between the two starter packs (Devon Park <-> Jordan Alvarez) and rerun.
    ws_selector = at.sidebar.selectbox[0]
    other_idx = 1 if ws_selector.index == 0 else 0
    ws_selector.select_index(other_idx).run()
    assert not at.exception

    # Hosted session ID and workspaces_dir MUST be preserved across normal workspace switches!
    assert str(at.session_state["career_intel_hosted_session_id"]) == initial_session_id
    assert Path(str(at.session_state["career_intel_hosted_workspaces_dir"])) == initial_ws_dir
    switched_active = Path(str(at.session_state["career_intel_active_workspace"]))
    assert switched_active != initial_active
    assert switched_active.parent == initial_ws_dir

    # Click "Reset Demo Session" and verify the old temp directory is deleted on disk.
    reset_btn = next(b for b in at.sidebar.button if b.label == "Reset Demo Session")
    reset_btn.click().run()
    assert not at.exception
    new_session_id = str(at.session_state["career_intel_hosted_session_id"])
    assert new_session_id != initial_session_id
    assert not initial_ws_dir.parent.exists()
    new_ws_dir = Path(str(at.session_state["career_intel_hosted_workspaces_dir"]))
    assert Path(str(at.session_state["career_intel_active_workspace"])).parent == new_ws_dir


def test_hosted_find_jobs_rate_limit_blocks_network_call(tmp_path, monkeypatch):
    import career_intel.ui.pages.discovery as discovery_page

    hosted_root = tmp_path / "hosted_ratelimit"
    monkeypatch.setenv(HOSTED_TEMP_ROOT_ENV, str(hosted_root))
    reset_global_rate_limiter(max_calls=10, window_seconds=3600)

    fake_sources = [
        SimpleNamespace(company="Cedar Cloud", provider="greenhouse", priority="high")
    ]
    monkeypatch.setattr(discovery_page, "load_discovery_source_options", lambda root: fake_sources)
    monkeypatch.setattr(discovery_page, "load_cached_discovery_preview", lambda *a, **k: None)

    network_calls: list[tuple] = []

    def _spy_preview(*args, **kwargs):
        network_calls.append((args, kwargs))
        raise discovery_page.DiscoveryPreviewError("mocked network stop")

    monkeypatch.setattr(discovery_page, "run_discovery_preview", _spy_preview)

    at = AppTest.from_file(str(REPO_ROOT / "streamlit_app.py"), default_timeout=20)
    at.run()
    assert not at.exception

    # Exhaust this session's rate limiter (0 calls remaining).
    exhausted = SessionRateLimiter(max_calls=1, window_seconds=3600)
    exhausted.check_and_record()
    at.session_state["career_intel_hosted_rate_limiter"] = exhausted

    # Navigate to Find Jobs, confirm checkbox, and click "Refresh public jobs".
    at.sidebar.radio[0].set_value("Find Jobs").run()
    assert not at.exception
    at.checkbox[0].check().run()
    refresh_btn = next(b for b in at.button if b.label == "Refresh public jobs")
    refresh_btn.click().run()
    assert not at.exception

    # Rate limit warning must be displayed and ZERO calls made to run_discovery_preview!
    assert any("rate limit reached" in w.value.casefold() for w in at.warning)
    assert network_calls == []
    reset_global_rate_limiter()


def test_startup_purge_and_capacity_refusal_on_delete_failure(tmp_path, monkeypatch):
    base_dir = tmp_path / "hosted_startup"
    manager = HostedSessionManager(base_dir=base_dir, ttl_seconds=3600, max_sessions=2)
    reset_startup_purge_state()

    # Simulate leftover sessions from before a server restart.
    stale_a = manager.create_session(now=1000.0)
    stale_b = manager.create_session(now=1010.0)
    assert len(manager.active_session_ids()) == 2

    # First startup purge removes all leftover sess-* dirs; second call in same process is a no-op.
    purged = manager.purge_all_sessions_on_startup()
    assert set(purged) == {stale_a.session_id, stale_b.session_id}
    assert manager.active_session_ids() == ()

    fresh_1 = manager.create_session(now=2000.0)
    fresh_2 = manager.create_session(now=2010.0)
    assert manager.purge_all_sessions_on_startup() == ()
    assert set(manager.active_session_ids()) == {fresh_1.session_id, fresh_2.session_id}

    # If deletion fails while at capacity (2/2), create_session MUST refuse instead of exceeding max_sessions.
    def _failing_rmtree(path):
        raise PermissionError("simulated locked directory")

    monkeypatch.setattr(shutil, "rmtree", _failing_rmtree)
    with pytest.raises(HostedSessionError, match="active session capacity"):
        manager.create_session(now=2020.0)
    assert len(manager.active_session_ids()) == 2
    reset_startup_purge_state()


def test_hosted_storage_quota_blocks_write_pages_across_workbench(tmp_path, monkeypatch):
    hosted_root = tmp_path / "hosted_quota_ui"
    monkeypatch.setenv(HOSTED_TEMP_ROOT_ENV, str(hosted_root))
    reset_startup_purge_state()

    at = AppTest.from_file(str(REPO_ROOT / "streamlit_app.py"), default_timeout=20)
    at.run()
    assert not at.exception

    # Drop storage quota below the seeded workspace size so any write-capable page must be blocked.
    session_root = Path(str(at.session_state["career_intel_hosted_workspaces_dir"])).parent
    monkeypatch.setattr(hosted_session_mod, "MAX_SESSION_STORAGE_BYTES", 1024)
    with pytest.raises(HostedSessionError, match="storage limit"):
        enforce_hosted_storage_quota(session_root)

    # Read-only Overview remains accessible, while write-capable Find Jobs & Resume Studio are blocked.
    at.sidebar.radio[0].set_value("Find Jobs").run()
    assert not at.exception
    assert any("storage limit" in w.value.casefold() for w in at.warning)

    at.sidebar.radio[0].set_value("Resume Studio").run()
    assert not at.exception
    assert any("storage limit" in w.value.casefold() for w in at.warning)

    at.sidebar.radio[0].set_value("Overview").run()
    assert not at.exception
    assert not any("storage limit" in w.value.casefold() for w in at.warning)


def test_hosted_deploy_files_are_strictly_allowlisted_and_clean_snapshot_excludes_secrets(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "export_public_snapshot", REPO_ROOT / "tools" / "export_public_snapshot.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    for root_file in (
        "streamlit_app.py",
        "requirements.txt",
        "Dockerfile",
        "render.yaml",
        ".streamlit/config.toml",
    ):
        assert root_file in mod.ALLOWLIST_ROOT_FILES
        assert (REPO_ROOT / root_file).is_file()
    # Whole .streamlit directory MUST NOT be allowlisted (only .streamlit/config.toml).
    assert ".streamlit" not in mod.ALLOWLIST_DIRS
    assert mod._is_allowlisted(".streamlit/config.toml") is True
    assert mod._is_allowlisted(".streamlit/secrets.toml") is False
    assert mod._is_allowlisted(".streamlit/custom.toml") is False

    # End-to-end clean snapshot export verification on a synthetic git repo mirroring hosted deploy layout.
    if shutil.which("git") is None:
        return
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()

    def _git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Devon Park",
                "-c",
                "user.email=devon.park@example.com",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=fake_repo,
            check=True,
            capture_output=True,
        )

    _git("init", "-q")
    for rel in (
        "streamlit_app.py",
        "requirements.txt",
        "Dockerfile",
        "render.yaml",
        ".streamlit/config.toml",
        "pyproject.toml",
    ):
        target = fake_repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, target)
    (fake_repo / ".streamlit" / "secrets.toml").write_text('api_key = "SHOULD_NOT_EXPORT"\n', encoding="utf-8")
    (fake_repo / "src" / "career_intel").mkdir(parents=True)
    (fake_repo / "src" / "career_intel" / "__init__.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
    _git("add", "-A")
    _git("commit", "-q", "-m", "fixture")

    priv_list = tmp_path / "private_terms.txt"
    priv_list.write_text("SYNTHETIC_PRIVATE_MARKER_999\n", encoding="utf-8")
    dest = tmp_path / "clean_snapshot"
    result = mod.export_public_snapshot(
        source_root=fake_repo,
        destination=dest,
        private_list=priv_list,
        confirmed=True,
    )
    assert result.gate_passed is True
    assert (dest / ".streamlit" / "config.toml").is_file()
    assert not (dest / ".streamlit" / "secrets.toml").exists()
    assert (dest / "streamlit_app.py").is_file()
    assert (dest / "requirements.txt").is_file()
    assert (dest / "Dockerfile").is_file()
    assert (dest / "render.yaml").is_file()


def test_app_style_never_hides_sidebar_expand_toolbar():
    app_source = (REPO_ROOT / "src" / "career_intel" / "ui" / "app.py").read_text(encoding="utf-8")
    assert '[data-testid="stToolbar"] { display: none; }' not in app_source
    assert '[data-testid="stExpandSidebarButton"]' in app_source
    assert ".react-aria-ComboBox" in app_source
