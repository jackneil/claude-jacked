"""Each value that the dashboard shows has a WebSocket push event.

While the socket is open the page does not poll, so a write that the page
can show must send an event:

* ``accounts_changed``, ``swap_log_changed`` and ``decision_log_entry``
  (for the credential switch rows) come from ``accounts_watch_loop``. It
  reads PRAGMA data_version on its own connection. That value moves only
  when another connection writes, so each loop test uses a temporary
  database file and writes through a second connection.
* ``credentials_changed`` comes from ``session_observation_loop`` when the
  identity of the active credential changes.
* ``remote_access_changed`` comes from ``PUT /api/settings/remote-access``.

No test starts a real server, a real socket or a real browser.
"""

import asyncio
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from jacked.api import dashboard_digest, session_observer, watchers
from jacked.web.database import Database


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "watch.db"))
    yield database
    database.close()


def _account(db, email="a@example.test", **fields):
    return db.create_account(
        email=email, access_token="tok-a", expires_at=int(time.time()) + 3600,
        refresh_token="ref-a", **fields,
    )["id"]


def _raw(db, sql, params=()):
    """Write through a raw second connection (another process, the CLI)."""
    def _write():
        conn = sqlite3.connect(db.db_path)
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()
    return _write


def _registry():
    registry = MagicMock()
    registry.client_count = 1
    registry.broadcast = AsyncMock()
    return registry


def _drive_accounts(db, actions, idle_cycles=3, *, quiet_first_cycle=True):
    """Run accounts_watch_loop: a quiet cycle, each action in its own cycle, idle.

    The loop seeds before its first sleep. Each action runs in a worker
    thread (the Database refuses the event loop). The return value is the
    list of event names that the loop broadcast.
    """
    return [name for name, _payload in _drive_accounts_calls(
        db, actions, idle_cycles, quiet_first_cycle=quiet_first_cycle)]


def _drive_accounts_calls(db, actions, idle_cycles=3, *, quiet_first_cycle=True):
    """As _drive_accounts, but return (event, payload) for each broadcast."""
    registry = _registry()
    app = SimpleNamespace(state=SimpleNamespace(db=db, ws_registry=registry))
    script = ([None] if quiet_first_cycle else []) + list(actions)
    script += [None] * idle_cycles
    real_sleep = asyncio.sleep

    async def _sleep(_seconds):
        if not script:
            raise asyncio.CancelledError
        action = script.pop(0)
        if action is not None:
            await asyncio.to_thread(action)
        await real_sleep(0)

    with patch.object(watchers.asyncio, "sleep", _sleep):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(watchers.accounts_watch_loop(app, interval=0))
    return [c.args for c in registry.broadcast.await_args_list]


# ---------------------------------------------------------------------------
# accounts_changed
# ---------------------------------------------------------------------------


def test_an_accounts_write_from_a_second_connection_sends_accounts_changed(db):
    account_id = _account(db)
    events = _drive_accounts(
        db,
        [_raw(db, "UPDATE accounts SET display_name = 'Work' WHERE id = ?", (account_id,))],
    )
    assert events == ["accounts_changed"]


def test_a_new_account_and_a_deleted_account_each_send_accounts_changed(db):
    _account(db)
    events = _drive_accounts(
        db,
        [lambda: _account(db, email="b@example.test"),
         lambda: db.delete_account(1)],
    )
    assert events == ["accounts_changed", "accounts_changed"]


def test_a_usage_only_write_sends_accounts_usage_changed_and_not_accounts_changed(db):
    """Most usage writers send no WebSocket message, so the digest keeps usage,
    in its own hash: the page patches the card and does not rebuild the view."""
    _account(db)
    other = _account(db, email="b@example.test")
    calls = _drive_accounts_calls(
        db, [lambda: db.update_account_usage_cache(other, five_hour=42.0)]
    )
    assert calls == [("accounts_usage_changed", {"account_ids": [other]})]


def test_an_unchanged_usage_poll_still_patches_the_card_age(db):
    """usage_cached_at moves on each write; the page shows it as the cache age."""
    account_id = _account(db)
    db.update_account_usage_cache(account_id, five_hour=42.0)
    calls = _drive_accounts_calls(
        db, [_raw(db, "UPDATE accounts SET usage_cached_at = usage_cached_at + 60 "
                      "WHERE id = ?", (account_id,))],
    )
    assert calls == [("accounts_usage_changed", {"account_ids": [account_id]})]


def test_a_usage_write_and_a_field_write_in_one_cycle_send_one_rebuild(db):
    account_id = _account(db)

    def both():
        db.update_account_usage_cache(account_id, five_hour=42.0)
        _raw(db, "UPDATE accounts SET display_name = 'Work' WHERE id = ?", (account_id,))()

    assert _drive_accounts(db, [both]) == ["accounts_changed"]


# The stamp columns, written out here so that a change to the module
# constant cannot make this test empty. The docstring of
# jacked.api.dashboard_digest gives the reason for each one.
STAMP_COLUMNS = [
    "cached_5h_read_at", "cached_7d_read_at", "last_error_at", "last_used_at",
    "last_validated_at", "profile_fetched_at", "updated_at",
    "refresh_last_failed_at", "cc_refresh_last_failed_at",
]


def test_the_stamp_columns_are_the_documented_set():
    assert dashboard_digest.ACCOUNT_STAMP_COLUMNS == frozenset(STAMP_COLUMNS)


@pytest.mark.parametrize("column", STAMP_COLUMNS)
def test_a_write_to_a_stamp_column_only_sends_nothing(db, column):
    account_id = _account(db)
    events = _drive_accounts(
        db,
        [_raw(db, f"UPDATE accounts SET {column} = ? WHERE id = ?", ("2031-01-01", account_id))],
    )
    assert events == []


def test_a_new_token_value_with_the_same_expiry_sends_nothing(db):
    """The digest sees a token only as present or absent, never its value."""
    account_id = _account(db)
    events = _drive_accounts(
        db,
        [_raw(db, "UPDATE accounts SET access_token = 'tok-b', cc_access_token = 'cc-b' "
                  "WHERE id = ?", (account_id,)),
         _raw(db, "UPDATE accounts SET cc_access_token = 'cc-c' WHERE id = ?", (account_id,))],
    )
    # The first write gives the account a Claude Code token (absent before):
    # the page shows that. The second only changes its value.
    assert events == ["accounts_changed"]


def test_a_write_to_another_table_sends_nothing_for_an_hour(db):
    _account(db)
    db.record_decision(1, "stay", trigger="tick")  # an auto-swap tick row
    actions = [
        _raw(db, "INSERT INTO decision_log (account_id, action) VALUES (1, 'stay')")
        if i % 20 == 0 else None
        for i in range(1200)
    ]
    assert _drive_accounts(db, actions) == []


def test_the_seed_read_sends_nothing(db):
    _account(db)
    assert _drive_accounts(db, [], idle_cycles=5) == []


def test_a_write_in_the_first_interval_after_the_seed_is_sent(db):
    account_id = _account(db)
    events = _drive_accounts(
        db,
        [_raw(db, "UPDATE accounts SET priority = 5 WHERE id = ?", (account_id,))],
        quiet_first_cycle=False,
    )
    assert events == ["accounts_changed"]


def test_a_failed_read_is_done_again_on_the_next_cycle(db):
    account_id = _account(db)
    real = db.list_accounts
    calls = {"n": 0}

    def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 2:  # the first read after the write
            raise sqlite3.OperationalError("database is locked")
        return real(**kwargs)

    with patch.object(db, "list_accounts", flaky):
        events = _drive_accounts(
            db,
            [_raw(db, "UPDATE accounts SET display_name = 'X' WHERE id = ?", (account_id,))],
        )
    assert events == ["accounts_changed"]


def test_after_a_failed_seed_the_read_that_seeds_sends_each_event_once(db):
    account_id = _account(db)
    real = db.list_accounts
    calls = {"n": 0}

    def fails_first(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(**kwargs)

    with patch.object(db, "list_accounts", fails_first):
        events = _drive_accounts(
            db,
            [_raw(db, "UPDATE accounts SET display_name = 'X' WHERE id = ?", (account_id,))],
            quiet_first_cycle=False,
        )
    assert sorted(events) == ["accounts_changed", "decision_log_entry", "swap_log_changed"]


# ---------------------------------------------------------------------------
# swap_log_changed and decision_log_entry
# ---------------------------------------------------------------------------


def test_a_swap_write_from_a_second_connection_sends_swap_log_changed_only(db):
    _account(db)
    _account(db, email="b@example.test")
    events = _drive_accounts(db, [lambda: db.record_swap(1, 2, "test", "manual")])
    assert events == ["swap_log_changed"]


def test_a_swap_status_change_sends_swap_log_changed(db):
    _account(db)
    _account(db, email="b@example.test")
    swap_id = db.record_swap(1, 2, "test", "auto", status="pending")
    events = _drive_accounts(db, [lambda: db.update_swap_status(swap_id, "failed")])
    assert events == ["swap_log_changed"]


def test_a_credential_switch_decision_row_sends_decision_log_entry(db):
    _account(db)
    events = _drive_accounts(
        db,
        [_raw(db, "INSERT INTO decision_log (account_id, action, trigger) "
                  "VALUES (1, 'credential_switch_outcome', 'transaction')")],
    )
    assert events == ["decision_log_entry"]


def test_an_auto_swap_tick_row_sends_no_second_decision_log_entry(db):
    """The tick sends decision_log_entry itself, with its payload."""
    _account(db)
    events = _drive_accounts(db, [lambda: db.record_decision(1, "swap", trigger="tick")])
    assert events == []


def test_the_events_carry_no_value(db):
    account_id = _account(db)
    registry = _registry()
    app = SimpleNamespace(state=SimpleNamespace(db=db, ws_registry=registry))
    script = [None, _raw(db, "UPDATE accounts SET display_name = 'X' WHERE id = ?",
                         (account_id,)), None]
    real_sleep = asyncio.sleep

    async def _sleep(_seconds):
        if not script:
            raise asyncio.CancelledError
        action = script.pop(0)
        if action is not None:
            await asyncio.to_thread(action)
        await real_sleep(0)

    with patch.object(watchers.asyncio, "sleep", _sleep):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(watchers.accounts_watch_loop(app, interval=0))
    (call,) = registry.broadcast.await_args_list
    assert call.args == ("accounts_changed", None)
    assert call.kwargs == {"source": "accounts_watcher"}


# ---------------------------------------------------------------------------
# credentials_changed
# ---------------------------------------------------------------------------


def _update(state="resolved", observed=1, desired=1, evidence=(), org="org-1"):
    return SimpleNamespace(
        state=SimpleNamespace(value=state),
        observed=SimpleNamespace(account_id=observed, organization_id=org) if observed else None,
        desired=SimpleNamespace(account_id=desired) if desired else None,
        evidence=evidence,
    )


def _drive_observer(passes, registry=None):
    """Run session_observation_loop over a list of updates (or exceptions)."""
    registry = registry or _registry()
    app = SimpleNamespace(state=SimpleNamespace(db=None, ws_registry=registry))
    script = list(passes)

    def refresh(_db):
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    real_sleep = asyncio.sleep

    async def _sleep(_seconds):
        if not script:
            raise asyncio.CancelledError
        await real_sleep(0)

    with patch.object(session_observer.asyncio, "sleep", _sleep):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(session_observer.session_observation_loop(app, refresh=refresh))
    return registry.broadcast.await_args_list


def test_an_identity_change_sends_credentials_changed_once():
    calls = _drive_observer(
        [_update(observed=1), _update(observed=1), _update(observed=2, desired=2),
         _update(observed=2, desired=2), _update(observed=2, desired=2)]
    )
    assert [c.args for c in calls] == [("credentials_changed",)]
    # The event carries no credential, token or email.
    assert calls[0].kwargs == {"source": "session_observer"}


def test_an_evidence_change_alone_sends_nothing():
    calls = _drive_observer(
        [_update(evidence=("a",)), _update(evidence=("b",)), _update(evidence=())]
    )
    assert calls == []


@pytest.mark.parametrize(
    "after",
    [
        _update(state="unusable", observed=None),
        _update(state="conflict"),
        _update(desired=2),
        _update(org="org-2"),
    ],
    ids=["state", "conflict", "selected-account", "organization"],
)
def test_a_state_or_selected_account_change_sends_credentials_changed(after):
    calls = _drive_observer([_update(), after, after])
    assert len(calls) == 1


def test_after_a_failed_first_pass_the_pass_that_seeds_sends_once():
    calls = _drive_observer([RuntimeError("authority locked"), _update(), _update()])
    assert len(calls) == 1


def test_the_first_pass_seeds_and_sends_nothing():
    assert _drive_observer([_update(), _update()]) == []


# ---------------------------------------------------------------------------
# remote_access_changed
# ---------------------------------------------------------------------------


@pytest.fixture
def remote_app(tmp_path):
    from jacked.api.main import app

    database = Database(str(tmp_path / "jacked.db"))
    registry = _registry()
    saved = {k: getattr(app.state, k) for k in ("db", "ws_registry") if hasattr(app.state, k)}
    app.state.db = database
    app.state.ws_registry = registry
    yield app, database, registry
    for key in ("db", "ws_registry"):
        if key in saved:
            setattr(app.state, key, saved[key])
        elif hasattr(app.state, key):
            delattr(app.state, key)
    database.close()


def test_the_remote_access_put_sends_remote_access_changed(remote_app):
    app, database, registry = remote_app
    seen = {}

    async def _record(topic, payload=None, source=None):
        # The setting is saved before the event goes out, so a page that
        # refetches at once reads the new answer.
        seen[topic] = database.get_setting("remote_access_scope")

    registry.broadcast.side_effect = _record
    resp = TestClient(app).put(
        "/api/settings/remote-access", json={"enabled": True, "scope": "all"}
    )
    assert resp.status_code == 200
    (call,) = registry.broadcast.await_args_list
    # No value: the answer depends on the address of each page.
    assert call.args == ("remote_access_changed", {})
    assert seen == {"remote_access_changed": "all"}


def test_a_refused_remote_put_sends_nothing(remote_app):
    app, _database, registry = remote_app
    resp = TestClient(app, client=("100.64.0.9", 1)).put(
        "/api/settings/remote-access", json={"enabled": True, "scope": "all"}
    )
    assert resp.status_code == 403
    assert registry.broadcast.await_args_list == []


def test_a_failed_send_is_done_again_on_the_next_pass(caplog):
    registry = _registry()
    registry.broadcast.side_effect = [RuntimeError("socket gone"), None]
    calls = _drive_observer([_update(), _update(observed=2), _update(observed=2),
                             _update(observed=2)], registry=registry)
    assert [c.args for c in calls] == [("credentials_changed",)] * 2
    assert "credentials_changed broadcast failed: RuntimeError" in caplog.text


def test_a_failed_refresh_does_not_hide_the_next_change():
    calls = _drive_observer([_update(), RuntimeError("authority locked"),
                             _update(observed=2), _update(observed=2)])
    assert len(calls) == 1


def test_the_watcher_warning_names_the_error_type_only(db, caplog):
    _account(db)
    secret = "row-value-that-must-not-reach-the-log"

    def boom(**_kwargs):
        raise ValueError(secret)

    with patch.object(db, "list_accounts", boom):
        _drive_accounts(db, [], idle_cycles=1)
    assert "Accounts watcher error: ValueError" in caplog.text
    assert secret not in caplog.text
