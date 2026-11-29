"""No folded count is lost when the service stops (reviews L4 and L8 of PR-2).

- L4: the stop flush ran while a check could still be in flight, so a
  bind error that the check folded after the flush was never written. The
  stop now waits for that check, bounded by ``serve_forward.STUCK_SECONDS``.
- L8: the DENIED fold of ``mutation_gate`` had no tick flush and no stop
  flush, so the count of the last refused burst was lost. The 30 s tick
  and the stop now write it, as they do for the bind fold.
"""

from __future__ import annotations

import logging
import threading

import pytest

from jacked.api import mutation_gate
from jacked.service import serve_config, serve_forward, serve_lifespan


class _OneTick:
    """A stop event for one pass of the watch loop."""

    def is_set(self):
        return False

    def wait(self, _timeout):
        return True


@pytest.fixture
def folds(monkeypatch, caplog):
    monkeypatch.setattr(serve_config, "_bind_warnings", {})
    mutation_gate.reset_denial_throttle()
    caplog.set_level(logging.INFO)
    yield caplog
    mutation_gate.reset_denial_throttle()


def _lines(caplog, name):
    return [r.getMessage() for r in caplog.records if r.name == name]


def test_the_stop_waits_for_a_check_in_flight_and_writes_what_it_folded(monkeypatch, folds):
    probe = serve_forward.ServeForwardProbe(spawn=lambda f: None, watch_spawn=lambda f: None, store=None)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    release = threading.Event()

    def slow_read(port):
        release.wait(5)
        serve_config._warn_bind_error("100.64.0.7", "EMFILE")  # a line
        serve_config._warn_bind_error("100.64.0.7", "EMFILE")  # folded
        return None, serve_config.NO_DAEMON, []

    monkeypatch.setattr(probe, "_read", slow_read)
    assert probe._claim(only_when_old=False)
    check = threading.Thread(target=probe.refresh, daemon=True)
    check.start()
    threading.Timer(0.2, release.set).start()

    serve_lifespan.stop_watch()
    check.join(5)

    lines = _lines(folds, "jacked.service.serve_config")
    assert lines[-1] == "1 more bind tests failed (EMFILE) since the last line."


def test_a_stuck_check_at_stop_is_named_and_the_stop_goes_on(monkeypatch, folds):
    probe = serve_forward.ServeForwardProbe(spawn=lambda f: None, watch_spawn=lambda f: None, store=None)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    monkeypatch.setattr(serve_forward, "STUCK_SECONDS", 0.05)
    assert probe._claim(only_when_old=False)  # a check that never ends

    serve_lifespan.stop_watch()

    assert any("still ran when the service stopped" in line for line in _lines(folds, "jacked.service.serve_lifespan"))


def _burst(n):
    for _ in range(n):
        mutation_gate.log_denial("POST /api/admin/debug/loops/{name}/pause", "127.0.0.1", "raw_tcp_forward", subject="debug request")


def test_the_watch_tick_writes_a_folded_denial_count_after_its_window(monkeypatch, folds):
    clock = {"now": 1000.0}
    monkeypatch.setattr(mutation_gate.time, "monotonic", lambda: clock["now"])
    _burst(4)
    clock["now"] += mutation_gate.DENIAL_LOG_INTERVAL_SECONDS + 1

    serve_forward.ServeForwardProbe(spawn=lambda f: None, watch_spawn=lambda f: None, store=None, run=lambda *a, **k: None)._watch_loop(_OneTick())

    lines = _lines(folds, "jacked.api.mutation_gate")
    assert len(lines) == 2
    assert lines[1].endswith("raw_tcp_forward (3 more after the last line)")


def test_the_stop_writes_a_folded_denial_count_inside_its_window(monkeypatch, folds):
    probe = serve_forward.ServeForwardProbe(spawn=lambda f: None, watch_spawn=lambda f: None, store=None)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    _burst(3)

    serve_lifespan.stop_watch()

    lines = _lines(folds, "jacked.api.mutation_gate")
    assert len(lines) == 2
    assert lines[1].endswith("raw_tcp_forward (2 more after the last line)")
    _burst(1)  # the stop flush ended the window: the next denial writes a full line
    assert len(_lines(folds, "jacked.api.mutation_gate")) == 3


def test_a_window_with_no_folded_denial_writes_nothing_at_the_tick(monkeypatch, folds):
    _burst(1)
    mutation_gate.flush_denial_throttle(every=True)
    assert len(_lines(folds, "jacked.api.mutation_gate")) == 1
