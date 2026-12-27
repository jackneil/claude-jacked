"""The projects that jacked recorded from its own session activity.

Two tables record a project path for each event: ``command_usage`` and
``hook_executions``. ``session_accounts`` records the folder of each session.
A writer can keep a path with back slashes (Windows), so each query here
changes a back slash to a forward slash before it compares or groups paths.
``Database`` calls these functions with a read connection.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable, Optional

# The tables that record a project path for each event.
ACTIVITY_TABLES = ("command_usage", "hook_executions")

_SUMMARY_SQL = """
SELECT
    repo_path,
    SUM(cmd_total) as commands_run,
    SUM(hook_total) as hook_executions,
    MAX(last_ts) as last_activity,
    MIN(first_ts) as first_seen,
    unique_sessions
FROM (
    SELECT REPLACE(repo_path, char(92), '/') as repo_path,
           COUNT(*) as cmd_total, 0 as hook_total,
           MAX(timestamp) as last_ts,
           MIN(timestamp) as first_ts,
           COUNT(DISTINCT session_id) as unique_sessions
    FROM command_usage
    WHERE repo_path IS NOT NULL AND repo_path != ''
    GROUP BY REPLACE(repo_path, char(92), '/')

    UNION ALL

    SELECT REPLACE(repo_path, char(92), '/') as repo_path,
           0 as cmd_total, COUNT(*) as hook_total,
           MAX(timestamp) as last_ts,
           MIN(timestamp) as first_ts,
           COUNT(DISTINCT session_id) as unique_sessions
    FROM hook_executions
    WHERE repo_path IS NOT NULL AND repo_path != ''
    GROUP BY REPLACE(repo_path, char(92), '/')
)
GROUP BY repo_path
ORDER BY last_activity DESC
LIMIT ?
"""


def activity_summary(conn: sqlite3.Connection, limit: int) -> list[dict]:
    """Return the per-project activity rows, the most recent project first."""
    return [dict(row) for row in conn.execute(_SUMMARY_SQL, (limit,)).fetchall()]


_PATHS_SQL = " UNION ".join(
    f"SELECT REPLACE(repo_path, char(92), '/') AS repo_path FROM {table} "
    "WHERE repo_path IS NOT NULL AND repo_path != ''"
    for table in ACTIVITY_TABLES
) + " ORDER BY repo_path"


def recorded_paths(conn: sqlite3.Connection) -> list[str]:
    """Return every recorded project path once, with forward slashes, in path order.

    There is no limit and no age rule: each project that a table records is
    in the list. ``UNION`` removes the duplicates.

    >>> conn = sqlite3.connect(":memory:")
    >>> for table in ACTIVITY_TABLES:
    ...     _ = conn.execute(f"CREATE TABLE {table} (repo_path TEXT)")
    >>> _ = conn.execute("INSERT INTO hook_executions VALUES ('C:\\\\w\\\\r'), ('/b'), (''), (NULL)")
    >>> _ = conn.execute("INSERT INTO command_usage VALUES ('/b'), ('C:/w/r'), ('/a')")
    >>> recorded_paths(conn)
    ['/a', '/b', 'C:/w/r']
    """
    return [row[0] for row in conn.execute(_PATHS_SQL).fetchall()]


def list_recorded_projects(db) -> list[str]:
    """Return :func:`recorded_paths` from ``db`` (a ``Database``) with a read connection."""
    with db._reader() as conn:
        return recorded_paths(conn)


# A space sorts before "T", so the times are compared in one form: the writers
# give isoformat(), and SQLite's datetime('now') has a space. MAX() of two
# values is NULL when one is NULL, and last_activity_at can be.
_SESSIONS_SQL = """
SELECT REPLACE(repo_path, char(92), '/') AS repo_path,
       MAX(MAX(REPLACE(COALESCE(last_activity_at, ''), ' ', 'T'),
               REPLACE(detected_at, ' ', 'T'))) AS last_activity
FROM session_accounts
WHERE repo_path IS NOT NULL AND repo_path != ''
GROUP BY REPLACE(repo_path, char(92), '/')
ORDER BY last_activity DESC
LIMIT ?
"""


def session_projects(db, limit: int) -> list[dict]:
    """Return the folders of the recorded sessions, the most recent one first.

    ``db`` is a ``Database``. Each row has ``repo_path`` (with forward
    slashes) and ``last_activity``, the newest time that any session there has.

    >>> from contextlib import nullcontext
    >>> from types import SimpleNamespace
    >>> conn = sqlite3.connect(":memory:")
    >>> conn.row_factory = sqlite3.Row
    >>> _ = conn.execute(
    ...     "CREATE TABLE session_accounts (repo_path TEXT, detected_at TEXT, last_activity_at TEXT)")
    >>> _ = conn.executemany("INSERT INTO session_accounts VALUES (?, ?, ?)", [
    ...     ("C:\\\\w\\\\r", "2026-11-03T08:00:00+00:00", "2026-11-03T09:00:00+00:00"),
    ...     ("C:/w/r", "2026-11-03 11:00:00", None),
    ...     ("/b", "2026-11-03T10:00:00+00:00", None),
    ...     ("", "2026-11-03T12:00:00+00:00", None), (None, "2026-11-03T12:00:00+00:00", None)])
    >>> for row in session_projects(SimpleNamespace(_reader=lambda: nullcontext(conn)), 10):
    ...     print(row["repo_path"], row["last_activity"])
    C:/w/r 2026-11-03T11:00:00
    /b 2026-11-03T10:00:00+00:00
    """
    with db._reader() as conn:
        return [dict(row) for row in conn.execute(_SESSIONS_SQL, (limit,)).fetchall()]


def recorded_project(conn: sqlite3.Connection, candidates: Iterable[str]) -> Optional[str]:
    """Return the recorded path that is equal to one of ``candidates``.

    The comparison is exact and case-sensitive, after each back slash in the
    recorded path and in each candidate changes to a forward slash. The
    return value is the recorded path with forward slashes, the same text
    that ``activity_summary`` gives.
    ``None`` means that no table records any of the candidates. The age of the
    activity has no effect.

    Each query first uses the ``repo_path`` index for an exact match. Only when
    that finds nothing does it compare the slash-changed text of each row, for
    a path that a writer kept with back slashes.

    >>> conn = sqlite3.connect(":memory:")
    >>> for table in ACTIVITY_TABLES:
    ...     _ = conn.execute(f"CREATE TABLE {table} (repo_path TEXT)")
    >>> _ = conn.execute("INSERT INTO hook_executions VALUES ('C:\\\\work\\\\repo')")
    >>> recorded_project(conn, ["C:/work/repo"])
    'C:/work/repo'
    >>> recorded_project(conn, ["c:/work/repo", "C:/work"]) is None
    True
    """
    forward = (c.replace("\\", "/") for c in candidates if isinstance(c, str) and c)
    wanted = list(dict.fromkeys(forward))
    if not wanted:
        return None
    marks = ", ".join("?" for _ in wanted)
    for table in ACTIVITY_TABLES:
        # The table names come from ACTIVITY_TABLES, never from a request.
        exact = conn.execute(
            f"SELECT repo_path FROM {table} WHERE repo_path IN ({marks}) LIMIT 1",
            wanted,
        ).fetchone()
        if exact is not None:
            return exact[0]
    for table in ACTIVITY_TABLES:
        found = conn.execute(
            f"SELECT REPLACE(repo_path, char(92), '/') FROM {table} "
            f"WHERE instr(repo_path, char(92)) > 0 "
            f"AND REPLACE(repo_path, char(92), '/') IN ({marks}) LIMIT 1",
            wanted,
        ).fetchone()
        if found is not None:
            return found[0]
    return None
