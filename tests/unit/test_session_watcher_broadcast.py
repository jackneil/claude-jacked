"""The session watcher sends sessions_changed only for a visible change.

The loop reads PRAGMA data_version on its own connection. That value moves
only when another connection writes, so each loop test uses a temporary
database file and does its writes through a second connection (the
Database writer or a raw sqlite3 connection). An in-memory database makes
the loop return at once.
"""

import asyncio
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jacked.api import session_diff, watchers
from jacked.web import session_states_sql
from jacked.web.database import Database


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "watch.db"))
    yield database
    database.close()


def _ago(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _session(db, session_id, account_id=1, *, idle_minutes=1.0, **fields):
    db.record_session_account(
        session_id, account_id=account_id, email=f"a{account_id}@x.test",
        detection_method="session_start", repo_path="/repo", **fields,
    )
    seen = _ago(idle_minutes)
    with db._writer() as conn:
        conn.execute(
            "UPDATE session_accounts SET detected_at = ?, last_activity_at = ? "
            "WHERE session_id = ?",
            (seen, seen, session_id),
        )


def _drive(db, actions, idle_cycles=3, *, quiet_first_cycle=True):
    """Run the loop: one quiet cycle, each action in its own cycle, then idle.

    The loop seeds before its first sleep. With ``quiet_first_cycle`` False,
    the first action runs inside the first sleep, between the seed and the
    first tick. Each action runs in a worker thread (the Database refuses
    the event loop). The return value is the list of broadcast calls.
    """
    registry = MagicMock()
    registry.client_count = 1
    registry.broadcast = AsyncMock()
    app = SimpleNamespace(state=SimpleNamespace(db=db, ws_registry=registry))
    script = ([None] if quiet_first_cycle else []) + list(actions)
    script += [None] * idle_cycles
    real_sleep = asyncio.sleep
    # A fake wall clock: each cycle is 3 s, so a timer-based broadcast
    # (the removed 60 s force) would show up in these tests.
    clock = {"now": 1_800_000_000.0}

    async def _sleep(_seconds):
        if not script:
            raise asyncio.CancelledError
        clock["now"] += 3.0
        action = script.pop(0)
        if action is not None:
            await asyncio.to_thread(action)
        await real_sleep(0)

    with (
        patch.object(watchers.asyncio, "sleep", _sleep),
        patch.object(time, "time", lambda: clock["now"]),
    ):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(watchers.session_accounts_watch_loop(app, interval=0))
    return registry.broadcast.await_args_list


def _sessions_changed(calls):
    return [c for c in calls if c.args and c.args[0] == "sessions_changed"]


# ---------------------------------------------------------------------------
# The loop, with a real database file
# ---------------------------------------------------------------------------


def test_an_unchanged_set_of_sessions_broadcasts_nothing_for_an_hour(db, tmp_path):
    _session(db, "sess-idle")
    side = sqlite3.connect(str(tmp_path / "watch.db"))
    side.execute("CREATE TABLE IF NOT EXISTS unrelated (n INTEGER)")
    side.commit()

    def unrelated_write():
        conn = sqlite3.connect(str(tmp_path / "watch.db"))
        try:
            conn.execute("INSERT INTO unrelated VALUES (1)")
            conn.commit()
        finally:
            conn.close()

    # An hour of 3 s cycles: a write to another table every minute moves
    # data_version, and the set of sessions stays the same.
    actions = [unrelated_write if i % 20 == 0 else None for i in range(1200)]
    try:
        calls = _drive(db, actions)
    finally:
        side.close()
    assert _sessions_changed(calls) == []


def test_a_new_session_broadcasts_once(db):
    _session(db, "sess-old")
    calls = _drive(db, [lambda: _session(db, "sess-new")])
    assert len(_sessions_changed(calls)) == 1


def test_an_ended_session_broadcasts_once(db):
    _session(db, "sess-end")
    calls = _drive(db, [lambda: db.end_session_account("sess-end")])
    assert len(_sessions_changed(calls)) == 1


def test_a_heartbeat_inside_an_active_session_broadcasts_nothing(db):
    _session(db, "sess-live", idle_minutes=1)
    calls = _drive(db, [lambda: db.heartbeat_session("sess-live")])
    assert _sessions_changed(calls) == []


def test_a_heartbeat_after_six_idle_minutes_broadcasts_once(db):
    _session(db, "sess-back", idle_minutes=6)
    calls = _drive(db, [lambda: db.heartbeat_session("sess-back")])
    assert len(_sessions_changed(calls)) == 1


def test_a_reassigned_session_broadcasts_once(db):
    a = db.create_account("a@x.test", "tok-a", 9999999999)
    b = db.create_account("b@x.test", "tok-b", 9999999999)
    _session(db, "sess-move", account_id=a["id"])
    calls = _drive(
        db, [lambda: db.reassign_sessions(a["id"], b["id"], _ago(60 * 24))]
    )
    assert len(_sessions_changed(calls)) == 1


def test_an_observation_state_change_broadcasts_once(db):
    _session(db, "sess-global", credential_scope="global",
             observation_state="observed")
    calls = _drive(db, [db.mark_global_sessions_pending])
    assert len(_sessions_changed(calls)) == 1


def test_an_account_switch_inside_one_session_broadcasts_once(db):
    _session(db, "sess-switch", account_id=1)

    def switch():
        db.record_session_account(
            "sess-switch", account_id=2, email="a2@x.test",
            detection_method="resolver_observation", repo_path="/repo",
        )

    calls = _drive(db, [switch])
    assert len(_sessions_changed(calls)) == 1


@pytest.mark.parametrize(
    "column, value", [("evidence", "launch_binding"), ("credential_scope", "scoped")]
)
def test_an_evidence_or_scope_write_broadcasts_once(db, tmp_path, column, value):
    _session(db, "sess-ev", evidence="unknown", credential_scope="global",
             observation_state="observed")

    def write():
        # The hook's own shape: activity time, observation time and the
        # evidence column change in one UPDATE on its own connection.
        conn = sqlite3.connect(str(tmp_path / "watch.db"))
        try:
            conn.execute(
                f"UPDATE session_accounts SET last_activity_at = ?, "
                f"observed_at = ?, {column} = ? WHERE session_id = ?",
                (_ago(0), _ago(0), value, "sess-ev"),
            )
            conn.commit()
        finally:
            conn.close()

    calls = _drive(db, [write])
    assert len(_sessions_changed(calls)) == 1


def test_the_loop_sees_a_write_from_a_second_connection(db, tmp_path):
    _session(db, "sess-a")
    now = _ago(0)

    def raw_insert():
        conn = sqlite3.connect(str(tmp_path / "watch.db"))
        try:
            conn.execute(
                "INSERT INTO session_accounts (session_id, account_id, email, "
                "detected_at, last_activity_at, repo_path) VALUES (?, ?, ?, ?, ?, ?)",
                ("sess-raw", 1, "a1@x.test", now, now, "/repo"),
            )
            conn.commit()
        finally:
            conn.close()

    calls = _drive(db, [raw_insert])
    assert len(_sessions_changed(calls)) == 1


def test_the_loop_retries_a_failed_read_on_the_next_cycle(db, monkeypatch):
    """A read error does not lose the change: data_version stays unread."""
    _session(db, "sess-old")
    real = db.get_active_session_states
    fails = {"left": 1}

    def flaky(*args, **kwargs):
        if fails["left"] and len(real(*args, **kwargs)) > 1:
            fails["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "get_active_session_states", flaky)
    calls = _drive(db, [lambda: _session(db, "sess-new")])
    assert fails["left"] == 0
    assert len(_sessions_changed(calls)) == 1


def test_the_sweeper_sends_no_direct_broadcast(db, monkeypatch):
    """The sweeper's writes reach the page through the watcher's diff."""
    _session(db, "sess-gone", idle_minutes=90, pid=4242)
    monkeypatch.setattr(watchers, "session_processes_running", lambda s: [False])
    registry = MagicMock()
    registry.client_count = 1
    registry.broadcast = AsyncMock()
    app = SimpleNamespace(state=SimpleNamespace(db=db, ws_registry=registry))
    sleeps = []

    async def _sleep(_seconds):
        sleeps.append(_seconds)
        if len(sleeps) > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(watchers.asyncio, "sleep", _sleep)
    asyncio.run(watchers.process_alive_sweeper_loop(app, interval=0))
    assert db.get_active_session_states(480) == []
    registry.broadcast.assert_not_awaited()


# ---------------------------------------------------------------------------
# The pure diff
# ---------------------------------------------------------------------------


def _row(**values):
    row = {
        "session_id": "s1", "account_id": 1, "email": "a@x.test",
        "detected_at": "2026-11-26T10:00:00+00:00",
        "last_activity_at": "2026-11-26T10:00:00+00:00",
        "observed_at": "2026-11-26T10:00:00+00:00",
        "observation_state": "observed", "evidence": "launch_binding",
    }
    row.update(values)
    return row


def test_the_hash_ignores_only_the_event_time_columns():
    base = session_diff.snapshot([_row()])
    later = session_diff.snapshot([_row(
        last_activity_at="2026-11-26T10:03:00+00:00",
        observed_at="2026-11-26T10:03:00+00:00",
    )])
    assert base["s1"][0] == later["s1"][0]
    for column, value in [
        ("account_id", 2), ("email", "b@x.test"),
        ("detected_at", "2026-11-26T10:01:00+00:00"),
        ("observation_state", "pending"), ("evidence", "unknown"),
        ("repo_path", "/other"),
    ]:
        assert session_diff.snapshot([_row(**{column: value})])["s1"][0] != base["s1"][0]


def test_the_activity_time_falls_back_to_detected_at():
    snap = session_diff.snapshot([_row(last_activity_at=None)])
    assert snap["s1"][1] == "2026-11-26T10:00:00+00:00"


@pytest.mark.parametrize(
    "later, expected",
    [
        ("2026-11-26T10:04:59+00:00", False),
        ("2026-11-26T10:05:00+00:00", True),
        ("2026-11-26T10:06:00+00:00", True),
    ],
)
def test_a_resurrection_is_a_gap_of_at_least_the_floor(later, expected):
    before = session_diff.snapshot([_row()])
    after = session_diff.snapshot([_row(last_activity_at=later)])
    assert session_diff.changed(before, after) is expected


def test_entry_and_exit_are_changes():
    one = session_diff.snapshot([_row()])
    assert session_diff.changed({}, one) is True
    assert session_diff.changed(one, {}) is True
    assert session_diff.changed(one, dict(one)) is False


def test_an_unreadable_activity_time_that_moves_is_a_change():
    before = session_diff.snapshot([_row(last_activity_at="garbage")])
    after = session_diff.snapshot([_row(last_activity_at="2026-11-26T10:01:00+00:00")])
    assert session_diff.changed(before, after) is True


def test_a_naive_activity_time_reads_as_utc():
    before = session_diff.snapshot([_row(last_activity_at="2026-11-26T10:00:00")])
    after = session_diff.snapshot([_row(last_activity_at="2026-11-26T10:06:00+00:00")])
    assert session_diff.changed(before, after) is True


def test_the_sweeper_bump_of_an_idle_live_session_broadcasts_once(db):
    """The hourly bump moves the activity time by an hour: a resurrection."""
    _session(db, "sess-quiet", idle_minutes=61)
    calls = _drive(db, [db.bump_all_stale_sessions])
    assert len(_sessions_changed(calls)) == 1


# ---------------------------------------------------------------------------
# Fix round 1
# ---------------------------------------------------------------------------


def test_a_write_between_start_and_the_first_tick_broadcasts_once(db):
    """The seed read runs before the first sleep, so the write is a change."""
    _session(db, "sess-old")
    calls = _drive(db, [lambda: _session(db, "sess-new")], quiet_first_cycle=False)
    assert len(_sessions_changed(calls)) == 1


def test_close_dead_sessions_reaches_the_page_as_one_broadcast(db):
    """The sweeper closes all dead sessions in one write: one message."""
    _session(db, "sess-dead-1", idle_minutes=5 * 60)
    _session(db, "sess-dead-2", idle_minutes=5 * 60 + 1)
    _session(db, "sess-live", idle_minutes=1)
    calls = _drive(db, [db.close_dead_sessions])
    assert len(_sessions_changed(calls)) == 1
    open_ids = {row["session_id"] for row in db.get_active_session_states(480)}
    assert open_ids == {"sess-live"}


def test_a_repeated_error_logs_one_warning_until_a_cycle_succeeds(
    db, monkeypatch, caplog
):
    """Each error type warns once, then logs at DEBUG until a cycle succeeds."""
    _session(db, "sess-old")
    real = db.get_active_session_states
    # Call 1 is the seed. Calls 1-3 and 5 fail with one type, call 4 with
    # another, call 6 succeeds (the seed). The write then makes call 7 fail
    # again (a new warning after the success) and call 8 succeed.
    plan = iter([RuntimeError, RuntimeError, RuntimeError, ValueError,
                 RuntimeError, None, RuntimeError, None])

    def flaky(*args, **kwargs):
        error = next(plan, None)
        if error is not None:
            raise error("boom")
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "get_active_session_states", flaky)
    caplog.set_level(logging.DEBUG, logger=watchers.logger.name)
    actions = [None] * 5 + [lambda: _session(db, "sess-new")]
    calls = _drive(db, actions, quiet_first_cycle=False)

    warnings = [
        r.getMessage() for r in caplog.records
        if r.name == watchers.logger.name and r.levelno == logging.WARNING
    ]
    assert warnings == [
        "Session watcher error: boom",
        "Session watcher error: boom",
        "Session watcher error: boom",
    ]
    repeated = [
        r for r in caplog.records
        if r.name == watchers.logger.name and r.levelno == logging.DEBUG
        and "repeated" in r.getMessage()
    ]
    assert len(repeated) == 3
    # The seed failed, so the read that seeds sends once; the write sends once.
    assert len(_sessions_changed(calls)) == 2


def test_a_failed_seed_read_cannot_hide_a_change(db, monkeypatch):
    """The seed read fails, a change lands, the next read seeds and sends once."""
    _session(db, "sess-old")
    real = db.get_active_session_states
    fails = {"left": 1}

    def flaky(*args, **kwargs):
        if fails["left"]:
            fails["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "get_active_session_states", flaky)
    calls = _drive(db, [lambda: _session(db, "sess-new")], quiet_first_cycle=False)
    assert fails["left"] == 0
    assert len(_sessions_changed(calls)) == 1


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
