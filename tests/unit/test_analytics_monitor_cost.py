"""What the live monitor costs: the walks, the ticks and the 7-day baselines (#418).

The monitor used a third of a core, because each tick listed every project
directory. The other monitor tests check what it finds, and they stay green
when a walk goes back on every tick. These tests run the real loop on a fake
clock, so they need no sleep and assert no wall-clock time.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jacked.web import analytics_anomalies, analytics_monitor, analytics_paths
from jacked.web.analytics_db import AnalyticsDB
from jacked.web.analytics_paths import ActiveTranscripts

PROJECTS = 300


class _Clock:
    """An epoch clock that only a test moves."""

    def __init__(self) -> None:
        self.start = self.now = time.time()

    def __call__(self) -> float:
        return self.now

    @property
    def elapsed(self) -> int:
        return round(self.now - self.start)


def _write(path: Path, clock: _Clock, text: str = "{}\n") -> Path:
    """Append *text* to a transcript, with the fake time as its mtime."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)
    os.utime(path, (clock.now, clock.now))
    return path


def _message(number: int) -> str:
    """One transcript line that the scanner reads as a message."""
    return json.dumps({
        "type": "assistant",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "sessionId": "s1",
        "message": {
            "id": f"msg_{number}",
            "model": "claude-opus-5",
            "usage": {"input_tokens": 10, "output_tokens": 10},
        },
    }) + "\n"


def _run_loop(monkeypatch, clock, projects, *, seconds, db=None, has_viewers, each_second=None):
    """Run the live monitor for *seconds* of fake time. Return the time of each tick."""
    ticks: list[int] = []
    real_poll, real_sleep = ActiveTranscripts.poll, asyncio.sleep

    def poll(self):
        ticks.append(clock.elapsed)
        return real_poll(self)

    async def fake_sleep(delay, *_args):
        clock.now += delay
        if clock.elapsed > seconds:
            raise asyncio.CancelledError
        if each_second:
            each_second(clock.elapsed)
        await real_sleep(0)

    monkeypatch.setattr(ActiveTranscripts, "poll", poll)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(analytics_paths, "get_claude_data_dirs", lambda: [projects])
    registry = SimpleNamespace(has_subscribers=lambda _topic: has_viewers(clock.elapsed))
    app = SimpleNamespace(state=SimpleNamespace(
        analytics_db=db or SimpleNamespace(), ws_registry=registry,
    ))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(analytics_monitor.live_monitor_loop(app, clock))
    return ticks


def test_the_monitor_walks_once_a_minute_and_lists_nothing_between(monkeypatch, tmp_path):
    clock = _Clock()
    for number in range(PROJECTS):
        (tmp_path / f"project-{number}").mkdir()
    for number in range(3):
        _write(tmp_path / f"project-{number}" / "live.jsonl", clock)
    listings: dict[int, int] = {}

    def counted(real):
        def listing(path=".", *args):
            if str(path).startswith(str(tmp_path)):
                listings[clock.elapsed] = listings.get(clock.elapsed, 0) + 1
            return real(path, *args)
        return listing

    # pathlib, glob and os.walk all read a directory through these two.
    monkeypatch.setattr(os, "scandir", counted(os.scandir))
    monkeypatch.setattr(os, "listdir", counted(os.listdir))

    ticks = _run_loop(monkeypatch, clock, tmp_path, seconds=150, has_viewers=lambda _now: True)

    assert ticks == list(range(151))
    assert listings == {0: PROJECTS + 1, 60: PROJECTS + 1, 120: PROJECTS + 1}


def test_the_monitor_ticks_once_a_minute_until_a_dashboard_opens(monkeypatch, tmp_path):
    """A viewer who opens the dashboard must not wait for the end of the minute."""
    ticks = _run_loop(
        monkeypatch, _Clock(), tmp_path, seconds=153, has_viewers=lambda now: now >= 150,
    )
    assert ticks == [0, 60, 120, 150, 151, 152, 153]


def test_the_known_set_reads_growth_between_walks_and_drops_quiet_files(tmp_path):
    clock = _Clock()
    transcripts = ActiveTranscripts([tmp_path], max_age_seconds=600, clock=clock)
    first = _write(tmp_path / "p" / "first.jsonl", clock, "x" * 42)
    assert transcripts.poll() == [(first, 42)]

    clock.now += 30
    _write(first, clock, "y" * 8)
    second = _write(tmp_path / "p" / "second.jsonl", clock, "z")
    assert transcripts.poll() == [(first, 50)]

    clock.now += 30
    assert sorted(transcripts.poll()) == [(first, 50), (second, 1)]

    clock.now += 540
    third = _write(tmp_path / "p" / "third.jsonl", clock, "w")
    second.unlink()
    assert sorted(transcripts.poll()) == [(first, 50), (third, 1)]

    clock.now += 61
    assert transcripts.poll() == [(third, 1)]


def test_the_monitor_reads_the_baselines_once_in_ten_minutes(monkeypatch, tmp_path):
    """Each pass read 7 days of messages, and a live session causes a pass each second."""
    clock = _Clock()
    live = _write(tmp_path / "p" / "s1.jsonl", clock, _message(0))
    db = AnalyticsDB(str(tmp_path / "analytics.db"))
    passes: list[int] = []
    reads: list[int] = []

    def recorded(real, times):
        def call(*args, **kwargs):
            times.append(clock.elapsed)
            return real(*args, **kwargs)
        return call

    for name, times in (("detect_anomalies", passes), ("compute_baselines", reads)):
        monkeypatch.setattr(analytics_anomalies, name, recorded(getattr(analytics_anomalies, name), times))

    _run_loop(
        monkeypatch, clock, tmp_path, seconds=1260, db=db, has_viewers=lambda _now: False,
        each_second=lambda now: _write(live, clock, _message(now)) if now % 60 == 0 else None,
    )

    assert passes == list(range(0, 1261, 60))
    assert reads == [0, 600, 1200]
    db.close()
