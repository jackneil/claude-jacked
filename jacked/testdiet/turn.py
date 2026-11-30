"""One full gate at a time on a machine, and a fair share of the cores for every wrapped run.

``jacked tests run`` takes a turn before it starts the gate:

- Every run holds a lock file of its own in ``~/.claude/jacked-tests/`` while
  it runs, so a run can count the others. A lock dies with its process, so a
  crash never leaves a run counted.
- A ``--kind full`` run also takes the machine's full-gate lock. When another
  full gate holds it, the run waits up to ``wait`` seconds and then fails
  fast (exit 75) with a line that names the holder. It never blocks past the
  time limit of an agent's shell call, which would make agents retry in a
  storm.
- When ``PYTEST_XDIST_AUTO_NUM_WORKERS`` is not set, the gate gets it: the
  performance cores divided by the wrapped runs active now. pytest-xdist
  reads it for ``-n auto`` and ``-n logical``.
- The gate gets ``JACKED_TESTS_GATE=1``. A ``jacked tests run`` inside a gate
  (jacked's own tests do this) sees it and takes no turn: the outer run has.

The gate also runs at a low priority (``process.Child.low_priority``).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

#: The marker that a gate is already running in a turn.
NESTED = "JACKED_TESTS_GATE"
#: The pytest-xdist variable that sets what ``-n auto`` means.
WORKERS = "PYTEST_XDIST_AUTO_NUM_WORKERS"
#: The exit code of a full run that found the slot taken (EX_TEMPFAIL).
EXIT_BUSY = 75
_POLL_SECONDS = 1.0


class SlotBusy(Exception):
    """Another full gate holds the machine's slot. The message names it."""


def turn_dir() -> Path:
    """``~/.claude/jacked-tests``: the lock files of the runs on this machine."""
    from jacked.packs import jacked_home

    return jacked_home() / ".claude" / "jacked-tests"


def performance_cores() -> int:
    """The cores a test run should spread over: the performance cores on Apple silicon, else all of them.

    Not verified on macOS here: any failure of ``sysctl`` falls back to ``os.cpu_count``.

    >>> performance_cores() >= 1
    True
    """
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"], capture_output=True, text=True,
                                 timeout=2, check=False).stdout.strip()
            if out.isdigit() and int(out) > 0:
                return int(out)
        except (OSError, subprocess.SubprocessError):
            pass
    return os.cpu_count() or 1


def fair_share(cores: int, others: int) -> int:
    """The workers of one run: the cores divided among it and the other active runs, at least 1.

    >>> fair_share(12, 0), fair_share(12, 2), fair_share(2, 5)
    (12, 4, 1)
    """
    return max(1, cores // (1 + others))


class _FileLock:
    """An exclusive lock on byte 0 of a file, taken without waiting. It dies with the process."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def try_lock(self) -> bool:
        handle = open(self.path, "a+b")  # noqa: SIM115 (held for the life of the lock)
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.handle.close()
        self.handle = None


def active_runs(folder: Path, own: Path) -> int:
    """The wrapped runs of other processes that are running now. A run file whose lock is free is stale and goes."""
    count = 0
    for path in folder.glob("run-*.lock"):
        if path == own:
            continue
        probe = _FileLock(path)
        if probe.try_lock():
            probe.release()
            path.unlink(missing_ok=True)
        else:
            count += 1
    return count


def _holder_line(folder: Path) -> str:
    try:
        holder = json.loads((folder / "full.json").read_text(encoding="utf-8"))
        started = datetime.fromisoformat(holder["started"])
        age = int((datetime.now(timezone.utc) - started).total_seconds())
        return f"process {int(holder['pid'])} in the folder {holder['folder']!r}, for {age} s"
    except (OSError, ValueError, KeyError, TypeError):
        return "another process"


def _take_full(folder: Path, wait: float, where: str) -> _FileLock:
    lock = _FileLock(folder / "full.lock")
    deadline = time.monotonic() + max(0.0, wait)
    while not lock.try_lock():
        if time.monotonic() >= deadline:
            raise SlotBusy(f"the full-gate slot of this machine is taken by {_holder_line(folder)}. Run the "
                           "tests of your change now (jacked tests affected -- CMD), or give --wait SECONDS.")
        time.sleep(_POLL_SECONDS)
    record = {"pid": os.getpid(), "folder": where, "started": datetime.now(timezone.utc).isoformat()}
    try:
        (folder / "full.json").write_text(json.dumps(record), encoding="utf-8")
    except OSError:
        pass  # the holder line then says "another process"
    return lock


@contextmanager
def machine_turn(kind: str | None, wait: float, where: str) -> Iterator[dict[str, str]]:
    """Take this run's turn; yield the environment of the gate. Raises ``SlotBusy`` for a taken full slot.

    ``where`` names the run's folder in the holder record. Inside a gate
    (``JACKED_TESTS_GATE`` set) nothing is taken and the environment is as it is.
    """
    env = dict(os.environ)
    if env.get(NESTED):
        yield env
        return
    env[NESTED] = "1"
    folder = turn_dir()
    folder.mkdir(parents=True, exist_ok=True)
    own = _FileLock(folder / f"run-{os.getpid()}-{secrets.token_hex(4)}.lock")
    own.try_lock()
    full = None
    try:
        if kind == "full":
            full = _take_full(folder, wait, where)
        if WORKERS not in env:
            env[WORKERS] = str(fair_share(performance_cores(), active_runs(folder, own.path)))
        yield env
    finally:
        if full is not None:
            full.release()
        own.release()
        try:
            own.path.unlink(missing_ok=True)
        except OSError:
            pass  # another run is probing it: it removes a free run file itself
