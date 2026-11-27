"""The kept state, the store and the lifespan of ``jacked.service.serve_forward``.

Fake CLI, fake clock and a store under tmp_path only: no test reaches the
real tailscale CLI or the real jacked data folder.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import threading

import pytest

from jacked.service import serve_forward
from jacked.service.serve_config import LocalAddresses
from jacked.service.serve_forward import (
    FORWARDED,
    KEPT_AFTER_RESTART,
    NOT_FORWARDED,
    UNKNOWN,
    SeenStore,
    ServeForwardProbe,
)

PORT = 8321
TOP_LEVEL_TCP = {"TCP": {str(PORT): {"TCPForward": f"127.0.0.1:{PORT}"}}}
OTHER_PORT = {"TCP": {"5432": {"TCPForward": "127.0.0.1:5432"}}}
LOGGER = "jacked.service.serve_forward"


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _answer(config):
    def run(args, timeout):
        return subprocess.CompletedProcess(["tailscale", *args], 0, json.dumps(config), "")

    return run


def _timeout(args, timeout):
    raise subprocess.TimeoutExpired(["tailscale", *args], timeout)


def _no_cli(args, timeout):
    raise FileNotFoundError(2, "No such file", "tailscale")


def _daemon_down(args, timeout):
    return subprocess.CompletedProcess(
        ["tailscale", *args], 1, "", "failed to connect to local tailscaled; it doesn't appear to be running\n"
    )


def _sequence(*runs):
    calls = []

    def run(args, timeout):
        current = runs[min(len(calls), len(runs) - 1)]
        calls.append(1)
        return current(args, timeout)

    return run


def _probe(run, clock=None, store=None):
    return ServeForwardProbe(
        run=run,
        clock=clock or _Clock(),
        spawn=lambda check: check(),
        watch_spawn=lambda loop: None,
        port=lambda: PORT,
        local=LocalAddresses,
        resolver=lambda name, port: None,
        store=store,
    )


def _reads(probe, clock, count):
    states = []
    for _ in range(count):
        states.append(probe.state(PORT))
        clock.now += serve_forward.WINDOW_SECONDS
    return states


def _kept_lines(caplog):
    return [r for r in caplog.records if r.name == LOGGER and "keeping the raw TCP forward" in r.getMessage()]


@pytest.fixture
def store(tmp_path):
    return SeenStore(lambda: tmp_path / ".claude" / "jacked-serve-forward.json")


# --- Review M3: the keep is for the service port only ---------------------------------


def test_a_forward_to_another_port_is_not_kept(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()
    probe = _probe(_sequence(_answer(OTHER_PORT), _timeout), clock)

    assert _reads(probe, clock, 2) == [NOT_FORWARDED, UNKNOWN]
    assert _kept_lines(caplog) == []


# --- Review M4: good answers, the kept flag, the store --------------------------------


@pytest.mark.parametrize("good", [_no_cli, _daemon_down], ids=["no CLI", "tailscaled not running"])
def test_no_cli_or_no_daemon_clears_a_kept_forward(good):
    """Nothing can relay, so the forward is gone."""
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _timeout, good), clock)

    assert _reads(probe, clock, 3) == [FORWARDED, FORWARDED, NOT_FORWARDED]


def test_no_cli_logs_once_that_no_forward_can_exist(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()
    _reads(_probe(_no_cli, clock), clock, 3)

    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert lines == ["No tailscale CLI, so no raw TCP forward of tailscale serve can exist."]


def test_the_kept_flag_and_its_reason_reach_the_fix(monkeypatch):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _timeout), clock)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    monkeypatch.setattr(serve_forward, "service_port", lambda: PORT)

    first = serve_forward.raw_tcp_forward_fix()
    clock.now += serve_forward.WINDOW_SECONDS
    kept = serve_forward.raw_tcp_forward_fix()

    assert (first["kept"], first["kept_reason"]) == (False, None)
    assert kept["kept"] is True
    assert kept["kept_reason"] == "the tailscale command did not answer in time"
    assert kept["off"] == [f"tailscale serve --tcp={PORT} off"]


def test_a_seen_forward_is_stored_and_a_good_read_removes_it(store, tmp_path):
    path = tmp_path / ".claude" / "jacked-serve-forward.json"
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _timeout, _answer({})), clock, store)

    probe.state(PORT)
    assert json.loads(path.read_text()) == {
        "version": 1,
        "ports": {str(PORT): {"off": [f"tailscale serve --tcp={PORT} off"], "foreground": False}},
    }
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)
    assert path.exists(), "a check with no answer must not clear the store"
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)
    assert not path.exists()


def test_a_restart_with_a_failing_cli_keeps_the_stored_forward(store, caplog):
    """The fail-open case of R-a: the kept state used to live in the process only."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()
    _probe(_answer(TOP_LEVEL_TCP), clock, store).state(PORT)

    restarted = _probe(_timeout, _Clock(), store)

    assert restarted.state(PORT) == FORWARDED
    assert restarted.kept() == (True, "TimeoutExpired")
    assert any("was seen before this start" in r.getMessage() for r in caplog.records)


def test_a_restart_keeps_the_stored_forward_before_its_first_check_ends(store):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    started = []
    restarted = ServeForwardProbe(
        run=_timeout, clock=_Clock(), spawn=started.append, watch_spawn=lambda loop: None,
        port=lambda: PORT, local=LocalAddresses, store=store,
    )
    restarted._load(PORT)

    assert restarted.state(PORT) == FORWARDED
    assert restarted.kept() == (True, KEPT_AFTER_RESTART)


def test_a_restart_with_a_good_read_clears_the_stored_forward(store, tmp_path):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)

    restarted = _probe(_answer({}), _Clock(), store)

    assert restarted.state(PORT) == NOT_FORWARDED
    assert not (tmp_path / ".claude" / "jacked-serve-forward.json").exists()


def test_a_machine_with_no_cli_never_writes_the_store(store, tmp_path):
    clock = _Clock()
    _reads(_probe(_no_cli, clock, store), clock, 3)

    assert not (tmp_path / ".claude" / "jacked-serve-forward.json").exists()


def test_a_store_that_does_not_read_is_no_record(tmp_path, caplog):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    caplog.set_level(logging.WARNING, logger=LOGGER)

    assert SeenStore(lambda: path).load(PORT) is None
    assert any("Could not read the stored tailscale serve state (JSONDecodeError)" in r.getMessage()
               for r in caplog.records)


# --- Review M7: a stuck check, the lifespan ----------------------------------------------


def test_a_check_that_runs_past_twice_its_time_out_logs_once(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()
    started = []
    probe = ServeForwardProbe(run=_timeout, clock=clock, spawn=started.append,
                              watch_spawn=lambda loop: None, port=lambda: PORT, local=LocalAddresses)
    probe.state(PORT)  # claims a check that never ends here

    clock.now += serve_forward.STUCK_SECONDS - 1
    probe.state(PORT)
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)
    probe.state(PORT)

    stuck = [r for r in caplog.records if "has run for" in r.getMessage()]
    assert len(stuck) == 1
    assert stuck[0].levelno == logging.WARNING
    assert len(started) == 1


def test_start_runs_one_check_before_serving_then_the_watch(monkeypatch):
    calls, loops = [], []

    def run(args, timeout):
        calls.append(1)
        return _answer(TOP_LEVEL_TCP)(args, timeout)

    probe = ServeForwardProbe(run=run, clock=_Clock(), spawn=lambda check: check(),
                              watch_spawn=loops.append, port=lambda: PORT, local=LocalAddresses)
    monkeypatch.setattr(serve_forward, "PROBE", probe)

    asyncio.run(serve_forward.start())

    assert calls == [1]
    assert len(loops) == 1
    assert probe.kept() == (False, None)
    serve_forward.stop_watch()
    loops[0]()  # the stop event is set: the loop ends at once


def test_start_does_not_wait_past_its_bound_for_a_stuck_first_check(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    release = threading.Event()

    def run(args, timeout):
        release.wait(5)
        return _answer({})(args, timeout)

    loops = []
    probe = ServeForwardProbe(run=run, spawn=lambda check: check(), watch_spawn=loops.append,
                              port=lambda: PORT, local=LocalAddresses)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    monkeypatch.setattr(serve_forward, "STUCK_SECONDS", 0.05)

    try:
        asyncio.run(serve_forward.start())
    finally:
        release.set()

    assert len(loops) == 1
    assert any("did not end in" in r.getMessage() for r in caplog.records)
    serve_forward.stop_watch()


def test_the_app_lifespan_starts_and_stops_the_watch(monkeypatch):
    """Every serving path runs the lifespan, webux --reload included."""
    from starlette.testclient import TestClient

    from jacked.api.main import app

    calls = []
    monkeypatch.setattr(serve_forward, "start", lambda: _record(calls, "start"))
    monkeypatch.setattr(serve_forward, "stop_watch", lambda: calls.append("stop"))

    with TestClient(app):
        assert calls == ["start"]

    assert calls == ["start", "stop"]


async def _record(calls, name):
    calls.append(name)


# --- Security review of fd1c8962: no daemon clears the lock, not the store ---------


def test_no_daemon_after_a_forward_clears_the_lock_but_keeps_the_store(store, tmp_path):
    """tailscaled keeps its serve config: the forward comes back when it starts."""
    path = tmp_path / ".claude" / "jacked-serve-forward.json"
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _daemon_down, _answer(TOP_LEVEL_TCP)), clock, store)

    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == NOT_FORWARDED
    assert path.exists()
    assert probe.next_wait() == serve_forward.SHORT_WINDOW_SECONDS
    clock.now += serve_forward.SHORT_WINDOW_SECONDS
    assert probe.state(PORT) == FORWARDED


def test_a_read_with_no_forward_ends_the_short_window(store, tmp_path):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli, _answer({})), clock, store)

    probe.state(PORT)  # a forward
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)  # no CLI
    assert probe.next_wait() == serve_forward.SHORT_WINDOW_SECONDS
    clock.now += serve_forward.SHORT_WINDOW_SECONDS
    probe.state(PORT)

    assert probe.next_wait() == serve_forward.WINDOW_SECONDS
    assert not (tmp_path / ".claude" / "jacked-serve-forward.json").exists()


def test_with_no_stored_forward_no_daemon_keeps_the_normal_window():
    probe = _probe(_daemon_down)
    probe.state(PORT)

    assert probe.next_wait() == serve_forward.WINDOW_SECONDS


def test_a_restart_while_tailscaled_is_stopped_watches_closely(store):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    clock = _Clock()
    restarted = _probe(_sequence(_daemon_down, _answer(TOP_LEVEL_TCP)), clock, store)

    assert restarted.state(PORT) == NOT_FORWARDED
    assert restarted.next_wait() == serve_forward.SHORT_WINDOW_SECONDS
    clock.now += serve_forward.SHORT_WINDOW_SECONDS
    assert restarted.state(PORT) == FORWARDED
