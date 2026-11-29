"""The loop switches of /api/admin/debug: pause, resume and the limits of a pause.

Moved from test_debug_memory.py.
"""

from __future__ import annotations

import ast
import asyncio
import logging
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jacked.api import loop_switches
from tests.unit.test_debug_memory import (
    MEMORY,
    PACKAGE,
    debug_client,  # noqa: F401 - fixture
)


class _FirstTick(Exception):
    """Ends the token refresh loop at its first tick.

    One ``task.cancel()`` does not always stop that loop. On Python 3.11,
    ``asyncio.wait_for`` returns the result of its call when the cancel
    arrives in the same turn as that call ends (fixed in 3.12). With an
    instant refresh, the loop then runs on after the cancel, and the test
    waits for ever.
    """


def test_a_paused_loop_runs_no_tick_until_resumed(debug_client, monkeypatch, caplog):  # noqa: F811
    from jacked.api import main

    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    ticks: list[float] = []

    async def _sync_provider_slots():
        ticks.append(time.monotonic())
        raise _FirstTick

    async def _refresh(buffer_seconds):
        return {"checked": 0, "refreshed": 0, "skipped": 0, "failed": 0}

    monkeypatch.setattr(main, "sync_provider_slots", _sync_provider_slots)
    monkeypatch.setattr("jacked.web.auth.refresh_all_expiring_tokens", _refresh)
    monkeypatch.setattr(main, "TOKEN_REFRESH_INTERVAL", 0.01)
    monkeypatch.setattr(loop_switches, "PAUSE_POLL_SECONDS", 0.01)

    monkeypatch.setattr(loop_switches, "clock", lambda: T0)
    monkeypatch.setattr(loop_switches, "wall_clock", lambda: T0)

    paused = debug_client.post("/api/admin/debug/loops/token_refresh/pause")
    assert paused.json()["paused"] is True
    assert debug_client.get(MEMORY).json()["paused_loops"] == [
        {"loop": "token_refresh", "resumes_at": _iso(T0 + 30 * 60)}
    ]

    async def _scenario():
        task = asyncio.create_task(main._token_refresh_loop())
        try:
            await asyncio.sleep(0.3)
            assert ticks == [], "a paused loop ran a tick"
            resumed = await asyncio.to_thread(
                debug_client.post, "/api/admin/debug/loops/token_refresh/resume"
            )
            assert resumed.json()["paused"] is False
            deadline = time.monotonic() + 5
            while not ticks and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert ticks, "the resumed loop ran no tick"
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError, _FirstTick):
                await task

    asyncio.run(_scenario())

    lines = [r.getMessage() for r in caplog.records if r.name == "jacked.api.loop_switches"]
    assert lines == [
        "Background loop token_refresh is paused by the debug switch for 30 minutes, "
        f"until {_iso(T0 + 30 * 60)}. Tokens can expire while this loop is paused.",
        "Background loop token_refresh is resumed by the debug switch",
    ]
    assert debug_client.get(MEMORY).json()["paused_loops"] == []


# A fixed wall clock for the pause limits: 2027-01-15T08:00:00Z.
T0 = 1_800_000_000.0


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


class _Clock:
    """The injected wall clock of loop_switches. A test moves it."""

    def __init__(self, now: float = T0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def fake_clock(monkeypatch):
    """One fake for both clocks: the limit and the shown time move together."""
    clock = _Clock()
    monkeypatch.setattr(loop_switches, "clock", clock)
    monkeypatch.setattr(loop_switches, "wall_clock", clock)
    return clock


@pytest.fixture
def two_clocks(monkeypatch):
    """A monotonic and a wall clock that a test moves apart."""
    monotonic, wall = _Clock(500.0), _Clock(T0)
    monkeypatch.setattr(loop_switches, "clock", monotonic)
    monkeypatch.setattr(loop_switches, "wall_clock", wall)
    return monotonic, wall


def test_a_pause_ends_when_the_wall_clock_passes_its_limit(debug_client, two_clocks):  # noqa: F811
    """Machine sleep or a forward step: the monotonic clock does not move
    (macOS and Linux do not count sleep), the wall clock does."""
    monotonic, wall = two_clocks
    answer = debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5").json()
    assert answer["resumes_at"] == _iso(T0 + 300)

    wall.now = T0 + 300
    assert not loop_switches.is_paused("logs_watch")
    assert monotonic.now == 500.0


def test_a_backward_wall_step_does_not_make_a_pause_longer(debug_client, two_clocks):  # noqa: F811
    monotonic, wall = two_clocks
    debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5")

    wall.now = T0 - 86400  # NTP or a manual change: one day back.
    monotonic.now = 500.0 + 300
    assert not loop_switches.is_paused("logs_watch")


def test_a_pause_lasts_until_one_of_its_deadlines(debug_client, two_clocks):  # noqa: F811
    monotonic, wall = two_clocks
    debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5")

    monotonic.now, wall.now = 500.0 + 299, T0 + 299
    assert loop_switches.is_paused("logs_watch")
    monotonic.now, wall.now = 500.0 + 299, T0 - 3600
    assert loop_switches.is_paused("logs_watch")


def test_a_token_refresh_pause_ends_when_the_laptop_wakes(two_clocks, caplog):
    """The failure the limit exists to prevent: a 30 minute pause, then a
    night of sleep. On wake the monotonic clock has not moved; refresh resumes."""
    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    monotonic, wall = two_clocks
    loop_switches.pause("token_refresh")

    wall.now = T0 + 8 * 3600
    assert not loop_switches.is_paused("token_refresh")
    assert [r.getMessage() for r in _pause_lines(caplog) if "by itself" in r.getMessage()] == [
        "Background loop token_refresh is resumed by itself at the end of its pause"
    ]
    loop_switches.reset()


def test_an_unknown_name_does_not_drop_the_line_of_an_ended_pause(fake_clock, caplog):
    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    loop_switches.pause("logs_watch", 1)
    fake_clock.now = T0 + 60

    with pytest.raises(KeyError):
        loop_switches.pause("no_such_loop", 5)
    with pytest.raises(KeyError):
        loop_switches.resume("no_such_loop")
    assert loop_switches.paused() == []

    ends = [r for r in _pause_lines(caplog) if "by itself" in r.getMessage()]
    assert len(ends) == 1
    loop_switches.reset()


def test_tasks_says_that_the_poll_loop_is_paused(debug_client, fake_clock):  # noqa: F811
    """The watchdog keeps a paused poll loop's heartbeat fresh, so the
    heartbeat alone would read as a healthy loop."""
    debug_client.post("/api/admin/debug/loops/active_account_poll/pause")

    body = debug_client.get("/api/admin/debug/tasks").json()

    assert body["heartbeat"]["active_poll_paused"] is True
    assert body["paused_loops"] == [
        {"loop": "active_account_poll", "resumes_at": _iso(T0 + 1800)}
    ]
    debug_client.post("/api/admin/debug/loops/active_account_poll/resume")
    body = debug_client.get("/api/admin/debug/tasks").json()
    assert body["heartbeat"]["active_poll_paused"] is False
    assert body["paused_loops"] == []


def test_a_pause_lasts_across_the_trays_in_process_restart(fake_clock, monkeypatch):
    """The tray restarts uvicorn on a new event loop in the same process. The
    lifespan runs reset_locks on its modules and does not clear the pause, so
    the loop stays paused on the new event loop until its limit."""
    import importlib

    from tests.unit.api.test_reset_locks import REGISTERED_MODULES

    loop_switches.pause("logs_watch", 10)
    for name in REGISTERED_MODULES:
        importlib.import_module(name).reset_locks()
    assert [p["loop"] for p in loop_switches.paused()] == ["logs_watch"]

    monkeypatch.setattr(loop_switches, "PAUSE_POLL_SECONDS", 0)

    async def _on_a_new_event_loop():
        task = asyncio.create_task(loop_switches.next_tick("logs_watch"))
        for _ in range(50):
            await asyncio.sleep(0)
        still_paused = not task.done()
        fake_clock.now = T0 + 600
        for _ in range(50):
            if task.done():
                break
            await asyncio.sleep(0)
        return still_paused, task.done()

    assert asyncio.run(_on_a_new_event_loop()) == (True, True)


def _pause_lines(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "jacked.api.loop_switches"]


def test_a_second_pause_sets_a_new_limit(debug_client, fake_clock, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    first = debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5").json()
    fake_clock.now += 60
    second = debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=60").json()

    assert (first["changed"], second["changed"]) == (True, False)
    assert first["resumes_at"] == _iso(T0 + 5 * 60)
    assert second["resumes_at"] == _iso(T0 + 60 + 60 * 60)
    assert [r.levelno for r in _pause_lines(caplog)] == [logging.WARNING, logging.WARNING]


def test_the_default_pause_is_30_minutes(debug_client, fake_clock):  # noqa: F811
    answer = debug_client.post("/api/admin/debug/loops/heal_sweep/pause").json()

    assert answer["resumes_at"] == _iso(T0 + 30 * 60)
    assert answer["paused_loops"] == [{"loop": "heal_sweep", "resumes_at": _iso(T0 + 1800)}]


@pytest.mark.parametrize("minutes", ["0", "-5", "1441", "100000"])
def test_pause_minutes_outside_the_range_is_a_422_that_names_it(debug_client, minutes):  # noqa: F811
    response = debug_client.post(f"/api/admin/debug/loops/heal_sweep/pause?minutes={minutes}")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "PAUSE_MINUTES_OUT_OF_RANGE"
    assert error["message"] == "Give a pause from 1 to 1440 minutes."
    assert loop_switches.paused() == []


def test_pause_minutes_that_is_not_a_number_is_a_422(debug_client):  # noqa: F811
    response = debug_client.post("/api/admin/debug/loops/heal_sweep/pause?minutes=soon")

    assert response.status_code == 422
    assert loop_switches.paused() == []


@pytest.mark.parametrize("minutes", [1, 1440])
def test_pause_minutes_at_each_end_of_the_range_is_accepted(debug_client, fake_clock, minutes):  # noqa: F811
    answer = debug_client.post(f"/api/admin/debug/loops/heal_sweep/pause?minutes={minutes}")

    assert answer.status_code == 200, answer.text
    assert answer.json()["resumes_at"] == _iso(T0 + minutes * 60)


def test_a_pause_ends_by_itself_at_its_limit(debug_client, fake_clock, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5")

    fake_clock.now = T0 + 5 * 60 - 1
    assert loop_switches.is_paused("logs_watch")
    assert debug_client.get(MEMORY).json()["paused_loops"] == [
        {"loop": "logs_watch", "resumes_at": _iso(T0 + 300)}
    ]

    fake_clock.now = T0 + 5 * 60
    assert not loop_switches.is_paused("logs_watch")
    assert not loop_switches.is_paused("logs_watch")
    assert debug_client.get(MEMORY).json()["paused_loops"] == []

    ends = [r for r in _pause_lines(caplog) if "by itself" in r.getMessage()]
    assert [r.getMessage() for r in ends] == [
        "Background loop logs_watch is resumed by itself at the end of its pause"
    ]
    # The resume route finds nothing to resume.
    assert debug_client.post("/api/admin/debug/loops/logs_watch/resume").json()["changed"] is False


def test_a_paused_loop_ticks_again_at_its_limit(debug_client, fake_clock, monkeypatch):  # noqa: F811
    """The limit comes from the injected clock, not from a wait."""
    from jacked.api import main

    ticks: list[float] = []

    async def _sync_provider_slots():
        ticks.append(fake_clock.now)
        raise _FirstTick

    async def _refresh(buffer_seconds):
        return {"checked": 0, "refreshed": 0, "skipped": 0, "failed": 0}

    monkeypatch.setattr(main, "sync_provider_slots", _sync_provider_slots)
    monkeypatch.setattr("jacked.web.auth.refresh_all_expiring_tokens", _refresh)
    monkeypatch.setattr(main, "TOKEN_REFRESH_INTERVAL", 0)
    monkeypatch.setattr(loop_switches, "PAUSE_POLL_SECONDS", 0)
    loop_switches.pause("token_refresh", 1)

    async def _scenario():
        task = asyncio.create_task(main._token_refresh_loop())
        try:
            for _ in range(200):
                await asyncio.sleep(0)
            assert ticks == [], "a paused loop ran a tick"
            fake_clock.now = T0 + 60
            for _ in range(200):
                if ticks:
                    break
                await asyncio.sleep(0)
            assert ticks == [T0 + 60], "the loop did not tick at the end of its pause"
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError, _FirstTick):
                await task

    asyncio.run(_scenario())


def test_only_a_pause_with_a_risk_says_so(debug_client, fake_clock, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    debug_client.post("/api/admin/debug/loops/token_refresh/pause")
    debug_client.post("/api/admin/debug/loops/logs_watch/pause")

    token, logs = _pause_lines(caplog)
    assert token.levelno == logging.WARNING
    assert "Tokens can expire while this loop is paused." in token.getMessage()
    assert "Tokens" not in logs.getMessage()


def test_an_unknown_loop_name_is_a_404_that_lists_the_names(debug_client):  # noqa: F811
    response = debug_client.post("/api/admin/debug/loops/no_such_loop/pause")

    assert response.status_code == 404
    assert response.json()["loops"] == list(loop_switches.LOOPS)
    assert "no_such_loop" not in response.text
    assert loop_switches.paused() == []


def test_the_watchdog_does_not_respawn_a_paused_poll_loop(monkeypatch):
    from jacked.api import usage_monitor

    state = SimpleNamespace(
        active_poll_last_tick_at=time.monotonic() - 3600,
        active_poll_last_respawn_at=0.0,
        active_poll_task=None,
    )
    app = SimpleNamespace(state=state)
    respawns = []
    monkeypatch.setattr(usage_monitor, "_respawn_active_poll", lambda a: respawns.append(a) or True)
    monkeypatch.setattr(usage_monitor, "_WATCHDOG_INTERVAL_SECONDS", 0.01)
    loop_switches.pause("active_account_poll")

    async def _scenario():
        task = asyncio.create_task(usage_monitor.active_poll_watchdog_loop(app))
        try:
            await asyncio.sleep(0.2)
            assert respawns == [], "the watchdog respawned a paused loop"
            assert time.monotonic() - state.active_poll_last_tick_at < 1
            # Control: once resumed, a stale heartbeat is a dead loop again.
            loop_switches.resume("active_account_poll")
            state.active_poll_last_tick_at = time.monotonic() - 3600
            deadline = time.monotonic() + 5
            while not respawns and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert respawns == [app]
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    try:
        asyncio.run(_scenario())
    finally:
        loop_switches.reset()


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def test_every_loop_that_main_starts_has_a_switch():
    """main.py's lifespan starts each task. Each has a switch or a reason."""
    from jacked.api import main

    tree = ast.parse(Path(main.__file__).read_text(encoding="utf-8"))
    lifespan = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifespan"
    )
    started = {}
    for node in ast.walk(lifespan):
        if isinstance(node, ast.Call) and _call_name(node) == "create_task":
            function = _call_name(node.args[0])
            started[function.lstrip("_").removesuffix("_loop")] = function
    assert set(started) == set(loop_switches.LOOPS) | set(loop_switches.NOT_SWITCHABLE)
    assert not set(loop_switches.LOOPS) & set(loop_switches.NOT_SWITCHABLE)

    # The function of each switchable loop calls next_tick with its own name.
    gates: dict[str, set[str]] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            names = {
                call.args[0].value
                for call in ast.walk(node)
                if isinstance(call, ast.Call)
                and _call_name(call) == "next_tick"
                and call.args
                and isinstance(call.args[0], ast.Constant)
            }
            if names:
                gates.setdefault(node.name, set()).update(names)
    for name in loop_switches.LOOPS:
        assert name in gates.get(started[name], set()), (
            f"{started[name]} does not call next_tick({name!r})"
        )
