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
import time

import pytest

from jacked.service import serve_fix, serve_forward, serve_lifespan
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


def _stored(tmp_path):
    """The file that the store keeps for the service port."""
    return tmp_path / ".claude" / f"jacked-serve-forward-{PORT}.json"


# --- Review M3: the keep is for the service port only ---------------------------------


def test_a_forward_to_another_port_is_not_kept(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()
    probe = _probe(_sequence(_answer(OTHER_PORT), _timeout), clock)

    assert _reads(probe, clock, 2) == [NOT_FORWARDED, UNKNOWN]
    assert _kept_lines(caplog) == []


# --- Review M4: good answers, the kept flag, the store --------------------------------


def test_no_cli_clears_a_kept_forward_and_the_store(store, tmp_path, caplog):
    """Rulings V1 and F3: no tailscale CLI and no sign of tailscaled on two
    checks one window apart (Tailscale is not installed) is the one answer
    that clears the store without a read. It is logged once."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _timeout, _no_cli, _no_cli, _no_cli), clock, store)

    assert _reads(probe, clock, 5) == [FORWARDED, FORWARDED, FORWARDED, NOT_FORWARDED, NOT_FORWARDED]
    assert not _stored(tmp_path).exists()
    no_cli = [r for r in caplog.records if r.name == LOGGER and "found no tailscale CLI and no sign" in r.getMessage()]
    assert len(no_cli) == 1 and no_cli[0].levelno == logging.INFO


def test_tailscaled_not_running_keeps_a_seen_forward(store, tmp_path):
    """Ruling V1: tailscaled keeps its serve config, so a seen forward comes
    back when it starts. "Not running" changes nothing until a check reads."""
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _daemon_down, _daemon_down), clock, store)

    assert _reads(probe, clock, 3) == [FORWARDED, FORWARDED, FORWARDED]
    assert probe.kept() == (True, "tailscaled is not running")
    assert _stored(tmp_path).exists()


def test_tailscaled_not_running_with_no_forward_seen_is_local():
    clock = _Clock()

    assert _reads(_probe(_daemon_down, clock), clock, 2) == [NOT_FORWARDED, NOT_FORWARDED]


def test_a_stored_forward_and_a_good_read_with_no_forward_is_local(store, tmp_path):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _daemon_down, _answer({})), clock, store)

    assert _reads(probe, clock, 3) == [FORWARDED, FORWARDED, NOT_FORWARDED]
    assert not _stored(tmp_path).exists()


def test_a_restart_while_tailscaled_is_stopped_stays_refused(store):
    """Stored and daemon down: refused at once, with no window."""
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    clock = _Clock()
    restarted = _probe(_daemon_down, clock, store)

    assert _reads(restarted, clock, 3) == [FORWARDED, FORWARDED, FORWARDED]
    assert restarted.kept() == (True, "tailscaled is not running")


def test_the_card_fix_says_when_tailscale_is_not_running(monkeypatch):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _daemon_down), clock)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    monkeypatch.setattr(serve_forward, "service_port", lambda: PORT)

    serve_fix.raw_tcp_forward_fix()
    clock.now += serve_forward.WINDOW_SECONDS
    fix = serve_fix.raw_tcp_forward_fix()

    assert (fix["kept"], fix["daemon_down"]) == (True, True)
    assert fix["kept_reason"] == "Tailscale is not running"
    assert fix["off"] == [f"tailscale serve --tcp={PORT} off"]


def test_no_cli_logs_once_that_no_forward_can_exist(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()
    _reads(_probe(_no_cli, clock), clock, 3)

    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert lines == [
        "jacked found no tailscale CLI and no sign of tailscaled on this machine, "
        "so nothing here can relay a raw TCP forward."
    ]


def test_the_kept_flag_and_its_reason_reach_the_fix(monkeypatch):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _timeout), clock)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    monkeypatch.setattr(serve_forward, "service_port", lambda: PORT)

    first = serve_fix.raw_tcp_forward_fix()
    clock.now += serve_forward.WINDOW_SECONDS
    kept = serve_fix.raw_tcp_forward_fix()

    assert (first["kept"], first["kept_reason"], first["daemon_down"]) == (False, None, False)
    assert (kept["kept"], kept["daemon_down"]) == (True, False)
    assert kept["kept_reason"] == "the tailscale command did not answer in time"
    assert kept["off"] == [f"tailscale serve --tcp={PORT} off"]


def test_a_seen_forward_is_stored_and_a_good_read_removes_it(store, tmp_path):
    path = _stored(tmp_path)
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _timeout, _answer({})), clock, store)

    probe.state(PORT)
    assert json.loads(path.read_text()) == {
        "version": 1, "port": PORT, "off": [f"tailscale serve --tcp={PORT} off"], "foreground": False, "by_name": False,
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
    assert not _stored(tmp_path).exists()


def test_a_machine_with_no_cli_never_writes_the_store(store, tmp_path):
    clock = _Clock()
    _reads(_probe(_no_cli, clock, store), clock, 3)

    assert not _stored(tmp_path).exists()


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

    asyncio.run(serve_lifespan.start())

    assert calls == [1]
    assert len(loops) == 1
    assert probe.kept() == (False, None)
    serve_lifespan.stop_watch()
    loops[0]()  # the stop event is set: the loop ends at once


def test_start_does_not_wait_past_its_bound_for_a_stuck_first_check(monkeypatch, caplog):
    """S-F11 and L-F4: start() returns at its bound, asyncio.run joins no
    thread that the stuck check holds, and one stuck stretch logs once."""
    caplog.set_level(logging.WARNING, logger=LOGGER)
    release = threading.Event()

    def run(args, timeout):
        release.wait(5)
        return _answer({})(args, timeout)

    loops = []
    probe = ServeForwardProbe(run=run, spawn=lambda check: None, watch_spawn=loops.append,
                              port=lambda: PORT, local=LocalAddresses)
    monkeypatch.setattr(serve_forward, "PROBE", probe)
    monkeypatch.setattr(serve_forward, "STUCK_SECONDS", 0.05)

    async def timed_start():
        began = time.monotonic()
        await serve_lifespan.start()
        return time.monotonic() - began

    began = time.monotonic()
    try:
        elapsed = asyncio.run(timed_start())
        total = time.monotonic() - began
        time.sleep(0.1)
        probe.prime()  # the first check still runs: no second stuck line

        assert elapsed < 1.0
        assert total < 1.0, f"asyncio.run waited {total:.2f} s for the stuck check"
        assert len(loops) == 1
        stuck = [r for r in caplog.records if "did not end in" in r.getMessage() or "has run for" in r.getMessage()]
        assert len(stuck) == 1, [r.getMessage() for r in stuck]
    finally:
        release.set()
    serve_lifespan.stop_watch()


def test_the_app_lifespan_starts_and_stops_the_watch(monkeypatch):
    """Every serving path runs the lifespan, webux --reload included."""
    from starlette.testclient import TestClient

    from jacked.api.main import app

    calls = []
    monkeypatch.setattr(serve_lifespan, "start", lambda: _record(calls, "start"))
    monkeypatch.setattr(serve_lifespan, "stop_watch", lambda: calls.append("stop"))

    with TestClient(app):
        assert calls == ["start"]

    assert calls == ["start", "stop"]


async def _record(calls, name):
    calls.append(name)


# --- Fix round 2, ruling F3: no CLI clears a seen forward only on positive -------
# --- evidence that no tailscaled runs (S-F3, L-F2) ------------------------------


def _signs(monkeypatch, *found):
    """The tailscaled evidence (installer path, LocalAPI socket, app bundle, service)."""
    from jacked.service import tailscale_cli

    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", lambda: found)


def test_one_cli_miss_after_a_seen_forward_keeps_it_and_the_store(store, tmp_path):
    """S-F3: a locator miss (brew relinks the CLI, an app update) is not
    evidence that nothing relays."""
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli, _answer(TOP_LEVEL_TCP)), clock, store)

    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == FORWARDED
    assert _stored(tmp_path).exists(), "one miss must not clear the store"
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == FORWARDED


def test_two_cli_misses_a_window_apart_with_no_sign_clear_the_forward(store, tmp_path):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli, _no_cli), clock, store)

    assert _reads(probe, clock, 3) == [FORWARDED, FORWARDED, NOT_FORWARDED]
    assert not _stored(tmp_path).exists()


def test_a_second_cli_miss_inside_one_window_does_not_clear(store):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli), clock, store)
    probe.state(PORT)
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)  # the first miss
    clock.now += 1
    probe.refresh()  # a second miss, 1 s later

    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == NOT_FORWARDED


def test_a_check_with_another_answer_between_two_misses_starts_again(store):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli, _timeout, _no_cli, _no_cli), clock, store)

    assert _reads(probe, clock, 5) == [FORWARDED, FORWARDED, FORWARDED, FORWARDED, NOT_FORWARDED]


def test_no_cli_with_a_sign_of_tailscaled_keeps_a_stored_forward(store, tmp_path, monkeypatch, caplog):
    """L-F2: the CLI exists but this process does not find it (a service
    PATH without /snap/bin, a refused installer path). That is no answer."""
    _signs(monkeypatch, "LocalAPI socket")
    caplog.set_level(logging.INFO, logger=LOGGER)
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    clock = _Clock()
    restarted = _probe(_no_cli, clock, store)

    assert _reads(restarted, clock, 4) == [FORWARDED] * 4
    assert _stored(tmp_path).exists()
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and "found no tailscale CLI" in r.getMessage()]
    assert len(warned) == 1
    assert "LocalAPI socket" in warned[0].getMessage()


def test_no_cli_with_a_sign_and_no_forward_seen_is_unknown(monkeypatch):
    _signs(monkeypatch, "app bundle")
    clock = _Clock()

    assert _reads(_probe(_no_cli, clock), clock, 2) == [UNKNOWN, UNKNOWN]


def test_no_cli_with_no_sign_and_no_forward_seen_is_local_at_once(monkeypatch):
    _signs(monkeypatch)
    clock = _Clock()

    assert _reads(_probe(_no_cli, clock), clock, 2) == [NOT_FORWARDED, NOT_FORWARDED]


# --- L-F5: the log follows each change of state, also across a restart ------------


def _messages(caplog):
    return [r.getMessage() for r in caplog.records if r.name == LOGGER]


def test_a_stored_forward_that_a_good_read_clears_logs_that_it_is_gone(store, caplog):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER)

    restarted = _probe(_answer({}), _Clock(), store)

    assert restarted.state(PORT) == NOT_FORWARDED
    gone = [m for m in _messages(caplog) if "is gone" in m]
    assert len(gone) == 1


def test_a_stored_forward_and_a_failed_first_check_logs_the_cause_type(store, caplog):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()

    restarted = _probe(_timeout, clock, store)
    _reads(restarted, clock, 3)

    assert len([m for m in _messages(caplog) if "(TimeoutExpired)" in m]) == 1
    loaded = [m for m in _messages(caplog) if "was seen before this start" in m]
    assert len(loaded) == 1
    assert "every change that comes in through this machine" in loaded[0]
    assert "local-only" not in loaded[0]
    # The fix line still names the commands after a restart.
    assert len([m for m in _messages(caplog) if f"tailscale serve --tcp={PORT} off" in m]) == 1


def test_the_forward_line_gives_http_mode_as_a_second_step(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    _probe(_answer(TOP_LEVEL_TCP)).state(PORT)

    line = next(m for m in _messages(caplog) if "forwards raw TCP" in m)
    assert "or use HTTP mode" not in line
    assert f"Then, to keep remote access, use HTTP mode: `tailscale serve --bg {PORT}`." in line


def test_the_forward_line_of_an_unreadable_store_still_names_a_fix(store, tmp_path, caplog):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    _stored(tmp_path).write_text("{not json")
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER)

    _probe(_timeout, _Clock(), store).state(PORT)

    line = next(m for m in _messages(caplog) if "forwards raw TCP" in m)
    assert "Fix: ." not in line and "Fix: , " not in line
    assert "tailscale serve status" in line
