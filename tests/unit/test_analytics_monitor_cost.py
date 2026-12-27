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
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jacked.web import analytics_anomalies, analytics_monitor, analytics_paths, analytics_scanner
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


def _message(number: int, minutes_ago: int = 0) -> str:
    """One transcript line that the scanner reads as a message."""
    sent = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return json.dumps({
        "type": "assistant",
        "timestamp": sent.isoformat(),
        "sessionId": "s1",
        "message": {
            "id": f"msg_{number}",
            "model": "claude-opus-5",
            "usage": {"input_tokens": 10, "output_tokens": 10},
        },
    }) + "\n"


def _run_loop(monkeypatch, clock, projects, *, seconds, db=None, has_viewers, each_second=None):
    """Run the live monitor for *seconds* of fake time. Return the time of each tick.

    Each run also checks that no poll is on the event loop thread: a poll reads
    the disk, and a slow disk would then stop every route of the service.
    """
    ticks: list[int] = []
    poll_threads: set[int] = set()
    real_poll, real_sleep = ActiveTranscripts.poll, asyncio.sleep

    def poll(self):
        ticks.append(clock.elapsed)
        poll_threads.add(threading.get_ident())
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
        analytics_db=db or SimpleNamespace(), analytics_scan_done=True, ws_registry=registry,
    ))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(analytics_monitor.live_monitor_loop(app, clock))
    # asyncio.run used this thread for the loop. The loop logs an error that a
    # poll raises and goes on, so the check is here and not in the poll.
    assert threading.get_ident() not in poll_threads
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
    """A file that grew and then became too old between two polls was dropped
    before its new size was read, and its last messages stayed missing. So did
    those of a file that appeared after the last walk before the gap. A clock
    set back by an hour must not stop the walks for that hour."""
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

    clock.now += 5
    _write(first, clock, "v" * 50)
    unseen = _write(tmp_path / "p" / "unseen.jsonl", clock, "n")
    clock.now += 700
    third = _write(tmp_path / "p" / "third.jsonl", clock, "w")
    second.unlink()
    assert sorted(transcripts.poll()) == [(first, 100), (third, 1), (unseen, 1)]
    assert transcripts.poll() == [(third, 1)]

    clock.now -= 3600
    fourth = _write(tmp_path / "p" / "fourth.jsonl", clock, "u")
    assert (fourth, 1) in transcripts.poll()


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


def _finished_session(db, session_id, cost):
    """Five messages from yesterday that cost *cost* together."""
    sent = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.insert_messages([{
        "id": f"{session_id}_{number}", "session_id": session_id, "project_hash": "p",
        "timestamp": sent, "estimated_cost_usd": cost / 5,
    } for number in range(5)])


def test_no_flag_comes_from_a_half_read_history(monkeypatch, tmp_path):
    """A live pass during the initial scan compared an ordinary session with the
    few projects scanned so far, and raised a cost flag. The app state is the one
    after a restart in the same process, where the DB is None: the monitor used
    that None for its whole life."""
    clock = _Clock()
    db = AnalyticsDB(str(tmp_path / "analytics.db"))
    lines = [_message(number, minutes_ago=10 - number) for number in range(6)]
    live = _write(tmp_path / "p" / "s1.jsonl", clock, "".join(lines))
    polls: list[int] = []
    live_passes: list[list[str]] = []
    real_poll, real_detect = ActiveTranscripts.poll, analytics_anomalies.detect_anomalies
    real_sleep = asyncio.sleep

    def poll(self):
        polls.append(1)
        return real_poll(self)

    def detect(db, session_ids=None, baselines=None):
        if session_ids is not None:
            live_passes.append(session_ids)
        return real_detect(db, session_ids=session_ids, baselines=baselines)

    async def until(condition):
        async def wait():
            while not condition():
                await real_sleep(0.001)
        await asyncio.wait_for(wait(), timeout=10)

    async def scan(_data_dirs, db, progress_callback=None):
        _finished_session(db, "cheap", 0.000001)
        await until(lambda: len(db.get_messages_for_session("s1")) == 6)
        ticks = len(polls)
        await until(lambda: len(polls) > ticks)  # the tick that stored them is over
        _finished_session(db, "usual", 1000.0)
        return {"projects": 2, "messages": 10}

    monkeypatch.setattr(asyncio, "sleep", lambda _delay: real_sleep(0))
    monkeypatch.setattr(ActiveTranscripts, "poll", poll)
    monkeypatch.setattr(analytics_paths, "get_claude_data_dirs", lambda: [tmp_path])
    monkeypatch.setattr(analytics_monitor, "_open_analytics_db", lambda: db)
    monkeypatch.setattr(analytics_scanner, "scan_all_projects", scan)
    monkeypatch.setattr(analytics_anomalies, "detect_anomalies", detect)

    async def scenario():
        app = SimpleNamespace(state=SimpleNamespace(analytics_db=None, analytics_scan_done=True))
        monitor = asyncio.create_task(analytics_monitor.live_monitor_loop(app, clock))
        await analytics_monitor.initial_scan_loop(app)
        passes_during_the_scan = list(live_passes)
        _write(live, clock, _message(6))
        await until(lambda: live_passes)  # live passes start when the scan is done
        monitor.cancel()
        with pytest.raises(asyncio.CancelledError):
            await monitor
        return passes_during_the_scan

    assert asyncio.run(scenario()) == []
    assert db.get_active_flags() == []
    db.close()
