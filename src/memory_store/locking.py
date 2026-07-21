"""Cross-process coordination for mutable memory-vault operations.

The durable vault remains plain files and Git. These locks only coordinate
local processes that are using Memory Store at the same time; lock files and
owner metadata live under the disposable ``.generated`` directory.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar, cast


DEFAULT_LOCK_TIMEOUT_SECONDS = 300
LOCK_POLL_SECONDS = 0.05
_LOCK_NAME_RE = re.compile(r"[^a-z0-9_.-]+")
_LOCAL_LOCKS: dict[str, threading.RLock] = {}
_LOCAL_LOCKS_GUARD = threading.Lock()
_THREAD_STATE = threading.local()
_CallableT = TypeVar("_CallableT", bound=Callable[..., Any])


class VaultBusyError(RuntimeError):
    """Raised when another process owns a requested vault operation lock."""

    code = "vault_busy"

    def __init__(self, lock_name: str, timeout_seconds: float, owner: dict[str, Any] | None = None) -> None:
        """Initialize a retryable vault-busy error.

        Args:
            lock_name: Logical lock name.
            timeout_seconds: Time spent waiting for the lock.
            owner: Best-effort metadata about the current lock holder.
        """

        self.lock_name = lock_name
        self.timeout_seconds = timeout_seconds
        self.owner = owner or {}
        operation = str(self.owner.get("operation") or lock_name)
        pid = self.owner.get("pid")
        holder = f" process {pid}" if pid else " another process"
        super().__init__(
            f"Vault is busy with `{operation}` in{holder}. "
            f"Wait for that operation to finish and retry (waited {timeout_seconds:g}s)."
        )

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-safe retry description.

        Returns:
            Error details suitable for CLI or MCP responses.
        """

        return {
            "code": self.code,
            "lock": self.lock_name,
            "retryable": True,
            "waited_seconds": self.timeout_seconds,
            "owner": self.owner,
            "message": str(self),
        }


def lock_timeout_seconds(config: dict[str, Any], default: int = DEFAULT_LOCK_TIMEOUT_SECONDS) -> int:
    """Return the configured cross-process lock wait.

    Args:
        config: Loaded vault configuration.
        default: Timeout used by older vaults without concurrency settings.

    Returns:
        Lock timeout in seconds.
    """

    writes = config.get("writes") or {}
    concurrency = (writes.get("concurrency") or {}) if isinstance(writes, dict) else {}
    value = concurrency.get("lock_timeout_seconds", default) if isinstance(concurrency, dict) else default
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 3600:
        return default
    return value


def create_branch_on_apply(config: dict[str, Any]) -> bool:
    """Return whether approved applies should switch the shared worktree branch.

    Branch switching is disabled by default because a single checked-out
    worktree cannot safely serve several agent processes at once.

    Args:
        config: Loaded vault configuration.

    Returns:
        ``True`` only when the vault explicitly opts into patch branches.
    """

    writes = config.get("writes") or {}
    concurrency = (writes.get("concurrency") or {}) if isinstance(writes, dict) else {}
    value = concurrency.get("create_branch_on_apply", False) if isinstance(concurrency, dict) else False
    return value if isinstance(value, bool) else False


def vault_operation_lock(name: str, operation: str) -> Callable[[_CallableT], _CallableT]:
    """Decorate a vault operation with a configured cross-process lock.

    The decorated callable must take the vault path as its first positional
    argument. The decorator is intentionally reentrant so a structured
    proposal can call the lower-level proposal and validation helpers.

    Args:
        name: Logical lock name.
        operation: Human-readable holder operation.

    Returns:
        A decorator preserving the wrapped callable's public signature.
    """

    def decorate(function: _CallableT) -> _CallableT:
        """Wrap one vault callable."""

        @wraps(function)
        def wrapped(vault_path: str | Path, *args: Any, **kwargs: Any) -> Any:
            """Run the wrapped callable while holding its vault lock."""

            from .config import load_config

            root = Path(vault_path).resolve()
            timeout = lock_timeout_seconds(load_config(root))
            with vault_lock(root, name, timeout_seconds=timeout, operation=operation):
                return function(vault_path, *args, **kwargs)

        return cast(_CallableT, wrapped)

    return decorate


@contextmanager
def vault_lock(
    vault_path: str | Path,
    name: str,
    *,
    timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
    operation: str | None = None,
) -> Iterator[None]:
    """Acquire a reentrant local and cross-process vault lock.

    Args:
        vault_path: Memory vault root.
        name: Logical lock name, such as ``write`` or ``vector``.
        timeout_seconds: Maximum time to wait.
        operation: Human-readable operation name stored as holder metadata.

    Yields:
        Control while the lock is held.

    Raises:
        VaultBusyError: If the timeout expires before the lock is available.
    """

    root = Path(vault_path).resolve()
    safe_name = _LOCK_NAME_RE.sub("-", name.strip().lower()).strip("-") or "vault"
    lock_dir = root / ".generated" / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{safe_name}.lock"
    owner_path = lock_dir / f"{safe_name}.json"
    key = str(lock_path).casefold() if os.name == "nt" else str(lock_path)
    local_lock = _local_lock(key)
    started = time.monotonic()
    if not local_lock.acquire(timeout=max(0.0, timeout_seconds)):
        raise VaultBusyError(safe_name, timeout_seconds, _read_owner(owner_path))

    held = _held_locks()
    if key in held:
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
            local_lock.release()
        return

    handle = None
    try:
        handle = lock_path.open("a+b")
        _ensure_lock_byte(handle)
        while not _try_os_lock(handle):
            elapsed = time.monotonic() - started
            if elapsed >= timeout_seconds:
                raise VaultBusyError(safe_name, timeout_seconds, _read_owner(owner_path))
            time.sleep(min(LOCK_POLL_SECONDS, max(0.0, timeout_seconds - elapsed)))
        held[key] = 1
        try:
            _write_owner(
                owner_path,
                {
                    "pid": os.getpid(),
                    "operation": operation or safe_name,
                    "acquired_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        except OSError:
            pass
        yield
    finally:
        if held.get(key) == 1:
            held.pop(key, None)
            try:
                owner_path.unlink(missing_ok=True)
            except OSError:
                pass
            if handle is not None:
                _unlock_os_lock(handle)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        local_lock.release()


def _local_lock(key: str) -> threading.RLock:
    """Return the process-local lock for a lock-file key."""

    with _LOCAL_LOCKS_GUARD:
        return _LOCAL_LOCKS.setdefault(key, threading.RLock())


def _held_locks() -> dict[str, int]:
    """Return lock recursion depths for the current thread."""

    held = getattr(_THREAD_STATE, "held", None)
    if held is None:
        held = {}
        _THREAD_STATE.held = held
    return held


def _ensure_lock_byte(handle: Any) -> None:
    """Ensure a Windows byte-range lock has one byte to lock."""

    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    handle.seek(0)


def _try_os_lock(handle: Any) -> bool:
    """Try to acquire the platform file lock without blocking."""

    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_os_lock(handle: Any) -> None:
    """Release the platform file lock."""

    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _read_owner(path: Path) -> dict[str, Any] | None:
    """Read best-effort lock-holder metadata."""

    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _write_owner(path: Path, owner: dict[str, Any]) -> None:
    """Write best-effort lock-holder metadata."""

    path.write_text(json.dumps(owner, indent=2, sort_keys=True), encoding="utf-8")
