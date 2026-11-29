"""The two database watcher loops share one seed, retry and log rule.

session_accounts_watch_loop and accounts_watch_loop go through one helper
(watchers._watch_database). Each failed cycle logs at DEBUG with the error
type only: the text of an error can hold row values (emails, repo paths).
A failure that goes on for WATCH_WARN_AFTER_FAILURES cycles in a row logs
one WARNING, because the push watchers are the only source of updates for
an open page. The next good cycle logs at INFO. A new error type that is
not a database error warns at once, one time.
"""

import inspect
import logging
import sqlite3
import time

import pytest

from jacked.api import watchers
from jacked.web.database import Database
from tests._watcher_driver import drive

SECRET = "row-value-that-must-not-reach-the-log"


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "watch.db"))
    database.create_account(email="a@example.test", access_token="tok-a",
                            expires_at=int(time.time()) + 3600, refresh_token="ref-a")
    yield database
    database.close()


# Each loop with the Database method that its read calls.
LOOPS = {
    "sessions": (watchers.session_accounts_watch_loop, "get_active_session_states", "Session watcher"),
    "accounts": (watchers.accounts_watch_loop, "list_accounts", "Accounts watcher"),
}


def _failing(db, method, plan):
    real = getattr(db, method)

    def flaky(*args, **kwargs):
        error = next(plan, None)
        if error is not None:
            raise error(SECRET)
        return real(*args, **kwargs)

    return flaky


def _records(caplog, level):
    return [r.getMessage() for r in caplog.records if r.name == watchers.logger.name and r.levelno == level]


@pytest.mark.parametrize("which", sorted(LOOPS))
def test_a_database_error_that_goes_on_warns_once_and_the_recovery_logs(which, db, monkeypatch, caplog):
    loop, method, name = LOOPS[which]
    n = watchers.WATCH_WARN_AFTER_FAILURES
    monkeypatch.setattr(db, method, _failing(db, method, iter([sqlite3.OperationalError] * (n + 2))))
    caplog.set_level(logging.DEBUG, logger=watchers.logger.name)
    drive(loop, db, [], idle_cycles=n + 3, quiet_first_cycle=False)
    assert _records(caplog, logging.WARNING) == [
        f"{name} failed {n} cycles in a row: OperationalError; the page gets no update until it reads again"
    ]
    assert _records(caplog, logging.INFO) == [f"{name} reads again after {n + 2} failed cycles"]
    assert SECRET not in caplog.text


@pytest.mark.parametrize("which", sorted(LOOPS))
def test_a_short_run_of_database_errors_logs_no_warning(which, db, monkeypatch, caplog):
    loop, method, _name = LOOPS[which]
    n = watchers.WATCH_WARN_AFTER_FAILURES
    monkeypatch.setattr(db, method, _failing(db, method, iter([sqlite3.OperationalError] * (n - 1))))
    caplog.set_level(logging.DEBUG, logger=watchers.logger.name)
    drive(loop, db, [], idle_cycles=n + 2, quiet_first_cycle=False)
    assert _records(caplog, logging.WARNING) == []
    assert _records(caplog, logging.INFO) == []
    assert len([m for m in _records(caplog, logging.DEBUG) if "OperationalError" in m]) == n - 1


@pytest.mark.parametrize("which", sorted(LOOPS))
def test_another_error_warns_at_once_with_its_type_only(which, db, monkeypatch, caplog):
    loop, method, name = LOOPS[which]
    monkeypatch.setattr(db, method, _failing(db, method, iter([ValueError, ValueError, RuntimeError])))
    caplog.set_level(logging.DEBUG, logger=watchers.logger.name)
    drive(loop, db, [], idle_cycles=4, quiet_first_cycle=False)
    assert _records(caplog, logging.WARNING) == [f"{name} error: ValueError", f"{name} error: RuntimeError"]
    assert SECRET not in caplog.text


@pytest.mark.parametrize("which", sorted(LOOPS))
def test_the_threshold_is_about_thirty_seconds_of_the_default_cycle(which):
    """A held lock or a busy writer can fail a few cycles (busy_timeout is
    5 s). About 30 s with no update is a stale page that a person sees."""
    loop = LOOPS[which][0]
    interval = inspect.signature(loop).parameters["interval"].default
    assert 20 <= interval * watchers.WATCH_WARN_AFTER_FAILURES <= 60


def test_a_cancelled_watcher_waits_for_its_read_before_it_closes_the_connection(tmp_path):
    """A thread cannot be stopped. Shutdown cancels the watcher and then closes
    the database: a read that still ran used a closed connection, and sqlite3
    crashed the process (Ubuntu CI, 2026-11-29). The cancel waits for the read."""
    import asyncio
    import threading
    from types import SimpleNamespace

    db = Database(str(tmp_path / "jacked.db"))
    started, release, results = threading.Event(), threading.Event(), []

    def read(conn):
        started.set()
        release.wait(10)
        results.append(conn.execute("SELECT 1").fetchone()[0])  # fails on a closed connection
        return {}

    async def ticks():
        return True

    spec = watchers._WatchSpec(name="Test watcher", source="test", read=read, diff=lambda a, b: [],
                               seed_events=(), tick=ticks)

    async def main():
        task = asyncio.create_task(watchers._watch_database(SimpleNamespace(state=SimpleNamespace()), db, spec))
        await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0.2)
        waiting = not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        return waiting

    try:
        assert asyncio.run(main()) is True
        assert results == [1]
    finally:
        release.set()
        db.close()
