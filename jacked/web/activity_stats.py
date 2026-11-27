"""Window statistics of agent invocations, hook executions and lessons.

The analytics routes ``/agents``, ``/hooks`` and ``/lessons`` show these
statistics. Each function counts every row of its window in SQL: a ``WHERE``
on the window, ``GROUP BY`` for the breakdowns, and ``COUNT``/``SUM`` for
the totals. There is no row limit. A total that comes from part of the
window is wrong with no sign of the error, so do not add a limit here.

The rules are the same as the rules of the Python code that came before
(it read only the newest 10,000 rows):

- A row is in the window when its ``timestamp`` text is at or after the
  cutoff text.
- A breakdown is in order of count, largest first. When two counts are
  equal, the entry whose newest row is newer comes first, then the name.
- An average is the sum divided by the count of the rows that have a
  duration, rounded to one decimal place.
- The totals are the sums of the breakdown rows. One query gives both, so
  they come from one snapshot and always agree. A second query could see a
  row that the first did not.
- A hook execution is a success when its ``success`` value is true in
  Python: not NULL, not zero, not empty.

Each function takes a ``Database`` and reads it with its read connection,
which refuses to run on the event loop. Call these functions from a plain
``def`` route or from ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import math
from typing import Any

# Python truth of a stored value, in SQL. ``success`` is BOOLEAN, so it is
# 1, 0 or NULL in practice, but a value of another type keeps its Python
# meaning: text is true when not empty, a number when not zero.
_SUCCESS = """CASE typeof(success)
    WHEN 'null' THEN 0
    WHEN 'text' THEN success <> ''
    WHEN 'blob' THEN length(success) > 0
    ELSE success <> 0
END"""

# The name of a hook execution: its hook_name, or its hook_type when the
# name is NULL or empty.
_HOOK_NAME = "COALESCE(NULLIF(hook_name, ''), hook_type)"


def _total_average(sums: list[float | None], count: int) -> float | None:
    """Return the average of all rows from the per-group sums and the row count.

    ``math.fsum`` adds the group sums with no rounding error between them.

    >>> _total_average([10.0, None, 0.5], 3)
    3.5
    """
    return _average(math.fsum(part for part in sums if part is not None), count)


def _average(total: float | None, count: int) -> float | None:
    """Return ``total / count`` rounded to one place, or None for no rows.

    >>> _average(25.0, 2), _average(None, 0)
    (12.5, None)
    """
    return round(total / count, 1) if count else None


def agent_stats(db: Any, cutoff: str) -> dict:
    """Return the fields of ``AgentStats`` for every invocation at or after ``cutoff``.

    >>> from jacked.web.database import Database
    >>> db = Database(":memory:")
    >>> _ = db.record_agent_invocation("a", timestamp="2026-01-02", duration_ms=10.0)
    >>> _ = db.record_agent_invocation("a", timestamp="2026-01-03")
    >>> _ = db.record_agent_invocation("b", timestamp="2025-12-31")
    >>> agent_stats(db, "2026-01-01")["agent_breakdown"]
    [{'agent': 'a', 'count': 2, 'avg_duration_ms': 10.0}]
    """
    with db._reader() as conn:
        groups = conn.execute(
            "SELECT agent_name, COUNT(*), COUNT(duration_ms), SUM(duration_ms) "
            "FROM agent_invocations WHERE timestamp >= ? GROUP BY agent_name "
            "ORDER BY COUNT(*) DESC, MAX(timestamp) DESC, agent_name",
            (cutoff,),
        ).fetchall()
    breakdown = []
    for name, count, group_timed, group_sum in groups:
        entry: dict = {"agent": name, "count": count}
        if group_timed:
            entry["avg_duration_ms"] = _average(group_sum, group_timed)
        breakdown.append(entry)
    return {
        "total_spawns": sum(row[1] for row in groups),
        "unique_agents": len(groups),
        "agent_breakdown": breakdown,
        "avg_duration_ms": _total_average([row[3] for row in groups], sum(row[2] for row in groups)),
    }


def hook_stats(db: Any, cutoff: str) -> dict:
    """Return the fields of ``HookStats`` for every execution at or after ``cutoff``.

    >>> from jacked.web.database import Database
    >>> db = Database(":memory:")
    >>> _ = db.record_hook_execution("Stop", timestamp="2026-01-02", success=True)
    >>> _ = db.record_hook_execution("Stop", timestamp="2026-01-03", success=False)
    >>> stats = hook_stats(db, "2026-01-01")
    >>> stats["success_rate"], stats["hook_breakdown"]
    (50.0, [{'hook': 'Stop', 'count': 2, 'success_rate': 50.0}])
    """
    with db._reader() as conn:
        groups = conn.execute(
            f"SELECT {_HOOK_NAME} AS hook, COUNT(*), SUM({_SUCCESS}), "
            "COUNT(duration_ms), SUM(duration_ms) "
            "FROM hook_executions WHERE timestamp >= ? GROUP BY hook "
            "ORDER BY COUNT(*) DESC, MAX(timestamp) DESC, hook",
            (cutoff,),
        ).fetchall()
    breakdown = []
    for name, count, group_successes, group_timed, group_sum in groups:
        entry: dict = {
            "hook": name,
            "count": count,
            "success_rate": round(group_successes / count * 100, 1),
        }
        if group_timed:
            entry["avg_duration_ms"] = _average(group_sum, group_timed)
        breakdown.append(entry)
    total = sum(row[1] for row in groups)
    successes = sum(row[2] for row in groups)
    rate = (successes / total * 100) if total > 0 else 0.0
    return {
        "total_executions": total,
        "success_rate": round(rate, 1),
        "hook_breakdown": breakdown,
        "avg_duration_ms": _total_average([row[4] for row in groups], sum(row[3] for row in groups)),
    }


def lesson_stats(db: Any) -> dict:
    """Return the fields of ``LessonStats`` for every lesson.

    The status counts are SQL. The tag counts read the ``tags`` column of
    every row in order of ``updated_at``, newest first, and parse it with
    ``json.loads``, with the rules that the route had before. SQLite's JSON
    functions parse more than ``json.loads`` does, and an older SQLite can
    be built without them. ``top_tags`` holds the ten most used tags. When
    two counts are equal, the tag that a newer lesson holds comes first.

    >>> from jacked.web.database import Database
    >>> db = Database(":memory:")
    >>> _ = db.record_lesson("x", tags='["a", "b"]')
    >>> _ = db.record_lesson("y", status="graduated", tags='["b"]')
    >>> stats = lesson_stats(db)
    >>> stats["total"], stats["graduated"], stats["top_tags"][0]
    (2, 1, {'tag': 'b', 'count': 2})
    """
    tag_counts: dict = {}
    with db._reader() as conn:
        total, active, graduated, archived = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(status = 'learning'), 0), "
            "COALESCE(SUM(status = 'graduated'), 0), "
            "COALESCE(SUM(status = 'archived'), 0) FROM lessons"
        ).fetchone()
        for (tags_raw,) in conn.execute(
            "SELECT tags FROM lessons WHERE tags IS NOT NULL "
            "ORDER BY updated_at DESC, id DESC"
        ):
            if not isinstance(tags_raw, str):
                continue
            try:
                for tag in json.loads(tags_raw):
                    tag_counts[tag] = tag_counts.get(tag, 0) + 1
            except (json.JSONDecodeError, TypeError):
                pass
    top_tags = sorted(
        ({"tag": tag, "count": count} for tag, count in tag_counts.items()),
        key=lambda entry: entry["count"],
        reverse=True,
    )[:10]
    return {
        "total": total,
        "active": active,
        "graduated": graduated,
        "archived": archived,
        "top_tags": top_tags,
    }
