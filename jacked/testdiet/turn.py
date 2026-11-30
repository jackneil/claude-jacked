"""One full gate at a time on a machine, and a fair share of the cores when wrapped runs overlap.

``jacked tests run`` takes a turn before it starts the gate:

- A ``--kind full`` run first takes the machine's full-gate lock. When
  another full gate holds it, the run waits up to ``wait`` seconds and then
  fails fast (exit 75) with a line that names the holder. It never blocks
  past the time limit of an agent's shell call, which would make agents retry
  in a storm.
- Every run then holds a lock file of its own in ``~/.claude/jacked-tests/``
  while it runs, so a run can count the others. A lock dies with its process,
  so a crash never leaves a run counted, and the next run removes the file.
- When other wrapped runs are active, the gate gets
  ``PYTEST_XDIST_AUTO_NUM_WORKERS``: the cores divided among the active runs,
  or the value already set when that is lower. pytest-xdist reads it for
  ``-n auto`` and ``-n logical``. A run alone keeps the runner's own default.
- The gate gets ``JACKED_TESTS_GATE=1``. A ``jacked tests run`` inside a gate
  (jacked's own tests do this) sees it and takes no turn: the outer run has.

The turn is bookkeeping. When its folder or a lock file cannot be used (a
sandbox that blocks writes to ``~/.claude``, a full disk), the gate runs
without a turn and one line says so.
"""

from __future__ import annotations

import errno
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

from jacked.public_errors import describe
from jacked.testdiet.model import emit

#: The marker that a gate is already running in a turn.
NESTED = "JACKED_TESTS_GATE"
#: The pytest-xdist variable that sets what ``-n auto`` means.
WORKERS = "PYTEST_XDIST_AUTO_NUM_WORKERS"
#: The exit code of a full run that found the slot taken (EX_TEMPFAIL).
EXIT_BUSY = 75
_POLL_SECONDS = 1.0
#: The names a run tries for its own lock file before it runs uncounted.
_OWN_TRIES = 3
#: The errors of a lock that another handle holds (EACCES on Windows, EWOULDBLOCK for flock). Any other error
#: is a filesystem that cannot lock (NFS without lockd): the turn then fails open instead of waiting forever.
_HELD = frozenset({errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK})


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


def share(current: str | None, others: int) -> int:
    """The workers of a run that overlaps ``others`` wrapped runs: its fair share, or ``current`` when lower.

    ``current`` is the value already set (a cap in the settings env, or the user's own).

    >>> share("1", 3), share("not a number", 3) == fair_share(performance_cores(), 3)
    (1, True)
    """
    fair = fair_share(performance_cores(), others)
    if current and current.strip().isdecimal() and int(current) > 0:
        return min(fair, int(current))
    return fair


class _FileLock:
    """An exclusive lock on byte 0 of a file, taken without waiting. It dies with the process."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def try_lock(self) -> bool:
        """Lock without waiting: False when another handle holds the lock. Any other error raises."""
        handle = open(self.path, "a+b")  # noqa: SIM115 (held for the life of the lock)
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in _HELD:
                return False
            raise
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


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass  # another run has it open (Windows): a later run removes it


def active_runs(folder: Path, own: Path | None) -> int:
    """The wrapped runs of other processes that are running now. A run file whose lock is free is stale and goes."""
    count = 0
    for path in folder.glob("run-*.lock"):
        if path == own:
            continue
        probe = _FileLock(path)
        try:
            free = probe.try_lock()
        except OSError:
            count += 1  # it cannot be opened or locked now (Windows removes it; a file of another user): count it
            continue
        if not free:
            count += 1
            continue
        probe.release()
        _unlink(path)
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
    told = False
    while not lock.try_lock():
        if time.monotonic() >= deadline:
            raise SlotBusy(f"the full-gate slot of this machine is taken by {_holder_line(folder)}. Run the gate "
                           "again with --wait SECONDS to wait for it, and give the shell call that much more time.")
        if not told:
            emit(f"the full-gate slot of this machine is taken by {_holder_line(folder)}. The run waits up to "
                 f"{wait:g} s for it.")
            told = True
        time.sleep(_POLL_SECONDS)
    record = {"pid": os.getpid(), "folder": where, "started": datetime.now(timezone.utc).isoformat()}
    try:
        (folder / "full.json").write_text(json.dumps(record), encoding="utf-8")
    except OSError:
        pass  # the holder line then says "another process"
    return lock


def _release_full(folder: Path, lock: _FileLock) -> None:
    _unlink(folder / "full.json")  # first, so a line never names a holder that is gone
    lock.release()


def _own_lock(folder: Path) -> _FileLock | None:
    """This run's lock file. Another run's probe can lock a new file first: then a new name, a few times.

    A file this run could not lock is removed at once, so it is never counted as a run.
    """
    for _ in range(_OWN_TRIES):
        lock = _FileLock(folder / f"run-{os.getpid()}-{secrets.token_hex(4)}.lock")
        try:
            if lock.try_lock():
                return lock
        except OSError:
            _unlink(lock.path)
            raise
        _unlink(lock.path)
    return None


def _enter(folder: Path, kind: str | None, wait: float, where: str) -> tuple[_FileLock | None, _FileLock | None, int]:
    """Take the slot (a full run), then the run's own lock; count the others. Raises OSError or ``SlotBusy``.

    Once the slot is held, an error of the count only leaves the run uncounted: the slot stays.
    """
    folder.mkdir(parents=True, exist_ok=True)
    full = _take_full(folder, wait, where) if kind == "full" else None
    try:
        own = _own_lock(folder)
        others = active_runs(folder, own.path if own else None)
    except OSError as exc:
        if full is None:
            raise
        emit(f"the run is not counted among the runs of this machine ({describe(exc)}).")
        return full, None, 0
    except BaseException:
        if full is not None:
            _release_full(folder, full)
        raise
    return full, own, others


@contextmanager
def machine_turn(kind: str | None, wait: float, where: str) -> Iterator[dict[str, str]]:
    """Take this run's turn; yield the environment of the gate. Raises ``SlotBusy`` for a taken full slot.

    ``where`` names the run's folder in the holder record. Inside a gate
    (``JACKED_TESTS_GATE`` set) nothing is taken and the environment is as it
    is. A turn that cannot be taken (an ``OSError``) yields the environment
    with the marker set and nothing held.
    """
    env = dict(os.environ)
    if env.get(NESTED):
        yield env
        return
    env[NESTED] = "1"
    folder = turn_dir()
    try:
        full, own, others = _enter(folder, kind, wait, where)
    except OSError as exc:
        emit(f"the run takes no machine turn: the folder {str(folder)!r} cannot be used ({describe(exc)}). "
             "The gate runs without one.")
        full, own, others = None, None, 0
    try:
        if others:
            env[WORKERS] = str(share(env.get(WORKERS), others))
        yield env
    finally:
        if full is not None:
            _release_full(folder, full)
        if own is not None:
            own.release()
            _unlink(own.path)
