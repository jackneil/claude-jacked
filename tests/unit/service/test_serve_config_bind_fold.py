"""Truth table T-B of the PR-2 fix pass: the fold of the bind-error lines (PR2-B).

The rule, for each (address, error) key:

- At most one line per ``DENIAL_LOG_INTERVAL_SECONDS``, counted from the last
  line written for that key. A good bind does not reset that clock, and it
  does not delete the key while the key holds a count or while its interval
  runs.
- No folded count is lost. A count goes into the first line that the
  interval allows: the next failure after the interval, the flush of the
  30 s check loop at each tick (each key whose interval has passed), or the
  flush at lifespan stop (every count).
- After a good bind, a key with count 0 whose interval has passed is deleted.

The rows use a fake clock and the real ``can_bind``, the real watch loop and
the real lifespan stop. Each time is a multiple of the interval constant.
"""

from __future__ import annotations

import errno
import logging
import random
import re

import pytest

from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS as I
from jacked.service import serve_config, serve_forward, serve_lifespan

from tests.unit.service.test_serve_config import _patch_sockets, _Socket

A, B, C = "100.64.0.9", "fe80::1", "192.0.2.7"
_FRESH = re.compile(r"Could not test whether a client address is on this machine \((\w+)\)\. "
                    r"jacked counts it as this machine\.(?: \((\d+) more since the last line\))?$")
_COUNT = re.compile(r"(\d+) more bind tests failed \((\w+)\) (since the last line|before a bind of that address worked)\.$")


class _Binds(_Socket):
    """A fake socket whose bind raises the error that ``errors`` holds for the address now."""

    def __init__(self):
        super().__init__()
        self.errors: dict[str, OSError] = {}

    def bind(self, address):
        error = self.errors.get(address[0])
        if error is not None:
            raise error


class _OneTick:
    """A stop event for one pass of ``ServeForwardProbe._watch_loop``."""

    def __init__(self):
        self.calls = 0

    def is_set(self):
        self.calls += 1
        return self.calls > 1

    def wait(self, timeout):
        return True


class _Run:
    """Play the events of a row on a fake clock, and record each bind-error line with its time."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        self.lines: list[tuple[float, str]] = []
        self.errors = 0
        self.sockets = _Binds()
        monkeypatch.setattr(serve_config, "_clock", lambda: self.now)
        _patch_sockets(monkeypatch, self.sockets)
        run = self

        class _Record(logging.Handler):
            def emit(self, record):
                run.lines.append((run.now - 1000.0, record.getMessage()))

        handler = _Record(logging.WARNING)
        level = serve_config.logger.level
        serve_config.logger.addHandler(handler)
        serve_config.logger.setLevel(logging.WARNING)
        self.stopped_at = None

        def remove():
            serve_config.logger.removeHandler(handler)
            serve_config.logger.setLevel(level)

        self._remove = remove

    def at(self, t: float) -> None:
        self.now = 1000.0 + t

    def error(self, t, address, name="EMFILE"):
        self.at(t)
        self.sockets.errors = {address: OSError(getattr(errno, name), "test")}
        self.errors += 1
        assert serve_config.can_bind(address) is True

    def good(self, t, address):
        self.at(t)
        self.sockets.errors = {}
        assert serve_config.can_bind(address) is True

    def tick(self, t):
        """One pass of the 30 s check loop of the probe."""
        self.at(t)
        serve_forward.PROBE._watch_loop(_OneTick())

    def stop(self, t):
        """The app lifespan end. Its flush writes every count, also inside an interval."""
        self.at(t)
        self.stopped_at = t
        serve_lifespan.stop_watch()

    def parsed(self):
        """``(time, error name, failures that the line covers, kind)``: a fresh line covers itself and its suffix."""
        out = []
        for t, text in self.lines:
            fresh, count = _FRESH.match(text), _COUNT.match(text)
            assert fresh or count, text
            if fresh:
                out.append((t, fresh.group(1), 1 + int(fresh.group(2) or 0), "fresh"))
            else:
                out.append((t, count.group(2), int(count.group(1)), count.group(3)))
        return out


def _fresh(name, folded=0):
    return f"Could not test whether a client address is on this machine ({name}). jacked counts it as this machine." + (
        f" ({folded} more since the last line)" if folded else "")


def _count(name, folded, ended=False):
    end = "before a bind of that address worked" if ended else "since the last line"
    return f"{folded} more bind tests failed ({name}) {end}."


# --- The rows ------------------------------------------------------------------
# Each row plays its events and gives the exact lines (time, text), or None when
# only the invariants below decide (the flapping rows).


def b1(run, address=A, name="EMFILE"):
    step = I / 2
    for k in range(10):
        run.error(k * step, address, name)
    run.stop(5 * I - 1)
    return [(0, _fresh(name))] + [(k * I, _fresh(name, 1)) for k in range(1, 5)] + [(5 * I - 1, _count(name, 1))]


def b2(run):
    t = 0.0
    while t < 3 * I:
        if t % 7 == 0:
            run.error(t, A)
        run.good(t, A)
        t += 1
    run.stop(3 * I)
    return None


def b3(run):
    run.error(0, A)
    for t in range(1, int(3 * I)):
        run.good(t, A)
    run.stop(3 * I)
    return [(0, _fresh("EMFILE"))]


def b4(run):
    for t in (0, I / 4, I / 2, 3 * I / 4):
        run.error(t, A)
    run.tick(I)
    return [(0, _fresh("EMFILE")), (I, _count("EMFILE", 3))]


def b5(run):
    for t in (0, I / 4, I / 2):
        run.error(t, A)
    run.stop(3 * I / 4)
    return [(0, _fresh("EMFILE")), (3 * I / 4, _count("EMFILE", 2))]


def b6(run):
    """Two keys, interleaved, each as B1 (EINVAL at a link-local address, EMFILE at a tailnet one)."""
    step = I / 2
    for k in range(10):
        run.error(k * step, A, "EMFILE")
        run.error(k * step, B, "EINVAL")
    run.stop(5 * I - 1)
    expected = []
    for k in range(5):
        expected += [(k * I, _fresh("EMFILE", 1 if k else 0)), (k * I, _fresh("EINVAL", 1 if k else 0))]
    return expected + [(5 * I - 1, _count("EMFILE", 1)), (5 * I - 1, _count("EINVAL", 1))]


def b6_foreign(run):
    """EADDRNOTAVAIL proves that an address is foreign (ruling F2): it ends the stretch of that address only."""
    run.error(0, A)
    run.error(I / 4, A)
    run.at(I / 2)
    run.sockets.errors = {A: OSError(errno.EADDRNOTAVAIL, "test")}
    assert serve_config.can_bind(A) is False
    run.error(I / 2, B, "EINVAL")
    run.error(3 * I / 4, B, "EINVAL")
    run.stop(I)
    return [(0, _fresh("EMFILE")), (I / 2, _fresh("EINVAL")),
            (I, _count("EMFILE", 1, ended=True)), (I, _count("EINVAL", 1))]


def b7(run):
    """R6-3: random errors and more good binds at 3 addresses for 15 intervals, with the loop ticks."""
    rng = random.Random(20261128)
    keys = [(A, "EMFILE"), (B, "EINVAL"), (C, "ENFILE")]
    t = 0.0
    while t < 15 * I:
        address, name = rng.choice(keys)
        if rng.random() < 0.3:
            run.error(t, address, name)
        else:
            run.good(t, address)
        if t % 30 == 0:
            run.tick(t)
        t += 0.5
    run.stop(15 * I)
    return None


ROWS = [
    pytest.param(b1, id="B1"),
    pytest.param(b2, id="B2"),
    pytest.param(b3, id="B3"),
    pytest.param(b4, id="B4"),
    pytest.param(b5, id="B5"),
    pytest.param(b6, id="B6"),
    pytest.param(b6_foreign, id="B6-foreign"),
    pytest.param(b7, id="B7-random"),
]


@pytest.mark.parametrize("row", ROWS)
def test_t_b_the_fold_of_the_bind_error_lines(monkeypatch, row):
    run = _Run(monkeypatch)
    try:
        expected = row(run)
    finally:
        run._remove()

    if expected is not None:
        assert run.lines == expected
    parsed = run.parsed()
    # At most one line per interval for each key, counted from its last line. The stop flush writes every count.
    for name in {name for _, name, _, _ in parsed}:
        times = [t for t, line_name, _, _ in parsed if line_name == name and t != run.stopped_at]
        assert all(later - earlier >= I for earlier, later in zip(times, times[1:])), (name, times)
        windows = [int(t // I) for t in times]
        assert len(windows) == len(set(windows)), (name, times)
    # No folded count is lost: the lines cover every failure (each row ends with the stop flush).
    assert sum(covered for _, _, covered, _ in parsed) == run.errors, parsed
    # B3: after a good bind, a key with no count whose interval has passed is gone.
    if row is b3:
        assert serve_config._bind_warnings == {}
