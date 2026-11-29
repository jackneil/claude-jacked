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
from pathlib import Path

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

    def stops():
        return [r for r in caplog.records if "stopped by itself" in r.getMessage()]

    # The timer thread stops the trace under the lock and logs after it, so the
    # trace can be off before the line exists (Windows CI, 2026-11-29): wait for both.
    deadline = time.monotonic() + 10
    while (tracemalloc.is_tracing() or not stops()) and time.monotonic() < deadline:
        time.sleep(0.05)

    assert not tracemalloc.is_tracing()
    assert len(stops()) == 1
    assert stops()[0].levelno == logging.WARNING
    tracing = debug_client.get(MEMORY).json()["tracing"]
    assert tracing["active"] is False
    assert tracing["started_at"] is None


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
