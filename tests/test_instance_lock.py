"""The single-instance lock must be exclusive and must never go stale."""
import os
import subprocess
import sys
from pathlib import Path

from core.instance_lock import HEADER, PID_WIDTH, InstanceLock, is_locked, read_lock_pid

ROOT = Path(__file__).resolve().parents[1]

HOLDER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from core.instance_lock import InstanceLock
lock = InstanceLock(sys.argv[2])
assert lock.acquire()
print("locked", flush=True)
time.sleep(120)
"""


def test_lock_is_exclusive_and_reusable(tmp_path):
    path = tmp_path / "data" / "run.lock"
    first = InstanceLock(path, attempts=1)
    second = InstanceLock(path, attempts=1)
    assert not is_locked(path)
    assert first.acquire()
    assert first.acquire()                      # idempotent
    assert is_locked(path)
    assert not second.acquire()
    first.release()
    assert not is_locked(path)
    assert second.acquire()
    second.release()
    second.release()                            # releasing twice is harmless


def test_pid_is_written_and_readable_while_locked(tmp_path):
    path = tmp_path / "run.lock"
    lock = InstanceLock(path)
    assert lock.acquire()
    try:
        assert read_lock_pid(path) == os.getpid()
        assert path.read_bytes().startswith(HEADER)
    finally:
        lock.release()


def test_read_lock_pid_tolerates_garbage(tmp_path):
    assert read_lock_pid(tmp_path / "missing") is None
    path = tmp_path / "run.lock"
    path.write_bytes(HEADER + b" " * PID_WIDTH)
    assert read_lock_pid(path) is None
    path.write_bytes(b"junk")
    assert read_lock_pid(path) is None


def test_lock_file_left_behind_is_not_a_lock(tmp_path):
    """Old design: a leftover run.lock blocked start forever. Now only a live holder counts."""
    path = tmp_path / "run.lock"
    path.write_bytes(HEADER + b"4242        \n")
    assert not is_locked(path)
    lock = InstanceLock(path)
    assert lock.acquire()
    lock.release()


def test_lock_is_released_when_the_holder_dies(tmp_path):
    path = tmp_path / "data" / "run.lock"
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(ROOT), str(path)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert proc.stdout.readline().strip() == "locked"
        assert is_locked(path)
        assert read_lock_pid(path) == proc.pid
        assert not InstanceLock(path, attempts=1).acquire()
    finally:
        proc.kill()                              # like taskkill /F or a power loss
        proc.wait()
    assert not is_locked(path)                   # the OS dropped the lock: nothing is stale
    lock = InstanceLock(path)
    assert lock.acquire()
    lock.release()
