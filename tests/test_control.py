"""stop.bat logic: ask politely, wait, only then (optionally) kill."""
import os

from core.control import (
    clear_stop_flag,
    lock_path,
    request_stop,
    stop_flag_path,
    stop_requested,
)
from core.instance_lock import HEADER, PID_WIDTH, InstanceLock


class Ticker:
    """Fake monotonic clock that advances on every call."""

    def __init__(self, step=0.5):
        self.now = 0.0
        self.step = step

    def __call__(self):
        self.now += self.step
        return self.now


def hold_lock(tmp_path, fake_pid=None):
    lock = InstanceLock(lock_path(tmp_path), attempts=1)
    assert lock.acquire()
    if fake_pid is not None:  # pretend that another process holds it
        with open(lock.path, "r+b") as handle:
            handle.seek(len(HEADER))
            handle.write(f"{fake_pid:<{PID_WIDTH}d}\n".encode("ascii"))
    return lock


def test_nothing_to_stop(tmp_path):
    flag = stop_flag_path(tmp_path)
    flag.parent.mkdir(parents=True)
    flag.write_text("stale")
    out = []
    assert request_stop(tmp_path, out=out.append) == 0
    assert "не запущен" in out[0]
    assert not flag.exists()               # a stale flag must not stop the next start


def test_running_monitor_that_reacts_to_the_flag(tmp_path):
    lock = hold_lock(tmp_path)
    out = []

    def monitor_notices_the_flag(_seconds):
        if stop_requested(tmp_path):
            lock.release()

    code = request_stop(tmp_path, out=out.append, sleep=monitor_notices_the_flag, monotonic=Ticker())
    assert code == 0
    assert not stop_flag_path(tmp_path).exists()
    assert any("остановлен" in line for line in out)


def test_unresponsive_monitor_without_force(tmp_path):
    lock = hold_lock(tmp_path)
    out = []
    try:
        code = request_stop(
            tmp_path, wait_seconds=5, out=out.append, sleep=lambda _s: None, monotonic=Ticker(1.0)
        )
    finally:
        lock.release()
    assert code == 1
    assert "--force" in out[-1]
    assert stop_requested(tmp_path)         # the request stays: the monitor still stops when it wakes up


def test_force_kills_the_process_by_pid(tmp_path):
    lock = hold_lock(tmp_path, fake_pid=424242)
    killed = []

    def fake_kill(pid):
        killed.append(pid)
        lock.release()                      # the OS frees the lock of a killed process
        return True

    out = []
    code = request_stop(
        tmp_path, wait_seconds=3, force=True, out=out.append,
        sleep=lambda _s: None, monotonic=Ticker(1.0), kill=fake_kill,
    )
    assert code == 0 and killed == [424242]
    assert not stop_flag_path(tmp_path).exists()
    assert any("принудительно" in line for line in out)


def test_force_never_kills_the_calling_process(tmp_path):
    lock = hold_lock(tmp_path)               # PID in the file is ours
    killed = []
    try:
        code = request_stop(
            tmp_path, wait_seconds=2, force=True, out=lambda _l: None,
            sleep=lambda _s: None, monotonic=Ticker(1.0), kill=lambda pid: killed.append(pid) or True,
        )
    finally:
        lock.release()
    assert code == 1 and killed == [] and os.getpid() > 0


def test_clear_stop_flag_is_idempotent(tmp_path):
    clear_stop_flag(tmp_path)
    clear_stop_flag(tmp_path)
    assert not stop_requested(tmp_path)
