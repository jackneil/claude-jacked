"""Background watcher loops for the jacked dashboard.

These async loops poll SQLite tables for changes and broadcast
notifications through the WebSocket registry.
"""

import asyncio
import logging
import sqlite3
import subprocess
from pathlib import Path

from jacked.api import dashboard_digest, session_diff
from jacked.api.websocket import WebSocketRegistry
from jacked.session_ancestry import session_processes_running, tracked_pid
from jacked.web.database import MAX_SESSION_STALENESS_MINUTES

logger = logging.getLogger(__name__)


async def session_accounts_watch_loop(app, interval: int = 3):
    """Send ``sessions_changed`` for each visible change to the open sessions.

    PRAGMA data_version (scoped to this loop's own connection) tells the loop
    cheaply that another connection wrote to the database. After each such
    write, a worker thread reads ``get_active_session_states`` with the
    longest staleness window. ``jacked.api.session_diff`` compares the read
    with the previous one. The loop broadcasts only when a session enters or
    leaves the set, when a column that the page can show changes, or when an
    idle session becomes active again (a resurrection).

    The loop has no timer broadcast. A heartbeat inside an active session
    sends nothing. The page removes a session that passes its own staleness
    setting at that time, with no message from the server.

    The loop reads the open sessions once before its first sleep. That read
    seeds the comparison and sends nothing, so a change in the first
    interval after start is a change from the seed and broadcasts. The loop
    moves its data_version mark only after a read succeeds, so a read that
    fails (for example ``database is locked``) is done again on the next
    cycle and the change is not lost. When the seed read fails, the read
    that seeds later also broadcasts once, because a change can land before
    it.

    A ``sqlite3`` error logs at DEBUG. Another error logs at WARNING the
    first time that its type occurs, then at DEBUG until a cycle succeeds,
    so an error that repeats does not log a warning every cycle.

    >>> # Verified in tests/unit/test_session_watcher_broadcast.py
    """
    db_obj = getattr(app.state, "db", None)
    if db_obj is None:
        return
    db_path = getattr(db_obj, "db_path", None)
    if not db_path or not Path(db_path).exists():
        return

    # Single raw connection: PRAGMA data_version is connection-scoped
    conn = sqlite3.connect(db_path, timeout=2.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout = 5000")

    def _data_version() -> int:
        return conn.execute("PRAGMA data_version").fetchone()[0]

    def _read_states() -> list[dict]:
        return db_obj.get_active_session_states(MAX_SESSION_STALENESS_MINUTES)

    last_data_version: int | None = None
    previous: session_diff.Snapshot | None = None
    warned_kinds: set[type] = set()
    # True after a seed read fails: a change can land before the next read,
    # so the read that seeds then broadcasts once.
    seed_failed = False

    async def _cycle() -> None:
        nonlocal last_data_version, previous, seed_failed
        dv = await asyncio.to_thread(_data_version)
        if previous is not None and dv == last_data_version:
            return
        current = session_diff.snapshot(await asyncio.to_thread(_read_states))
        last_data_version = dv
        if previous is None:
            previous = current
            if not seed_failed:
                return
            seed_failed = False
            is_change = True
        else:
            is_change = session_diff.changed(previous, current)
            previous = current
        if not is_change:
            return

        registry: WebSocketRegistry = getattr(app.state, "ws_registry", None)
        if registry and registry.client_count > 0:
            await registry.broadcast("sessions_changed", source="session_watcher")
            logger.debug(
                "Open sessions changed: notified %d client(s)",
                registry.client_count,
            )

    async def _guarded_cycle() -> None:
        nonlocal seed_failed
        try:
            await _cycle()
        except sqlite3.Error as e:
            seed_failed = seed_failed or previous is None
            logger.debug("Session watcher DB error: %s", e)
        except Exception as e:
            seed_failed = seed_failed or previous is None
            kind = type(e)
            if kind in warned_kinds:
                logger.debug("Session watcher error (repeated): %s", e)
            else:
                warned_kinds.add(kind)
                logger.warning("Session watcher error: %s", e)
        else:
            warned_kinds.clear()

    try:
        await _guarded_cycle()
        while True:
            await asyncio.sleep(interval)
            await _guarded_cycle()
    finally:
        try:
            conn.close()
        except Exception:
            pass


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
        while True:
            await asyncio.sleep(interval)
            try:
                dv = await asyncio.to_thread(
                    lambda: conn.execute("PRAGMA data_version").fetchone()[0]
                )
                if dv == last_data_version:
                    continue
                last_data_version = dv

                changed_tables = []
                for table in last_max_ids:
                    cur_max = await asyncio.to_thread(lambda t=table: _get_max_id(t))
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
    write path. PRAGMA data_version (scoped to this loop's own connection,
    as in ``logs_watch_loop``) tells the loop that another connection
    wrote. After each such write, a worker thread reads three digests from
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

    The seed, retry and failed-seed rules are those of
    ``session_accounts_watch_loop``. The first read seeds the digests and
    sends nothing. The data_version mark moves only after a read succeeds,
    so a failed read is done again on the next cycle. When the seed read
    fails, the read that seeds later sends ``accounts_changed``,
    ``swap_log_changed`` and ``decision_log_entry`` once, because a
    change can land before it.

    >>> # Verified in tests/unit/test_dashboard_push_events.py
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

    def _data_version() -> int:
        return conn.execute("PRAGMA data_version").fetchone()[0]

    def _read() -> tuple[int, dict[str, object]]:
        dv = _data_version()
        accounts = db_obj.list_accounts(include_inactive=True)
        swaps = conn.execute(dashboard_digest.SWAP_LOG_DIGEST_SQL).fetchall()
        decisions = conn.execute(dashboard_digest.SWAP_DECISION_DIGEST_SQL).fetchall()
        return dv, {
            "accounts": dashboard_digest.accounts_snapshot(accounts),
            "swap_log_changed": dashboard_digest.rows_digest(swaps),
            "decision_log_entry": dashboard_digest.rows_digest(decisions),
        }

    last_data_version: int | None = None
    previous: dict[str, object] | None = None
    seed_failed = False
    warned_kinds: set[type] = set()

    async def _cycle() -> None:
        nonlocal last_data_version, previous, seed_failed
        if previous is not None:
            if await asyncio.to_thread(_data_version) == last_data_version:
                return
        dv, current = await asyncio.to_thread(_read)
        last_data_version = dv
        events: list[tuple[str, dict | None]] = []
        if previous is None:
            if seed_failed:
                events = [("accounts_changed", None), ("swap_log_changed", None),
                          ("decision_log_entry", None)]
            seed_failed = False
        else:
            rebuild, usage_ids = dashboard_digest.account_changes(
                previous["accounts"], current["accounts"]
            )
            if rebuild:
                events.append(("accounts_changed", None))
            elif usage_ids:
                events.append(("accounts_usage_changed", {"account_ids": usage_ids}))
            for name in ("swap_log_changed", "decision_log_entry"):
                if current[name] != previous[name]:
                    events.append((name, None))
        previous = current

        registry: WebSocketRegistry = getattr(app.state, "ws_registry", None)
        if not events or not registry or registry.client_count == 0:
            return
        for event, payload in events:
            await registry.broadcast(event, payload, source="accounts_watcher")
        logger.debug(
            "%s: notified %d client(s)",
            ", ".join(name for name, _ in events),
            registry.client_count,
        )

    async def _guarded_cycle() -> None:
        nonlocal seed_failed
        try:
            await _cycle()
        except Exception as e:
            seed_failed = seed_failed or previous is None
            kind = type(e)
            if isinstance(e, sqlite3.Error) or kind in warned_kinds:
                logger.debug("Accounts watcher error: %s", e)
            else:
                warned_kinds.add(kind)
                # The type only: the text of an error can hold row values.
                logger.warning("Accounts watcher error: %s", kind.__name__)
        else:
            warned_kinds.clear()

    try:
        await _guarded_cycle()
        while True:
            await asyncio.sleep(interval)
            await _guarded_cycle()
    finally:
        try:
            conn.close()
        except Exception:
            pass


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
        while True:
            await asyncio.sleep(interval)
            try:
                stale = await asyncio.to_thread(db_obj.get_stale_open_sessions)
                if not stale:
                    continue

                # Split into PID-tracked and non-PID sessions
                pid_sessions = [s for s in stale if tracked_pid(s) is not None]
                no_pid_sessions = [s for s in stale if tracked_pid(s) is None]

                # PID-tracked: one batched liveness + identity check.
                running = await asyncio.to_thread(
                    session_processes_running, pid_sessions
                )
                for sess, state in zip(pid_sessions, running):
                    if state is None:
                        continue
                    if state:
                        await asyncio.to_thread(
                            db_obj.heartbeat_session, sess["session_id"]
                        )
                    else:
                        await asyncio.to_thread(
                            db_obj.end_session_account, sess["session_id"]
                        )
                        logger.info(
                            "Sweeper: closed session %s (PID %s ended or reused)",
                            sess["session_id"][-8:],
                            sess["pid"],
                        )

                # Non-PID: old heuristic fallback
                if no_pid_sessions:
                    alive = await asyncio.to_thread(_any_claude_process_alive)
                    if alive:
                        await asyncio.to_thread(db_obj.bump_all_stale_sessions)
                    else:
                        await asyncio.to_thread(db_obj.close_dead_sessions)

            except Exception as e:
                logger.warning("Process sweeper error: %s", e)
                continue
    except asyncio.CancelledError:
        pass
