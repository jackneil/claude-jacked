"""The memory report and the loop switches of /api/admin/debug.

The routes run on the service app with a loopback client and no lifespan,
so no background loop starts and no real home folder is read. A test that
needs a loop starts the real loop function itself, with fast intervals.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import os
import sys
import time
import tracemalloc
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from jacked.api import loop_switches, memory_report

MEMORY = "/api/admin/debug/memory"
TRACE = "/api/admin/debug/memory/trace"
PACKAGE = Path(__file__).resolve().parents[2] / "jacked"


class _RemoteAccessOff:
    def get_settings(self, keys):
        return {key: None for key in keys}


@pytest.fixture
def debug_client():
    """A loopback client of the service app. It stops tracing and resumes loops."""
    from jacked.api.main import app

    sentinel = object()
    previous = getattr(app.state, "db", sentinel)
    was_tracing = tracemalloc.is_tracing()
    app.state.db = _RemoteAccessOff()
    try:
        yield TestClient(app, client=("127.0.0.1", 50000))
    finally:
        if previous is sentinel:
            app.state._state.pop("db", None)
        else:
            app.state.db = previous
        if not was_tracing:
            memory_report.stop_trace()
        loop_switches.reset()


def _strings(value) -> list[str]:
    """Every string in a JSON value, keys included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for key, item in value.items() for s in [key, *_strings(item)]]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


def test_memory_answer_holds_the_named_fields_and_no_environment_value(debug_client, monkeypatch):
    secret = f"jacked-debug-sentinel-{uuid.uuid4().hex}"
    monkeypatch.setenv("JACKED_DEBUG_SENTINEL", secret)
    held = [secret * 2 for _ in range(100)]
    assert debug_client.post(TRACE).status_code == 200

    response = debug_client.get(MEMORY, params={"census": 1})

    assert response.status_code == 200, response.text
    assert secret not in response.text
    body = response.json()
    assert set(body) == {"process", "python", "tracing", "census", "paused_loops"}

    # The operating system gives both numbers on Windows, macOS and Linux.
    process = body["process"]
    assert process["error"] is None
    assert isinstance(process["resident_bytes"], int) and process["resident_bytes"] > 0
    assert isinstance(process["private_bytes"], int) and process["private_bytes"] > 0

    python = body["python"]
    assert python["allocated_blocks"] > 0
    assert len(python["gc"]["counts"]) == 3
    assert len(python["gc"]["generations"]) == 3

    tracing = body["tracing"]
    assert tracing["active"] is True
    assert tracing["frames"] == memory_report.TRACE_FRAMES
    assert tracing["traced_bytes"] > 0
    assert tracing["untraced_private_bytes"] == process["private_bytes"] - tracing["traced_bytes"]
    assert tracing["started_at"] and tracing["stops_at"]
    assert body["paused_loops"] == []

    # No string of the answer is the value of an environment variable.
    environment = {value for value in os.environ.values() if len(value) >= 6}
    assert not set(_strings(body)) & environment
    del held


def _allocate_for_the_trace():
    return [bytearray(64 * 1024) for _ in range(256)]


ALLOCATING_LINE = inspect.getsourcelines(_allocate_for_the_trace)[1] + 1


def test_trace_growth_names_the_line_that_allocated(debug_client):
    started = debug_client.post(TRACE).json()
    assert started["active"] is True

    held = _allocate_for_the_trace()
    growth = debug_client.get(MEMORY, params={"top": 5}).json()["tracing"]["growth"]

    assert 1 <= len(growth) <= 5
    here = f"{Path(__file__).name}:{ALLOCATING_LINE}"
    line = next(row for row in growth if row["location"].endswith(here))
    assert line["size_diff_bytes"] >= 16 * 1024 * 1024
    assert line["count_diff"] >= 256
    assert len(debug_client.get(MEMORY).json()["tracing"]["growth"]) <= 30
    del held

    assert debug_client.delete(TRACE).json() == {"stopped": True, "held_by_another_owner": False}
    tracing = debug_client.get(MEMORY).json()["tracing"]
    assert tracing["active"] is False
    assert tracing["owner"] is None
    assert tracing["growth"] == []
    assert tracing["traced_bytes"] is None
    assert debug_client.delete(TRACE).json() == {"stopped": False, "held_by_another_owner": False}


def test_growth_locations_hold_no_absolute_path_and_no_home_folder(debug_client):
    real_home = os.environ.get("JACKED_TESTS_REAL_HOME", "")
    debug_client.post(TRACE)
    held = _allocate_for_the_trace()

    growth = debug_client.get(MEMORY, params={"top": 100}).json()["tracing"]["growth"]

    assert growth
    for row in growth:
        path = row["location"].rsplit(":", 1)[0]
        assert not os.path.isabs(path), row["location"]
        assert "\\" not in path, row["location"]
        if real_home:
            assert real_home not in row["location"]
        assert str(Path.home()) not in row["location"]
    assert any(row["location"].endswith(f"test_debug_memory.py:{ALLOCATING_LINE}") for row in growth)
    del held


def test_relative_location_uses_the_longest_import_root(tmp_path):
    site = tmp_path / "lib" / "site-packages"
    package = site / "pkg" / "mod.py"
    roots = memory_report._roots_for([str(tmp_path / "lib"), str(site)])

    assert memory_report.relative_location(str(package), roots) == "pkg/mod.py"
    assert memory_report.relative_location(str(tmp_path / "elsewhere" / "x.py"), roots) == "x.py"
    assert memory_report.relative_location("<string>", roots) == "<string>"


def test_top_is_at_least_one(debug_client):
    assert debug_client.get(MEMORY, params={"top": 0}).status_code == 422


def test_the_census_runs_only_when_asked(debug_client, monkeypatch):
    calls = []
    real_get_objects = memory_report.gc.get_objects

    def _spy(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            calls.append("event loop")
        except RuntimeError:
            calls.append("worker thread")
        return real_get_objects(*args, **kwargs)

    monkeypatch.setattr(memory_report.gc, "get_objects", _spy)

    assert debug_client.get(MEMORY).json()["census"] is None
    assert calls == []

    census = debug_client.get(MEMORY, params={"census": 1}).json()["census"]
    assert calls == ["worker thread"]
    counts = {row["type"]: row["count"] for row in census}
    assert counts["dict"] > 0
    assert any(name.startswith("pathlib.") for name in counts)
    assert [row["count"] for row in census] == sorted(counts.values(), reverse=True)
    assert all(set(row) == {"type", "count"} for row in census)


def test_the_timer_of_an_old_start_does_not_stop_a_new_trace(debug_client, caplog):
    """The generation check: an old timer that fires after a new start (it
    waited for the lock, or its cancel came too late) changes nothing."""
    caplog.set_level(logging.INFO, logger="jacked.api.memory_report")
    debug_client.post(TRACE)
    old_generation = memory_report._generation
    debug_client.post(TRACE)

    memory_report._stop_at_limit(old_generation)

    assert tracemalloc.is_tracing()
    assert not [r for r in caplog.records if "stopped by itself" in r.getMessage()]
    memory_report._stop_at_limit(memory_report._generation)
    assert not tracemalloc.is_tracing()


def test_a_trace_that_another_owner_started_is_never_stopped(debug_client, caplog):
    caplog.set_level(logging.INFO, logger="jacked.api.memory_report")
    tracemalloc.start(3)
    try:
        started = debug_client.post(TRACE).json()
        assert started["active"] is True
        assert started["owner"] == "other"
        assert started["frames"] == 3
        # The timer never stops this trace, so it shows no stop time.
        assert started["stops_at"] is None
        assert started["started_at"] is not None

        assert debug_client.delete(TRACE).json() == {
            "stopped": False,
            "held_by_another_owner": True,
        }
        assert tracemalloc.is_tracing()

        debug_client.post(TRACE)
        memory_report._stop_at_limit(memory_report._generation)
        assert tracemalloc.is_tracing()
        assert debug_client.get(MEMORY).json()["tracing"]["started_at"] is None
        assert not [r for r in caplog.records if "stopped by itself" in r.getMessage()]
        assert [r for r in caplog.records if "another owner started it" in r.getMessage()]
    finally:
        tracemalloc.stop()


def test_a_missing_smaps_rollup_keeps_the_resident_value(tmp_path):
    status = tmp_path / "status"
    status.write_bytes(b"Name:\tjacked\nVmRSS:\t  4096 kB\n")

    resident, private, error = memory_report._linux_memory(
        str(status), str(tmp_path / "no-smaps_rollup")
    )

    assert (resident, private, error) == (4096 * 1024, None, "FileNotFoundError")


def test_tracing_stops_by_itself_at_the_limit_and_logs_it(debug_client, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="jacked.api.memory_report")

    monkeypatch.setattr(memory_report, "TRACE_LIMIT_SECONDS", 0.2)
    assert debug_client.post(TRACE).json()["active"] is True
    deadline = time.monotonic() + 10
    while tracemalloc.is_tracing() and time.monotonic() < deadline:
        time.sleep(0.05)

    assert not tracemalloc.is_tracing()
    stops = [r for r in caplog.records if "stopped by itself" in r.getMessage()]
    assert len(stops) == 1
    assert stops[0].levelno == logging.WARNING
    tracing = debug_client.get(MEMORY).json()["tracing"]
    assert tracing["active"] is False
    assert tracing["started_at"] is None


def test_a_paused_loop_runs_no_tick_until_resumed(debug_client, monkeypatch, caplog):
    from jacked.api import main

    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    ticks: list[float] = []

    async def _sync_provider_slots():
        ticks.append(time.monotonic())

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
            with suppress(asyncio.CancelledError):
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


def test_a_pause_ends_when_the_wall_clock_passes_its_limit(debug_client, two_clocks):
    """Machine sleep or a forward step: the monotonic clock does not move
    (macOS and Linux do not count sleep), the wall clock does."""
    monotonic, wall = two_clocks
    answer = debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5").json()
    assert answer["resumes_at"] == _iso(T0 + 300)

    wall.now = T0 + 300
    assert not loop_switches.is_paused("logs_watch")
    assert monotonic.now == 500.0


def test_a_backward_wall_step_does_not_make_a_pause_longer(debug_client, two_clocks):
    monotonic, wall = two_clocks
    debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5")

    wall.now = T0 - 86400  # NTP or a manual change: one day back.
    monotonic.now = 500.0 + 300
    assert not loop_switches.is_paused("logs_watch")


def test_a_pause_lasts_until_one_of_its_deadlines(debug_client, two_clocks):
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


def test_tasks_says_that_the_poll_loop_is_paused(debug_client, fake_clock):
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


def test_a_second_pause_sets_a_new_limit(debug_client, fake_clock, caplog):
    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    first = debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=5").json()
    fake_clock.now += 60
    second = debug_client.post("/api/admin/debug/loops/logs_watch/pause?minutes=60").json()

    assert (first["changed"], second["changed"]) == (True, False)
    assert first["resumes_at"] == _iso(T0 + 5 * 60)
    assert second["resumes_at"] == _iso(T0 + 60 + 60 * 60)
    assert [r.levelno for r in _pause_lines(caplog)] == [logging.WARNING, logging.WARNING]


def test_the_default_pause_is_30_minutes(debug_client, fake_clock):
    answer = debug_client.post("/api/admin/debug/loops/heal_sweep/pause").json()

    assert answer["resumes_at"] == _iso(T0 + 30 * 60)
    assert answer["paused_loops"] == [{"loop": "heal_sweep", "resumes_at": _iso(T0 + 1800)}]


@pytest.mark.parametrize("minutes", ["0", "-5", "1441", "100000"])
def test_pause_minutes_outside_the_range_is_a_422_that_names_it(debug_client, minutes):
    response = debug_client.post(f"/api/admin/debug/loops/heal_sweep/pause?minutes={minutes}")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "PAUSE_MINUTES_OUT_OF_RANGE"
    assert error["message"] == "Give a pause from 1 to 1440 minutes."
    assert loop_switches.paused() == []


def test_pause_minutes_that_is_not_a_number_is_a_422(debug_client):
    response = debug_client.post("/api/admin/debug/loops/heal_sweep/pause?minutes=soon")

    assert response.status_code == 422
    assert loop_switches.paused() == []


@pytest.mark.parametrize("minutes", [1, 1440])
def test_pause_minutes_at_each_end_of_the_range_is_accepted(debug_client, fake_clock, minutes):
    answer = debug_client.post(f"/api/admin/debug/loops/heal_sweep/pause?minutes={minutes}")

    assert answer.status_code == 200, answer.text
    assert answer.json()["resumes_at"] == _iso(T0 + minutes * 60)


def test_a_pause_ends_by_itself_at_its_limit(debug_client, fake_clock, caplog):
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


def test_a_paused_loop_ticks_again_at_its_limit(debug_client, fake_clock, monkeypatch):
    """The limit comes from the injected clock, not from a wait."""
    from jacked.api import main

    ticks: list[float] = []

    async def _sync_provider_slots():
        ticks.append(fake_clock.now)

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
            assert ticks, "the loop did not tick at the end of its pause"
            assert set(ticks) == {T0 + 60}
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(_scenario())


def test_only_a_pause_with_a_risk_says_so(debug_client, fake_clock, caplog):
    caplog.set_level(logging.INFO, logger="jacked.api.loop_switches")
    debug_client.post("/api/admin/debug/loops/token_refresh/pause")
    debug_client.post("/api/admin/debug/loops/logs_watch/pause")

    token, logs = _pause_lines(caplog)
    assert token.levelno == logging.WARNING
    assert "Tokens can expire while this loop is paused." in token.getMessage()
    assert "Tokens" not in logs.getMessage()


def test_an_unknown_loop_name_is_a_404_that_lists_the_names(debug_client):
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


# --- The memory read does not grow the process that it measures --------------


def test_the_windows_memory_read_defines_no_type_per_call():
    """A Structure class built in the function body, with ctypes.POINTER of
    it, stays in ctypes._pointer_type_cache for good: about 7 KB per call."""
    tree = ast.parse(Path(memory_report.__file__).read_text(encoding="utf-8"))
    function = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_windows_memory"
    )
    assert not [node for node in ast.walk(function) if isinstance(node, ast.ClassDef)]
    calls = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
    }
    assert not calls & {"WinDLL", "POINTER"}, "build the library and the pointer type once"


@pytest.mark.skipif(sys.platform != "win32", reason="GetProcessMemoryInfo exists only on Windows")
def test_repeated_windows_memory_reads_add_no_pointer_type():
    import ctypes

    memory_report.process_memory()
    cache = getattr(ctypes, "_pointer_type_cache", None)
    before = len(cache) if cache is not None else None
    for _ in range(50):
        assert memory_report.process_memory()["error"] is None
    assert (len(cache) if cache is not None else None) == before
