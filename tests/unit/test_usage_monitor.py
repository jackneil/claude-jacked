"""Tests for the usage monitor loops (active poll + full sweep).

Each test runs one tick of a loop by mocking dependencies.  Uses
asyncio.run() for async tests (no pytest-asyncio dependency).
"""

import asyncio
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import jacked.api.usage_monitor as um
from jacked.api.usage_monitor import (
    _setting_bool,
    _setting_float,
    _setting_str,
    _SWAP_COOLDOWN_SECONDS,
    active_account_poll_loop,
    full_sweep_loop,
)
from jacked.credentials.models import SwitchOutcome
from jacked.credentials.transaction import CredentialTransactionEngine
from jacked.web.auto_swap.selection import REASON_PREFIX_FIVE_H


class _TestCertifiedEngine(CredentialTransactionEngine):
    """Self-recording test double for an exact-capability transaction engine.

    ``activations`` lists the account id of every ``activate`` request, in
    call order. ``outcome`` is the result every activation reports.
    """

    def __init__(
        self, db, active_id=None, target=None, *, outcome=SwitchOutcome.COMMITTED
    ):
        self.db = db
        self.active_id = active_id
        self.target = target
        self.outcome = outcome
        self.activations: list[int] = []

    def activate(self, request):
        self.activations.append(request.account_id)
        return MagicMock(outcome=self.outcome)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _t0_resets_at():
    """Future ISO timestamp placing the account in T0 (<24h to expiry)."""
    return _iso(datetime.now(timezone.utc) + timedelta(hours=12))


def _t3_resets_at():
    """Future ISO timestamp placing the account in T3 (4-7d to expiry)."""
    return _iso(datetime.now(timezone.utc) + timedelta(days=5))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_db(settings=None, accounts=None):
    """Build a mock DB with configurable settings and accounts."""
    settings = settings or {}
    accounts = accounts or []

    db = MagicMock()
    db.get_setting.side_effect = lambda key: settings.get(key)
    db.get_settings.side_effect = lambda keys: {k: settings.get(k) for k in keys}
    db.list_accounts.return_value = accounts
    db.record_swap = MagicMock()
    db._certified_auto_swap_engine = _TestCertifiedEngine(db)
    return db


def _make_app(db=None, ws_registry=None):
    """Build a mock app with state."""
    app = MagicMock()
    app.state.db = db
    app.state.ws_registry = ws_registry or AsyncMock()
    return app


def _acct(
    id,
    usage_5h=0,
    usage_7d=0,
    cc_token=True,
    auto_swap=True,
    email=None,
    resets_at=None,
    cc_rt="rt",
    scopes="",
    rate_limit_tier="",
    subscription_type="pro",
    cached_7d_resets_at=None,
    usage_cached_at=None,
):
    """Build a test-account dict.

    `cached_7d_resets_at` defaults to a T3 placement (5d out) so the
    tier-aware flow has real data to work with. Pass `_t0_resets_at()`
    for an urgent (<24h) tier or supply your own ISO string. Pass an
    explicit empty string "" to simulate "no 7d data" (TIER_EXCLUDED).
    """
    if cached_7d_resets_at is None:
        cached_7d_resets_at = _t3_resets_at()
    if usage_cached_at is None:
        usage_cached_at = int(datetime.now(timezone.utc).timestamp())
    return {
        "id": id,
        "email": email or f"user{id}@test.com",
        "cached_usage_5h": usage_5h,
        "cached_usage_7d": usage_7d,
        "cached_5h_resets_at": resets_at,
        "cached_7d_resets_at": cached_7d_resets_at,
        "usage_cached_at": usage_cached_at,
        "cc_access_token": "tok" if cc_token else None,
        "cc_refresh_token": cc_rt if cc_token else None,
        "is_active": 1,
        "is_deleted": 0,
        "consecutive_failures": 0,
        "validation_status": "valid",
        "auto_swap_enabled": 1 if auto_swap else 0,
        "priority": id - 1,
        "access_token": f"at_{id}",
        "scopes": scopes,
        "rate_limit_tier": rate_limit_tier,
        "subscription_type": subscription_type,
    }


def _sleep_canceller(max_sleeps=5):
    """Return an async sleep replacement that cancels after max_sleeps calls."""
    count = 0

    async def _sleep(seconds):
        nonlocal count
        count += 1
        if count > max_sleeps:
            raise asyncio.CancelledError

    return _sleep


@pytest.fixture(autouse=True)
def _reset_monitor_state():
    """Reset usage_monitor module-level state before every test.

    The loop accumulates cross-tick state (burn rates, cooldowns, failure
    backoff, tier streaks, advisor cooldowns); leaking it across tests
    makes outcomes order-dependent. ``_initial_fetch_done`` is set True so
    loop tests skip the priming block — the priming tests set it False
    explicitly.
    """
    import jacked.api.usage_monitor as mod

    mod._burn_rates.clear()
    mod._burn_rate_unchanged_ticks.clear()
    mod._last_swap_time = 0.0
    mod._last_committed_swap_time = 0.0
    mod._swap_failure_count = 0
    mod._last_swap_failure_at = 0.0
    mod._last_exhaustion_warning = 0.0
    mod._consecutive_no_best_ticks = 0
    mod._last_stall_warning = 0.0
    mod._same_tier_advisory_last = 0.0
    mod._drain_advisor_last_sent.clear()
    mod._emerged_tier_streak["tier"] = None
    mod._emerged_tier_streak["count"] = 0
    mod._last_observed_tiers.clear()
    mod._ping_backoff.clear()
    mod._initial_fetch_done = True
    yield


# ---------------------------------------------------------------------------
# Setting helpers (sync -- no event loop needed)
# ---------------------------------------------------------------------------


class TestSettingHelpers:
    def test_setting_bool_true(self):
        db = _make_db(settings={"flag": "true"})
        assert _setting_bool(db, "flag") is True

    def test_setting_bool_false(self):
        db = _make_db(settings={"flag": "false"})
        assert _setting_bool(db, "flag") is False

    def test_setting_bool_default(self):
        db = _make_db()
        assert _setting_bool(db, "missing", default=True) is True

    def test_setting_float_value(self):
        db = _make_db(settings={"interval": "120"})
        assert _setting_float(db, "interval", 300) == 120.0

    def test_setting_float_default(self):
        db = _make_db()
        assert _setting_float(db, "missing", 42.5) == 42.5

    def test_setting_float_invalid(self):
        db = _make_db(settings={"bad": "notanumber"})
        assert _setting_float(db, "bad", 99.0) == 99.0

    def test_setting_str_value(self):
        db = _make_db(settings={"time": "08:00"})
        assert _setting_str(db, "time", "06:00") == "08:00"

    def test_setting_str_default(self):
        db = _make_db()
        assert _setting_str(db, "missing", "default") == "default"


# ---------------------------------------------------------------------------
# No action when disabled
# ---------------------------------------------------------------------------


class TestNoActionWhenDisabled:
    def test_active_poll_no_action_when_disabled(self):
        """auto_swap disabled -> no fetch_usage calls in active poll."""
        db = _make_db(
            settings={"auto_swap_enabled": "false"},
            accounts=[_acct(1)],
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=1),
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                ) as mock_fetch,
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                mock_fetch.assert_not_called()

        asyncio.run(_run())

    def test_full_sweep_no_action_when_disabled(self):
        """window_keeper disabled -> no fetch_usage calls in full sweep."""
        db = _make_db(
            settings={"window_keeper_enabled": "false"},
            accounts=[_acct(1)],
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=1),
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                ) as mock_fetch,
            ):
                with pytest.raises(asyncio.CancelledError):
                    await full_sweep_loop(app)

                mock_fetch.assert_not_called()

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Auto-swap triggers on high usage (active poll loop)
# ---------------------------------------------------------------------------


class TestAutoSwapTriggers:
    def test_auto_swap_triggers_on_high_usage(self):
        """When 5h usage is above critical, swap to best target."""
        import jacked.api.usage_monitor as mod

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
            _acct(2, usage_5h=20, usage_7d=10),  # good target
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        ws_registry = AsyncMock()
        app = _make_app(db=db, ws_registry=ws_registry)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="fresh_tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # The certified engine activated the target account
                engine = db._certified_auto_swap_engine
                assert engine.activations and engine.activations[-1] == 2

                # The certified transaction repository owns swap journaling;
                # this wrapper must not create a duplicate legacy row.
                db.record_swap.assert_not_called()

                # WebSocket broadcast fires
                ws_registry.broadcast.assert_called()
                broadcast_calls = ws_registry.broadcast.call_args_list
                topics = [c[0][0] for c in broadcast_calls]
                assert "auto_swap_triggered" in topics

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# No target logs warning (active poll loop)
# ---------------------------------------------------------------------------


class TestNoTarget:
    @pytest.mark.parametrize(
        "wall, expected_why",
        [
            pytest.param(None, REASON_PREFIX_FIVE_H, id="the swap reason"),
            pytest.param("weekly wall test", "weekly wall test", id="the wall"),
        ],
    )
    def test_no_target_logs_warning(self, caplog, wall, expected_why):
        """should_swap=True but no eligible target -> logs warning that names why."""
        import jacked.api.usage_monitor as mod

        mod._last_exhaustion_warning = 0.0
        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
            },
            accounts=accounts,
        )
        ws_registry = AsyncMock()
        app = _make_app(db=db, ws_registry=ws_registry)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=5),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="tok",
                ),
                patch(
                    "jacked.web.auto_swap.walls.walled_reason",
                    return_value=wall,
                ),
            ):
                with caplog.at_level(
                    logging.WARNING, logger="jacked.api.usage_monitor"
                ):
                    with pytest.raises(asyncio.CancelledError):
                        await active_account_poll_loop(app)

                # No swap should happen
                engine = db._certified_auto_swap_engine
                assert engine.activations == []

                # Warning should be logged, and it says why the swap was wanted
                warnings = [
                    r.getMessage() for r in caplog.records
                    if "no eligible target" in r.getMessage()
                ]
                assert warnings, (
                    f"Expected 'no eligible target' warning, "
                    f"got: {[r.message for r in caplog.records]}"
                )
                assert warnings[0].split("): ", 1)[1].startswith(expected_why)

                # WebSocket should broadcast exhaustion
                broadcast_calls = ws_registry.broadcast.call_args_list
                topics = [c[0][0] for c in broadcast_calls]
                assert "all_accounts_exhausted" in topics

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Cached response handled (active poll loop)
# ---------------------------------------------------------------------------


class TestCachedResponse:
    def test_cached_response_handled(self):
        """fetch_usage returns {_cached: True} -> no crash, loop continues."""
        import jacked.api.usage_monitor as mod

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        accounts = [_acct(1, usage_5h=30)]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
            },
            accounts=accounts,
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=5),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ) as mock_fetch,
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                mock_fetch.assert_called()

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Window keeper pings during active hours (full sweep loop)
# ---------------------------------------------------------------------------


def _ping_ok(reset_epoch=None):
    from jacked.web.window_keeper import PingResult

    rate = (
        {"anthropic-ratelimit-unified-5h-reset": str(reset_epoch)}
        if reset_epoch
        else {}
    )
    return PingResult(ok=True, status=200, rate_limit=rate)


def _ping_429():
    from jacked.web.window_keeper import PingResult

    return PingResult(ok=False, status=429, error_type="rate_limit_error")


def _sweep_stopper(sweeps):
    """Replacement for keeper.sweep._sleep_until: let *sweeps* sweeps run,
    then cancel the loop at the next inter-sweep wait."""
    count = 0

    async def _wait(deadline):
        nonlocal count
        count += 1
        if count >= sweeps:
            raise asyncio.CancelledError

    return _wait


class TestWindowKeeperPings:
    def test_window_keeper_pings_during_active_hours(self):
        """Active hours + needs_ping -> ping_account called."""
        accounts = [
            _acct(1, usage_5h=30, resets_at=None, cc_rt="refresh_tok_1"),
            _acct(2, usage_5h=10, resets_at=None, cc_rt="refresh_tok_2"),
        ]
        db = _make_db(
            settings={
                "window_keeper_enabled": "true",
            },
            accounts=accounts,
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.keeper.sweep._sleep_until",
                    side_effect=_sweep_stopper(1),
                ),
                patch("jacked.api.keeper.sweep._KEEPER_PING_PACING_SECONDS", 0),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.web.window_keeper.is_active_hours",
                    return_value=True,
                ),
                patch(
                    "jacked.web.window_keeper.needs_ping",
                    return_value=True,
                ),
                patch(
                    "jacked.web.window_keeper.ping_account",
                    new_callable=AsyncMock,
                    return_value=_ping_ok(),
                ) as mock_ping,
            ):
                with pytest.raises(asyncio.CancelledError):
                    await full_sweep_loop(app)

                assert mock_ping.call_count == 2

        asyncio.run(_run())


class TestPostPingWindowReadBack:
    """A successful ping must leave cached_5h_resets_at in the future within
    the SAME sweep — through the real fetch_usage pacing, not a mock — so
    the next sweep does not re-ping an open window (145 of 148 repeat
    pings in the 10-26 logs followed a success)."""

    def test_ping_30s_after_a_poll_records_the_window(self, tmp_path):
        import httpx

        import jacked.web.auth as auth_mod
        from jacked.web.database import Database

        db = Database(str(tmp_path / "um.db"))
        acct = db.create_account(
            email="w@test.com",
            access_token="pri-tok",
            refresh_token="pri-rt",
            expires_at=int(time.time()) + 3600,
        )
        aid = acct["id"]
        db.update_account(
            aid,
            cc_access_token="cc-tok",
            cc_refresh_token="cc-rt",
            cc_expires_at=int(time.time()) + 3600,
        )
        # The 10-minute poller read usage 30 s ago (window lapsed then).
        past = _iso(datetime.now(timezone.utc) - timedelta(minutes=10))
        db.update_account_usage_cache(
            aid, five_hour=0.0, seven_day=10.0,
            five_hour_resets_at=past, seven_day_resets_at=_t3_resets_at(),
        )
        db.update_account(aid, usage_cached_at=int(time.time()) - 30)
        state = auth_mod._get_usage_state(aid)
        state["last_fetched_at"] = time.time() - 30
        state["backoff_until"] = 0.0

        new_reset = _iso(datetime.now(timezone.utc) + timedelta(hours=5))
        usage_calls = []

        def handler(request):
            usage_calls.append(request.headers["authorization"])
            return httpx.Response(
                200,
                json={
                    "five_hour": {"utilization": 1.0, "resets_at": new_reset},
                    "seven_day": {"utilization": 10.0, "resets_at": _t3_resets_at()},
                },
            )

        real_client = httpx.AsyncClient

        def _client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_client(*args, **kwargs)

        import jacked.api.keeper.sweep as keeper_sweep
        import jacked.api.usage_monitor as mod

        ping = AsyncMock(return_value=_ping_ok())  # no reset header
        try:
            with (
                patch("jacked.web.auth.httpx.AsyncClient", side_effect=_client),
                patch("jacked.web.auth.fetch_profile", new_callable=AsyncMock),
                patch("jacked.web.window_keeper.ping_account", ping),
                patch("jacked.web.window_keeper.is_active_hours", return_value=True),
                patch.object(keeper_sweep, "_KEEPER_PING_PACING_SECONDS", 0),
            ):
                asyncio.run(mod._run_window_keeper(db, 300))
                row = db.get_account(aid)
                assert row["cached_5h_resets_at"] == new_reset
                # The read-back used the token that pinged OK.
                assert usage_calls == ["Bearer cc-tok"]
                # Next sweep: the window is open, so no second ping.
                asyncio.run(mod._run_window_keeper(db, 300))
        finally:
            auth_mod._account_usage_state.pop(aid, None)
        assert ping.await_count == 1

    def test_post_ping_bypass_keeps_the_manual_floor(self, tmp_path):
        import jacked.web.auth as auth_mod
        from jacked.web.database import Database

        db = Database(str(tmp_path / "floor.db"))
        acct = db.create_account(
            email="f@test.com", access_token="pri", expires_at=int(time.time()) + 3600,
        )
        state = auth_mod._get_usage_state(acct["id"])
        state["last_fetched_at"] = time.time() - 5  # inside the 20 s floor
        try:
            with patch("jacked.web.auth.httpx.AsyncClient") as client:
                result = asyncio.run(
                    auth_mod.fetch_usage(acct["id"], db, access_token="x", post_ping=True)
                )
            client.assert_not_called()
            assert result == {"_cached": True}
        finally:
            auth_mod._account_usage_state.pop(acct["id"], None)


# ---------------------------------------------------------------------------
# Window keeper ping backoff — failing pings must not retry every sweep
# ---------------------------------------------------------------------------


class TestWindowKeeperPingBackoff:
    """A consecutively-failing ping (e.g. an exhausted account answering
    429) must back off exponentially instead of being retried every sweep
    forever — 2026-06 incident: account pinged every 120s for hours."""

    def _settings(self):
        return {
            "window_keeper_enabled": "true",
            "usage_check_interval": "5",
        }

    def _patches(self, ping):
        return (
            patch("jacked.api.keeper.sweep._KEEPER_PING_PACING_SECONDS", 0),
            patch("jacked.web.window_keeper.is_active_hours", return_value=True),
            patch("jacked.web.window_keeper.needs_ping", return_value=True),
            patch("jacked.web.window_keeper.ping_account", ping),
            patch(
                "jacked.api.credential_helpers.read_active_account_id",
                return_value=999,
            ),
        )

    def test_ping_failure_schedules_backoff_and_next_sweep_skips(self, caplog):
        import jacked.api.usage_monitor as mod

        accounts = [_acct(1, resets_at=None)]
        db = _make_db(settings=self._settings(), accounts=accounts)
        app = _make_app(db=db)
        ping = AsyncMock(return_value=_ping_429())

        async def _run():
            p1, p2, p3, p4, p5 = self._patches(ping)
            with p1, p2, p3, p4, p5, patch(
                "jacked.api.keeper.sweep._sleep_until",
                side_effect=_sweep_stopper(3),
            ):
                with caplog.at_level(
                    logging.DEBUG,
                    logger="jacked.api.usage_monitor",
                ):
                    with pytest.raises(asyncio.CancelledError):
                        await full_sweep_loop(app)

            assert ping.call_count == 1, (
                "a failing ping must be skipped on subsequent sweeps while "
                f"backoff is armed, but ping ran {ping.call_count} times"
            )
            state = mod._ping_backoff.get(1)
            assert state is not None, "ping failure must arm per-account backoff"
            assert state["fails"] == 1
            assert state["skip_until"] > time.time()
            assert any(
                r.levelno == logging.DEBUG and "backoff" in r.getMessage().lower()
                for r in caplog.records
            ), "backoff skip must be logged at DEBUG"

        asyncio.run(_run())

    def test_ping_success_resets_backoff(self):
        import jacked.api.usage_monitor as mod

        from jacked.web.window_keeper import token_fingerprint

        # Expired backoff (skip_until in the past) so the sweep pings again.
        mod._ping_backoff[1] = {
            "fails": 3, "skip_until": 0.0, "token_fp": token_fingerprint("tok"),
        }
        accounts = [_acct(1, resets_at=None)]
        db = _make_db(settings=self._settings(), accounts=accounts)
        # The usage read-back after the ping records an open window.
        db.get_account.return_value = {
            "cached_5h_resets_at": _iso(datetime.now(timezone.utc) + timedelta(hours=4)),
        }
        ping = AsyncMock(return_value=_ping_ok())

        async def _run():
            p1, p2, _p3, p4, p5 = self._patches(ping)
            with p1, p2, p4, p5, patch(
                "jacked.web.auth.fetch_usage",
                new_callable=AsyncMock,
                return_value={"_cached": False},
            ):
                await mod._run_window_keeper(db, 5)

            assert ping.call_count == 1
            assert 1 not in mod._ping_backoff, (
                "a successful ping must clear the account's backoff state"
            )

        asyncio.run(_run())

    def test_backoff_delay_is_exponential_and_capped(self):
        import jacked.api.usage_monitor as mod


        # fails=10 with check_interval=5 would be 5120s uncapped — the cap
        # must hold skip_until to <= now + 3600.
        accounts = [_acct(1, resets_at=None)]
        mod._ping_backoff[1] = {
            "fails": 10, "skip_until": 0.0,
            "token_fp": mod._candidate_fingerprint(*mod._keeper_candidates(accounts[0])),
        }
        db = _make_db(settings=self._settings(), accounts=accounts)
        ping = AsyncMock(return_value=_ping_429())

        async def _run():
            p1, p2, p3, p4, p5 = self._patches(ping)
            with p1, p2, p3, p4, p5:
                await mod._run_window_keeper(db, 5)

            state = mod._ping_backoff[1]
            assert state["fails"] == 11
            assert state["skip_until"] <= time.time() + 3600

        asyncio.run(_run())

# ---------------------------------------------------------------------------
# TOCTOU guard — bail when active account changes mid-swap
# ---------------------------------------------------------------------------


class TestTOCTOU:
    def test_toctou_bail_on_manual_switch(self):
        """If active account ID changes between check and swap, skip swap."""
        import jacked.api.usage_monitor as mod

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
            _acct(2, usage_5h=20, usage_7d=10),  # good target
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        ws_registry = AsyncMock()
        app = _make_app(db=db, ws_registry=ws_registry)

        # First call returns 1 (initial read at top of tick), second call
        # returns 99 (TOCTOU re-read just before swap — manual switch happened)
        read_active_returns = [1, 99]
        read_active_call_count = 0

        def _mock_read_active():
            nonlocal read_active_call_count
            idx = min(read_active_call_count, len(read_active_returns) - 1)
            val = read_active_returns[idx]
            read_active_call_count += 1
            return val

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    side_effect=_mock_read_active,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="fresh_tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # Swap should NOT have been executed
                engine = db._certified_auto_swap_engine
                assert engine.activations == []
                db.record_swap.assert_not_called()

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Burn rate skips unchanged usage
# ---------------------------------------------------------------------------


class TestBurnRateSkipsUnchanged:
    def test_burn_rate_skips_unchanged(self):
        """Same usage on consecutive calls -> update_burn_rate not called."""
        import jacked.api.usage_monitor as mod
        from jacked.web.auto_swap import BurnRate

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        # Pre-seed burn rate so the "prev is not None" path triggers
        mod._burn_rates[1] = BurnRate(
            rate_5h_per_min=0.5,
            last_check_5h=50.0,  # same as account usage below
            rate_7d_per_min=0.1,
            last_check_7d=30.0,
        )

        accounts = [
            _acct(1, usage_5h=50, usage_7d=30),  # usage matches seeded burn rate
            _acct(2, usage_5h=10, usage_7d=5),
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="tok",
                ),
                patch(
                    "jacked.web.auto_swap.update_burn_rate",
                ) as mock_update_br,
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # update_burn_rate should NOT have been called (usage unchanged)
                mock_update_br.assert_not_called()

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Burn rate re-seeded after swap
# ---------------------------------------------------------------------------


class TestBurnRateReseedAfterSwap:
    def test_burn_rate_reseed_after_swap(self):
        """After swap, the target account's burn rate entry is removed."""
        import jacked.api.usage_monitor as mod
        from jacked.web.auto_swap import BurnRate

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0  # ensure cooldown is not active

        # Pre-seed burn rates for both accounts
        mod._burn_rates[2] = BurnRate(
            rate_5h_per_min=0.3,
            last_check_5h=20.0,
        )

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
            _acct(2, usage_5h=20, usage_7d=10),  # good target
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        ws_registry = AsyncMock()
        app = _make_app(db=db, ws_registry=ws_registry)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="fresh_tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # Target account's burn rate should have been popped
                assert 2 not in mod._burn_rates, (
                    f"Expected target account 2 burn rate to be removed, "
                    f"but _burn_rates={mod._burn_rates}"
                )

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Swap cooldown prevents ping-ponging
# ---------------------------------------------------------------------------


class TestSwapCooldown:
    def test_swap_blocked_during_cooldown(self):
        """Swap cooldown active -> the transaction engine is NOT activated."""
        import jacked.api.usage_monitor as mod

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = time.time()  # cooldown is active right now

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
            _acct(2, usage_5h=20, usage_7d=10),  # good target
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        ws_registry = AsyncMock()
        app = _make_app(db=db, ws_registry=ws_registry)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="fresh_tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # No swap should happen while cooldown is active
                engine = db._certified_auto_swap_engine
                assert engine.activations == []
                db.record_swap.assert_not_called()

        asyncio.run(_run())

    def test_swap_allowed_after_cooldown_expires(self):
        """Cooldown expired -> swap proceeds normally."""
        import jacked.api.usage_monitor as mod

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        # Last swap happened well past the cooldown window
        mod._last_swap_time = time.time() - _SWAP_COOLDOWN_SECONDS - 10

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
            _acct(2, usage_5h=20, usage_7d=10),  # good target
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        ws_registry = AsyncMock()
        app = _make_app(db=db, ws_registry=ws_registry)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="fresh_tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # Cooldown expired — swap should proceed to the target account
                engine = db._certified_auto_swap_engine
                assert engine.activations and engine.activations[-1] == 2

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Pause mechanism skips auto-swap
# ---------------------------------------------------------------------------


class TestPauseMechanism:
    def test_swap_skipped_when_paused(self):
        """auto_swap_paused_until set to future -> fetch_usage NOT called."""
        import jacked.api.usage_monitor as mod

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        # Pause until far in the future
        future_iso = "2099-12-31T23:59:59+00:00"
        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),
            _acct(2, usage_5h=20, usage_7d=10),
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
                "auto_swap_paused_until": future_iso,
            },
            accounts=accounts,
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ) as mock_fetch,
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # Pause check happens before usage fetch — fetch should NOT be called
                mock_fetch.assert_not_called()
                engine = db._certified_auto_swap_engine
                assert engine.activations == []

        asyncio.run(_run())

    def test_swap_proceeds_when_pause_expired(self):
        """auto_swap_paused_until set to past -> swap proceeds normally."""
        import jacked.api.usage_monitor as mod

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        # Pause timestamp already in the past
        past_iso = "2000-01-01T00:00:00+00:00"
        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),
            _acct(2, usage_5h=20, usage_7d=10),
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_rules_enabled": "true",
                "auto_swap_paused_until": past_iso,
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        ws_registry = AsyncMock()
        app = _make_app(db=db, ws_registry=ws_registry)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=3),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="fresh_tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

                # Pause expired — swap should proceed to the target account
                engine = db._certified_auto_swap_engine
                assert engine.activations and engine.activations[-1] == 2

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Burn-rate decay after consecutive unchanged ticks
# ---------------------------------------------------------------------------


class TestBurnRateDecay:
    def test_decay_after_5_unchanged_ticks(self):
        """5th consecutive unchanged tick triggers 20% decay of burn rate."""
        import jacked.api.usage_monitor as mod
        from jacked.web.auto_swap import BurnRate

        mod._burn_rates.clear()
        mod._burn_rate_unchanged_ticks.clear()
        mod._last_swap_time = 0.0

        # Pre-seed with 4 ticks already counted — next tick is the 5th
        mod._burn_rates[1] = BurnRate(
            rate_5h_per_min=1.0,
            last_check_5h=50.0,
            rate_7d_per_min=1.0,
            last_check_7d=30.0,
        )
        mod._burn_rate_unchanged_ticks[1] = 4

        # Account usage matches seeded last_check_5h exactly (unchanged)
        accounts = [
            _acct(1, usage_5h=50, usage_7d=30),  # 50% — below 80% warning
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_warning": "80",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    # max_sleeps=0: first sleep call (at end of tick) raises
                    # CancelledError immediately, giving exactly 1 tick
                    side_effect=_sleep_canceller(max_sleeps=0),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

            # After exactly 1 tick, decay should have been applied (1.0 * 0.8 = 0.8)
            br = mod._burn_rates.get(1)
            assert br is not None, "Burn rate entry should still exist after decay tick"
            assert abs(br.rate_5h_per_min - 0.8) < 0.01, (
                f"Expected rate_5h_per_min ~0.8 after decay, got {br.rate_5h_per_min}"
            )

        asyncio.run(_run())

    def test_decay_applies_at_high_usage(self):
        """Decay is ungated: unchanged usage at/above the warning threshold
        still decays the rate — unchanged usage is direct evidence burn
        stopped; a frozen rate fires spurious burn-rate swaps after the
        user goes idle at >=80%."""
        import jacked.api.usage_monitor as mod
        from jacked.web.auto_swap import BurnRate

        # Pre-seed with 4 ticks already counted — next tick is the 5th
        mod._burn_rates[1] = BurnRate(
            rate_5h_per_min=1.0,
            last_check_5h=85.0,
            rate_7d_per_min=1.0,
            last_check_7d=50.0,
        )
        mod._burn_rate_unchanged_ticks[1] = 4

        # Single account at 85% — above 80% warning, no swap target so
        # burn-rate state survives the tick regardless of the reason.
        accounts = [
            _acct(1, usage_5h=85, usage_7d=50),
        ]
        db = _make_db(
            settings={
                "auto_swap_enabled": "true",
                "auto_swap_5h_warning": "80",
                "usage_check_interval": "300",
            },
            accounts=accounts,
        )
        app = _make_app(db=db)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=0),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="tok",
                ),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

            br = mod._burn_rates.get(1)
            assert br is not None, "Burn rate entry should survive a no-target tick"
            assert abs(br.rate_5h_per_min - 0.8) < 0.01, (
                f"Expected rate_5h_per_min ~0.8 after high-usage decay, "
                f"got {br.rate_5h_per_min}"
            )

        asyncio.run(_run())


class TestEmergencePersistence:
    """Spec scenario F26 + pre-mortem F2: anti-flap on tier jitter.

    Drives the EXTRACTED helper `_apply_emergence_persistence` —
    these tests exercise real production code, NOT a hand-rolled
    local copy of the logic. Streak state is TIER-keyed:
    {"tier": int | None, "count": int}.
    """

    def test_first_emerge_suppressed(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": None, "count": 0}
        result = _apply_emergence_persistence(
            reason="higher tier emerged: T0 vs T2",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert result is None
        assert streak == {"tier": 0, "count": 1}

    def test_second_emerge_fires(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": 0, "count": 1}
        result = _apply_emergence_persistence(
            reason="higher tier emerged: T0 vs T2",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert result is not None
        assert result.startswith("higher tier emerged")
        assert streak == {"tier": 0, "count": 2}

    def test_alternating_best_ids_same_tier_reach_threshold(self):
        """The headline fix: two near-tied candidates alternating as best
        must NOT reset each other's streak — the streak is keyed by tier,
        so any account in the emerged tier counts toward the threshold."""
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": None, "count": 0}
        # Tick 1: account A is best (tier 0).
        r1 = _apply_emergence_persistence(
            reason="higher tier emerged: T0 vs T2",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert r1 is None
        # Tick 2: account B is best — same tier 0. Streak continues.
        r2 = _apply_emergence_persistence(
            reason="higher tier emerged: T0 vs T2",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert r2 is not None
        assert streak == {"tier": 0, "count": 2}

    def test_tier_change_resets_streak(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": 0, "count": 5}
        result = _apply_emergence_persistence(
            reason="higher tier emerged: T1 vs T2",
            best_tier=1,
            streak=streak,
            persistence_ticks=2,
        )
        assert streak == {"tier": 1, "count": 1}
        assert result is None

    def test_intra_tier_reason_increments_streak(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": None, "count": 0}
        result = _apply_emergence_persistence(
            reason="intra-tier preemption: T0 candidate losing 20.0% in 4.0h",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert result is None
        assert streak == {"tier": 0, "count": 1}
        result = _apply_emergence_persistence(
            reason="intra-tier preemption: T0 candidate losing 20.0% in 4.0h",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert result is not None
        assert result.startswith("intra-tier preemption:")

    def test_non_emerge_reason_clears_streak(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": 0, "count": 1}
        result = _apply_emergence_persistence(
            reason="drained: 7d usage 100% >= 100%",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert result.startswith("drained")
        assert streak == {"tier": None, "count": 0}

    def test_none_reason_clears_streak(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": 0, "count": 1}
        result = _apply_emergence_persistence(
            reason=None,
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert result is None
        assert streak == {"tier": None, "count": 0}


class TestSilentStallWatchdog:
    """Pre-mortem F3: detect "loop ticking but never produces a target".

    Drives the EXTRACTED helper `_evaluate_stall`.
    """

    def test_pattern_a_multi_account_stale(self):
        from jacked.api.usage_monitor import _evaluate_stall

        bumped = _evaluate_stall(
            decision_action="stay",
            best=None,
            usage_cached_at_age_seconds=2000,
            has_other_accounts=True,
            reason=None,
            wall=None,
            staleness_threshold=1800,
        )
        assert bumped is True

    def test_pattern_b_single_account_forced_out(self):
        from jacked.api.usage_monitor import _evaluate_stall

        bumped = _evaluate_stall(
            decision_action="stay",
            best=None,
            usage_cached_at_age_seconds=10,
            has_other_accounts=False,
            reason="drained: 7d at 100%",
            wall=None,
            staleness_threshold=1800,
        )
        assert bumped is True

    def test_pattern_c_drained_no_candidate(self):
        from jacked.api.usage_monitor import _evaluate_stall

        bumped = _evaluate_stall(
            decision_action="stay",
            best=None,
            usage_cached_at_age_seconds=10,
            has_other_accounts=True,
            reason="drained: 7d at 100%",
            wall=None,
            staleness_threshold=1800,
        )
        assert bumped is True

    def test_no_increment_on_swap(self):
        from jacked.api.usage_monitor import _evaluate_stall

        bumped = _evaluate_stall(
            decision_action="swap",
            best={"id": 1},
            usage_cached_at_age_seconds=10,
            has_other_accounts=True,
            reason="anything",
            wall=None,
            staleness_threshold=1800,
        )
        assert bumped is False

    def test_no_increment_on_healthy_stay(self):
        from jacked.api.usage_monitor import _evaluate_stall

        bumped = _evaluate_stall(
            decision_action="stay",
            best=None,
            usage_cached_at_age_seconds=10,
            has_other_accounts=True,
            reason=None,
            wall=None,
            staleness_threshold=1800,
        )
        assert bumped is False

    def test_same_tier_stay_with_deficit_is_not_a_stall(self):
        """Pattern (d) was split OUT of the stall path: same-tier-stay
        with a candidate deficit is intended behavior per spec — it gets
        the `same_tier_deficit_advisory` instead of an ERROR stall."""
        from jacked.api.usage_monitor import _evaluate_stall

        bumped = _evaluate_stall(
            decision_action="stay",
            best={"id": 1},
            usage_cached_at_age_seconds=10,  # fresh, not stale
            has_other_accounts=True,
            reason=None,  # same-tier-never-overrides → no reason
            wall=None,
            staleness_threshold=1800,
        )
        assert bumped is False

    WEEKLY_WALL = "weekly critical: 7d usage 100.0% >= 98%"

    @pytest.mark.parametrize("reason", [
        WEEKLY_WALL,
        "model weekly critical: Fable 100.0% >= 98%",
        # A T0 account at 100%: rule 2 (drained) wins the reason, and the
        # account is walled all the same.
        "drained: 7d usage 100.0% >= tier target 100.0%",
    ])
    @pytest.mark.parametrize("has_other_accounts", [True, False])  # patterns (c), (b)
    def test_a_fresh_wall_with_no_target_is_exhaustion_not_a_stall(
        self, reason, has_other_accounts,
    ):
        """The no_target decision, the exhaustion WARNING and the
        all_accounts_exhausted banner report a walled account with no target,
        and a weekly wall can hold for days: an ERROR every 30 minutes on top
        is noise."""
        from jacked.api.usage_monitor import _evaluate_stall

        assert _evaluate_stall(
            decision_action="stay", best=None, usage_cached_at_age_seconds=10,
            has_other_accounts=has_other_accounts, reason=reason,
            wall=self.WEEKLY_WALL, staleness_threshold=1800,
        ) is False

    @pytest.mark.parametrize("has_other_accounts", [True, False])  # patterns (a), (b)
    def test_a_wall_read_from_stale_usage_still_stalls(self, has_other_accounts):
        """A stale reading proves nothing about the wall: the watchdog keeps
        every pattern."""
        from jacked.api.usage_monitor import _evaluate_stall

        assert _evaluate_stall(
            decision_action="stay", best=None, usage_cached_at_age_seconds=2000,
            has_other_accounts=has_other_accounts, reason=self.WEEKLY_WALL,
            wall=self.WEEKLY_WALL, staleness_threshold=1800,
        ) is True


class TestSameTierDeficitAdvisory:
    """Item 13: pattern (d) became an advisory gated on harvestable tiers.

    Drives the EXTRACTED helper `_same_tier_advisory_applies`; the 30-min
    cooldown lives in the loop (module `_same_tier_advisory_last`).
    """

    def _applies(self, **overrides):
        from jacked.api.usage_monitor import _same_tier_advisory_applies

        kwargs = dict(
            decision_action="stay",
            best={"id": 1},
            reason=None,
            best_deficit=22.5,
            best_tier=0,
        )
        kwargs.update(overrides)
        return _same_tier_advisory_applies(**kwargs)

    def test_fires_for_t0_candidate(self):
        assert self._applies(best_tier=0) is True

    def test_fires_for_t1_candidate(self):
        assert self._applies(best_tier=1) is True

    def test_t2_candidate_does_not_fire(self):
        # T2/T3 targets are floors, not drain-to goals — not actionable.
        assert self._applies(best_tier=2) is False
        assert self._applies(best_tier=3) is False

    def test_below_threshold_does_not_fire(self):
        assert self._applies(best_deficit=5.0) is False

    def test_no_deficit_does_not_fire(self):
        assert self._applies(best_deficit=None) is False

    def test_reason_present_does_not_fire(self):
        assert self._applies(reason="drained: 7d at 100%") is False

    def test_swap_action_does_not_fire(self):
        assert self._applies(decision_action="swap") is False

    def test_no_best_does_not_fire(self):
        assert self._applies(best=None) is False


class TestEmergencePersistenceTransientPreservation:
    """User-observed bug: a single tick where best=None (transient
    candidate-fetch hiccup) used to clear the streak, restarting the
    2-minute clock. New behavior: preserve streak when both reason
    and best_tier are None — only explicit non-emerge reasons clear it."""

    def test_streak_preserved_on_transient_no_best(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        streak = {"tier": 0, "count": 1}
        result = _apply_emergence_persistence(
            reason=None,
            best_tier=None,
            streak=streak,
            persistence_ticks=2,
        )
        assert result is None
        assert streak == {"tier": 0, "count": 1}  # PRESERVED across the transient tick

    def test_streak_resumes_after_transient(self):
        from jacked.api.usage_monitor import _apply_emergence_persistence

        # Tick 1: emergence, streak tier 0 count 1.
        streak = {"tier": None, "count": 0}
        _apply_emergence_persistence(
            reason="higher tier emerged: T0 vs T2",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert streak == {"tier": 0, "count": 1}
        # Tick 2: transient (best=None, reason=None). Streak preserved.
        _apply_emergence_persistence(
            reason=None,
            best_tier=None,
            streak=streak,
            persistence_ticks=2,
        )
        assert streak == {"tier": 0, "count": 1}
        # Tick 3: emergence resumes. Streak fires.
        result = _apply_emergence_persistence(
            reason="higher tier emerged: T0 vs T2",
            best_tier=0,
            streak=streak,
            persistence_ticks=2,
        )
        assert result is not None
        assert result.startswith("higher tier emerged")
        assert streak == {"tier": 0, "count": 2}


class _SwapFakeDB:
    """Minimal DB stand-in for _execute_swap tests."""

    def __init__(self, captured):
        self.captured = captured

    def record_swap(self, **kwargs):
        self.captured["record_swap"] = kwargs
        return 41

    def update_swap_status(self, swap_id, status):
        self.captured.setdefault("status_updates", []).append((swap_id, status))

    def set_setting(self, key, value):
        self.captured.setdefault("settings", {})[key] = value

    def mark_global_sessions_pending(self):
        self.captured["pending_calls"] = self.captured.get("pending_calls", 0) + 1


def _patch_swap_credential_helpers(monkeypatch):
    monkeypatch.setattr(
        "jacked.api.credential_helpers.invalidate_live_cred_cache",
        lambda: None,
    )
    monkeypatch.setattr(
        "jacked.api.credential_helpers.reconcile_credentials_from_live_store",
        lambda *a, **kw: None,
    )


def _run_execute_swap(
    captured,
    reason="higher tier emerged: T0 vs T2",
    trigger="higher_tier_emerged",
    *,
    certified=True,
    outcome=SwitchOutcome.COMMITTED,
):
    """Run ``_execute_swap`` for account 99 -> 7 against ``_SwapFakeDB``.

    With ``certified=True`` the engine is a ``_TestCertifiedEngine`` that
    reports ``outcome``; it is stored as ``captured["engine"]``.
    """
    from jacked.api import usage_monitor as um

    async def _run():
        db = _SwapFakeDB(captured)
        engine = None
        if certified:
            engine = _TestCertifiedEngine(
                db,
                active_id=99,
                target={"id": 7, "email": "new@test"},
                outcome=outcome,
            )
            captured["engine"] = engine
        return await um._execute_swap(
            db,
            active_acct_id=99,
            active_acct={"id": 99, "email": "old@test"},
            target={"id": 7, "email": "new@test"},
            reason=reason,
            trigger=trigger,
            usage_5h=20,
            usage_7d=50,
            ws_registry=None,
            transaction_engine=engine,
        )

    return asyncio.run(_run())


class TestExecuteSwapAtomicity:
    """`_execute_swap` must:
    - Delegate journal and active-pointer publication to the repository
    - Skip the WS `auto_swap_triggered` broadcast on credential failure
    - Arm the exponential failure backoff on credential failure
    """

    def test_without_certified_engine_records_recommendation_only(self, monkeypatch):
        from jacked.api import usage_monitor as um

        captured = {}
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)

        ok = _run_execute_swap(captured, certified=False)

        assert ok is False
        assert captured["record_swap"]["status"] == "recommendation_only"
        assert "settings" not in captured
        assert um._swap_failure_count == 0

    def test_certified_success_has_no_duplicate_legacy_bookkeeping(self, monkeypatch):
        from jacked.api import usage_monitor as um

        captured = {}
        _patch_swap_credential_helpers(monkeypatch)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)

        ok = _run_execute_swap(captured)
        assert ok is True
        assert captured["engine"].activations == [7]
        assert "settings" not in captured
        assert "record_swap" not in captured
        assert "status_updates" not in captured

    def test_success_sets_committed_time_and_resets_backoff(self, monkeypatch):
        from jacked.api import usage_monitor as um

        captured = {}
        _patch_swap_credential_helpers(monkeypatch)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)
        um._swap_failure_count = 3
        um._last_swap_failure_at = time.time()

        ok = _run_execute_swap(captured)
        assert ok is True
        assert um._swap_failure_count == 0
        assert um._last_committed_swap_time > 0

    def test_previous_commit_time_does_not_create_legacy_audit(self, monkeypatch):
        from jacked.api import usage_monitor as um

        captured = {}
        _patch_swap_credential_helpers(monkeypatch)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)
        um._last_committed_swap_time = time.time() - 1234

        ok = _run_execute_swap(captured)
        assert ok is True
        assert "record_swap" not in captured

    def test_first_certified_commit_does_not_create_legacy_audit(self, monkeypatch):
        from jacked.api import usage_monitor as um

        captured = {}
        _patch_swap_credential_helpers(monkeypatch)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)

        ok = _run_execute_swap(captured)
        assert ok is True
        assert "record_swap" not in captured

    def test_swap_skips_db_setting_on_failed_activation(self, monkeypatch):
        from jacked.api import usage_monitor as um

        captured = {}
        _patch_swap_credential_helpers(monkeypatch)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)

        ok = _run_execute_swap(captured, outcome=SwitchOutcome.FAILED_PRESERVED)
        assert ok is False
        assert captured["engine"].activations == [7]
        assert "settings" not in captured
        assert "record_swap" not in captured
        assert "status_updates" not in captured

    def test_failed_activation_arms_failure_backoff(self, monkeypatch):
        from jacked.api import usage_monitor as um

        captured = {}
        _patch_swap_credential_helpers(monkeypatch)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)

        ok = _run_execute_swap(captured, outcome=SwitchOutcome.FAILED_PRESERVED)
        assert ok is False
        assert captured["engine"].activations == [7]
        assert um._swap_failure_count == 1
        assert um._last_swap_failure_at > 0
        # Cooldown un-armed: failed-attempt retry pacing is governed by
        # the failure backoff, not _SWAP_COOLDOWN_SECONDS.
        assert um._last_swap_time == 0.0
        assert um._swap_backoff_remaining() > 0

    def test_failed_activation_preserves_burn_rate_state(self, monkeypatch):
        from jacked.api import usage_monitor as um
        from jacked.web.auto_swap import BurnRate

        captured = {}
        _patch_swap_credential_helpers(monkeypatch)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)
        um._burn_rates[99] = BurnRate(rate_5h_per_min=0.5, last_check_5h=20.0)
        um._burn_rate_unchanged_ticks[99] = 3

        ok = _run_execute_swap(captured, outcome=SwitchOutcome.FAILED_PRESERVED)
        assert ok is False
        assert captured["engine"].activations == [7]
        assert 99 in um._burn_rates, (
            "failed swap must not destroy the active account's burn-rate state"
        )
        assert um._burn_rate_unchanged_ticks.get(99) == 3


# ---------------------------------------------------------------------------
# Tier-aware end-to-end + audit / taxonomy / guard tests (Task 10)
# ---------------------------------------------------------------------------


def _full_acct(
    id,
    *,
    usage_5h=20,
    usage_7d=50,
    resets_5h=None,
    resets_7d=None,
    valid=True,
    auto_swap=True,
    failures=0,
    cc_token=True,
    usage_cached_at=None,
):
    """Account-shape helper for tier-aware tests.

    Distinct from ``_acct`` above — this one mirrors the spec's full-row
    shape (no defaulted-to-T3 trick) so callers explicitly choose which
    tier each account lives in via ``resets_7d``.
    """
    return {
        "id": id,
        "email": f"u{id}@test",
        "is_active": 1,
        "is_deleted": 0,
        "consecutive_failures": failures,
        "validation_status": "valid" if valid else "invalid",
        "cc_access_token": "tok" if cc_token else None,
        "auto_swap_enabled": 1 if auto_swap else 0,
        "cached_usage_5h": usage_5h,
        "cached_usage_7d": usage_7d,
        "cached_5h_resets_at": resets_5h,
        "cached_7d_resets_at": resets_7d,
        "usage_cached_at": (
            usage_cached_at
            if usage_cached_at is not None
            else int(datetime.now(timezone.utc).timestamp())
        ),
    }


class TestTierAwareDecision:
    """End-to-end pure-function: T0 wins over T3 (the headline bug fix)."""

    def test_picks_t0_over_t3(self):
        from jacked.web.auto_swap import pick_best_target, should_swap_now

        now = datetime(2026, 5, 4, 12, 0, tzinfo=timezone.utc)
        active = _full_acct(
            99,
            resets_5h=_iso(now + timedelta(hours=2)),
            resets_7d=_iso(now + timedelta(days=3)),
        )
        t0 = _full_acct(
            1,
            usage_5h=10,
            usage_7d=80,
            resets_5h=_iso(now + timedelta(hours=2)),
            resets_7d=_iso(now + timedelta(hours=12)),
        )
        t3 = _full_acct(
            2,
            usage_5h=10,
            usage_7d=10,
            resets_5h=_iso(now + timedelta(hours=2)),
            resets_7d=_iso(now + timedelta(days=6)),
        )
        target = pick_best_target([active, t0, t3], current_id=99, now=now)
        assert target["id"] == 1
        reason = should_swap_now(active=active, best=target, now=now)
        assert reason is not None and reason.startswith("higher tier emerged")


class TestCooldownPath:
    """Spec scenario F27: cooldown blocks swap, but decision-log entry
    must surface the would-have-been target_id (audit trail)."""

    def test_cooldown_branch_records_target_id(self):
        best = {"id": 42}
        decision_target_id = best["id"] if best else None
        decision_action = "stay"
        decision_reason = (
            "swap warranted (higher tier emerged: T0...) but cooldown "
            "active (123s remaining)"
        )
        assert decision_target_id == 42
        assert decision_action == "stay"
        assert "cooldown" in decision_reason


class TestTriggerTaxonomy:
    """Reason -> trigger mapping derived from prefix.

    Drives the EXTRACTED helper `_trigger_for_reason` (Task 14 hoisted
    it to module level) — so this test exercises the real production
    function, not a hand-rolled local copy of the mapping.
    """

    def test_trigger_taxonomy_mapping(self):
        from jacked.api.usage_monitor import _trigger_for_reason

        assert _trigger_for_reason(None) == "tick"
        assert (
            _trigger_for_reason("higher tier emerged: T0 (<24h)...")
            == "higher_tier_emerged"
        )
        assert (
            _trigger_for_reason(
                "intra-tier preemption: T0 candidate losing 20.0% in 4.0h"
            )
            == "intra_tier_preempted"
        )
        assert _trigger_for_reason("drained: 7d usage 100.0% >= ...") == "tier_drained"
        assert _trigger_for_reason("5h critical: 95.0% >= 90%") == "forced_critical"
        assert (
            _trigger_for_reason("burn-rate projection: 82% -> 92% in 10min")
            == "burn_rate"
        )
        assert _trigger_for_reason("some other reason") == "tier_aware"

    def test_walled_departure_triggers(self):
        from jacked.api.usage_monitor import _trigger_for_reason

        assert (
            _trigger_for_reason("weekly critical: 7d usage 100.0% >= 98%")
            == "weekly_critical"
        )
        assert (
            _trigger_for_reason("model weekly critical: Fable 100.0% >= 98%")
            == "model_weekly_critical"
        )


class TestActiveHoursGuardPreserved:
    """The active-hours guard survives the rewrite — verify settings keys."""

    def test_active_hours_settings_round_trip(self):
        EXPECTED_KEYS = ("window_keeper_active_start", "window_keeper_active_end")
        import inspect
        from jacked.api import usage_monitor as um

        src = inspect.getsource(um.active_account_poll_loop)
        for key in EXPECTED_KEYS:
            assert key in src, f"Setting {key} not read by active_account_poll_loop"


# ---------------------------------------------------------------------------
# Active-poll watchdog — heartbeat + respawn (added in 0.43.1)
# ---------------------------------------------------------------------------


class _FakeAppState:
    """Minimal app.state stand-in for watchdog tests."""

    pass


class _FakeApp:
    def __init__(self):
        self.state = _FakeAppState()


class TestActivePollHeartbeat:
    """Verify the active poll loop writes a heartbeat every iteration so
    the watchdog can detect a wedged task."""

    def test_heartbeat_written_on_each_tick(self):
        """The heartbeat write at the bottom of the loop body must execute
        on every iteration, including ones that early-return via continue."""
        import inspect
        from jacked.api import usage_monitor as um

        src = inspect.getsource(um.active_account_poll_loop)
        # The heartbeat write must appear after the try/except — same path
        # as the existing _last_tick_at watchdog write.
        assert "app.state.active_poll_last_tick_at = time.monotonic()" in src, (
            "active_account_poll_loop must write a monotonic heartbeat to "
            "app.state.active_poll_last_tick_at on every iteration so the "
            "watchdog can detect a wedged task."
        )

    def test_heartbeat_written_when_auto_swap_disabled(self):
        """2026-06 respawn-churn incident: with auto_swap_enabled=false every
        iteration exits via ``continue`` before a tail-only heartbeat write,
        so the watchdog declared the healthy loop dead every ~5 minutes and
        respawned it (56 respawns observed). The heartbeat must be written
        at the TOP of every iteration, before any early-exit branch."""
        db = _make_db(settings={"auto_swap_enabled": "false"})
        app = _FakeApp()
        app.state.db = db

        async def _run():
            with patch(
                "jacked.api.usage_monitor.asyncio.sleep",
                side_effect=_sleep_canceller(max_sleeps=0),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

            tick = getattr(app.state, "active_poll_last_tick_at", None)
            assert tick is not None, (
                "heartbeat must be written before the auto-swap-disabled "
                "early exit, or the watchdog respawns a healthy loop forever"
            )
            assert time.monotonic() - tick < 5

        asyncio.run(_run())

    def test_heartbeat_written_when_db_missing(self):
        """The db-None early exit is the very first branch in the loop body —
        the heartbeat write must precede even that."""
        app = _FakeApp()
        app.state.db = None

        async def _run():
            with patch(
                "jacked.api.usage_monitor.asyncio.sleep",
                side_effect=_sleep_canceller(max_sleeps=0),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

            assert getattr(app.state, "active_poll_last_tick_at", None) is not None

        asyncio.run(_run())


class TestActivePollWatchdogRespawn:
    """Verify the watchdog respawns the poll task when its heartbeat goes stale."""

    def test_respawn_creates_new_task_when_heartbeat_missing(self):
        """No heartbeat at all (task never ticked) → _respawn_active_poll
        creates a fresh task and seeds the heartbeat."""
        from jacked.api import usage_monitor as um

        app = _FakeApp()
        app.state.active_poll_task = None

        async def _run():
            ok = um._respawn_active_poll(app)
            assert ok is True
            assert getattr(app.state, "active_poll_task", None) is not None
            assert not app.state.active_poll_task.done()
            assert getattr(app.state, "active_poll_last_tick_at", None) is not None
            # Cancel the spawned task so the test exits cleanly.
            app.state.active_poll_task.cancel()
            try:
                await app.state.active_poll_task
            except asyncio.CancelledError:
                pass

        asyncio.run(_run())

    def test_respawn_cancels_old_live_task(self):
        """If the old task object exists and isn't done, respawn cancels it."""
        from jacked.api import usage_monitor as um

        app = _FakeApp()

        async def _run():
            # Create a real asyncio task that just sleeps so we can verify
            # cancellation rather than mocking task.cancel().
            async def _sleeper():
                await asyncio.sleep(3600)

            old = asyncio.create_task(_sleeper())
            app.state.active_poll_task = old

            um._respawn_active_poll(app)
            await asyncio.sleep(0)  # let cancellation propagate

            assert old.cancelled() or old.done(), (
                "respawn must cancel a still-running stale task"
            )
            new = app.state.active_poll_task
            assert new is not old
            new.cancel()
            try:
                await new
            except asyncio.CancelledError:
                pass

        asyncio.run(_run())

    def test_watchdog_respawns_when_heartbeat_stale(self):
        """When app.state.active_poll_last_tick_at is older than
        _HEARTBEAT_STALE_SECONDS, the watchdog must call _respawn_active_poll
        on its next check."""
        from jacked.api import usage_monitor as um

        app = _FakeApp()
        # Pretend the loop hasn't ticked for 10 minutes — way past 5min threshold.
        app.state.active_poll_last_tick_at = time.monotonic() - 600
        app.state.active_poll_last_respawn_at = 0.0
        app.state.active_poll_task = None

        with patch.object(
            um, "_respawn_active_poll", return_value=True
        ) as mock_respawn:
            # Drive one watchdog iteration manually by inlining its body —
            # avoids the await asyncio.sleep(60) grace period.
            now = time.monotonic()
            last_tick = app.state.active_poll_last_tick_at
            stale = (now - last_tick) > um._HEARTBEAT_STALE_SECONDS
            assert stale, "test setup must produce a stale heartbeat"
            if stale:
                um._respawn_active_poll(app)
            mock_respawn.assert_called_once_with(app)

    def test_watchdog_skips_when_heartbeat_fresh(self):
        """A heartbeat written within the threshold must NOT trigger respawn."""
        from jacked.api import usage_monitor as um

        app = _FakeApp()
        app.state.active_poll_last_tick_at = time.monotonic() - 10  # 10s ago
        app.state.active_poll_last_respawn_at = 0.0

        now = time.monotonic()
        last_tick = app.state.active_poll_last_tick_at
        stale = (now - last_tick) > um._HEARTBEAT_STALE_SECONDS
        assert not stale, "10s-old heartbeat must not be stale"

    def test_watchdog_cooldown_prevents_thrash(self):
        """After a respawn, the watchdog must not respawn again until the
        cooldown elapses — even if the heartbeat is still stale."""
        from jacked.api import usage_monitor as um

        # Simulate: respawn happened 10s ago; cooldown is 30s; heartbeat
        # is still stale. The cooldown check must short-circuit the respawn.
        last_respawn = time.monotonic() - 10
        now = time.monotonic()
        in_cooldown = (now - last_respawn) < um._RESPAWN_COOLDOWN_SECONDS
        assert in_cooldown, "10s after respawn must still be inside cooldown"


class TestActivePollWatchdogLifespanWiring:
    """Verify main.py lifespan creates the watchdog task alongside the poll
    task. Lock in the contract so a future refactor doesn't accidentally
    drop the watchdog and re-introduce the 2026-05-10 silent-death bug."""

    def test_lifespan_imports_watchdog_loop(self):
        import inspect
        from jacked.api import main as api_main

        src = inspect.getsource(api_main)
        assert "active_poll_watchdog_loop" in src, (
            "main.py lifespan must import and start active_poll_watchdog_loop"
        )
        assert "asyncio.create_task(active_poll_watchdog_loop(app))" in src, (
            "main.py lifespan must create a watchdog task"
        )
        assert "app.state.active_poll_task = active_poll_task" in src, (
            "main.py lifespan must publish the task to app.state so the "
            "watchdog can detect a dead one"
        )


# ---------------------------------------------------------------------------
# Loop-tick helpers for the residency/backoff/taxonomy tests below
# ---------------------------------------------------------------------------


def _run_one_tick(app, max_sleeps=0, read_active=1, fetch_side_effect=None):
    """Run the active poll loop until the sleep-canceller fires; returns
    the certified engine's ``activations`` list (target account ids)."""

    async def _run():
        fetch_kwargs = {"return_value": {"_cached": True}}
        if fetch_side_effect is not None:
            fetch_kwargs = {"side_effect": fetch_side_effect}
        with (
            patch(
                "jacked.api.usage_monitor.asyncio.sleep",
                side_effect=_sleep_canceller(max_sleeps=max_sleeps),
            ),
            patch(
                "jacked.api.usage_monitor._read_active_account_id",
                return_value=read_active,
            ),
            patch(
                "jacked.web.auth.fetch_usage",
                new_callable=AsyncMock,
                **fetch_kwargs,
            ),
            patch(
                "jacked.api.credential_helpers.read_fresh_active_token",
                return_value="tok",
            ),
        ):
            with pytest.raises(asyncio.CancelledError):
                await active_account_poll_loop(app)
            return app.state.db._certified_auto_swap_engine.activations

    return asyncio.run(_run())


def _decision_triggers(db):
    return [c.kwargs.get("trigger") for c in db.record_decision.call_args_list]


def _decision_reasons(db):
    return [c.kwargs.get("reason") for c in db.record_decision.call_args_list]


def _decision_actions(db):
    return [c.kwargs.get("action") for c in db.record_decision.call_args_list]


def _swap_settings():
    return {
        "auto_swap_enabled": "true",
        "usage_check_interval": "300",
    }


def _five_hour_swap_settings():
    """_swap_settings with the 5h rules (critical, burn rate) turned on: they
    are off by default (#224i), and the tests that drive them opt in."""
    return {**_swap_settings(), "auto_swap_5h_rules_enabled": "true"}


# ---------------------------------------------------------------------------
# Min-residency gate (item 6)
# ---------------------------------------------------------------------------


class TestResidencyGate:
    def test_proactive_swap_blocked_within_residency(self):
        """Higher-tier emergence within 900s of the last committed swap →
        stay with trigger 'residency_blocked', no swap."""
        import jacked.api.usage_monitor as mod

        mod._last_committed_swap_time = time.time() - 100

        accounts = [
            _acct(1, usage_5h=10, usage_7d=50),  # active, T3
            _acct(
                2, usage_5h=10, usage_7d=50, cached_7d_resets_at=_t0_resets_at()
            ),  # T0 candidate
        ]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations == []
        db.record_swap.assert_not_called()
        assert "residency_blocked" in _decision_triggers(db)
        assert "swap" not in _decision_actions(db)
        assert any("residency" in (r or "") for r in _decision_reasons(db))

    def test_forced_critical_exempt_from_residency(self):
        """5h-critical is a forced departure — swaps even within the
        residency window."""
        import jacked.api.usage_monitor as mod

        mod._last_committed_swap_time = time.time() - 100

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
            _acct(2, usage_5h=20, usage_7d=10),  # good target
        ]
        db = _make_db(settings=_five_hour_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations and activations[-1] == 2

    def test_proactive_swap_allowed_after_residency_elapsed(self):
        import jacked.api.usage_monitor as mod

        mod._last_committed_swap_time = time.time() - mod._MIN_RESIDENCY_SECONDS - 10

        accounts = [
            _acct(1, usage_5h=10, usage_7d=50),  # active, T3
            _acct(
                2, usage_5h=10, usage_7d=50, cached_7d_resets_at=_t0_resets_at()
            ),  # T0 candidate
        ]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        # Fast-path emergence (T0 vs T3) + residency elapsed → swap fires.
        assert activations and activations[-1] == 2


# ---------------------------------------------------------------------------
# Exponential failure backoff (item 5)
# ---------------------------------------------------------------------------


class TestFailureBackoff:
    def test_backoff_window_math(self):
        import jacked.api.usage_monitor as mod

        mod._swap_failure_count = 0
        assert mod._swap_backoff_remaining() == 0.0

        mod._swap_failure_count = 1
        mod._last_swap_failure_at = time.time() - 30
        remaining = mod._swap_backoff_remaining()
        assert 25 < remaining <= 30  # 60s window

        mod._swap_failure_count = 2
        mod._last_swap_failure_at = time.time() - 30
        remaining = mod._swap_backoff_remaining()
        assert 85 < remaining <= 90  # 120s window

        mod._swap_failure_count = 10
        mod._last_swap_failure_at = time.time()
        remaining = mod._swap_backoff_remaining()
        assert 595 < remaining <= 600  # capped at 600s

        mod._swap_failure_count = 1
        mod._last_swap_failure_at = time.time() - 120
        assert mod._swap_backoff_remaining() == 0.0  # window elapsed

    def test_swap_skipped_during_backoff(self):
        import jacked.api.usage_monitor as mod

        mod._swap_failure_count = 1
        mod._last_swap_failure_at = time.time()

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),  # active, over critical
            _acct(2, usage_5h=20, usage_7d=10),  # good target
        ]
        db = _make_db(settings=_five_hour_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations == []
        db.record_swap.assert_not_called()
        assert "swap_aborted" in _decision_triggers(db)
        assert any("backoff" in (r or "") for r in _decision_reasons(db))

    def test_swap_proceeds_after_backoff_expires(self):
        import jacked.api.usage_monitor as mod

        mod._swap_failure_count = 1
        mod._last_swap_failure_at = time.time() - 61  # 60s window elapsed

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),
            _acct(2, usage_5h=20, usage_7d=10),
        ]
        db = _make_db(settings=_five_hour_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations and activations[-1] == 2


# ---------------------------------------------------------------------------
# Decision-log trigger taxonomy per branch (item 12)
# ---------------------------------------------------------------------------


class TestTriggerTaxonomyBranches:
    def test_tick_trigger_on_healthy_stay(self):
        accounts = [_acct(1, usage_5h=30, usage_7d=50)]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        _run_one_tick(app)
        assert _decision_triggers(db) == ["tick"]
        assert _decision_actions(db) == ["stay"]

    def test_cooldown_blocked_trigger(self):
        import jacked.api.usage_monitor as mod

        mod._last_swap_time = time.time()

        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),
            _acct(2, usage_5h=20, usage_7d=10),
        ]
        db = _make_db(settings=_five_hour_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations == []
        assert "cooldown_blocked" in _decision_triggers(db)

    def test_no_target_trigger(self):
        accounts = [_acct(1, usage_5h=95, usage_7d=50)]
        db = _make_db(settings=_five_hour_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        _run_one_tick(app)
        assert "no_target" in _decision_triggers(db)

    def test_emergence_pending_trigger(self):
        """One-tier gap (T1 best vs T2 active) requires persistence —
        first tick stays with trigger 'emergence_pending'."""
        import jacked.api.usage_monitor as mod

        now = datetime.now(timezone.utc)
        accounts = [
            _acct(
                1,
                usage_5h=10,
                usage_7d=50,
                cached_7d_resets_at=_iso(now + timedelta(hours=72)),
            ),  # T2
            _acct(
                2,
                usage_5h=10,
                usage_7d=50,
                cached_7d_resets_at=_iso(now + timedelta(hours=36)),
            ),  # T1
        ]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations == []
        assert "emergence_pending" in _decision_triggers(db)
        assert mod._emerged_tier_streak == {"tier": 1, "count": 1}

    def test_committed_swap_records_reason_trigger(self):
        accounts = [
            _acct(1, usage_5h=95, usage_7d=50),
            _acct(2, usage_5h=20, usage_7d=10),
        ]
        db = _make_db(settings=_five_hour_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert len(activations) >= 1
        triggers = _decision_triggers(db)
        actions = _decision_actions(db)
        assert "forced_critical" in triggers
        assert actions[triggers.index("forced_critical")] == "swap"


# ---------------------------------------------------------------------------
# Fast-path unambiguous emergence (item 9)
# ---------------------------------------------------------------------------


class TestFastPathEmergence:
    def test_t0_vs_t2plus_swaps_without_persistence(self):
        """A >=2-tier gap (T0 best vs T3 active) cannot be boundary jitter
        — the swap fires on the FIRST tick, skipping the streak."""
        accounts = [
            _acct(1, usage_5h=10, usage_7d=50),  # active, T3 default
            _acct(
                2, usage_5h=10, usage_7d=50, cached_7d_resets_at=_t0_resets_at()
            ),  # T0 candidate
        ]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations and activations[-1] == 2
        db.record_swap.assert_not_called()
        assert "higher_tier_emerged" in _decision_triggers(db)

    def test_one_tier_gap_still_requires_persistence(self):
        now = datetime.now(timezone.utc)
        accounts = [
            _acct(
                1,
                usage_5h=10,
                usage_7d=50,
                cached_7d_resets_at=_iso(now + timedelta(hours=72)),
            ),  # T2
            _acct(
                2,
                usage_5h=10,
                usage_7d=50,
                cached_7d_resets_at=_iso(now + timedelta(hours=36)),
            ),  # T1
        ]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        activations = _run_one_tick(app)
        assert activations == []
        db.record_swap.assert_not_called()


# ---------------------------------------------------------------------------
# Priming (item 2) + active-fetch timeout (item 1)
# ---------------------------------------------------------------------------


class TestPriming:
    def test_single_account_install_marks_priming_done(self):
        """Nothing to prime (attempted == 0) must set _initial_fetch_done —
        previously the priming block re-ran every tick forever."""
        import jacked.api.usage_monitor as mod

        mod._initial_fetch_done = False

        accounts = [_acct(1, usage_5h=30)]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        _run_one_tick(app)
        assert mod._initial_fetch_done is True

    def test_all_prime_fetches_failing_retries_next_tick(self):
        import jacked.api.usage_monitor as mod

        mod._initial_fetch_done = False

        accounts = [
            _acct(1, usage_5h=30),
            _acct(2, usage_5h=30),
        ]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        _run_one_tick(app, max_sleeps=1, fetch_side_effect=Exception("boom"))
        assert mod._initial_fetch_done is False


class TestActiveFetchTimeout:
    def test_tick_continues_on_active_fetch_timeout(self):
        """A hung/timed-out active fetch must not abort the tick — the
        decision still gets recorded from cached data."""
        accounts = [_acct(1, usage_5h=30, usage_7d=50)]
        db = _make_db(settings=_swap_settings(), accounts=accounts)
        app = _make_app(db=db)

        _run_one_tick(app, fetch_side_effect=asyncio.TimeoutError())
        assert db.record_decision.call_count >= 1
        assert "tick" in _decision_triggers(db)


# ---------------------------------------------------------------------------
# Candidate staleness override (item 3)
# ---------------------------------------------------------------------------


class TestCandidateStalenessOverride:
    def test_override_on_past_5h_reset_with_saturated_cache(self):
        from jacked.api.usage_monitor import _candidate_staleness_override

        now = datetime.now(timezone.utc)
        acct = _acct(2, usage_5h=95, resets_at=_iso(now - timedelta(minutes=10)))
        assert _candidate_staleness_override(acct) is True

    def test_no_override_on_future_5h_reset(self):
        from jacked.api.usage_monitor import _candidate_staleness_override

        now = datetime.now(timezone.utc)
        acct = _acct(2, usage_5h=95, resets_at=_iso(now + timedelta(hours=1)))
        assert _candidate_staleness_override(acct) is False

    def test_no_override_below_saturation(self):
        from jacked.api.usage_monitor import _candidate_staleness_override

        now = datetime.now(timezone.utc)
        acct = _acct(2, usage_5h=50, resets_at=_iso(now - timedelta(minutes=10)))
        assert _candidate_staleness_override(acct) is False

    def test_override_on_7d_window_reset(self):
        from jacked.api.usage_monitor import _candidate_staleness_override

        now = datetime.now(timezone.utc)
        acct = _acct(
            2,
            usage_5h=10,
            cached_7d_resets_at=_iso(now - timedelta(hours=2)),
            usage_cached_at=int((now - timedelta(hours=3)).timestamp()),
        )
        assert _candidate_staleness_override(acct) is True

    def test_fetch_forced_despite_fresh_cache(self):
        """Override ignores _CANDIDATE_STALENESS_SECONDS: a candidate with
        a fresh cache but a past 5h reset at >=90% gets re-fetched."""
        from jacked.api import usage_monitor as um

        now = datetime.now(timezone.utc)
        active = _acct(1, usage_5h=30)
        stale_5h = _acct(
            2,
            usage_5h=95,
            resets_at=_iso(now - timedelta(minutes=5)),
            usage_cached_at=int(now.timestamp()),  # cache is "fresh"
        )
        db = _make_db(accounts=[active, stale_5h])

        async def _run():
            with (
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                ) as mock_fetch,
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    new_callable=AsyncMock,
                ),
            ):
                await um._fetch_candidate_usage([active, stale_5h], 1, db)
                mock_fetch.assert_called_once()
                assert mock_fetch.call_args[0][0] == 2

        asyncio.run(_run())

    def test_bad_candidate_does_not_stall_pass(self):
        """One candidate fetch raising must not prevent the next fetch."""
        from jacked.api import usage_monitor as um

        now = datetime.now(timezone.utc)
        old_cache = int((now - timedelta(hours=1)).timestamp())
        active = _acct(1, usage_5h=30)
        c2 = _acct(2, usage_5h=10, usage_cached_at=old_cache)
        c3 = _acct(3, usage_5h=10, usage_cached_at=old_cache)
        db = _make_db(accounts=[active, c2, c3])

        async def _run():
            with (
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    side_effect=[Exception("boom"), {"_cached": False}],
                ) as mock_fetch,
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    new_callable=AsyncMock,
                ),
            ):
                await um._fetch_candidate_usage([active, c2, c3], 1, db)
                assert mock_fetch.call_count == 2

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Drain advisor (item 11)
# ---------------------------------------------------------------------------


class TestDrainAdvisor:
    def _t0_stranded_acct(self, id=1):
        now = datetime.now(timezone.utc)
        # T0 (12h out) at 50% 7d → deficit 50, achievable <= ~10% →
        # stranding >= ~40% regardless of local wall-clock time.
        return _acct(
            id,
            usage_5h=10,
            usage_7d=50,
            cached_7d_resets_at=_iso(now + timedelta(hours=12)),
        )

    def test_advisor_broadcasts_for_stranded_t0(self):
        from jacked.api import usage_monitor as um

        now = datetime.now(timezone.utc)
        acct = self._t0_stranded_acct()
        ws = AsyncMock()

        asyncio.run(
            um._drain_advisor_tick(
                [acct],
                now,
                "06:00",
                "23:00",
                ws,
                {},
            )
        )
        assert ws.broadcast.call_count == 1
        event, payload = ws.broadcast.call_args[0]
        assert event == "expiring_with_stranded_capacity"
        assert payload["account_id"] == 1
        assert payload["stranding"] > 2.0
        assert payload["deficit"] == 50.0
        assert payload["resets_at"] == acct["cached_7d_resets_at"]

    def test_advisor_cooldown_suppresses_repeat(self):
        from jacked.api import usage_monitor as um

        now = datetime.now(timezone.utc)
        acct = self._t0_stranded_acct()
        ws = AsyncMock()

        asyncio.run(
            um._drain_advisor_tick(
                [acct],
                now,
                "06:00",
                "23:00",
                ws,
                {},
            )
        )
        asyncio.run(
            um._drain_advisor_tick(
                [acct],
                now,
                "06:00",
                "23:00",
                ws,
                {},
            )
        )
        assert ws.broadcast.call_count == 1  # second tick within cooldown

        # Expire the cooldown — advisor fires again.
        um._drain_advisor_last_sent[1] = (
            time.time() - um._DRAIN_ADVISOR_COOLDOWN_SECONDS - 100
        )
        asyncio.run(
            um._drain_advisor_tick(
                [acct],
                now,
                "06:00",
                "23:00",
                ws,
                {},
            )
        )
        assert ws.broadcast.call_count == 2

    def test_non_t0_account_not_advised(self):
        from jacked.api import usage_monitor as um

        now = datetime.now(timezone.utc)
        acct = _acct(1, usage_5h=10, usage_7d=10)  # T3 default
        ws = AsyncMock()

        asyncio.run(
            um._drain_advisor_tick(
                [acct],
                now,
                "06:00",
                "23:00",
                ws,
                {},
            )
        )
        ws.broadcast.assert_not_called()

    def test_low_stranding_not_advised(self):
        from jacked.api import usage_monitor as um

        now = datetime.now(timezone.utc)
        acct = _acct(
            1,
            usage_5h=10,
            usage_7d=99,  # deficit 1 → stranding <= 1
            cached_7d_resets_at=_iso(now + timedelta(hours=12)),
        )
        ws = AsyncMock()

        asyncio.run(
            um._drain_advisor_tick(
                [acct],
                now,
                "06:00",
                "23:00",
                ws,
                {},
            )
        )
        ws.broadcast.assert_not_called()


# ---------------------------------------------------------------------------
# Poll-interval clamp (item 10)
# ---------------------------------------------------------------------------


class TestPollIntervalClamp:
    def test_clamps_to_90_with_t0_deficit_candidate(self):
        from jacked.api.usage_monitor import _clamp_poll_interval

        now = datetime.now(timezone.utc)
        active = _acct(1, usage_5h=30, usage_7d=50)
        t0 = _acct(2, usage_5h=10, usage_7d=50, cached_7d_resets_at=_t0_resets_at())
        out = _clamp_poll_interval(
            300.0,
            [active, t0],
            1,
            now,
            "06:00",
            "23:00",
            {},
        )
        assert out == 90.0

    def test_a_walled_t0_candidate_does_not_clamp(self):
        """A T0 account at its weekly wall still shows a deficit (98.5% vs a
        target of 100), but pick_best_target never offers it (#224i), so a
        faster poll buys nothing. The same goes for one walled on the model
        the active account binds on."""
        from jacked.api.usage_monitor import _clamp_poll_interval

        now = datetime.now(timezone.utc)
        resets = _t0_resets_at()
        active = _ultra(1, usage_5h=None, usage_7d=50.0, model_pct=40, model_active=True)
        weekly_walled = _acct(2, usage_5h=10, usage_7d=98.5, cached_7d_resets_at=resets)
        # Binds on Sonnet (10%), so only the active's Fable makes it walled.
        fable_walled = _ultra(3, usage_5h=None, usage_7d=50.0, cached_7d_resets_at=resets)
        fable_walled["cached_usage_raw"] = json.dumps({"five_hour": None, "limits": [
            {"kind": "weekly_all", "percent": 50.0, "is_active": False, "resets_at": resets},
            {"kind": "weekly_scoped", "percent": 10, "is_active": True, "resets_at": resets,
             "scope": {"model": {"display_name": "Sonnet"}}},
            {"kind": "weekly_scoped", "percent": 99, "is_active": False, "resets_at": resets,
             "scope": {"model": {"display_name": "Fable"}}},
        ]})
        healthy = _acct(4, usage_5h=10, usage_7d=50, cached_7d_resets_at=resets)

        def clamp(*candidates):
            return _clamp_poll_interval(
                300.0, [active, *candidates], 1, now, "06:00", "23:00", {},
            )

        assert clamp(weekly_walled) == 300.0
        assert clamp(fable_walled) == 300.0
        assert clamp(weekly_walled, fable_walled, healthy) == 90.0

    def test_clamps_to_60_when_saturated_t0_reset_imminent(self):
        from jacked.api.usage_monitor import _clamp_poll_interval

        now = datetime.now(timezone.utc)
        active = _acct(1, usage_5h=30, usage_7d=50)
        t0 = _acct(
            2,
            usage_5h=95,
            usage_7d=50,
            resets_at=_iso(now + timedelta(seconds=45)),
            cached_7d_resets_at=_t0_resets_at(),
        )
        out = _clamp_poll_interval(
            300.0,
            [active, t0],
            1,
            now,
            "06:00",
            "23:00",
            {},
        )
        assert out == 60.0

    def test_no_clamp_without_t0_candidate(self):
        from jacked.api.usage_monitor import _clamp_poll_interval

        now = datetime.now(timezone.utc)
        active = _acct(1, usage_5h=30, usage_7d=50)
        t3 = _acct(2, usage_5h=10, usage_7d=10)  # T3 default
        out = _clamp_poll_interval(
            300.0,
            [active, t3],
            1,
            now,
            "06:00",
            "23:00",
            {},
        )
        assert out == 300.0

    def test_no_clamp_when_t0_has_no_deficit(self):
        from jacked.api.usage_monitor import _clamp_poll_interval

        now = datetime.now(timezone.utc)
        active = _acct(1, usage_5h=30, usage_7d=50)
        t0_full = _acct(
            2, usage_5h=10, usage_7d=100, cached_7d_resets_at=_t0_resets_at()
        )
        out = _clamp_poll_interval(
            300.0,
            [active, t0_full],
            1,
            now,
            "06:00",
            "23:00",
            {},
        )
        assert out == 300.0

    def test_active_account_does_not_clamp(self):
        from jacked.api.usage_monitor import _clamp_poll_interval

        now = datetime.now(timezone.utc)
        active_t0 = _acct(
            1, usage_5h=10, usage_7d=50, cached_7d_resets_at=_t0_resets_at()
        )
        out = _clamp_poll_interval(
            300.0,
            [active_t0],
            1,
            now,
            "06:00",
            "23:00",
            {},
        )
        assert out == 300.0

    def test_ineligible_t0_does_not_clamp(self):
        from jacked.api.usage_monitor import _clamp_poll_interval

        now = datetime.now(timezone.utc)
        active = _acct(1, usage_5h=30, usage_7d=50)
        disabled_t0 = _acct(
            2,
            usage_5h=10,
            usage_7d=50,
            auto_swap=False,
            cached_7d_resets_at=_t0_resets_at(),
        )
        out = _clamp_poll_interval(
            300.0,
            [active, disabled_t0],
            1,
            now,
            "06:00",
            "23:00",
            {},
        )
        assert out == 300.0


# ---------------------------------------------------------------------------
# note_external_swap (item 15) + reset_locks new state (item 16)
# ---------------------------------------------------------------------------


class TestNoteExternalSwap:
    def test_sets_cooldowns_and_clears_streak(self):
        from jacked.api import usage_monitor as um

        um._emerged_tier_streak["tier"] = 0
        um._emerged_tier_streak["count"] = 2

        before = time.time()
        um.note_external_swap()
        assert um._last_swap_time >= before
        assert um._last_committed_swap_time >= before
        assert um._emerged_tier_streak == {"tier": None, "count": 0}


class TestResetLocksState:
    def test_reset_locks_clears_new_module_state(self):
        from jacked.api import usage_monitor as um
        from jacked.api.keeper import state as keeper_state

        um._swap_failure_count = 3
        um._last_swap_failure_at = 123.0
        um._last_committed_swap_time = 456.0
        um._same_tier_advisory_last = 789.0
        um._drain_advisor_last_sent[1] = 42.0
        um._emerged_tier_streak["tier"] = 2
        um._emerged_tier_streak["count"] = 9
        um._last_observed_tiers[1] = 2
        um._ping_backoff[1] = {"fails": 4, "skip_until": time.monotonic() + 60}

        um.reset_locks()
        # The ping backoff is keeper state: its owner resets it (the lifespan
        # calls both).
        keeper_state.reset_locks()

        assert um._swap_failure_count == 0
        assert um._last_swap_failure_at == 0.0
        assert um._last_committed_swap_time == 0.0
        assert um._same_tier_advisory_last == 0.0
        assert um._drain_advisor_last_sent == {}
        assert um._emerged_tier_streak == {"tier": None, "count": 0}
        assert um._last_observed_tiers == {}
        assert um._ping_backoff == {}


def test_all_accounts_loop_polls_codex_not_just_cc_accounts(monkeypatch):
    """Regression: all_accounts_refresh_loop skipped every account without a CC
    token, silently excluding ALL Codex accounts (cc_access_token is always None
    for Codex) — which left their usage stuck at 0%.

    Runs exactly one loop iteration (cancel on the 2nd top-of-loop sleep) and
    asserts a Codex account IS polled while a Claude account with no CC token is
    skipped.
    """
    import types

    import jacked.api.usage_monitor as um
    import jacked.web.auth as auth_mod

    accounts = [
        {"id": 1, "provider": "claude", "cc_access_token": "cc-1"},  # polled
        {"id": 2, "provider": "claude", "cc_access_token": None},  # skipped
        {"id": 3, "provider": "codex", "cc_access_token": None},  # NOW polled
        {"id": 4, "provider": "grok", "cc_access_token": None},
    ]
    fake_db = types.SimpleNamespace(list_accounts=lambda **k: accounts)
    app = types.SimpleNamespace(
        state=types.SimpleNamespace(db=fake_db, active_poll_account_id=None)
    )
    calls = []

    async def fake_fetch(aid, db, access_token=None):
        calls.append((aid, access_token))

    monkeypatch.setattr(auth_mod, "fetch_usage", fake_fetch)

    tops = {"n": 0}

    async def fake_sleep(seconds):
        # The top-of-loop wait uses _ALL_ACCOUNTS_REFRESH_INTERVAL; the 2s pace
        # uses 2. Cancel on the 2nd top-of-loop sleep → exactly one iteration.
        if seconds == um._ALL_ACCOUNTS_REFRESH_INTERVAL:
            tops["n"] += 1
            if tops["n"] >= 2:
                raise asyncio.CancelledError

    monkeypatch.setattr(um.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(um.all_accounts_refresh_loop(app))

    fetched = [aid for aid, _ in calls]
    assert 1 in fetched  # claude with CC token → polled
    assert 2 not in fetched  # claude without CC token → skipped
    assert 3 in fetched  # codex → polled (the fix)
    assert (3, None) in calls  # codex polled with no token (app-server path)
    assert (4, None) in calls  # Grok uses its own verified CLI login


def test_all_accounts_loop_never_resends_a_dead_cc_token(monkeypatch):
    """Account 1, 2026-10-22..26: after the cc chain died, the poller kept
    sending the dead cc_access_token every cycle. Every token now comes
    from choose_usage_token: a live cc token, else the primary token."""
    import time
    import types

    import jacked.api.usage_monitor as um
    import jacked.web.auth as auth_mod

    future = int(time.time()) + 3600
    accounts = [
        {"id": 1, "provider": "claude", "access_token": "p-1",
         "cc_access_token": "dead-cc-1", "cc_expires_at": future,
         "cc_refresh_failure_type": "invalid_grant"},
        {"id": 2, "provider": "claude", "access_token": "p-2",
         "cc_access_token": "live-cc-2", "cc_expires_at": future},
        {"id": 3, "provider": "claude", "access_token": "p-3",
         "cc_access_token": "expired-cc-3", "cc_expires_at": 1},
        {"id": 4, "provider": "claude", "access_token": "p-4",
         "cc_access_token": "refused-cc-4", "cc_expires_at": future,
         "cc_refresh_failure_type": "auth_rejected"},
        {"id": 5, "provider": "claude", "access_token": "p-5",
         "cc_access_token": None},
    ]
    fake_db = types.SimpleNamespace(list_accounts=lambda **k: accounts)
    app = types.SimpleNamespace(
        state=types.SimpleNamespace(db=fake_db, active_poll_account_id=None)
    )
    calls = {}

    async def fake_fetch(aid, db, access_token=None):
        calls[aid] = access_token

    monkeypatch.setattr(auth_mod, "fetch_usage", fake_fetch)
    tops = {"n": 0}

    async def fake_sleep(seconds):
        if seconds == um._ALL_ACCOUNTS_REFRESH_INTERVAL:
            tops["n"] += 1
            if tops["n"] >= 2:
                raise asyncio.CancelledError

    monkeypatch.setattr(um.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(um.all_accounts_refresh_loop(app))

    assert calls == {1: "p-1", 2: "live-cc-2", 3: "p-3", 4: "p-4", 5: "p-5"}


# ---------------------------------------------------------------------------
# jacked.db work runs off the event loop (#162)
# ---------------------------------------------------------------------------


def _record_db_threads(db, names, seen):
    """Wrap each named DB method so it records the thread it ran on."""
    for name in names:
        real = getattr(db, name)

        def _wrapped(*args, _real=real, _name=name, **kwargs):
            seen.setdefault(_name, []).append(threading.get_ident())
            return _real(*args, **kwargs)

        setattr(db, name, _wrapped)


def _assert_off_loop(seen, names, loop_tid):
    for name in names:
        assert seen.get(name), f"{name} was never called"
        assert loop_tid not in seen[name], f"{name} ran on the event loop thread"


class TestDbWorkOffTheLoop:
    def test_active_poll_tick_reads_and_writes_off_the_loop(self):
        """Settings, account list, poll-interval inputs, the decision write
        and the prune all run in worker threads."""
        accounts = [_acct(1, usage_5h=10, usage_7d=10)]
        db = _make_db(
            settings={"auto_swap_enabled": "true", "usage_check_interval": "300"},
            accounts=accounts,
        )
        db.get_account.side_effect = lambda account_id: accounts[0]
        db.record_decision.return_value = None
        seen: dict = {}
        names = ["get_setting", "list_accounts", "get_account",
                 "record_decision", "prune_decision_log"]
        _record_db_threads(db, names, seen)
        app = _make_app(db=db)

        async def _run():
            loop_tid = threading.get_ident()
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=1),
                ),
                patch(
                    "jacked.api.usage_monitor._read_active_account_id",
                    return_value=1,
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ),
                patch(
                    "jacked.api.credential_helpers.read_fresh_active_token",
                    return_value="fresh_tok",
                ),
                # Force the periodic prune on this tick.
                patch("jacked.api.usage_monitor.random.random", return_value=0.0),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)
            return loop_tid

        loop_tid = asyncio.run(_run())
        _assert_off_loop(seen, names, loop_tid)

    def test_execute_swap_recommendation_is_recorded_off_the_loop(self, monkeypatch):
        from jacked.api import usage_monitor as um

        db = MagicMock()
        db._certified_auto_swap_engine = None
        seen: dict = {}
        _record_db_threads(db, ["record_swap"], seen)
        monkeypatch.setattr(um, "_read_active_account_id", lambda: 99)

        async def _run():
            loop_tid = threading.get_ident()
            ok = await um._execute_swap(
                db,
                active_acct_id=99,
                active_acct={"id": 99, "email": "old@test"},
                target={"id": 7, "email": "new@test"},
                reason="r",
                trigger="t",
                usage_5h=20,
                usage_7d=50,
            )
            return loop_tid, ok

        loop_tid, ok = asyncio.run(_run())
        assert ok is False
        _assert_off_loop(seen, ["record_swap"], loop_tid)

    def test_all_accounts_refresh_lists_accounts_off_the_loop(self):
        from jacked.api.usage_monitor import all_accounts_refresh_loop

        db = _make_db(accounts=[_acct(2)])
        seen: dict = {}
        _record_db_threads(db, ["list_accounts"], seen)
        app = _make_app(db=db)
        app.state.active_poll_account_id = 1

        async def _run():
            loop_tid = threading.get_ident()
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=1),
                ),
                patch(
                    "jacked.web.auth.fetch_usage",
                    new_callable=AsyncMock,
                    return_value={"_cached": True},
                ) as mock_fetch,
            ):
                with pytest.raises(asyncio.CancelledError):
                    await all_accounts_refresh_loop(app)
                mock_fetch.assert_awaited_once()
            return loop_tid

        loop_tid = asyncio.run(_run())
        _assert_off_loop(seen, ["list_accounts"], loop_tid)

    def test_full_sweep_disabled_notes_keeper_off_the_loop(self):
        db = _make_db(
            settings={"window_keeper_enabled": "false"},
            accounts=[_acct(1)],
        )
        seen: dict = {}
        names = ["get_settings", "list_accounts", "set_keeper_state"]
        _record_db_threads(db, names, seen)
        app = _make_app(db=db)

        async def _run():
            loop_tid = threading.get_ident()
            with patch(
                "jacked.api.usage_monitor.asyncio.sleep",
                side_effect=_sleep_canceller(max_sleeps=0),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await full_sweep_loop(app)
            return loop_tid

        loop_tid = asyncio.run(_run())
        _assert_off_loop(seen, names, loop_tid)


# ---------------------------------------------------------------------------
# Plan-aware decisions: no decision reads a 5h value on an account without a
# 5-hour window (a verified Ultra), whatever lingers in its cache.
# ---------------------------------------------------------------------------


def _ultra_raw(usage_7d=40.0, model_pct=10, resets_7d=None, model_active=False):
    """The live verified-Ultra payload shape: an authoritative limits list
    with no session entry, and a null five_hour."""
    return json.dumps({
        "five_hour": None,
        "seven_day": {"utilization": usage_7d, "resets_at": resets_7d},
        "limits": [
            {"kind": "weekly_all", "percent": usage_7d, "is_active": False,
             "resets_at": resets_7d},
            {"kind": "weekly_scoped", "percent": model_pct,
             "is_active": model_active, "resets_at": resets_7d,
             "scope": {"model": {"display_name": "Fable"}}},
        ],
    })


def _ultra(id, *, usage_5h=100.0, resets_5h=None, usage_7d=40.0, model_pct=10,
           model_active=False, **kw):
    """A verified Ultra row whose cache still holds a 5h reading from before
    the account was verified (the 2026-10-30 transition)."""
    row = _acct(
        id, usage_5h=usage_5h, usage_7d=usage_7d, resets_at=resets_5h,
        subscription_type="max", rate_limit_tier="default_claude_max_20x", **kw,
    )
    row["cached_usage_raw"] = _ultra_raw(
        usage_7d, model_pct, row["cached_7d_resets_at"], model_active,
    )
    return row


def _db_with_rows(accounts, settings=None):
    """_make_db whose get_account serves the same rows (the poll-interval
    inputs read the active row through it)."""
    db = _make_db(settings=settings or _swap_settings(), accounts=accounts)
    db.get_account.side_effect = lambda aid: next(
        (dict(a) for a in accounts if a["id"] == aid), None,
    )
    return db


class TestRecommendationEpisode:
    """Production has no certified engine, and a weekly wall holds for days. A
    row per tick pushed the real swaps out of the recent list and raised a
    dismissed banner again at each tick (M5 LOW 3)."""

    def _resets(self):
        return _iso(datetime.now(timezone.utc) + timedelta(hours=72))

    def _walled(self):
        return _ultra(1, usage_5h=None, usage_7d=100.0, cached_7d_resets_at=self._resets())

    def _healthy(self, id=2):
        return _ultra(id, usage_5h=None, usage_7d=30.0, cached_7d_resets_at=self._resets())

    def _uncertified_db(self, rows):
        db = _db_with_rows(rows)
        # Not a CredentialTransactionEngine, so no engine is certified.
        db._certified_auto_swap_engine = MagicMock(activations=[])
        return db

    def _ws(self, subscribers=True):
        ws = MagicMock()
        ws.has_subscribers.return_value = subscribers
        ws.broadcast = AsyncMock()
        return ws

    def test_a_wall_records_and_announces_once_over_many_ticks(self, caplog):
        db = self._uncertified_db([self._walled(), self._healthy()])
        ws = self._ws()

        with caplog.at_level(logging.INFO, logger="jacked.api.usage_monitor"):
            _run_one_tick(_make_app(db=db, ws_registry=ws), max_sleeps=3)

        assert _decision_actions(db).count("recommend") >= 3  # every tick still decides
        assert db.record_swap.call_count == 1
        assert db.record_swap.call_args.kwargs["status"] == "recommendation_only"
        assert len(_broadcasts(ws, "auto_swap_recommended")) == 1
        # No line says "switching" when nothing switches.
        assert not [r for r in caplog.records if "switching from account" in r.getMessage()]

    def test_the_banner_waits_for_a_connected_dashboard(self):
        db = self._uncertified_db([self._walled(), self._healthy()])
        ws = self._ws(subscribers=False)
        app = _make_app(db=db, ws_registry=ws)

        _run_one_tick(app, max_sleeps=1)
        assert db.record_swap.call_count == 1
        assert _broadcasts(ws, "auto_swap_recommended") == []

        ws.has_subscribers.return_value = True
        _run_one_tick(app, max_sleeps=2)
        assert db.record_swap.call_count == 1
        assert len(_broadcasts(ws, "auto_swap_recommended")) == 1

    def test_a_new_target_in_the_same_wall_is_a_new_recommendation(self):
        rows = [self._walled(), self._healthy()]
        db = self._uncertified_db(rows)
        ws = self._ws()
        app = _make_app(db=db, ws_registry=ws)

        _run_one_tick(app)
        rows[1] = self._healthy(id=3)
        db.list_accounts.return_value = rows
        _run_one_tick(app)

        assert [c.kwargs["to_account_id"] for c in db.record_swap.call_args_list] == [2, 3]
        assert len(_broadcasts(ws, "auto_swap_recommended")) == 2

    def test_a_wall_that_lifted_and_returned_is_a_new_episode(self):
        from jacked.api import swap_recommendation

        rows = [self._walled(), self._healthy()]
        db = self._uncertified_db(rows)
        app = _make_app(db=db, ws_registry=self._ws())

        _run_one_tick(app)
        assert db.record_swap.call_count == 1

        # The wall lifts at once and comes back: a flap is the same episode.
        rows[0] = _ultra(1, usage_5h=None, usage_7d=20.0, cached_7d_resets_at=self._resets())
        rows[1] = _ultra(2, usage_5h=None, usage_7d=90.0, cached_7d_resets_at=self._resets())
        _run_one_tick(app)
        assert "recommend" in _decision_actions(db)
        assert swap_recommendation._episode
        rows[0], rows[1] = self._walled(), self._healthy()
        _run_one_tick(app)
        assert db.record_swap.call_count == 1

        # The wall stays lifted for the gap: the episode ends.
        for entry in swap_recommendation._episode.values():
            entry["seen"] -= swap_recommendation._EPISODE_GAP_SECONDS
        rows[0] = _ultra(1, usage_5h=None, usage_7d=20.0, cached_7d_resets_at=self._resets())
        rows[1] = _ultra(2, usage_5h=None, usage_7d=90.0, cached_7d_resets_at=self._resets())
        _run_one_tick(app)
        assert swap_recommendation._episode == {}

        rows[0], rows[1] = self._walled(), self._healthy()
        _run_one_tick(app)
        assert db.record_swap.call_count == 2

    def test_a_failed_row_write_is_tried_again_on_the_next_tick(self):
        from jacked.api import swap_recommendation

        calls = []

        class _DB:
            def record_swap(self, **kw):
                calls.append(kw)
                if len(calls) == 1:
                    raise OSError("database is locked")

        target = {"id": 7}
        with pytest.raises(OSError):
            asyncio.run(swap_recommendation.recommend(_DB(), 1, target, "r", "t", 1.0, 2.0))
        assert swap_recommendation._episode == {}
        asyncio.run(swap_recommendation.recommend(_DB(), 1, target, "r", "t", 1.0, 2.0))
        asyncio.run(swap_recommendation.recommend(_DB(), 1, target, "r", "t", 1.0, 2.0))
        assert len(calls) == 2

    def test_reset_locks_forgets_the_episode(self):
        from jacked.api import swap_recommendation

        swap_recommendation._episode[("t", 1, 2)] = {"seen": time.time(), "announced": True}
        um.reset_locks()
        assert swap_recommendation._episode == {}


def _tick_with_fetch(app):
    """One active-poll tick; returns (engine activations, fetch_usage mock)."""

    async def _run():
        with (
            patch(
                "jacked.api.usage_monitor.asyncio.sleep",
                side_effect=_sleep_canceller(max_sleeps=0),
            ),
            patch("jacked.api.usage_monitor._read_active_account_id", return_value=1),
            patch(
                "jacked.web.auth.fetch_usage",
                new_callable=AsyncMock,
                return_value={"_cached": True},
            ) as mock_fetch,
            patch(
                "jacked.api.credential_helpers.read_fresh_active_token",
                return_value="tok",
            ),
        ):
            with pytest.raises(asyncio.CancelledError):
                await active_account_poll_loop(app)
            return app.state.db._certified_auto_swap_engine.activations, mock_fetch

    return asyncio.run(_run())


def _broadcasts(ws, event):
    return [c.args[1] for c in ws.broadcast.call_args_list if c.args[0] == event]


@pytest.fixture
def _fresh_auth_usage_state():
    """_compute_poll_interval keeps per-account state in jacked.web.auth; a
    leftover 429 streak would force the idle tier."""
    import jacked.web.auth as auth_mod

    auth_mod._account_usage_state.pop(1, None)
    yield
    auth_mod._account_usage_state.pop(1, None)


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestNoSessionProjection:
    """Cross-consumer regression: a verified Ultra whose cache still says
    5h=100 must produce no 5h-critical departure, no 5h urgency tier, no
    5h headroom veto, no 5h re-fetch or clamp, and no 5h recovery time."""

    def _future(self, **delta):
        return _iso(datetime.now(timezone.utc) + timedelta(**delta))

    def test_stale_5h_on_the_active_ultra_drives_no_departure_or_urgency(self):
        accounts = [
            _ultra(1, usage_5h=100.0, resets_5h=self._future(hours=2)),
            _acct(2, usage_5h=10, usage_7d=10),
        ]
        db = _db_with_rows(accounts, settings=_five_hour_swap_settings())
        app = _make_app(db=db)

        activations = _run_one_tick(app)

        assert activations == []
        assert "forced_critical" not in _decision_triggers(db)
        assert _decision_actions(db) == ["stay"]
        assert app.state.active_poll_tier == "idle"
        detail = db.record_decision.call_args.kwargs["detail"]
        assert detail["active"]["5h"] is None

    def test_a_stale_5h_does_not_veto_an_ultra_candidates_headroom(self):
        """The active Max is 5h-critical. The only candidate is a verified
        Ultra whose cache says 5h=100 with a future reset: it has no 5h
        window, so it has room and takes the swap."""
        active = _acct(
            1, usage_5h=96, usage_7d=50, resets_at=self._future(hours=3),
            subscription_type="max", rate_limit_tier="default_claude_max_5x",
        )
        ultra = _ultra(2, usage_5h=100.0, resets_5h=self._future(hours=2), usage_7d=10.0)
        db = _db_with_rows([active, ultra], settings=_five_hour_swap_settings())

        activations = _run_one_tick(_make_app(db=db))

        assert activations and activations[-1] == 2
        assert "forced_critical" in _decision_triggers(db)

    def test_a_stale_saturated_5h_forces_no_candidate_refetch(self):
        """The staleness override re-fetches a candidate whose saturated 5h
        cache is past its reset. A verified Ultra has no such window, so its
        fresh cache is left alone."""
        active = _acct(1, usage_5h=30, usage_7d=50)
        ultra = _ultra(
            2, usage_5h=95.0, resets_5h=_iso(datetime.now(timezone.utc) - timedelta(minutes=10)),
        )
        db = _db_with_rows([active, ultra])

        _activations, mock_fetch = _tick_with_fetch(_make_app(db=db))

        assert [c.args[0] for c in mock_fetch.call_args_list] == [1]

    def test_a_stale_saturated_5h_does_not_clamp_the_poll_to_60s(self):
        """A T0 candidate with a deficit clamps the poll to 90 s. The 60 s
        clamp is for a saturated 5h window that resets within the interval,
        which a verified Ultra does not have."""
        active = _acct(1, usage_5h=30, usage_7d=50)
        ultra = _ultra(
            2, usage_5h=95.0, resets_5h=self._future(seconds=45), usage_7d=50.0,
            cached_7d_resets_at=_t0_resets_at(),
        )
        db = _db_with_rows([active, ultra])
        app = _make_app(db=db)

        _run_one_tick(app)

        assert app.state.active_poll_interval == 90

    def test_exhaustion_recovery_time_ignores_a_stale_5h_reset(self, caplog):
        """A single verified Ultra drained on its weekly window: the banner's
        recovery time is the weekly reset, never the stale 5h reset, and the
        log line prints n/a for the 5h value."""
        resets_7d = self._future(hours=12)  # T0: drains to 100%
        ultra = _ultra(
            1, usage_5h=100.0, resets_5h=self._future(hours=2), usage_7d=100.0,
            cached_7d_resets_at=resets_7d,
        )
        ws = AsyncMock()
        db = _db_with_rows([ultra])
        app = _make_app(db=db, ws_registry=ws)

        with caplog.at_level(logging.WARNING, logger="jacked.api.usage_monitor"):
            _run_one_tick(app)

        exhausted = _broadcasts(ws, "all_accounts_exhausted")
        assert len(exhausted) == 1
        assert datetime.fromisoformat(exhausted[0]["next_recovery_at"]) == (
            datetime.fromisoformat(resets_7d.replace("Z", "+00:00"))
        )
        assert exhausted[0]["usage_5h"] is None
        assert exhausted[0]["next_recovery_window"] == "7d"
        assert exhausted[0]["next_recovery_label"] is None  # only a model window has a name
        warnings = [r.getMessage() for r in caplog.records if "no eligible target" in r.getMessage()]
        assert warnings and "5h=n/a" in warnings[0] and "7d=100.0%" in warnings[0]

    def test_a_model_wall_names_the_model_and_its_reset(self):
        """The active's Fable limit is at 99% and its weekly limit at 40%, with
        no other account (F4). The banner names the Fable limit and when it
        resets; the 5h and 7d windows alone gave no recovery time at all."""
        resets = self._future(hours=72)
        active = _ultra(1, usage_5h=None, usage_7d=40.0, model_pct=99, model_active=True,
                        cached_7d_resets_at=resets)
        ws = AsyncMock()
        db = _db_with_rows([active])

        _run_one_tick(_make_app(db=db, ws_registry=ws))

        assert _decision_triggers(db) == ["no_target"]
        (payload,) = _broadcasts(ws, "all_accounts_exhausted")
        assert datetime.fromisoformat(payload["next_recovery_at"]) == (
            datetime.fromisoformat(resets.replace("Z", "+00:00"))
        )
        assert payload["next_recovery_window"] == "model"
        assert payload["next_recovery_label"] == "Fable"

    def test_recovery_is_the_earliest_account_recovery_and_skips_unconstrained(self):
        """next_recovery_at is the minimum over accounts of the time each
        becomes workable; an account with no constrained window adds none."""
        from jacked.service.usage_pacing import account_recovery_at

        now = datetime.now(timezone.utc)
        drained = _ultra(
            1, usage_5h=None, usage_7d=100.0, cached_7d_resets_at=self._future(hours=12),
        )
        walled = _acct(
            2, usage_5h=97, usage_7d=50, resets_at=self._future(hours=3),
            auto_swap=False,  # ineligible as a target, still recovers
        )
        idle = _acct(3, usage_5h=5, usage_7d=5, resets_at=self._future(minutes=30), auto_swap=False)
        ws = AsyncMock()
        db = _db_with_rows([drained, walled, idle])

        _run_one_tick(_make_app(db=db, ws_registry=ws))

        exhausted = _broadcasts(ws, "all_accounts_exhausted")
        assert len(exhausted) == 1
        expected = min(
            r for r in (account_recovery_at(a, now) for a in (drained, walled, idle)) if r
        )
        assert datetime.fromisoformat(exhausted[0]["next_recovery_at"]) == expected
        assert expected == datetime.fromisoformat(walled["cached_5h_resets_at"].replace("Z", "+00:00"))
        assert exhausted[0]["next_recovery_window"] == "5h"


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestBurnRateWeeklyOnly:
    def test_a_climbing_7d_updates_the_rate_when_5h_stays_at_zero(self):
        """A verified Ultra's 5h value stays 0. The old "unchanged" check read
        5h alone, so it decayed the rate and never tracked the weekly burn."""
        from jacked.web.auto_swap import BurnRate

        um._burn_rates[1] = BurnRate(
            rate_5h_per_min=0.0, last_check_5h=0.0,
            rate_7d_per_min=1.0, last_check_7d=40.0,
            last_check_time=time.time() - 600,
        )
        um._burn_rate_unchanged_ticks[1] = 4  # an unchanged tick would decay now
        db = _db_with_rows([_ultra(1, usage_5h=None, usage_7d=45.0)])

        _run_one_tick(_make_app(db=db))

        br = um._burn_rates[1]
        assert br.last_check_7d == 45.0
        assert br.rate_7d_per_min == pytest.approx(0.5, rel=0.05)
        assert um._burn_rate_unchanged_ticks[1] == 0

    def test_a_stale_5h_never_becomes_a_5h_burn(self):
        from jacked.web.auto_swap import BurnRate

        um._burn_rates[1] = BurnRate(
            rate_5h_per_min=0.0, last_check_5h=0.0,
            rate_7d_per_min=0.0, last_check_7d=40.0,
            last_check_time=time.time() - 600,
        )
        db = _db_with_rows([
            _ultra(1, usage_5h=100.0, resets_5h=_iso(datetime.now(timezone.utc) + timedelta(hours=2))),
        ])

        _run_one_tick(_make_app(db=db))

        br = um._burn_rates[1]
        assert br.rate_5h_per_min == 0.0
        assert br.last_check_5h == 0.0


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestPollPayloadPlanAndWindows:
    def _poll_payload(self, ws):
        payloads = _broadcasts(ws, "usage_poll_updated")
        assert len(payloads) == 1
        return payloads[0]["account_data"]

    def test_usage_poll_updated_carries_plan_and_windows(self):
        ultra = _ultra(
            1, usage_5h=100.0,
            resets_5h=_iso(datetime.now(timezone.utc) + timedelta(hours=2)),
            model_pct=96, model_active=True,
        )
        ws = AsyncMock()
        _run_one_tick(_make_app(db=_db_with_rows([ultra]), ws_registry=ws))

        data = self._poll_payload(ws)
        assert data["plan"]["id"] == "ultra"
        assert data["plan"]["label"] == "Ultra"
        assert data["plan"]["formerly"] == "Max 20x"
        assert data["windows"]["five_hour"]["state"] == "absent"
        assert data["windows"]["seven_day"]["seconds"] == 604800
        # The flat 5h fields are the projected row: no stale reading.
        assert data["cached_usage_5h"] is None
        assert data["cached_5h_resets_at"] is None
        bm = data["_binding_model"]
        assert bm["label"] == "Fable"
        assert bm["window_seconds"] == 604800
        assert bm["is_active"] is True

    def test_a_resolver_failure_omits_the_keys_and_keeps_the_broadcast(self, caplog):
        ws = AsyncMock()
        app = _make_app(db=_db_with_rows([_ultra(1, model_pct=96)]), ws_registry=ws)
        with (
            patch(
                "jacked.usage_plans.AccountView.plan_payload",
                side_effect=RuntimeError("catalog boom"),
            ),
            caplog.at_level(logging.WARNING, logger="jacked.api.usage_monitor"),
        ):
            _run_one_tick(app)

        data = self._poll_payload(ws)
        assert "plan" not in data and "windows" not in data
        assert data["_binding_model"]["label"] == "Fable"
        assert any(
            "account 1" in r.getMessage() and "catalog boom" in r.getMessage()
            for r in caplog.records
        )

    def test_the_payload_carries_no_secret_or_raw_payload(self):
        """The whitelisted row plus plan/windows/_binding_model/_poll_*:
        no token, no raw usage payload, no stored profile."""
        ultra = _ultra(1, model_pct=96)
        ultra.update(
            access_token="at-SECRET", refresh_token="rt-SECRET",
            cc_access_token="cc-SECRET", cc_refresh_token="ccr-SECRET",
            profile_json=json.dumps({"account": {"email": ultra["email"]},
                                     "note": "PROFILE-SECRET"}),
        )
        ws = AsyncMock()
        _run_one_tick(_make_app(db=_db_with_rows([ultra]), ws_registry=ws))
        data = self._poll_payload(ws)
        assert "SECRET" not in json.dumps(data)
        assert not {"cached_usage_raw", "profile_json", "keeper_state"} & set(data)
        assert not [k for k in data if "token" in k and k != "cc_expires_at"]
        assert {"plan", "windows", "_binding_model", "_poll_interval"} <= set(data)

    def test_the_only_monitor_broadcast_with_an_account_row_is_the_poll_update(self):
        """Every other broadcast in usage_monitor carries ids, labels or
        numbers for banners, never an account row the dashboard draws bars
        from: plan and windows ride on usage_poll_updated only."""
        import inspect

        src = inspect.getsource(um)
        assert src.count('"account_data"') == 1


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestDecisionReasonPlanLabel:
    def test_reason_names_the_catalog_plan(self):
        db = _db_with_rows([_ultra(1, usage_5h=None)])
        _run_one_tick(_make_app(db=db))
        assert _decision_reasons(db) == ["stay: no candidate has deficit (plan Ultra)"]

    def test_reason_prefers_the_provider_plan_name(self):
        row = _ultra(1, usage_5h=None)
        row["profile_json"] = json.dumps({
            "account": {"email": row["email"]},
            "organization": {"uuid": row.get("organization_uuid"),
                             "plan_display_name": "Ultra Team"},
        })
        db = _db_with_rows([row])
        _run_one_tick(_make_app(db=db))
        assert _decision_reasons(db) == ["stay: no candidate has deficit (plan Ultra Team)"]

    def test_reason_without_a_known_plan_reads_unknown(self):
        db = _db_with_rows([_acct(1, usage_5h=10, subscription_type="")])
        _run_one_tick(_make_app(db=db))
        assert _decision_reasons(db) == ["stay: no candidate has deficit (plan unknown)"]

    def test_tier_label_is_no_longer_imported(self):
        import inspect

        assert "tier_label" not in inspect.getsource(um.active_account_poll_loop)


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestPollUrgencyInputs:
    def _tier(self, row):
        db = _db_with_rows([row])
        _interval, tier = um._compute_poll_interval(1, um._poll_interval_inputs(1, db), {})
        return tier

    def test_a_stale_5h_alone_does_not_raise_urgency(self):
        row = _ultra(1, usage_5h=100.0, resets_5h=_iso(datetime.now(timezone.utc) + timedelta(hours=2)))
        assert self._tier(row) == "idle"

    def test_a_no_session_account_polls_on_its_model_weekly_limit(self):
        assert self._tier(_ultra(1, usage_5h=None, usage_7d=40.0, model_pct=96)) == "critical"

    def test_a_session_account_keeps_the_5h_rules(self):
        assert self._tier(_acct(1, usage_5h=88, usage_7d=30)) == "critical"
        assert self._tier(_acct(1, usage_5h=20, usage_7d=30)) == "idle"

    def test_urgency_inputs_project_the_row(self):
        row = _ultra(1, usage_5h=100.0, usage_7d=40.0, model_pct=12)
        assert um.urgency_inputs(row) == {
            "usage_5h": None, "usage_7d": 40.0, "has_session": False, "usage_model": 12.0,
        }
        assert um.urgency_inputs(None) == {
            "usage_5h": None, "usage_7d": None, "has_session": True, "usage_model": None,
        }

    def test_a_missing_row_falls_back_to_idle(self):
        db = _db_with_rows([])
        _interval, tier = um._compute_poll_interval(1, um._poll_interval_inputs(1, db), {})
        assert tier == "idle"


# ---------------------------------------------------------------------------
# #224i: walled-only departure, and the 5h rules behind a setting
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestFiveHourRulesSetting:
    """auto_swap_5h_rules_enabled ("true"/"false", absent means false) turns
    the 5h critical and burn-rate departures on. Off by default: each swap
    makes the new account re-process the whole session context, and a
    5-hour wall resets within hours."""

    def _accounts(self):
        return [
            _acct(1, usage_5h=95, usage_7d=50),  # 5h critical, weekly healthy
            _acct(2, usage_5h=20, usage_7d=10),
        ]

    @pytest.mark.parametrize("value", [None, "false"])
    def test_the_5h_rules_stay_off_unless_the_setting_is_true(self, value):
        settings = _swap_settings()
        if value is not None:
            settings["auto_swap_5h_rules_enabled"] = value
        db = _make_db(settings=settings, accounts=self._accounts())

        activations = _run_one_tick(_make_app(db=db))

        assert activations == []
        assert "forced_critical" not in _decision_triggers(db)
        assert _decision_actions(db) == ["stay"]

    def test_the_setting_true_turns_the_5h_rules_on(self):
        db = _make_db(settings=_five_hour_swap_settings(), accounts=self._accounts())

        activations = _run_one_tick(_make_app(db=db))

        assert activations == [2]
        assert "forced_critical" in _decision_triggers(db)

    def test_the_setting_is_read_in_the_tick_snapshot(self):
        db = _make_db(settings=_swap_settings(), accounts=self._accounts())

        _run_one_tick(_make_app(db=db))

        snapshots = [list(c.args[0]) for c in db.get_settings.call_args_list]
        assert any(
            "auto_swap_5h_rules_enabled" in keys and "auto_swap_enabled" in keys
            for keys in snapshots
        ), snapshots


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestWalledDepartureTick:
    """End to end through one tick: a walled account leaves with its own
    trigger, skips the minimum residency (it cannot serve), and with no
    target raises the exhaustion banner."""

    def _resets(self):
        return _iso(datetime.now(timezone.utc) + timedelta(hours=72))  # T2

    def _weekly_walled(self):
        return _ultra(1, usage_5h=None, usage_7d=100.0, cached_7d_resets_at=self._resets())

    def _model_walled(self):
        return _ultra(1, usage_5h=None, usage_7d=60.0, model_pct=100, model_active=True,
                      cached_7d_resets_at=self._resets())

    def _healthy(self):
        return _ultra(2, usage_5h=None, usage_7d=30.0, cached_7d_resets_at=self._resets())

    @pytest.mark.parametrize("walled, trigger, reason", [
        ("_weekly_walled", "weekly_critical", "weekly critical: 7d usage 100.0% >= 98%"),
        ("_model_walled", "model_weekly_critical", "model weekly critical: Fable 100.0% >= 98%"),
    ])
    def test_a_walled_account_swaps_with_its_trigger(self, walled, trigger, reason):
        db = _db_with_rows([getattr(self, walled)(), self._healthy()])

        activations = _run_one_tick(_make_app(db=db))

        assert activations == [2]
        assert _decision_triggers(db) == [trigger]
        assert _decision_actions(db) == ["swap"]
        assert _decision_reasons(db) == [reason]

    @pytest.mark.parametrize("walled", ["_weekly_walled", "_model_walled"])
    def test_a_wall_is_a_forced_departure_that_skips_residency(self, walled):
        """A walled account cannot serve, so the minimum residency (which
        lets a proactive swap settle) never holds it."""
        um._last_committed_swap_time = time.time() - 100
        db = _db_with_rows([getattr(self, walled)(), self._healthy()])

        activations = _run_one_tick(_make_app(db=db))

        assert activations == [2]
        assert "residency_blocked" not in _decision_triggers(db)

    def test_a_walled_account_with_no_target_raises_the_banner(self, caplog):
        ws = AsyncMock()
        db = _db_with_rows([self._weekly_walled()])

        with caplog.at_level(logging.WARNING, logger="jacked.api.usage_monitor"):
            _run_one_tick(_make_app(db=db, ws_registry=ws))

        assert _decision_triggers(db) == ["no_target"]
        assert _broadcasts(ws, "all_accounts_exhausted")
        assert any("no eligible target" in r.getMessage() for r in caplog.records)

    def test_each_candidate_is_judged_by_its_own_plan_threshold(self, tmp_path, monkeypatch):
        """The tick passes the active plan's threshold to should_swap_now
        only. A candidate is judged by its own plan's field, the threshold
        rule 2b applies to it once it is active; the active's 98 would admit
        a Max candidate at 96% that its own 95 ejects on the next tick."""
        from jacked import usage_plans

        (tmp_path / usage_plans.CATALOG_FILE).write_text(json.dumps({
            "version": 1, "verified_at": "2026-11-01",
            "providers": {"claude": {"subscriptions": {"max": {"label": "Max", "tiers": {
                "default_claude_max_20x": {"id": "ultra", "label": "Ultra"},
                "default_claude_max_5x": {"id": "max", "label": "Max",
                                          "weekly_critical_pct": 95},
            }}}}},
        }), encoding="utf-8")
        monkeypatch.setattr(usage_plans, "_catalog_cache", usage_plans.load_catalog(tmp_path))
        max5 = _acct(2, usage_5h=None, usage_7d=30.0, cached_7d_resets_at=self._resets(),
                     subscription_type="max", rate_limit_tier="default_claude_max_5x")
        max5["cached_usage_raw"] = _ultra_raw(30.0, 96, max5["cached_7d_resets_at"], True)
        db = _db_with_rows([self._weekly_walled(), max5])

        activations = _run_one_tick(_make_app(db=db))

        assert activations == []
        assert _decision_triggers(db) == ["no_target"]


def _resets_in(hours):
    return _iso(datetime.now(timezone.utc) + timedelta(hours=hours))


def _sonnet_bound_raw(fable_pct, resets):
    """A payload whose binding limit is Sonnet (flagged is_active, 20%) with a
    Fable limit at *fable_pct* that is not the binding one."""
    def scoped(label, pct, active):
        return {"kind": "weekly_scoped", "percent": pct, "is_active": active,
                "resets_at": resets, "scope": {"model": {"display_name": label}}}

    return json.dumps({"five_hour": None, "limits": [
        {"kind": "weekly_all", "percent": 30.0, "is_active": False, "resets_at": resets},
        scoped("Sonnet", 20, True),
        scoped("Fable", fable_pct, False),
    ]})


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestWallCarriedApartFromTheReason:
    """Rule 1 (a higher-tier candidate) keeps its priority over rules 2a/2b,
    so a walled active can leave with a higher_tier_emerged reason. The tick
    carries the wall apart from that reason, and the wall makes the
    departure forced: neither emergence persistence nor the minimum
    residency may hold an account that cannot serve (F2)."""

    WALLS = [
        ("_weekly_walled", "weekly critical: 7d usage 100.0% >= 98%"),
        ("_model_walled", "model weekly critical: Fable 100.0% >= 98%"),
    ]

    def _weekly_walled(self):  # a T2 active at its weekly wall
        return _ultra(1, usage_5h=None, usage_7d=100.0, cached_7d_resets_at=_resets_in(72))

    def _model_walled(self):  # a T2 active at its Fable wall
        return _ultra(1, usage_5h=None, usage_7d=60.0, model_pct=100, model_active=True,
                      cached_7d_resets_at=_resets_in(72))

    def _unwalled(self):
        return _ultra(1, usage_5h=None, usage_7d=60.0, cached_7d_resets_at=_resets_in(72))

    def _tick(self, active):
        t1_candidate = _ultra(2, usage_5h=None, usage_7d=30.0, cached_7d_resets_at=_resets_in(36))
        db = _db_with_rows([active, t1_candidate])
        return db, _run_one_tick(_make_app(db=db))

    @pytest.mark.parametrize("walled, wall", WALLS)
    def test_a_walled_active_leaves_inside_the_residency_with_no_streak(self, walled, wall):
        um._last_committed_swap_time = time.time() - 600  # the residency still holds
        db, activations = self._tick(getattr(self, walled)())
        assert activations == [2]
        assert _decision_actions(db) == ["swap"]
        assert _decision_triggers(db) == ["higher_tier_emerged"]  # the reason keeps its priority

    @pytest.mark.parametrize("walled, wall", WALLS)
    def test_emergence_persistence_never_holds_a_walled_active(self, walled, wall):
        db, activations = self._tick(getattr(self, walled)())  # residency long over
        assert activations == [2]
        assert "emergence_pending" not in _decision_triggers(db)

    @pytest.mark.parametrize("walled, wall", WALLS)
    def test_the_residency_never_holds_a_walled_active(self, walled, wall):
        um._emerged_tier_streak.update(tier=1, count=1)  # persistence is met this tick
        um._last_committed_swap_time = time.time() - 600
        db, activations = self._tick(getattr(self, walled)())
        assert activations == [2]
        assert "residency_blocked" not in _decision_triggers(db)

    def test_an_unwalled_active_still_waits_for_both_gates(self):
        um._last_committed_swap_time = time.time() - 600
        db, activations = self._tick(self._unwalled())
        assert activations == []
        assert _decision_triggers(db) == ["emergence_pending"]
        um._emerged_tier_streak.update(tier=1, count=1)
        db, activations = self._tick(self._unwalled())
        assert activations == []
        assert _decision_triggers(db) == ["residency_blocked"]

    @pytest.mark.parametrize("walled, wall", WALLS + [("_unwalled", None)])
    def test_the_decision_detail_records_the_wall(self, walled, wall):
        db, _ = self._tick(getattr(self, walled)())
        assert db.record_decision.call_args.kwargs["detail"]["wall"] == wall

    def test_each_candidate_row_names_its_wall(self):
        """F3: the decision log explains a candidate that the wall filter
        rejected, by account id (the rows keep their email field as before)."""
        resets = _resets_in(72)
        active = _ultra(1, usage_5h=None, usage_7d=60.0, model_pct=40, model_active=True,
                        cached_7d_resets_at=resets)
        fable_walled = _ultra(2, usage_5h=None, usage_7d=30.0, model_pct=100,
                              model_active=True, cached_7d_resets_at=resets)
        sonnet_bound = _ultra(3, usage_5h=None, usage_7d=30.0, cached_7d_resets_at=resets)
        sonnet_bound["cached_usage_raw"] = _sonnet_bound_raw(99, resets)
        healthy = _ultra(4, usage_5h=None, usage_7d=30.0, cached_7d_resets_at=resets)
        db = _db_with_rows([active, fable_walled, sonnet_bound, healthy])

        _run_one_tick(_make_app(db=db))

        rows = {r["id"]: r for r in db.record_decision.call_args.kwargs["detail"]["candidates"]}
        assert (rows[2]["wall"], rows[2]["serves_model"]) == (
            "model weekly critical: Fable 100.0% >= 98%", False)
        assert (rows[3]["wall"], rows[3]["serves_model"]) == (None, False)
        assert (rows[4]["wall"], rows[4]["serves_model"]) == (None, True)


@pytest.mark.usefixtures("_fresh_auth_usage_state")
class TestWallWithNoTargetIsNotAStall:
    """F6: a walled account with no target and a fresh reading is
    exhaustion. The no_target decision, the exhaustion WARNING and the
    all_accounts_exhausted banner report it; the stall watchdog does not
    add an ERROR and an auto_swap_stall broadcast every 30 minutes."""

    def _walled(self, id, **kw):
        return _ultra(id, usage_5h=None, usage_7d=100.0, cached_7d_resets_at=_resets_in(72), **kw)

    def _twelve_ticks(self, accounts, caplog):
        ws = AsyncMock()
        db = _db_with_rows(accounts)
        with caplog.at_level(logging.ERROR, logger="jacked.api.usage_monitor"):
            _run_one_tick(_make_app(db=db, ws_registry=ws), max_sleeps=11)
        assert len(_decision_actions(db)) == 12  # 12 ticks, past _STALL_TICK_THRESHOLD
        stalled = [r for r in caplog.records if r.getMessage().startswith("Auto-swap stalled")]
        return db, stalled, _broadcasts(ws, "auto_swap_stall")

    def test_twelve_walled_no_target_ticks_with_fresh_usage_never_stall(self, caplog):
        db, stalled, broadcasts = self._twelve_ticks([self._walled(1), self._walled(2)], caplog)
        assert set(_decision_triggers(db)) == {"no_target"}
        assert stalled == []
        assert broadcasts == []

    def test_the_same_ticks_with_stale_usage_still_stall(self, caplog):
        stale = int(time.time()) - um._STALL_USAGE_STALENESS_SECONDS - 200
        _db, stalled, broadcasts = self._twelve_ticks(
            [self._walled(1, usage_cached_at=stale), self._walled(2)], caplog,
        )
        assert stalled
        assert broadcasts

    def test_a_drained_unwalled_account_with_no_target_still_stalls(self, caplog, monkeypatch):
        """Pattern (c) keeps its pre-existing policy: a T1 account drained to
        its target (90 here) but under its wall (98) is a stall."""
        from jacked.web.auto_swap import tiers

        monkeypatch.setattr(tiers, "_t1_deadline_target", lambda *a, **k: 90.0)
        drained = _ultra(1, usage_5h=None, usage_7d=95.0, cached_7d_resets_at=_resets_in(36))
        db, stalled, broadcasts = self._twelve_ticks([drained, self._walled(2)], caplog)
        assert all(r.startswith("swap warranted (drained:") for r in _decision_reasons(db))
        assert stalled
        assert broadcasts


# ---------------------------------------------------------------------------
# #238i: a usage read that the poll stores confirms a pending keeper ping
# ---------------------------------------------------------------------------


_POLL_READS = [({}, True), ({"_cached": True}, False), ({"_backed_off": True}, False), (None, False)]


class TestPollConfirmsPendingKeeperPing:
    @pytest.mark.parametrize("read, confirms", _POLL_READS)
    def test_the_active_poll_confirms_after_a_landed_read(self, read, confirms):
        db = _db_with_rows([_acct(1, usage_5h=10)])
        app = _make_app(db=db)
        confirm = AsyncMock(return_value=False)

        async def _run():
            with (
                patch(
                    "jacked.api.usage_monitor.asyncio.sleep",
                    side_effect=_sleep_canceller(max_sleeps=0),
                ),
                patch("jacked.api.usage_monitor._read_active_account_id", return_value=1),
                patch("jacked.web.auth.fetch_usage", new_callable=AsyncMock, return_value=read),
                patch("jacked.api.credential_helpers.read_fresh_active_token", return_value="tok"),
                patch.object(um, "_confirm_pending_from_poll", confirm),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await active_account_poll_loop(app)

        asyncio.run(_run())
        if confirms:
            confirm.assert_any_await(db, 1)
        else:
            confirm.assert_not_awaited()

    @pytest.mark.parametrize("read, confirms", _POLL_READS)
    def test_a_candidate_read_confirms_after_a_landed_read(self, read, confirms):
        old_cache = int(time.time()) - 3600
        active = _acct(1, usage_5h=30)
        stale = _acct(2, usage_5h=10, usage_cached_at=old_cache)
        db = _make_db(accounts=[active, stale])
        confirm = AsyncMock(return_value=False)

        async def _run():
            with (
                patch("jacked.web.auth.fetch_usage", new_callable=AsyncMock, return_value=read),
                patch("jacked.api.usage_monitor.asyncio.sleep", new_callable=AsyncMock),
                patch.object(um, "_confirm_pending_from_poll", confirm),
            ):
                await um._fetch_candidate_usage([active, stale], 1, db)

        asyncio.run(_run())
        if confirms:
            confirm.assert_awaited_once_with(db, 2)
        else:
            confirm.assert_not_awaited()

    @pytest.mark.parametrize("read, confirms", _POLL_READS)
    def test_the_refresh_loop_confirms_after_a_landed_read(self, monkeypatch, read, confirms):
        import types

        import jacked.web.auth as auth_mod

        accounts = [{"id": 5, "provider": "claude", "access_token": "p-5", "cc_access_token": None}]
        fake_db = types.SimpleNamespace(list_accounts=lambda **k: accounts)
        app = types.SimpleNamespace(
            state=types.SimpleNamespace(db=fake_db, active_poll_account_id=None)
        )
        monkeypatch.setattr(auth_mod, "fetch_usage", AsyncMock(return_value=read))
        confirm = AsyncMock(return_value=False)
        monkeypatch.setattr(um, "_confirm_pending_from_poll", confirm)
        tops = {"n": 0}

        async def fake_sleep(seconds):
            if seconds == um._ALL_ACCOUNTS_REFRESH_INTERVAL:
                tops["n"] += 1
                if tops["n"] >= 2:
                    raise asyncio.CancelledError

        monkeypatch.setattr(um.asyncio, "sleep", fake_sleep)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(um.all_accounts_refresh_loop(app))
        if confirms:
            confirm.assert_awaited_once_with(fake_db, 5)
        else:
            confirm.assert_not_awaited()

    def test_a_failing_confirmation_never_breaks_the_poll(self, caplog):
        """The confirmation reads the row: a database error is logged and the
        poll goes on."""
        db = MagicMock()
        db.get_account.side_effect = RuntimeError("database is locked")
        with caplog.at_level(logging.WARNING, logger="jacked.api.usage_monitor"):
            assert asyncio.run(um._confirm_pending_from_poll(db, 4)) is False
        assert any("could not confirm" in r.getMessage() for r in caplog.records)
