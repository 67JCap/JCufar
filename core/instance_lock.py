"""Single-instance lock that the operating system releases automatically.

The lock is an exclusive lock on the first byte of ``data/run.lock``
(``msvcrt.locking`` on Windows, ``fcntl.flock`` elsewhere). Because the OS
drops the lock when the process dies (crash, taskkill, reboot), there are
no stale locks and the PID inside the file is only informational.

File layout: HEADER (the locked byte is its first byte) + PID padded to a
fixed width. Readers look only at the part *after* the header, which is not
locked, so reading works on Windows too.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

HEADER = b"JCufar lock\n"
PID_WIDTH = 12

if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def _open(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
    return os.open(str(path), flags, 0o666)


class InstanceLock:
    """Exclusive process lock. ``acquire()`` returns False if another process holds it."""

    def __init__(self, path: Path, attempts: int = 3, delay: float = 0.15):
        self.path = Path(path)
        self._fd: int | None = None
        # `status`/`stop` probe the lock for a moment; a couple of retries keep a
        # starting monitor from failing because of such a probe.
        self._attempts = max(1, attempts)
        self._delay = delay

    def acquire(self) -> bool:
        if self._fd is not None:
            return True
        try:
            fd = _open(self.path)
        except OSError:
            return False
        for attempt in range(self._attempts):
            if _try_lock(fd):
                break
            if attempt + 1 < self._attempts:
                time.sleep(self._delay)
        else:
            os.close(fd)
            return False
        self._fd = fd
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, HEADER + f"{os.getpid():<{PID_WIDTH}d}\n".encode("ascii"))
        except OSError:
            pass  # the lock itself is what matters; the PID is informational
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        _unlock(fd)
        try:
            os.close(fd)
        except OSError:
            pass


def is_locked(path: Path) -> bool:
    """True when another process (or another handle) currently holds the lock."""
    path = Path(path)
    if not path.exists():
        return False
    try:
        fd = _open(path)
    except OSError:
        return True  # cannot even open it - treat as busy
    try:
        if _try_lock(fd):
            _unlock(fd)
            return False
        return True
    finally:
        os.close(fd)


def read_lock_pid(path: Path) -> int | None:
    """PID written by the lock holder, or None."""
    try:
        with open(path, "rb") as f:
            f.seek(len(HEADER))
            raw = f.read(PID_WIDTH).strip()
        return int(raw) if raw else None
    except (OSError, ValueError):
        return None
