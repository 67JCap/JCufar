"""Stopping a running JCufar from another process (stop.bat).

How it works:
  * the running monitor owns an OS-level lock on data/run.lock (see instance_lock);
  * `request_stop` creates data/stop.flag; the monitor checks for it every
    second, finishes the current step and exits cleanly;
  * with force=True a monitor that did not react in time is killed by PID,
    after verifying the lock is still held and (on Windows) that the PID is Python.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from core.instance_lock import is_locked, read_lock_pid

STOP_FLAG_NAME = "stop.flag"
LOCK_NAME = "run.lock"


def lock_path(project_root: Path) -> Path:
    return Path(project_root) / "data" / LOCK_NAME


def stop_flag_path(project_root: Path) -> Path:
    return Path(project_root) / "data" / STOP_FLAG_NAME


def clear_stop_flag(project_root: Path) -> None:
    try:
        stop_flag_path(project_root).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def stop_requested(project_root: Path) -> bool:
    return stop_flag_path(project_root).exists()


def _is_python_process_windows(pid: int) -> bool:
    """Verify via tasklist that a Windows PID belongs to python.exe or pythonw.exe."""
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            return False
        lowered = result.stdout.lower()
        return "python.exe" in lowered or "pythonw.exe" in lowered
    except (OSError, subprocess.SubprocessError):
        return False


def kill_process(pid: int) -> bool:
    """Forcefully terminate a process (and its children on Windows)."""
    try:
        if sys.platform == "win32":
            if not _is_python_process_windows(pid):
                return False
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=20,
            )
            return result.returncode == 0
        os.kill(pid, signal.SIGKILL)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def request_stop(
    project_root: Path,
    wait_seconds: float = 30.0,
    force: bool = False,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    kill: Callable[[int], bool] = kill_process,
) -> int:
    """Ask the running monitor to stop. Returns an exit code (0 = it is not running anymore)."""
    project_root = Path(project_root)
    lock = lock_path(project_root)
    flag = stop_flag_path(project_root)

    if not is_locked(lock):
        clear_stop_flag(project_root)
        out("JCufar сейчас не запущен.")
        return 0

    pid = read_lock_pid(lock)
    who = f" (PID {pid})" if pid else ""
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text("stop\n", encoding="ascii")
    except OSError as exc:
        out(f"Не удалось создать файл остановки {flag}: {exc}")
        return 1
    out(f"Запрос на остановку отправлен{who}. Жду завершения (до {int(wait_seconds)} с)...")

    def wait_until_released(seconds: float) -> bool:
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            if not is_locked(lock):
                return True
            sleep(0.5)
        return not is_locked(lock)

    if wait_until_released(wait_seconds):
        clear_stop_flag(project_root)
        out("JCufar остановлен.")
        return 0

    if force and pid and pid != os.getpid() and is_locked(lock):
        out(f"Программа не ответила вовремя - завершаю процесс{who} принудительно...")
        kill(pid)
        if wait_until_released(10.0):
            clear_stop_flag(project_root)
            out("JCufar остановлен (принудительно).")
            return 0

    out(
        "JCufar не остановился. Подождите ещё немного (он может быть занят запросом) "
        "и повторите, либо используйте: stop.bat --force"
    )
    return 1
