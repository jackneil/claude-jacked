"""The analytics stats count every row of their window (no row limit).

``/agents``, ``/hooks`` and ``/lessons`` read only the newest 10,000 rows
before this change and filtered the window in Python after that limit. On a
machine with more rows in the window, every total, rate and breakdown was
low, with no sign of the error. ``jacked.web.activity_stats`` counts in SQL.

``reference_*`` below is the route code that came before, with its limit
removed: it reads every row and applies the same Python rules. Each test
seeds more than 10,000 rows in the window, plus rows outside it, and
requires the SQL result to equal the reference exactly.
"""

from __future__ import annotations

import contextlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jacked.api.routes import analytics
from jacked.web import activity_stats
from jacked.web.database import Database

INSIDE = 10_050
OUTSIDE = 700
DAYS = 7


def _cutoff(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _stamp(minutes_ago: float, naive: bool = False) -> str:
    moment = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    if naive:
        # Old rows on real machines have no offset ("2026-02-14T21:46:15.884379").
        return moment.replace(tzinfo=None).isoformat()
    return moment.isoformat()


# --- the route code that came before, with its limit removed ----------------


def _in_window(rows, cutoff):
    return [r for r in rows if (r.get("timestamp") or "") >= cutoff]


def reference_agent_stats(rows: list[dict], cutoff: str) -> dict:
    rows = _in_window(rows, cutoff)
    total = len(rows)
    if total == 0:
        return {"total_spawns": 0, "unique_agents": 0, "agent_breakdown": [],
                "avg_duration_ms": None}
    agent_data: dict = {}
    durations: list = []
    for r in rows:
        name = r.get("agent_name", "unknown")
        if name not in agent_data:
            agent_data[name] = {"agent": name, "count": 0, "durations": []}
        agent_data[name]["count"] += 1
        dur = r.get("duration_ms")
        if dur is not None:
            agent_data[name]["durations"].append(dur)
            durations.append(dur)
    breakdown = []
    for data in sorted(agent_data.values(), key=lambda x: x["count"], reverse=True):
        entry: dict = {"agent": data["agent"], "count": data["count"]}
        if data["durations"]:
            entry["avg_duration_ms"] = round(sum(data["durations"]) / len(data["durations"]), 1)
        breakdown.append(entry)
    avg_dur = round(sum(durations) / len(durations), 1) if durations else None
    return {"total_spawns": total, "unique_agents": len(agent_data),
            "agent_breakdown": breakdown, "avg_duration_ms": avg_dur}


def reference_hook_stats(rows: list[dict], cutoff: str) -> dict:
    rows = _in_window(rows, cutoff)
    total = len(rows)
    if total == 0:
        return {"total_executions": 0, "success_rate": 0.0, "hook_breakdown": [],
                "avg_duration_ms": None}
    hook_data: dict = {}
    successes = 0
    durations: list = []
    for r in rows:
        name = r.get("hook_name") or r.get("hook_type", "unknown")
        if name not in hook_data:
            hook_data[name] = {"hook": name, "count": 0, "success": 0, "durations": []}
        hook_data[name]["count"] += 1
        if r.get("success"):
            hook_data[name]["success"] += 1
            successes += 1
        dur = r.get("duration_ms")
        if dur is not None:
            hook_data[name]["durations"].append(dur)
            durations.append(dur)
    breakdown = []
    for data in sorted(hook_data.values(), key=lambda x: x["count"], reverse=True):
        entry: dict = {
            "hook": data["hook"],
            "count": data["count"],
            "success_rate": round(data["success"] / data["count"] * 100, 1) if data["count"] else 0,
        }
        if data["durations"]:
            entry["avg_duration_ms"] = round(sum(data["durations"]) / len(data["durations"]), 1)
        breakdown.append(entry)
    rate = (successes / total * 100) if total > 0 else 0.0
    avg_dur = round(sum(durations) / len(durations), 1) if durations else None
    return {"total_executions": total, "success_rate": round(rate, 1),
            "hook_breakdown": breakdown, "avg_duration_ms": avg_dur}


def reference_lesson_stats(rows: list[dict]) -> dict:
    total = len(rows)
    if total == 0:
        return {"total": 0, "active": 0, "graduated": 0, "archived": 0, "top_tags": []}
    active = graduated = archived = 0
    tag_counts: dict = {}
    for r in rows:
        st = r.get("status", "learning")
        if st == "learning":
            active += 1
        elif st == "graduated":
            graduated += 1
        elif st == "archived":
            archived += 1
        tags_raw = r.get("tags")
        if isinstance(tags_raw, str):
            try:
                for t in json.loads(tags_raw):
                    tag_counts[t] = tag_counts.get(t, 0) + 1
            except (json.JSONDecodeError, TypeError):
                pass
    top_tags = sorted(
        [{"tag": k, "count": v} for k, v in tag_counts.items()],
        key=lambda x: x["count"], reverse=True,
    )[:10]
    return {"total": total, "active": active, "graduated": graduated,
            "archived": archived, "top_tags": top_tags}


def every_row(db: Database, table: str, order: str) -> list[dict]:
    """All rows in the order of the old query, without its LIMIT."""
    with db._reader() as conn:
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]


# --- seeds --------------------------------------------------------------------


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "jacked.db"))
    yield database
    database.close()


def _seed_agents(db: Database) -> None:
    # Counts are not all different, so the order of equal counts is tested:
    # "tie-alpha-old" and "tie-zeta-new" have equal counts. "tie-zeta-new"
    # has the newer row, so name order and recency order disagree.
    plan = [("planner", 6_000), ("coder", 3_000), ("tie-alpha-old", 525), ("tie-zeta-new", 524)]
    rows = []
    minute = 1.0
    for name, count in plan:
        for i in range(count):
            minute += 0.5
            duration = None if i % 7 == 0 else float(i % 50) + 0.25
            rows.append((name, _stamp(minute, naive=i % 3 == 0), duration))
    # The 525th row of "tie-zeta-new" is the newest row of all.
    rows.append(("tie-zeta-new", _stamp(0.1), 3.5))
    # Outside the window: an agent that has only old rows, and old rows of others.
    for i in range(OUTSIDE):
        rows.append(("old-only" if i % 2 else "planner", _stamp(DAYS * 1440 + 60 + i), 999.0))
    with db._writer() as conn:
        conn.executemany(
            "INSERT INTO agent_invocations (agent_name, timestamp, duration_ms) VALUES (?, ?, ?)",
            rows,
        )


def _seed_hooks(db: Database) -> None:
    rows = []
    successes = [True, False, None, True, 1, 0]
    for i in range(INSIDE):
        # hook_name NULL and "" fall back to hook_type.
        name = ("pre-check", None, "", "post-check", None)[i % 5]
        hook_type = ("PreToolUse", "Stop")[i % 2]
        duration = None if i % 11 == 0 else (i % 97) / 8
        rows.append((hook_type, name, _stamp(1 + i * 0.9, naive=i % 4 == 0),
                     successes[i % len(successes)], duration))
    for i in range(OUTSIDE):
        rows.append(("Ancient", "old-only", _stamp(DAYS * 1440 + 60 + i), True, 5.0))
    with db._writer() as conn:
        conn.executemany(
            "INSERT INTO hook_executions (hook_type, hook_name, timestamp, success, duration_ms) "
            "VALUES (?, ?, ?, ?, ?)",
            rows,
        )


def _seed_lessons(db: Database) -> None:
    statuses = ["learning", "graduated", "archived", None, "other"]
    rows = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(INSIDE + OUTSIDE):
        tags = json.dumps([f"tag-{i % 13}", "é-common"] if i % 4 else [f"tag-{i % 3}"])
        if i % 9 == 0:
            tags = "not json"
        elif i % 10 == 0:
            tags = None
        updated = (base + timedelta(seconds=i)).strftime("%Y-%m-%d %H:%M:%S")
        rows.append((f"lesson {i}", statuses[i % len(statuses)], tags, updated))
    with db._writer() as conn:
        conn.executemany(
            "INSERT INTO lessons (content, status, tags, updated_at) VALUES (?, ?, ?, ?)",
            rows,
        )


# --- tests --------------------------------------------------------------------


def test_agent_stats_count_every_row_of_the_window(db):
    _seed_agents(db)
    cutoff = _cutoff(DAYS)
    rows = every_row(db, "agent_invocations", "timestamp DESC")
    expected = reference_agent_stats(rows, cutoff)
    assert expected["total_spawns"] == INSIDE
    assert activity_stats.agent_stats(db, cutoff) == expected
    names = [entry["agent"] for entry in expected["agent_breakdown"]]
    assert names == ["planner", "coder", "tie-zeta-new", "tie-alpha-old"]
    assert "old-only" not in names


def test_hook_stats_count_every_row_of_the_window(db):
    _seed_hooks(db)
    cutoff = _cutoff(DAYS)
    rows = every_row(db, "hook_executions", "timestamp DESC")
    expected = reference_hook_stats(rows, cutoff)
    assert expected["total_executions"] == INSIDE
    assert activity_stats.hook_stats(db, cutoff) == expected
    hooks = [entry["hook"] for entry in expected["hook_breakdown"]]
    # "pre-check" and "post-check" have equal counts; "pre-check" has the newest row.
    assert hooks[2:] == ["pre-check", "post-check"]
    assert set(hooks) == {"pre-check", "post-check", "PreToolUse", "Stop"}


def test_lesson_stats_count_every_lesson(db):
    _seed_lessons(db)
    rows = every_row(db, "lessons", "updated_at DESC, id DESC")
    expected = reference_lesson_stats(rows)
    assert expected["total"] == INSIDE + OUTSIDE
    assert activity_stats.lesson_stats(db) == expected
    assert expected["top_tags"][0]["tag"] == "é-common"
    assert len(expected["top_tags"]) == 10


class _CountingConnection:
    """A read connection that records each SQL text it runs."""

    def __init__(self, conn, queries):
        self._conn, self._queries = conn, queries

    def execute(self, sql, *args):
        self._queries.append(sql)
        return self._conn.execute(sql, *args)


def test_the_totals_are_the_sums_of_the_breakdown_from_one_query(db, monkeypatch):
    """One SELECT for each stat: the totals and the breakdown share one snapshot."""
    _seed_agents(db)
    _seed_hooks(db)
    queries: list[str] = []
    real_reader = db._reader

    @contextlib.contextmanager
    def counting_reader():
        with real_reader() as conn:
            yield _CountingConnection(conn, queries)

    monkeypatch.setattr(db, "_reader", counting_reader)
    cutoff = _cutoff(DAYS)

    agents = activity_stats.agent_stats(db, cutoff)
    assert len(queries) == 1
    hooks = activity_stats.hook_stats(db, cutoff)
    assert len(queries) == 2

    assert agents["total_spawns"] == sum(e["count"] for e in agents["agent_breakdown"]) == INSIDE
    assert hooks["total_executions"] == sum(e["count"] for e in hooks["hook_breakdown"]) == INSIDE


def test_the_stats_of_an_empty_window_are_the_empty_models(db):
    cutoff = _cutoff(DAYS)
    assert analytics.AgentStats(**activity_stats.agent_stats(db, cutoff)) == analytics.AgentStats()
    assert analytics.HookStats(**activity_stats.hook_stats(db, cutoff)) == analytics.HookStats()
    assert analytics.LessonStats(**activity_stats.lesson_stats(db)) == analytics.LessonStats()


def test_the_routes_send_the_stats_of_every_row(db):
    _seed_agents(db)
    _seed_hooks(db)
    _seed_lessons(db)
    app = FastAPI()
    app.state.db = db
    app.include_router(analytics.router, prefix="/api/analytics")
    with TestClient(app) as client:
        agents = client.get(f"/api/analytics/agents?days={DAYS}").json()
        hooks = client.get(f"/api/analytics/hooks?days={DAYS}").json()
        lessons = client.get("/api/analytics/lessons").json()
    assert agents["total_spawns"] == sum(e["count"] for e in agents["agent_breakdown"]) == INSIDE
    assert hooks["total_executions"] == INSIDE
    assert sum(e["count"] for e in hooks["hook_breakdown"]) == INSIDE
    assert lessons["total"] == INSIDE + OUTSIDE
