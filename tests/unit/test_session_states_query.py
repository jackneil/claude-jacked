"""The session states query reads only the open sessions and gives the old rows.

ACTIVE_SESSION_STATES_SQL (jacked/web/session_states_sql.py) finds the first
span of each session over the open sessions only. These tests compare its
rows with the old query, which grouped the whole table, and read the query
plan: the first span uses its index and does not scan the table. The
session watcher tests are in test_session_watcher_broadcast.py.
"""

import re
from datetime import datetime, timedelta, timezone

import pytest

from jacked.web import session_states_sql
from jacked.web.database import Database
from tests.unit.test_session_watcher_broadcast import _session


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "watch.db"))
    yield database
    database.close()


# The query before fix round 1: first_span grouped the whole table. It is
# kept here as the reference for the result of the current query.
_FIRST_SPAN_OVER_ALL_HISTORY = """           FROM session_accounts GROUP BY session_id"""
_FIRST_SPAN_OVER_OPEN_SESSIONS = """           FROM session_accounts
           WHERE session_id IN (
               SELECT session_id FROM ranked_open WHERE rn = 1
           )
           GROUP BY session_id"""


def _old_states_sql():
    sql = session_states_sql.ACTIVE_SESSION_STATES_SQL
    assert sql.count(_FIRST_SPAN_OVER_OPEN_SESSIONS) == 1
    return sql.replace(_FIRST_SPAN_OVER_OPEN_SESSIONS, _FIRST_SPAN_OVER_ALL_HISTORY)


def _history_db(db):
    a = db.create_account("a@x.test", "tok-a", 9999999999)
    b = db.create_account("b@x.test", "tok-b", 9999999999)
    # Closed history: sessions that ended, some with several spans.
    for n in range(40):
        _session(db, f"sess-closed-{n}", account_id=a["id"], idle_minutes=30 + n)
        if n % 3 == 0:
            db.record_session_account(
                f"sess-closed-{n}", account_id=b["id"], email="b@x.test",
                detection_method="resolver_observation", repo_path="/repo",
            )
        db.end_session_account(f"sess-closed-{n}")
    # Open sessions with several spans each: the first span is account a,
    # the latest is account b.
    for n in range(5):
        sid = f"sess-open-{n}"
        _session(db, sid, account_id=a["id"], idle_minutes=10 + n)
        for _ in range(n + 1):
            db.record_session_account(
                sid, account_id=b["id"], email="b@x.test",
                detection_method="resolver_observation", repo_path="/repo",
            )
            db.record_session_account(
                sid, account_id=a["id"], email="a@x.test",
                detection_method="resolver_observation", repo_path="/repo",
            )
        db.record_session_account(
            sid, account_id=b["id"], email="b@x.test",
            detection_method="resolver_observation", repo_path="/repo",
        )
    _session(db, "sess-open-single", account_id=a["id"], idle_minutes=2)
    with db._reader() as conn:
        spans = conn.execute(
            "SELECT COUNT(*) FROM session_accounts WHERE session_id = 'sess-open-4'"
        ).fetchone()[0]
        closed = conn.execute(
            "SELECT COUNT(*) FROM session_accounts WHERE ended_at IS NOT NULL"
        ).fetchone()[0]
    assert spans > 5 and closed > 40
    return a, b


def test_the_states_query_returns_the_rows_of_the_old_query(db):
    a, b = _history_db(db)
    current = db.get_active_session_states(480)
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=480)).isoformat()
    with db._reader() as conn:
        reference = [dict(r) for r in conn.execute(_old_states_sql(), (cutoff,))]
    # Tied activity times (a coarse clock) can order differently between
    # the two plans, so compare the rows by session ID and check the order
    # on its own.
    def by_id(rows):
        return sorted(rows, key=lambda r: r["session_id"])

    assert by_id(current) == by_id(reference)
    times = [r["last_activity_at"] for r in current]
    assert times == sorted(times, reverse=True)
    assert {r["session_id"] for r in current} == (
        {f"sess-open-{n}" for n in range(5)} | {"sess-open-single"}
    )
    for row in current:
        if row["session_id"] != "sess-open-single":
            assert row["account_id"] == b["id"]
            assert row["started_account_id"] == a["id"]


# A plan row that reads all of session_accounts, under its name or the
# alias "s" that the query gives it. Old SQLite builds write "SCAN TABLE".
_FULL_SCAN = re.compile(r"^SCAN (TABLE )?(session_accounts|s)\b")
_FIRST_SPAN_ROOT = re.compile(r"^(MATERIALIZE|CO-ROUTINE) (first|first_span)\b")


def _first_span_plan(conn, sql, cutoff):
    """Return the plan rows of the first_span part (all rows if none is named)."""
    rows = list(conn.execute("EXPLAIN QUERY PLAN " + sql, (cutoff,)))
    roots = {r[0] for r in rows if _FIRST_SPAN_ROOT.match(r[3])}
    if not roots:
        return [r[3] for r in rows]
    part = set(roots)
    for node, parent, _unused, _detail in rows:
        if parent in part:
            part.add(node)
    return [r[3] for r in rows if r[0] in part]


def test_the_first_span_reads_only_open_sessions_through_its_index(db):
    _history_db(db)
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=480)).isoformat()
    with db._reader() as conn:
        new_plan = _first_span_plan(
            conn, session_states_sql.ACTIVE_SESSION_STATES_SQL, cutoff
        )
        old_plan = _first_span_plan(conn, _old_states_sql(), cutoff)
    # The reference query scans the whole table, so the check can fail.
    assert any(_FULL_SCAN.match(detail) for detail in old_plan), old_plan
    assert not any(_FULL_SCAN.match(detail) for detail in new_plan), new_plan
