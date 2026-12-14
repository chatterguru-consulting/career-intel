"""Per-session temp workspaces, session-scoped caching, and rate limiting for hosted mode (Slice E6.5).

Isolates every hosted browser visitor in a dedicated temporary directory seeded
strictly from public-safe starter packs (never touching owner private files),
coordinates creation/eviction/expiration safely across concurrent requests,
scopes dashboard caching to the active session instead of global shared state,
and enforces both per-session and application-wide live-discovery rate limits.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .starter_packs import initialize_workspace_from_pack

HOSTED_MODE_ENV = "CAREER_INTEL_HOSTED_MODE"
HOSTED_TEMP_ROOT_ENV = "CAREER_INTEL_HOSTED_TEMP_ROOT"
HOSTED_PRESERVED_SESSION_KEYS: frozenset[str] = frozenset(
    {
        "career_intel_hosted_mode",
        "career_intel_hosted_session_id",
        "career_intel_hosted_workspaces_dir",
        "career_intel_hosted_cache",
        "career_intel_hosted_rate_limiter",
    }
)
DEFAULT_SESSION_TTL_SECONDS = 3600
DEFAULT_MAX_ACTIVE_SESSIONS = 40
DEFAULT_MAX_DISCOVERY_CALLS_PER_SESSION = 15
DEFAULT_GLOBAL_DISCOVERY_CALLS_PER_HOUR = 60
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 3600
DEFAULT_CLEANUP_INTERVAL_SECONDS = 30
MAX_WORKSPACES_PER_HOSTED_SESSION = 4
MAX_SESSION_STORAGE_BYTES = 25 * 1024 * 1024  # 25 MiB per hosted session
HOSTED_WRITE_PAGES: frozenset[str] = frozenset(
    {
        "Discover Companies",
        "Find Jobs",
        "Companies & Coverage",
        "Add Official Job",
        "Review Inbox",
        "Pursuits",
        "Resume Studio",
        "Set Up Workspace",
    }
)
DEFAULT_SEED_PACKS: tuple[str, ...] = ("software_data", "aerospace_rf_hardware")

_SESSION_ID_RE = re.compile(r"^sess-[a-f0-9]{16,32}$")
_LAST_ACTIVE_FILE = ".last_active"

HOSTED_PRIVACY_NOTICE = (
    "Hosted Demo Mode: Your session runs in a temporary directory on the demo server "
    "(not purely in browser memory). Session files are removed when you click Reset Demo Session, "
    "after 1 hour of inactivity while the server is running, or on server restart. "
    "Live public job scans are rate-limited per session and across the demo server. "
    "Do not paste private API keys or sensitive personal documents here — run the local "
    "Desktop App for 100% on-device privacy."
)

_SESSION_LOCK = threading.RLock()
_STARTUP_PURGED_DIRS: set[str] = set()
_GLOBAL_RATE_LIMITER_LOCK = threading.Lock()
_GLOBAL_RATE_LIMITER: SessionRateLimiter | None = None
_SWEEPER_LOCK = threading.Lock()
_ACTIVE_SWEEPERS: dict[str, threading.Thread] = {}


def reset_startup_purge_state() -> None:
    """Clear the per-process startup purge guard (intended for tests)."""
    with _SESSION_LOCK:
        _STARTUP_PURGED_DIRS.clear()


class HostedSessionError(RuntimeError):
    """Raised when hosted session creation, validation, quota, or rate-limiting fails."""


@dataclass(frozen=True)
class HostedSessionHandle:
    """Paths and metadata for one isolated hosted browser session."""

    session_id: str
    session_root: Path
    workspaces_dir: Path
    default_workspace: Path


class HostedDashboardCache:
    """Session-scoped in-memory dashboard cache (never shared across visitors)."""

    def __init__(self, max_entries: int = 3) -> None:
        self._max_entries = max(1, int(max_entries))
        self._entries: dict[tuple[str, tuple[Any, ...]], Any] = {}
        self._order: list[tuple[str, tuple[Any, ...]]] = []

    def get_or_load(
        self,
        root: Path,
        fingerprint: tuple[Any, ...],
        loader: Callable[[Path], Any],
    ) -> Any:
        key = (str(Path(root).expanduser().resolve()), fingerprint)
        if key in self._entries:
            return self._entries[key]
        value = loader(Path(root))
        self._entries[key] = value
        self._order.append(key)
        while len(self._order) > self._max_entries:
            oldest = self._order.pop(0)
            self._entries.pop(oldest, None)
        return value

    def clear(self) -> None:
        self._entries.clear()
        self._order.clear()

    def __len__(self) -> int:
        return len(self._entries)


class SessionRateLimiter:
    """Thread-safe sliding-window rate limiter bounding live network actions."""

    def __init__(
        self,
        *,
        max_calls: int = DEFAULT_MAX_DISCOVERY_CALLS_PER_SESSION,
        window_seconds: int = DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
        scope_label: str = "session",
    ) -> None:
        if max_calls < 1 or window_seconds < 1:
            raise HostedSessionError("Rate limiter max_calls and window_seconds must be positive.")
        self.max_calls = int(max_calls)
        self.window_seconds = int(window_seconds)
        self.scope_label = str(scope_label or "session")
        self._lock = threading.Lock()
        self._timestamps: list[float] = []

    def _prune_unlocked(self, now: float) -> None:
        cutoff = now - self.window_seconds
        self._timestamps = [ts for ts in self._timestamps if ts > cutoff]

    def remaining(self, *, now: float | None = None) -> int:
        current = time.time() if now is None else float(now)
        with self._lock:
            self._prune_unlocked(current)
            return max(0, self.max_calls - len(self._timestamps))

    def can_consume(self, *, now: float | None = None) -> bool:
        return self.remaining(now=now) > 0

    def check_and_record(self, *, now: float | None = None) -> int:
        """Consume one unit or raise HostedSessionError when the cap is reached."""
        current = time.time() if now is None else float(now)
        with self._lock:
            self._prune_unlocked(current)
            if len(self._timestamps) >= self.max_calls:
                raise HostedSessionError(
                    f"Hosted demo {self.scope_label} rate limit reached "
                    f"({self.max_calls} live scans per hour). "
                    "Wait before scanning again or run the local Desktop App with no shared limits."
                )
            self._timestamps.append(current)
            return max(0, self.max_calls - len(self._timestamps))


def get_global_rate_limiter() -> SessionRateLimiter:
    """Return the process-wide rate limiter shared across all hosted sessions."""
    global _GLOBAL_RATE_LIMITER
    with _GLOBAL_RATE_LIMITER_LOCK:
        if _GLOBAL_RATE_LIMITER is None:
            _GLOBAL_RATE_LIMITER = SessionRateLimiter(
                max_calls=DEFAULT_GLOBAL_DISCOVERY_CALLS_PER_HOUR,
                window_seconds=DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
                scope_label="server-wide",
            )
        return _GLOBAL_RATE_LIMITER


def reset_global_rate_limiter(
    *,
    max_calls: int = DEFAULT_GLOBAL_DISCOVERY_CALLS_PER_HOUR,
    window_seconds: int = DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
) -> SessionRateLimiter:
    """Reset the process-wide hosted rate limiter (for tests or server configuration)."""
    global _GLOBAL_RATE_LIMITER
    with _GLOBAL_RATE_LIMITER_LOCK:
        _GLOBAL_RATE_LIMITER = SessionRateLimiter(
            max_calls=max_calls,
            window_seconds=window_seconds,
            scope_label="server-wide",
        )
        return _GLOBAL_RATE_LIMITER


def check_hosted_network_rate_limit(
    session_state: MutableMapping[str, Any],
    *,
    now: float | None = None,
) -> tuple[int, int] | None:
    """Enforce both per-session and app-wide rate limits when running in hosted mode.

    Returns ``None`` in local (non-hosted) mode. In hosted mode, checks both
    limiters atomically before consuming a slot so a rejected request consumes
    neither limiter and makes zero network calls.
    """
    if not session_state.get("career_intel_hosted_mode"):
        return None

    current = time.time() if now is None else float(now)
    session_limiter = session_state.get("career_intel_hosted_rate_limiter")
    if not isinstance(session_limiter, SessionRateLimiter):
        session_limiter = SessionRateLimiter(
            max_calls=DEFAULT_MAX_DISCOVERY_CALLS_PER_SESSION,
            window_seconds=DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
            scope_label="session",
        )
        session_state["career_intel_hosted_rate_limiter"] = session_limiter

    global_limiter = get_global_rate_limiter()
    with _GLOBAL_RATE_LIMITER_LOCK:
        if not session_limiter.can_consume(now=current):
            # Trigger the exact error message without modifying global_limiter.
            session_limiter.check_and_record(now=current)
        if not global_limiter.can_consume(now=current):
            global_limiter.check_and_record(now=current)
        sess_rem = session_limiter.check_and_record(now=current)
        glob_rem = global_limiter.check_and_record(now=current)
    return sess_rem, glob_rem


def session_storage_bytes(session_root: Path) -> int:
    """Compute total regular-file bytes inside one hosted session directory."""
    root = Path(session_root)
    if not root.exists():
        return 0
    total = 0
    for dirpath, _, filenames in os.walk(root, followlinks=False):
        for fname in filenames:
            fpath = Path(dirpath) / fname
            if fpath.is_symlink():
                continue
            try:
                total += fpath.stat().st_size
            except OSError:
                pass
    return total


def enforce_hosted_storage_quota(
    session_root: Path,
    *,
    max_storage_bytes: int | None = None,
) -> int:
    """Enforce the per-session disk storage quota before hosted write operations."""
    limit = MAX_SESSION_STORAGE_BYTES if max_storage_bytes is None else int(max_storage_bytes)
    used = session_storage_bytes(session_root)
    if used >= limit:
        limit_mib = max(1, limit // (1024 * 1024)) if limit >= 1024 * 1024 else limit
        unit = "MiB" if limit >= 1024 * 1024 else "bytes"
        raise HostedSessionError(
            f"Hosted demo session storage limit ({limit_mib} {unit}) reached. "
            "Click Reset Demo Session to start fresh."
        )
    return used


def enforce_hosted_workspace_limits(
    workspaces_dir: Path,
    *,
    max_workspaces: int = MAX_WORKSPACES_PER_HOSTED_SESSION,
    max_storage_bytes: int | None = None,
) -> None:
    """Enforce workspace-count and disk-storage limits inside a hosted session."""
    ws_dir = Path(workspaces_dir)
    if ws_dir.exists():
        count = sum(1 for child in ws_dir.iterdir() if child.is_dir() and not child.is_symlink())
        if count >= max_workspaces:
            raise HostedSessionError(
                f"Hosted demo sessions are limited to {max_workspaces} workspaces. "
                "Switch workspaces, click Reset Demo Session, or run the local Desktop App."
            )
    enforce_hosted_storage_quota(ws_dir.parent, max_storage_bytes=max_storage_bytes)


def default_hosted_temp_root() -> Path:
    override = str(os.environ.get(HOSTED_TEMP_ROOT_ENV, "")).strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path(tempfile.gettempdir()) / "career_intel_hosted_sessions"


def _validate_session_id(session_id: str) -> str:
    cleaned = str(session_id or "").strip()
    if not _SESSION_ID_RE.fullmatch(cleaned):
        raise HostedSessionError(f"Invalid hosted session identifier: {session_id!r}")
    return cleaned


def _remove_dir_verified(path: Path) -> tuple[bool, str]:
    """Delete a directory tree and verify it is actually gone (never silently ignore errors)."""
    if not path.exists():
        return True, ""
    try:
        shutil.rmtree(path)
    except OSError as exc:
        return False, str(exc)
    if path.exists():
        return False, f"Directory still exists after removal attempt: {path}"
    return True, ""


class HostedSessionManager:
    """Thread-safe manager for isolated per-session temporary workspace directories."""

    def __init__(
        self,
        base_dir: Path | None = None,
        *,
        ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
        max_sessions: int = DEFAULT_MAX_ACTIVE_SESSIONS,
        seed_packs: Sequence[str] = DEFAULT_SEED_PACKS,
        packs_root: Path | None = None,
        cleanup_interval_seconds: int = DEFAULT_CLEANUP_INTERVAL_SECONDS,
    ) -> None:
        self.base_dir = Path(base_dir or default_hosted_temp_root()).expanduser().resolve()
        if self.base_dir.is_symlink():
            raise HostedSessionError(f"Refusing symlinked hosted session root: {self.base_dir}")
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.max_sessions = max(1, int(max_sessions))
        self.seed_packs = tuple(seed_packs) or DEFAULT_SEED_PACKS
        self.packs_root = packs_root
        self.cleanup_interval_seconds = max(1, int(cleanup_interval_seconds))
        self._last_sweep_at: float = 0.0
        self.last_cleanup_failures: tuple[tuple[str, str], ...] = ()

    def _session_path(self, session_id: str) -> Path:
        sid = _validate_session_id(session_id)
        path = (self.base_dir / sid).resolve()
        try:
            path.relative_to(self.base_dir)
        except ValueError as exc:
            raise HostedSessionError(f"Session path escapes base directory: {session_id!r}") from exc
        return path

    def _write_heartbeat(self, session_root: Path, *, now: float | None = None) -> None:
        ts = time.time() if now is None else float(now)
        marker = session_root / _LAST_ACTIVE_FILE
        marker.write_text(f"{ts:.3f}\n", encoding="utf-8")

    def _read_heartbeat(self, session_root: Path) -> float:
        marker = session_root / _LAST_ACTIVE_FILE
        try:
            return float(marker.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            try:
                return session_root.stat().st_mtime
            except OSError:
                return 0.0

    def _cleanup_unlocked(
        self,
        *,
        now: float,
        max_keep: int | None = None,
    ) -> tuple[str, ...]:
        if not self.base_dir.exists():
            self.last_cleanup_failures = ()
            return ()

        keep_limit = self.max_sessions if max_keep is None else max(0, int(max_keep))
        removed: list[str] = []
        failures: list[tuple[str, str]] = []
        active: list[tuple[float, Path]] = []

        for child in sorted(self.base_dir.iterdir(), key=lambda p: p.name):
            if child.is_symlink() or not child.is_dir():
                continue
            if not _SESSION_ID_RE.fullmatch(child.name):
                continue
            last_seen = self._read_heartbeat(child)
            if (now - last_seen) >= self.ttl_seconds:
                ok, err = _remove_dir_verified(child)
                if ok:
                    removed.append(child.name)
                else:
                    failures.append((child.name, err))
            else:
                active.append((last_seen, child))

        if len(active) > keep_limit:
            active.sort(key=lambda pair: pair[0])
            excess = len(active) - keep_limit
            for _, victim in active[:excess]:
                ok, err = _remove_dir_verified(victim)
                if ok:
                    removed.append(victim.name)
                else:
                    failures.append((victim.name, err))

        self._last_sweep_at = now
        self.last_cleanup_failures = tuple(failures)
        return tuple(removed)

    def cleanup_expired_sessions(
        self,
        *,
        now: float | None = None,
        max_keep: int | None = None,
    ) -> tuple[str, ...]:
        """Delete expired temp session directories and enforce session cap atomically."""
        current = time.time() if now is None else float(now)
        with _SESSION_LOCK:
            return self._cleanup_unlocked(now=current, max_keep=max_keep)

    def ensure_background_sweeper(self, *, interval_seconds: int = 300) -> None:
        """Start one lightweight daemon sweeper thread per base_dir to purge idle sessions."""
        key = str(self.base_dir)
        sleep_s = max(10, int(interval_seconds))
        with _SWEEPER_LOCK:
            existing = _ACTIVE_SWEEPERS.get(key)
            if existing is not None and existing.is_alive():
                return

            def _loop() -> None:
                while True:
                    time.sleep(sleep_s)
                    try:
                        self.cleanup_expired_sessions()
                    except Exception:
                        pass

            worker = threading.Thread(
                target=_loop,
                name=f"career-intel-sweeper-{abs(hash(key)) % 10000}",
                daemon=True,
            )
            worker.start()
            _ACTIVE_SWEEPERS[key] = worker

    def _active_session_dirs_unlocked(self) -> tuple[Path, ...]:
        if not self.base_dir.exists():
            return ()
        return tuple(
            child
            for child in sorted(self.base_dir.iterdir(), key=lambda p: p.name)
            if child.is_dir() and not child.is_symlink() and _SESSION_ID_RE.fullmatch(child.name)
        )

    def purge_all_sessions_on_startup(self) -> tuple[str, ...]:
        """Purge leftover temp session directories once per process startup for ``base_dir``."""
        key = str(self.base_dir)
        with _SESSION_LOCK:
            if key in _STARTUP_PURGED_DIRS:
                return ()
            _STARTUP_PURGED_DIRS.add(key)
            if not self.base_dir.exists():
                self.last_cleanup_failures = ()
                return ()
            removed: list[str] = []
            failures: list[tuple[str, str]] = []
            for child in self._active_session_dirs_unlocked():
                ok, err = _remove_dir_verified(child)
                if ok:
                    removed.append(child.name)
                else:
                    failures.append((child.name, err))
            self.last_cleanup_failures = tuple(failures)
            return tuple(removed)

    def active_session_ids(self) -> tuple[str, ...]:
        """List currently present session directories under ``base_dir``."""
        with _SESSION_LOCK:
            return tuple(child.name for child in self._active_session_dirs_unlocked())

    def create_session(self, *, now: float | None = None) -> HostedSessionHandle:
        """Atomically evict expired/excess sessions and allocate one fresh isolated session."""
        current = time.time() if now is None else float(now)
        with _SESSION_LOCK:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            # Evict down to max_sessions - 1 BEFORE creating so active count NEVER exceeds max_sessions.
            self._cleanup_unlocked(now=current, max_keep=self.max_sessions - 1)
            remaining = len(self._active_session_dirs_unlocked())
            if remaining >= self.max_sessions:
                raise HostedSessionError(
                    f"Hosted demo server is at active session capacity ({self.max_sessions}); "
                    "cleanup could not free a session slot. Please retry shortly."
                )

            session_id = f"sess-{secrets.token_hex(12)}"
            session_root = self._session_path(session_id)
            workspaces_dir = session_root / "workspaces"
            workspaces_dir.mkdir(parents=True, exist_ok=True)

            seeded_paths: list[Path] = []
            try:
                for pack_id in self.seed_packs:
                    target = workspaces_dir / pack_id
                    initialize_workspace_from_pack(
                        pack_id,
                        target,
                        confirmed=True,
                        packs_root=self.packs_root,
                    )
                    seeded_paths.append(target)
                self._write_heartbeat(session_root, now=current)
            except BaseException:
                _remove_dir_verified(session_root)
                raise

            return HostedSessionHandle(
                session_id=session_id,
                session_root=session_root,
                workspaces_dir=workspaces_dir,
                default_workspace=seeded_paths[0],
            )

    def touch_session(self, session_id: str, *, now: float | None = None) -> HostedSessionHandle | None:
        """Verify session is unexpired, refresh heartbeat, and opportunistically sweep old sessions."""
        current = time.time() if now is None else float(now)
        with _SESSION_LOCK:
            session_root = self._session_path(session_id)
            if not session_root.is_dir():
                return None
            last_seen = self._read_heartbeat(session_root)
            if (current - last_seen) >= self.ttl_seconds:
                _remove_dir_verified(session_root)
                return None

            workspaces_dir = session_root / "workspaces"
            if not workspaces_dir.is_dir():
                _remove_dir_verified(session_root)
                return None

            self._write_heartbeat(session_root, now=current)
            if (current - self._last_sweep_at) >= self.cleanup_interval_seconds:
                self._cleanup_unlocked(now=current)

            first_ws = next(
                (p for p in sorted(workspaces_dir.iterdir()) if p.is_dir()),
                workspaces_dir,
            )
            return HostedSessionHandle(
                session_id=session_id,
                session_root=session_root,
                workspaces_dir=workspaces_dir,
                default_workspace=first_ws,
            )

    def destroy_session(self, session_id: str) -> bool:
        """Immediately remove one session's temporary directory and verify deletion."""
        with _SESSION_LOCK:
            session_root = self._session_path(session_id)
            if not session_root.exists():
                return False
            ok, err = _remove_dir_verified(session_root)
            if not ok:
                raise HostedSessionError(f"Failed to delete hosted session {session_id}: {err}")
            return True
