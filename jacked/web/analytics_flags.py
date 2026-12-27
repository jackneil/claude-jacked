"""The anomaly flags of the analytics DB.

:class:`FlagStore` is the flags half of
:class:`jacked.web.analytics_db.AnalyticsDB`, which owns the connections, the
write lock and the schema.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

#: Flag types that no detector raises now. A row that an older version left
#: open is resolved when the DB opens, so it cannot stay on the dashboard.
RETIRED_FLAG_TYPES = ("subagent_explosion",)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_retired_flags(conn: sqlite3.Connection) -> None:
    """Resolve each open flag of a retired type. No row is deleted."""
    marks = ",".join("?" for _ in RETIRED_FLAG_TYPES)
    conn.execute(
        "UPDATE flags SET resolved_at = ? "
        f"WHERE resolved_at IS NULL AND flag_type IN ({marks})",
        (_now_iso(), *RETIRED_FLAG_TYPES),
    )


class FlagStore:
    """Flag reads and writes, for a class that gives ``_reader`` and ``_writer``."""

    def upsert_flag(self, flag_type: str, severity: str,
                    session_id: str | None, project_hash: str | None,
                    message: str, detail: str | None = None) -> int:
        """Open the flag of a session and type, and return its row ID.

        The newest row of the pair is used again, open or resolved, and a new
        row is inserted only when the pair has none. ``created_at`` becomes
        the present time, because the dashboard shows it as the time that the
        problem occurred. The table has no unique index: versions up to
        0.124.2 inserted a row each time, and those rows stay as they are.
        So the write transaction opens before the lookup: two processes can
        overlap during an upgrade, and the write lock of this class does not
        reach across processes.

        >>> from jacked.web.analytics_db import AnalyticsDB
        >>> db = AnalyticsDB(":memory:")
        >>> first = db.upsert_flag("cost_outlier", "warning", "s1", "p1", "3x")
        >>> db.resolve_flag(first)
        >>> db.upsert_flag("cost_outlier", "critical", "s1", "p1", "6x") == first
        True
        >>> [(flag["severity"], flag["message"]) for flag in db.get_active_flags()]
        [('critical', '6x')]
        >>> db.close()
        """
        with self._writer() as conn:
            conn.execute("BEGIN IMMEDIATE")
            newest = conn.execute(
                "SELECT id FROM flags WHERE session_id IS ? AND flag_type = ? "
                "ORDER BY id DESC LIMIT 1",
                (session_id, flag_type),
            ).fetchone()
            if newest is None:
                return conn.execute(
                    "INSERT INTO flags (created_at, flag_type, severity, session_id, "
                    " project_hash, message, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (_now_iso(), flag_type, severity, session_id, project_hash, message, detail),
                ).lastrowid
            conn.execute(
                "UPDATE flags SET created_at = ?, severity = ?, project_hash = ?, "
                " message = ?, detail = ?, resolved_at = NULL WHERE id = ?",
                (_now_iso(), severity, project_hash, message, detail, newest["id"]),
            )
            return newest["id"]

    def get_active_flags(self) -> list[dict]:
        """WHERE resolved_at IS NULL."""
        with self._reader() as conn:
            rows = conn.execute(
                "SELECT * FROM flags WHERE resolved_at IS NULL ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def resolve_flag(self, flag_id: int) -> None:
        """UPDATE resolved_at for a single flag."""
        with self._writer() as conn:
            conn.execute(
                "UPDATE flags SET resolved_at = ? WHERE id = ?",
                (_now_iso(), flag_id),
            )

    def resolve_flags_for_session(self, session_id: str) -> None:
        """Bulk resolve all flags for a session."""
        with self._writer() as conn:
            conn.execute(
                "UPDATE flags SET resolved_at = ? WHERE session_id = ? AND resolved_at IS NULL",
                (_now_iso(), session_id),
            )
