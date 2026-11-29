"""Background watcher loops for the jacked dashboard.

These async loops poll SQLite tables for changes and broadcast
notifications through the WebSocket registry.
"""

import asyncio
import logging
import sqlite3
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jacked.api import dashboard_digest, session_diff
from jacked.api.loop_switches import next_tick
from jacked.api.websocket import WebSocketRegistry
from jacked.session_ancestry import session_processes_running, tracked_pid
from jacked.web.database import MAX_SESSION_STALENESS_MINUTES


async def _in_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """``asyncio.to_thread``, but a cancel waits for the thread to end before it goes up.

    No one can stop a thread. A cancelled loop closes its connection at once,
    and the lifespan closes the database after the drain, so a read that still
    runs would use a closed connection: sqlite3 then crashes the process
    (Ubuntu CI, 2026-11-29). The wait is as long as the one read.
    """
    future = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        await asyncio.wait({future})
        if not future.cancelled():
            future.exception()  # the cancel is the answer; this marks an error of the read as read
        raise


logger = logging.getLogger(__name__)


# A failure that goes on for this many cycles in a row logs one WARNING:
# about 30 s at the default 3 s cycle. A held lock or a busy writer can fail
# a few cycles; 30 s with no update to an open page is a fault that a
# person sees, and the push watchers are the only source of updates for it.
WATCH_WARN_AFTER_FAILURES = 10


@dataclass(frozen=True)
class _WatchSpec:
    """What one database watcher reads, compares and sends.

    ``read(conn)`` runs in a worker thread and returns the current state.
    ``diff(previous, current)`` returns the ``(event, payload)`` pairs of a
    change. ``seed_events`` go out once when a failed seed read is followed
    by a good one, because a change can land before it.
    """

    name: str
    source: str
    read: Callable[[sqlite3.Connection], Any]
    diff: Callable[[Any, Any], list[tuple[str, dict | None]]]
    seed_events: tuple[tuple[str, dict | None], ...]
    tick: Callable[[], Awaitable[bool]]  # waits one interval: next_tick with the loop_switches name


def _error_kind(error: BaseException) -> str:
    """The type of an error, and its SQLite code: never its text, which can
    hold row values (emails, repo paths, tokens).

    >>> _error_kind(ValueError("a@example.test"))
    'ValueError'
    >>> err = sqlite3.OperationalError("x")
    >>> err.sqlite_errorname = "SQLITE_BUSY"
    >>> _error_kind(err)
    'OperationalError (SQLITE_BUSY)'
    """
    code = getattr(error, "sqlite_errorname", None)
    return f"{type(error).__name__} ({code})" if isinstance(code, str) else type(error).__name__


class _WatchLog:
    """The log rule of a watcher: one helper, so the two loops cannot drift.

    Each failed cycle logs at DEBUG. A new error type that is not a database
    error warns at once, one time. A run of WATCH_WARN_AFTER_FAILURES failed
    cycles warns once, and the next good cycle logs at INFO. Each line gives
    the error type only (``_error_kind``).
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.failures = 0
        self.warned_run = False
        self.warned_kinds: set[type] = set()

    def failed(self, error: Exception) -> None:
        self.failures += 1
        kind = _error_kind(error)
        if not isinstance(error, sqlite3.Error) and type(error) not in self.warned_kinds:
            self.warned_kinds.add(type(error))
            logger.warning("%s error: %s", self.name, kind)
        else:
            logger.debug("%s error: %s", self.name, kind)
        if self.failures >= WATCH_WARN_AFTER_FAILURES and not self.warned_run:
            self.warned_run = True
            logger.warning(
                "%s failed %d cycles in a row: %s; the page gets no update until it reads again",
                self.name, self.failures, kind,
            )

    def succeeded(self) -> None:
        if self.warned_run:
            logger.info("%s reads again after %d failed cycles", self.name, self.failures)
        self.failures = 0
        self.warned_run = False
        self.warned_kinds.clear()


async def _watch_database(app, db_obj, spec: _WatchSpec) -> None:
    """Run one database watcher: the seed, retry and log rule of both loops.

    PRAGMA data_version (scoped to the watcher's own connection) tells it
    cheaply that another connection wrote to the database. After each such
    write, a worker thread reads the state (``spec.read``). The first read
    seeds the comparison and sends nothing, so a change in the first
    interval after start is a change from the seed and sends. Each later
    read is compared with the state that the watcher last sent (or the
    seed), not with the last read: a read that sends nothing keeps that
    base, so small steps add up until ``spec.diff`` sees a change. The
    data_version mark moves only after a read succeeds, so a read that fails
    (for example ``database is locked``) is done again on the next cycle and
    the change is not lost. When the seed read fails, the read that seeds
    later sends ``spec.seed_events`` once. ``_WatchLog`` owns the log rule.
    """
    db_path = getattr(db_obj, "db_path", None)
    if not db_path or not Path(db_path).exists():
        return
    # Single raw connection: PRAGMA data_version is connection-scoped.
    conn = sqlite3.connect(db_path, timeout=2.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout = 5000")

    def _data_version() -> int:
        return conn.execute("PRAGMA data_version").fetchone()[0]

    def _read() -> tuple[int, Any]:
        return _data_version(), spec.read(conn)

    state = {"version": None, "previous": None, "seeded": False, "seed_failed": False}
    log = _WatchLog(spec.name)

    async def _cycle() -> None:
        if state["seeded"] and await _in_thread(_data_version) == state["version"]:
            return
        version, current = await _in_thread(_read)
        state["version"] = version
        if not state["seeded"]:
            events = list(spec.seed_events) if state["seed_failed"] else []
            state["seeded"], state["seed_failed"] = True, False
            state["previous"] = current
        else:
            events = spec.diff(state["previous"], current)
            # The base of the comparison is the state that was last sent. A
            # read that sends nothing keeps it, so small steps add up.
            if events:
                state["previous"] = current
        registry: WebSocketRegistry = getattr(app.state, "ws_registry", None)
        if not events or not registry or registry.client_count == 0:
            return
        for event, payload in events:
            await registry.broadcast(event, payload, source=spec.source)
        logger.debug(
            "%s: notified %d client(s)",
            ", ".join(name for name, _ in events), registry.client_count,
        )

    async def _guarded_cycle() -> None:
        try:
            await _cycle()
        except Exception as e:  # each cycle is retried; _WatchLog logs it
            state["seed_failed"] = state["seed_failed"] or not state["seeded"]
            log.failed(e)
        else:
            log.succeeded()

    try:
        await _guarded_cycle()
        while await spec.tick():
            await _guarded_cycle()
    finally:
        try:
            conn.close()
        except Exception:
            pass


async def session_accounts_watch_loop(app, interval: int = 3):
    """Send ``sessions_changed`` for each visible change to the open sessions.

    After each write to the database (``_watch_database``), a worker thread
    reads ``get_active_session_states`` with the longest staleness window.
    ``jacked.api.session_diff`` compares the read with the state that the
    loop last broadcast. The loop broadcasts only when a session enters or
    leaves the set, when a column that the page can show changes, or when
    the activity time of a session is the floor (5 min) or more past the
    value of the last broadcast.

    The loop has no timer broadcast. A heartbeat within the floor of the last
    broadcast sends nothing; the heartbeat that passes it sends once, so the
    "ago" age and the order on the page lag by less than the floor. The page
    removes a session that passes its own staleness setting at that time,
    with no message from the server.

    The seed, retry and log rules are those of ``_watch_database``: when the
    seed read fails, the read that seeds later broadcasts once.

    >>> # Verified in tests/unit/test_session_watcher_broadcast.py
    """
    db_obj = getattr(app.state, "db", None)
    if db_obj is None:
        return

    def _read(_conn) -> session_diff.Snapshot:
        return session_diff.snapshot(db_obj.get_active_session_states(MAX_SESSION_STALENESS_MINUTES))

    def _diff(previous, current) -> list[tuple[str, dict | None]]:
        return [("sessions_changed", None)] if session_diff.changed(previous, current) else []

    spec = _WatchSpec(
        name="Session watcher", source="session_watcher", read=_read, diff=_diff,
        seed_events=(("sessions_changed", None),),
        tick=lambda: next_tick("session_accounts_watch", interval),
    )
    await _watch_database(app, db_obj, spec)


async def logs_watch_loop(app, interval: int = 3):
    """Watch hook_executions and version_checks for changes.

    Same PRAGMA data_version pattern as session_accounts_watch_loop.
    Broadcasts 'logs_changed' with payload.tables listing which table(s) changed.

    >>> # Verified via integration test
    """
    db_obj = getattr(app.state, "db", None)
    if db_obj is None:
        return
    db_path = getattr(db_obj, "db_path", None)
    if not db_path or not Path(db_path).exists():
        return

    conn = sqlite3.connect(db_path, timeout=2.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout = 5000")

    last_data_version: int | None = None
    last_max_ids: dict[str, int | None] = {
        "hook_executions": None,
        "version_checks": None,
    }

    def _get_max_id(table: str) -> int | None:
        row = conn.execute(f"SELECT MAX(id) FROM {table}").fetchone()
        return row[0] if row else None

    # Seed initial values
    try:
        last_data_version = conn.execute("PRAGMA data_version").fetchone()[0]
        for table in last_max_ids:
            last_max_ids[table] = _get_max_id(table)
    except sqlite3.Error:
        pass

    try:
        while await next_tick("logs_watch", interval):
            try:
                dv = await _in_thread(
                    lambda: conn.execute("PRAGMA data_version").fetchone()[0]
                )
                if dv == last_data_version:
                    continue
                last_data_version = dv

                changed_tables = []
                for table in last_max_ids:
                    cur_max = await _in_thread(lambda t=table: _get_max_id(t))
                    if cur_max != last_max_ids[table]:
                        changed_tables.append(table)
                        last_max_ids[table] = cur_max

                if not changed_tables:
                    continue

                registry: WebSocketRegistry = getattr(app.state, "ws_registry", None)
                if registry and registry.client_count > 0:
                    await registry.broadcast(
                        "logs_changed",
                        payload={"tables": changed_tables},
                        source="logs_watcher",
                    )
                    logger.debug(
                        "Log tables changed (%s) — notified %d client(s)",
                        ", ".join(changed_tables),
                        registry.client_count,
                    )
            except sqlite3.Error as e:
                logger.debug("Logs watcher DB error: %s", e)
                continue
            except Exception as e:
                logger.warning("Logs watcher error: %s", e)
                continue
    finally:
        try:
            conn.close()
        except Exception:
            pass


async def accounts_watch_loop(app, interval: int = 3):
    """Send the accounts, swap log and decision log events for each real change.

    The writers of these tables are the API routes, the CLI and other
    jacked processes, so the loop watches the database file and not one
    write path (``_watch_database``). After each write by another
    connection, a worker thread reads three digests from
    ``jacked.api.dashboard_digest``:

    * ``accounts_changed``: the account rows
      (``Database.list_accounts(include_inactive=True)``, the rows that
      ``GET /api/auth/accounts`` converts), without the stamp columns,
      changed outside the usage columns (``account_changes``).
    * ``accounts_usage_changed``: only the usage columns of some accounts
      changed. Its payload is ``{"account_ids": [...]}`` and nothing else;
      the page refetches the accounts and patches those cards in place.
    * ``swap_log_changed``: ``SWAP_LOG_DIGEST_SQL``.
    * ``decision_log_entry``: ``SWAP_DECISION_DIGEST_SQL``, the decision
      rows that a credential switch writes. Those writers send no message.
      The auto-swap tick sends ``decision_log_entry`` for its own rows, with
      a payload; the event from this loop has no payload.

    data_version moves on a write to any table, so the loop compares each
    digest with that of the previous read, and sends an event only when its
    own digest changed. The events carry no value (the usage event carries
    only account ids): each page refetches.

    The seed, retry and log rules are those of ``_watch_database``. When
    the seed read fails, the read that seeds later sends
    ``accounts_changed``, ``swap_log_changed`` and ``decision_log_entry``
    once, because a change can land before it.

    >>> # Verified in tests/unit/test_dashboard_push_events.py
    """
    db_obj = getattr(app.state, "db", None)
    if db_obj is None:
        return

    def _read(conn: sqlite3.Connection) -> dict[str, object]:
        accounts = db_obj.list_accounts(include_inactive=True)
        swaps = conn.execute(dashboard_digest.SWAP_LOG_DIGEST_SQL).fetchall()
        decisions = conn.execute(dashboard_digest.SWAP_DECISION_DIGEST_SQL).fetchall()
        return {
            "accounts": dashboard_digest.accounts_snapshot(accounts),
            "swap_log_changed": dashboard_digest.rows_digest(swaps),
            "decision_log_entry": dashboard_digest.rows_digest(decisions),
        }

    def _diff(previous, current) -> list[tuple[str, dict | None]]:
        events: list[tuple[str, dict | None]] = []
        rebuild, usage_ids = dashboard_digest.account_changes(previous["accounts"], current["accounts"])
        if rebuild:
            events.append(("accounts_changed", None))
        elif usage_ids:
            events.append(("accounts_usage_changed", {"account_ids": usage_ids}))
        for name in ("swap_log_changed", "decision_log_entry"):
            if current[name] != previous[name]:
                events.append((name, None))
        return events

    spec = _WatchSpec(
        name="Accounts watcher", source="accounts_watcher", read=_read, diff=_diff,
        seed_events=(("accounts_changed", None), ("swap_log_changed", None), ("decision_log_entry", None)),
        tick=lambda: next_tick("accounts_watch", interval),
    )
    await _watch_database(app, db_obj, spec)


def _any_claude_process_alive() -> bool:
    """Check if any Claude Code process is running.

    Uses ``pgrep -x claude`` for exact process name matching.
    Returns False on any error (fail-safe — never incorrectly closes sessions).

    >>> # Can't reliably doctest process detection
    """
    # macOS/Linux only — returns False (fail-safe) on Windows
    try:
        result = subprocess.run(
            ["pgrep", "-x", "claude"],
            capture_output=True, timeout=5,
        )
        return result.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


async def process_alive_sweeper_loop(app, interval: int = 60):
    """Close sessions whose Claude process has exited.

    For sessions with a PID: one batched check (``session_processes_running``,
    the verdict the credential holder set uses too). A session whose process
    is alive and is still the process that wrote its row gets a heartbeat. A
    session whose process ended, or whose PID a newer process reuses (its
    process token differs), is closed. An unknown answer (for example a row
    with no token whose process reads as started after the row, which a
    wall-clock step can cause) leaves the row alone (never a false close).
    For sessions without a usable PID (none, 0 or 1): fall back to the old
    "any claude running?" heuristic.

    The sweeper sends no WebSocket message itself. Its writes go through the
    Database connection, so ``session_accounts_watch_loop`` sees them and
    applies its one rule. A closed session leaves the set and broadcasts
    once. The bump of an idle live session (once each hour, when the session
    passes the 60 minute staleness window) still broadcasts once: it moves
    the activity time forward by an hour, which is a resurrection.

    >>> # Verified via integration test
    """
    db_obj = getattr(app.state, "db", None)
    if db_obj is None:
        return

    try:
        while await next_tick("process_alive_sweeper", interval):
            try:
                stale = await _in_thread(db_obj.get_stale_open_sessions)
                if not stale:
                    continue

                # Split into PID-tracked and non-PID sessions
                pid_sessions = [s for s in stale if tracked_pid(s) is not None]
                no_pid_sessions = [s for s in stale if tracked_pid(s) is None]

                # PID-tracked: one batched liveness + identity check.
                running = await _in_thread(
                    session_processes_running, pid_sessions
                )
                for sess, state in zip(pid_sessions, running):
                    if state is None:
                        continue
                    if state:
                        await _in_thread(
                            db_obj.heartbeat_session, sess["session_id"]
                        )
                    else:
                        await _in_thread(
                            db_obj.end_session_account, sess["session_id"]
                        )
                        logger.info(
                            "Sweeper: closed session %s (PID %s ended or reused)",
                            sess["session_id"][-8:],
                            sess["pid"],
                        )

                # Non-PID: old heuristic fallback
                if no_pid_sessions:
                    alive = await _in_thread(_any_claude_process_alive)
                    if alive:
                        await _in_thread(db_obj.bump_all_stale_sessions)
                    else:
                        await _in_thread(db_obj.close_dead_sessions)

            except Exception as e:
                logger.warning("Process sweeper error: %s", e)
                continue
    except asyncio.CancelledError:
        pass
