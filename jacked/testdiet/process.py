"""Start the gate command, wait for it, and send it the stop signals that this process gets.

``start_and_wait`` gives the exit code of the gate. ``Signals`` holds the
SIGTERM and SIGHUP handlers of one run (POSIX, main thread only). The list
command of ``jacked tests collect`` uses the same path (``Child``), so a
stop signal goes to it as it goes to the gate.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from jacked.findbin import find_on_path
from jacked.testdiet.model import emit

#: The exit code of a command that cannot start (the shell convention).
EXIT_NOT_STARTED = 127
#: The exit code of a run that an interrupt stopped before the gate started (the shell convention).
EXIT_INTERRUPTED = 130


_SIGNAL_BASE = 128


def program_argv(argv: list[str]) -> list[str]:
    """Return the argv to start. On Windows, a bare program name is resolved first.

    Popen with no shell finds only ``.exe`` files on Windows.
    ``find_on_path`` searches PATH only, as a shell does, and honors
    PATHEXT, so ``npx`` finds ``npx.cmd``. A name with a path separator, a
    name that is not on PATH, and every name on other systems stay as typed.
    """
    if sys.platform != "win32" or not argv or "/" in argv[0] or "\\" in argv[0]:
        return argv
    found = find_on_path(argv[0])
    return [found, *argv[1:]] if found else argv


# The signals that a supervisor sends to stop a process (docker stop,
# systemd, kill <pid>). The run sends them on to the gate and keeps waiting.
_FORWARDED = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))


class Stopped(BaseException):
    """A SIGTERM or a SIGHUP came after the gate stopped. The recorder stops its steps."""


class Signals:
    """The SIGTERM and SIGHUP handlers of one run, on POSIX, in the main thread.

    The handlers are set before the gate starts and stay until the run ends.
    A signal before the gate exists is kept, then sent on when it exists.
    While the gate runs, a signal goes to it one time for each signal
    number, and only while it still runs. After the gate stops, the first
    signal stops the recorder: it raises ``Stopped`` only inside the
    post-run steps (``raise_ok``), and is only noted at all other points.
    """

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.pending: list[int] = []
        self.sent: set[int] = set()
        self.child_done = False
        self.raise_ok = False
        self.stopped: int | None = None
        #: True when an interrupt (Ctrl-C) came while the gate ran.
        self.interrupted = False
        #: The exit code of the gate, when it stopped.
        self.code: int | None = None
        #: The first SIGTERM or SIGHUP that this process got, at any point (None for no signal).
        self.received: int | None = None
        self._old: dict = {}

    def install(self) -> None:
        """Set the handlers. A signal that this process ignores (``nohup``) stays ignored.

        The gate then inherits the ignore, as it does with ``nohup <gate>``, and
        that signal is not sent on.
        """
        if os.name == "nt" or threading.current_thread() is not threading.main_thread():
            return
        for signum in _FORWARDED:
            try:
                if signal.getsignal(signum) is signal.SIG_IGN:
                    continue
                self._old[signum] = signal.signal(signum, self._handle)
            except (ValueError, OSError):
                continue

    def restore(self) -> None:
        for signum, handler in self._old.items():
            try:
                signal.signal(signum, handler if handler is not None else signal.SIG_DFL)
            except (ValueError, OSError):
                continue
        self._old = {}

    def started(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        pending, self.pending = self.pending, []
        for signum in pending:
            self._send(signum)

    def _send(self, signum: int) -> None:
        if self.proc is None or signum in self.sent or self.proc.poll() is not None:
            return
        self.sent.add(signum)
        try:
            self.proc.send_signal(signum)
        except OSError:
            pass

    def _handle(self, signum, frame) -> None:
        if self.received is None:
            self.received = signum
        if self.child_done:
            if self.stopped is None:
                self.stopped = signum
                if self.raise_ok:
                    raise Stopped(signum)
            return
        if self.proc is None:
            self.pending.append(signum)
        else:
            self._send(signum)


@dataclass(frozen=True)
class Child:
    """The command that ``start_and_wait`` starts: its name in the lines, its interrupt line, and its streams.

    The default is the gate: it gets the standard streams of this process.
    ``stdin`` and ``stdout`` go to ``subprocess.Popen`` as they are. A file
    for ``stdout`` keeps the output with no size cap, and the wait cannot
    block on a full pipe.
    """

    name: str = "gate"
    interrupt_line: str = ("the run got an interrupt: the user stopped the run. It waits for the gate command to "
                           "stop, and the record says that the user stopped it.")
    stdin: int | IO | None = None
    stdout: int | IO | None = None
    #: The environment of the child; None inherits this process's.
    env: dict[str, str] | None = None
    #: Start the child below normal priority (Windows) or at nice 10 (POSIX); its own children inherit it.
    low_priority: bool = False


GATE = Child()


def start_and_wait(argv: list[str], cwd: Path, signals: Signals, child: Child = GATE) -> int:
    """Start the command (``child``, the gate by default), wait for it, and return its exit code.

    The child gets the streams of ``child``, and no shell. A command that
    cannot start gives 127. A child that a signal stops gives 128 plus the
    signal number. An interrupt of this process does not stop the wait: the
    child gets the interrupt from the terminal too, and its exit code is the
    result. On POSIX, a SIGTERM or a SIGHUP of this process goes to the child
    (see ``Signals``), and the wait goes on.

    In the main thread, an interrupt during the start is noted, not raised:
    the child can send it before ``Popen`` returns. When the child then
    exists, the interrupt counts as one during the wait. When the child
    cannot start, ``KeyboardInterrupt`` goes up, as for an interrupt before
    the start.
    """
    name = os.path.basename(argv[0]) if argv else ""
    with _InterruptNote(signals, child) as note:
        try:
            proc = subprocess.Popen(program_argv(argv), cwd=cwd, stdin=child.stdin, stdout=child.stdout,
                                    env=child.env, **_priority(child.low_priority))
        except (OSError, ValueError) as exc:
            signals.child_done = True
            if note.early:
                raise KeyboardInterrupt from None
            emit(f"the {child.name} command {name!r} cannot start ({type(exc).__name__}). The exit code is 127.")
            return EXIT_NOT_STARTED
        signals.started(proc)
        note.started()
        while True:
            try:
                code = proc.wait()
                break
            except KeyboardInterrupt:
                note.interrupt()
    signals.child_done = True
    signals.code = _SIGNAL_BASE - code if code < 0 else code
    return signals.code


def _priority(low: bool) -> dict:
    """The Popen arguments of a low-priority child: below normal on Windows, nice 10 elsewhere.

    >>> _priority(False)
    {}
    """
    if not low:
        return {}
    if sys.platform == "win32":
        return {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS}
    return {"preexec_fn": _nice}


def _nice() -> None:
    try:
        os.nice(10)
    except OSError:
        pass


class _InterruptNote:
    """The SIGINT handler of one ``start_and_wait``, in the main thread: it notes an interrupt and raises nothing.

    It is set only where the handler is Python's default, so an interrupt
    raises ``KeyboardInterrupt``. Elsewhere (another thread, a handler of the
    caller, an ignored SIGINT) nothing changes, and a ``KeyboardInterrupt``
    from the wait gets the same line.
    """

    def __init__(self, signals: Signals, child: Child) -> None:
        self._signals = signals
        self._child = child
        self._old = None
        self._running = False
        #: True when an interrupt came before the child existed.
        self.early = False

    def __enter__(self) -> _InterruptNote:
        if (threading.current_thread() is threading.main_thread()
                and signal.getsignal(signal.SIGINT) is signal.default_int_handler):
            self._old = signal.signal(signal.SIGINT, self._handle)
        return self

    def __exit__(self, *exc) -> None:
        if self._old is not None:
            signal.signal(signal.SIGINT, self._old)

    def _handle(self, signum, frame) -> None:
        if self._running:
            self.interrupt()
        else:
            self.early = True

    def started(self) -> None:
        """The child exists: an interrupt that came during the start now counts."""
        self._running = True
        if self.early:
            self.interrupt()

    def interrupt(self) -> None:
        if not self._signals.interrupted:
            emit(self._child.interrupt_line)
        self._signals.interrupted = True
