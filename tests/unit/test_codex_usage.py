"""M4: Codex usage via `codex app-server` JSON-RPC.

Covers the normalizer (against a RECORDED real app-server response), the
DB cache write (5h/7d percents + ISO reset times land in the same columns the
Anthropic path uses), a real subprocess round-trip through a fake app-server
that speaks the newline-delimited JSON-RPC protocol, and the web.auth.fetch_usage
provider dispatch for both the live login and isolated saved logins.
"""

import asyncio
import base64
import json
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest

from jacked.codex import usage as cu
from jacked.web.auto_swap.walls import walled_reason
from jacked.web.database import Database
from tests._platform import write_python_shim

# Verbatim result captured from a live `codex app-server` 0.142.3
# account/rateLimits/read (token values were never in this payload).
RECORDED_RESULT = {
    "rateLimits": {
        "limitId": "codex",
        "limitName": None,
        "primary": {"usedPercent": 2, "windowDurationMins": 300, "resetsAt": 1782683811},
        "secondary": {"usedPercent": 26, "windowDurationMins": 10080, "resetsAt": 1783199300},
        "credits": {"hasCredits": False, "unlimited": False, "balance": "0"},
        "planType": "pro",
        "rateLimitReachedType": None,
    },
    "rateLimitsByLimitId": {
        "codex": {"primary": {"usedPercent": 2}, "planType": "pro"},
        "codex_bengalfox": {"limitName": "GPT-5.3-Codex-Spark", "primary": {"usedPercent": 0}},
    },
    "rateLimitResetCredits": {"availableCount": 0},
}

# Verbatim result captured live 2026-07-23: the weekly-only shape. secondary
# is null and the lone primary IS the weekly window (windowDurationMins
# 10080). Mapping positionally here filed the weekly percent under "5h" and
# left a dead 100% frozen in the "7d" cache (#weekly-only regression).
WEEKLY_ONLY_RESULT = {
    "rateLimits": {
        "limitId": "codex",
        "limitName": None,
        "primary": {"usedPercent": 23, "windowDurationMins": 10080, "resetsAt": 1785266094},
        "secondary": None,
        "credits": {"hasCredits": False, "unlimited": False, "balance": "0"},
        "individualLimit": None,
        "planType": "pro",
        "rateLimitReachedType": None,
    },
    "rateLimitsByLimitId": {
        "codex": {"limitId": "codex", "primary": {"usedPercent": 23}, "planType": "pro"},
    },
    "rateLimitResetCredits": {"availableCount": 0, "credits": []},
}


# --------------------------------------------------------------------------
# Normalizer
# --------------------------------------------------------------------------

def test_normalize_maps_primary_to_5h_secondary_to_7d():
    norm = cu.normalize_rate_limits(RECORDED_RESULT)
    assert norm["five_hour"]["utilization"] == 2
    assert norm["seven_day"]["utilization"] == 26
    assert norm["plan_type"] == "pro"


def test_normalize_converts_epoch_resets_to_iso():
    norm = cu.normalize_rate_limits(RECORDED_RESULT)
    five = norm["five_hour"]["resets_at"]
    # ISO string that parses back to the original epoch
    assert datetime.fromisoformat(five) == datetime.fromtimestamp(
        1782683811, tz=timezone.utc
    )


def test_normalize_weekly_only_primary_lands_in_7d():
    # windowDurationMins wins over position: a lone weekly primary must land
    # in seven_day, leaving five_hour empty — not the other way around.
    norm = cu.normalize_rate_limits(WEEKLY_ONLY_RESULT)
    assert norm["seven_day"]["utilization"] == 23
    assert norm["seven_day"]["reported"] is True
    assert datetime.fromisoformat(norm["seven_day"]["resets_at"]) == datetime.fromtimestamp(
        1785266094, tz=timezone.utc
    )
    assert norm["five_hour"]["utilization"] is None
    assert norm["five_hour"]["resets_at"] is None
    assert norm["five_hour"]["reported"] is False
    # Explicit null secondary + recognized duration = authoritative shape.
    assert norm["windows_complete"] is True


def test_normalize_positional_fallback_without_durations():
    # Old payloads without windowDurationMins keep the legacy mapping — but
    # an un-understood shape is NOT authoritative (must never drive a clear).
    norm = cu.normalize_rate_limits({"rateLimits": {
        "primary": {"usedPercent": 4, "resetsAt": 1782683811},
        "secondary": {"usedPercent": 40, "resetsAt": 1783199300},
    }})
    assert norm["five_hour"]["utilization"] == 4
    assert norm["seven_day"]["utilization"] == 40
    assert norm["windows_complete"] is False


def test_normalize_drops_second_window_for_same_slot(caplog):
    # Two weekly-duration windows must not misfile one under "5h": the first
    # keeps the seven_day slot, the second is dropped — LOUDLY (a drop means
    # codex changed shape; DEBUG would be invisible in the running server).
    with caplog.at_level("WARNING", logger="jacked.codex.usage"):
        norm = cu.normalize_rate_limits({"rateLimits": {
            "primary": {"usedPercent": 11, "windowDurationMins": 10080, "resetsAt": 1785266094},
            "secondary": {"usedPercent": 99, "windowDurationMins": 20160, "resetsAt": 1785266094},
        }})
    assert norm["seven_day"]["utilization"] == 11
    assert norm["five_hour"]["utilization"] is None
    assert norm["windows_complete"] is False  # a drop vetoes clearing
    assert any("dropping codex rate-limit window" in r.message for r in caplog.records)


def test_normalize_fallback_logs_warning(caplog):
    # A present window without a usable duration is the "shape changed"
    # signal — it must warn at default log level, not debug.
    cu._warned_shapes.clear()  # per-process throttle: isolate from other tests
    with caplog.at_level("WARNING", logger="jacked.codex.usage"):
        cu.normalize_rate_limits({"rateLimits": {
            "primary": {"usedPercent": 4, "resetsAt": 1782683811},
            "secondary": None,
        }})
    assert any("no usable windowDurationMins" in r.message for r in caplog.records)


@pytest.mark.parametrize("bad_dur", [True, False, "10080", float("nan"), -5, 0, None, {}])
def test_normalize_unusable_durations_fall_back_positional(bad_dur):
    # JSON true is an int to Python (True < 1440 would classify as 5h); NaN
    # compares False everywhere; strings/objects/negatives are garbage. All
    # must take the positional fallback, never duration classification.
    norm = cu.normalize_rate_limits({"rateLimits": {
        "primary": {"usedPercent": 7, "windowDurationMins": bad_dur, "resetsAt": 1782683811},
        "secondary": None,
    }})
    assert norm["five_hour"]["utilization"] == 7  # positional: primary → 5h
    assert norm["seven_day"]["utilization"] is None
    assert norm["windows_complete"] is False


def test_normalize_duration_boundary_and_float():
    # Exactly 1440 (one day) is NOT the short window; float durations count.
    norm = cu.normalize_rate_limits({"rateLimits": {
        "primary": {"usedPercent": 9, "windowDurationMins": 1440, "resetsAt": 1785266094},
        "secondary": {"usedPercent": 3, "windowDurationMins": 300.0, "resetsAt": 1782683811},
    }})
    assert norm["seven_day"]["utilization"] == 9
    assert norm["five_hour"]["utilization"] == 3
    assert norm["windows_complete"] is True


def test_normalize_secondary_only_classified_by_duration():
    # primary null, secondary present: duration classification, not position.
    norm = cu.normalize_rate_limits({"rateLimits": {
        "primary": None,
        "secondary": {"usedPercent": 55, "windowDurationMins": 300, "resetsAt": 1782683811},
    }})
    assert norm["five_hour"]["utilization"] == 55
    assert norm["seven_day"]["utilization"] is None
    assert norm["seven_day"]["reported"] is False
    assert norm["windows_complete"] is True


def test_normalize_partial_payload_is_not_authoritative():
    # secondary KEY entirely absent (not an explicit null): possibly a
    # truncated/degraded read — never authoritative, never clears.
    norm = cu.normalize_rate_limits({"rateLimits": {
        "primary": {"usedPercent": 2, "windowDurationMins": 300, "resetsAt": 1782683811},
    }})
    assert norm["five_hour"]["utilization"] == 2
    assert norm["windows_complete"] is False


def test_normalize_handles_missing_windows():
    norm = cu.normalize_rate_limits({"rateLimits": {}})
    assert norm["five_hour"]["utilization"] is None
    assert norm["five_hour"]["resets_at"] is None
    assert norm["seven_day"]["utilization"] is None


def test_normalize_surfaces_credits_and_reset_credits():
    norm = cu.normalize_rate_limits(RECORDED_RESULT)
    assert norm["credits"]["balance"] == "0"
    assert norm["reset_credits"]["availableCount"] == 0
    assert "codex_bengalfox" in norm["by_limit"]


def test_epoch_to_iso_none_and_garbage():
    assert cu._epoch_to_iso(None) is None
    assert cu._epoch_to_iso("not-a-number") is None


# --------------------------------------------------------------------------
# fetch_codex_usage -> DB cache (mocked driver)
# --------------------------------------------------------------------------

@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "jacked.db"))
    yield d
    d.close()


def test_fetch_codex_usage_writes_cache(db, tmp_path, monkeypatch):
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")

    async def fake_read(**kwargs):
        return RECORDED_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    # home=tmp keeps the swap lock out of the real ~/.codex
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is not None

    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] == 2
    assert row["cached_usage_7d"] == 26
    assert row["cached_5h_resets_at"] is not None
    assert row["cached_7d_resets_at"] is not None
    assert row["usage_cached_at"] is not None


def test_fetch_weekly_only_clears_stale_5h_and_updates_7d(db, tmp_path, monkeypatch):
    """The weekly-only regression: a dead window's cache must be CLEARED.

    Seed the cache as the old positional bug left it (weekly percent under
    "5h", a frozen 100% under "7d"), then fetch the weekly-only payload: the
    real weekly usage must land in 7d and the 5h columns must go NULL — not
    keep serving the stale reading to the dashboard and auto-swap.
    """
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(
        acct["id"],
        five_hour=23.0,
        seven_day=100.0,
        five_hour_resets_at="2026-07-28T19:14:54+00:00",
        seven_day_resets_at="2026-07-18T06:04:44+00:00",
    )

    async def fake_read(**kwargs):
        return WEEKLY_ONLY_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is not None

    row = db.get_account(acct["id"])
    assert row["cached_usage_7d"] == 23
    assert row["cached_7d_resets_at"] is not None
    assert row["cached_usage_5h"] is None
    assert row["cached_5h_resets_at"] is None


def test_fetch_5h_only_clears_stale_7d_and_updates_5h(db, tmp_path, monkeypatch):
    """Mirror of the weekly-only case: a 5h-only authoritative payload must
    clear the dead 7d column and file the 5h percent correctly."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(acct["id"], five_hour=50.0, seven_day=90.0)

    async def fake_read(**kwargs):
        return {"rateLimits": {
            "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1782683811},
            "secondary": None,
            "planType": "pro",
        }}

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is not None

    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] == 12
    assert row["cached_usage_7d"] is None
    assert row["cached_7d_resets_at"] is None


def test_fetch_partial_read_preserves_other_window(db, tmp_path, monkeypatch):
    """A degraded read (secondary KEY absent, not an explicit null) must NOT
    clear the other window — 'absent from this read' is not 'gone forever'."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(
        acct["id"], seven_day=85.0, seven_day_resets_at="2026-07-28T19:14:54+00:00"
    )

    async def fake_read(**kwargs):
        return {"rateLimits": {
            "primary": {"usedPercent": 5, "windowDurationMins": 300, "resetsAt": 1782683811},
            "planType": "pro",
        }}

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is not None

    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] == 5
    assert row["cached_usage_7d"] == 85.0  # preserved, not destroyed
    assert row["cached_7d_resets_at"] == "2026-07-28T19:14:54+00:00"


def test_fetch_unrecognized_shape_never_clears(db, tmp_path, monkeypatch):
    """A weekly-only account whose duration field got renamed falls back to
    positional (weekly% lands under 5h — wrong but visible via WARNING); the
    un-understood shape must NOT also clear the 7d column."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(acct["id"], seven_day=23.0)

    async def fake_read(**kwargs):
        return {"rateLimits": {
            "primary": {"usedPercent": 31, "windowDurationMinutes": 10080, "resetsAt": 1785266094},
            "secondary": None,
            "planType": "pro",
        }}

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is not None

    row = db.get_account(acct["id"])
    assert row["cached_usage_7d"] == 23.0  # fallback shape may never clear


def test_fetch_all_none_read_preserves_seeded_cache(db, tmp_path, monkeypatch):
    """The degraded-read invariant, pinned directly: an empty payload must
    leave previously cached usage untouched."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(acct["id"], five_hour=23.0, seven_day=42.0)

    async def empty(**kwargs):
        return {"rateLimits": {}}

    monkeypatch.setattr(cu, "read_codex_rate_limits", empty)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is None
    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] == 23.0
    assert row["cached_usage_7d"] == 42.0


def test_fetch_proceeds_when_root_identity_matches(db, tmp_path, monkeypatch):
    """The PRODUCTION path of the TOCTOU guard: the real ~/.codex always has
    an auth.json matching the polled account, so the re-check must match and
    PROCEED to read + write. A regression in the identity comparison would
    make every real poll skip silently while auth-less test rigs stay green —
    this test pins the proceed branch."""
    home = tmp_path / ".codex"
    home.mkdir()
    acct = db.create_account(
        "dev@example.com", "tok", cu.time.time() + 99999, provider="codex"
    )
    (home / "auth.json").write_text(json.dumps(_root_auth("", "dev@example.com")))

    called = []

    async def fake_read(**kwargs):
        called.append(1)
        return WEEKLY_ONLY_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=home))
    assert result is not None
    assert called == [1]
    row = db.get_account(acct["id"])
    assert row["cached_usage_7d"] == 23


def test_fetch_resets_at_only_travels_with_its_percent(db, tmp_path, monkeypatch):
    """A window carrying resetsAt but no usedPercent must not pair a fresh
    reset time with the preserved stale percent."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(
        acct["id"], five_hour=40.0, five_hour_resets_at="2026-07-20T00:00:00+00:00"
    )

    async def fake_read(**kwargs):
        return {"rateLimits": {
            # 5h window reported, but degraded: resetsAt without usedPercent
            "primary": {"windowDurationMins": 300, "resetsAt": 1785266094},
            "secondary": {"usedPercent": 9, "windowDurationMins": 10080, "resetsAt": 1785266094},
            "planType": "pro",
        }}

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is not None
    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] == 40.0  # stale percent preserved...
    assert row["cached_5h_resets_at"] == "2026-07-20T00:00:00+00:00"  # ...with ITS reset time
    assert row["cached_usage_7d"] == 9


def test_fallback_warning_throttles_to_debug_on_repeat(caplog):
    """The steady-state fallback (old codex client) warns once per shape per
    process, then drops to DEBUG — WARNING must stay signal, not noise."""
    cu._warned_shapes.clear()
    payload = {"rateLimits": {
        "primary": {"usedPercent": 4, "resetsAt": 1782683811},
        "secondary": None,
    }}
    with caplog.at_level("DEBUG", logger="jacked.codex.usage"):
        cu.normalize_rate_limits(payload)
        cu.normalize_rate_limits(payload)
    warnings = [r for r in caplog.records
                if r.levelname == "WARNING" and "windowDurationMins" in r.message]
    assert len(warnings) == 1


def test_update_usage_cache_none_still_preserves_without_clear(db):
    """Partial updates (the Anthropic path) keep their None-skips: only an
    explicit clear flag nulls a column."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999)
    db.update_account_usage_cache(acct["id"], five_hour=10.0, seven_day=20.0)
    db.update_account_usage_cache(acct["id"], five_hour=11.0)  # 7d untouched
    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] == 11.0
    assert row["cached_usage_7d"] == 20.0
    db.update_account_usage_cache(acct["id"], seven_day=21.0, clear_five_hour=True)
    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] is None
    assert row["cached_usage_7d"] == 21.0


def test_update_usage_cache_clear_beats_passed_values(db):
    """clear_* wins over a value AND a resets_at passed for the same window —
    percent and resets_at are nulled together, never left half-set."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999)
    db.update_account_usage_cache(
        acct["id"], five_hour=10.0, five_hour_resets_at="2026-07-28T00:00:00+00:00"
    )
    db.update_account_usage_cache(
        acct["id"],
        five_hour=99.0,
        five_hour_resets_at="2026-07-29T00:00:00+00:00",
        clear_five_hour=True,
    )
    row = db.get_account(acct["id"])
    assert row["cached_usage_5h"] is None
    assert row["cached_5h_resets_at"] is None
    # And the seven-day twin — the symmetric guard must hold on both windows.
    db.update_account_usage_cache(
        acct["id"], seven_day=20.0, seven_day_resets_at="2026-07-28T00:00:00+00:00"
    )
    db.update_account_usage_cache(
        acct["id"],
        seven_day=88.0,
        seven_day_resets_at="2026-07-30T00:00:00+00:00",
        clear_seven_day=True,
    )
    row = db.get_account(acct["id"])
    assert row["cached_usage_7d"] is None
    assert row["cached_7d_resets_at"] is None


def test_fetch_skips_write_when_root_swapped_under_gate(db, tmp_path, monkeypatch):
    """TOCTOU guard: the live-account gate runs outside the swap lock, so a
    swap can land account B in the root before the poll takes the lock. The
    in-lock identity re-check must skip the read — B's usage (or B's window
    shape clearing columns) must never be written under A's id."""
    home = tmp_path / ".codex"
    home.mkdir()
    acct_a = db.create_account(
        "dev-a@example.com", "tok", cu.time.time() + 99999, provider="codex"
    )
    db.create_account(
        "dev-b@example.com", "tok", cu.time.time() + 99999, provider="codex"
    )
    db.update_account_usage_cache(acct_a["id"], five_hour=40.0, seven_day=60.0)
    # The root now holds B (the swap completed after the caller's gate).
    (home / "auth.json").write_text(json.dumps(_root_auth("", "dev-b@example.com")))

    called = []

    async def fake_read(**kwargs):
        called.append(1)
        return WEEKLY_ONLY_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    result = asyncio.run(cu.fetch_codex_usage(acct_a["id"], db, home=home))
    assert result == {"_cached": True}
    assert called == []  # never even spawned the app-server
    row = db.get_account(acct_a["id"])
    assert row["cached_usage_5h"] == 40.0  # A's cache untouched
    assert row["cached_usage_7d"] == 60.0


def test_fetch_codex_usage_records_error_on_failure(db, tmp_path, monkeypatch):
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")

    async def boom(**kwargs):
        raise cu.CodexUsageError("app-server exploded")

    monkeypatch.setattr(cu, "read_codex_rate_limits", boom)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is None
    row = db.get_account(acct["id"])
    assert row["last_error"] == "app-server exploded"
    assert row["consecutive_failures"] == 1


def test_fetch_codex_usage_all_none_is_soft_failure(db, tmp_path, monkeypatch):
    """An empty/partial app-server read must NOT stamp the account fresh+valid."""
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")

    async def empty(**kwargs):
        return {"rateLimits": {}}  # no primary/secondary -> all None

    monkeypatch.setattr(cu, "read_codex_rate_limits", empty)
    result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert result is None
    row = db.get_account(acct["id"])
    # SOFT failure: recorded, but does NOT increment consecutive_failures (would
    # starve a healthy-but-empty/new account out of auto-swap fallback).
    assert row["consecutive_failures"] == 0
    assert row["last_error"] is not None
    assert row["cached_usage_5h"] is None  # not stamped with empty data


def test_fetch_codex_usage_skips_when_swap_locked(db, tmp_path, monkeypatch):
    """If a swap holds the lock, the poll skips (returns cached) — no app-server."""
    from jacked.codex.switching import _codex_swap_lock

    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    home = tmp_path / ".codex"
    home.mkdir()
    called = []

    async def fake_read(**kwargs):
        called.append(1)
        return RECORDED_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    # Hold the swap lock, then poll — it must skip without spawning app-server.
    with _codex_swap_lock(home):
        result = asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=home))
    assert result == {"_cached": True}
    assert called == []


# --------------------------------------------------------------------------
# Real subprocess round-trip through a fake app-server
# --------------------------------------------------------------------------

_FAKE_CODEX = """import sys, json, os
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        print(json.dumps({"id": mid, "result": {"userAgent": "fake-codex"}}), flush=True)
        # emit a notification too — the reader must skip it
        print(json.dumps({"method": "remoteControl/status/changed", "params": {}}), flush=True)
    elif method == "account/rateLimits/read":
        print(json.dumps({"id": mid, "result": {"rateLimits": {
            "primary": {"usedPercent": 7, "windowDurationMins": 300, "resetsAt": 1782683811},
            "secondary": {"usedPercent": 33, "windowDurationMins": 10080, "resetsAt": 1783199300},
            "planType": "pro"}}}), flush=True)
    # 'initialized' notification: no response
exit_file = os.environ.get("JACKED_TEST_CHILD_EXIT_FILE")
if exit_file:
    with open(exit_file, "w", encoding="utf-8") as marker:
        marker.write(str(os.getpid()))
"""


def _write_fake_codex(tmp_path):
    # Runs on this interpreter so the fake works even when `python3` is not on
    # PATH, and via a .cmd launcher on Windows, which has no shebang support
    # (exec'ing a shebang script there raises WinError 193). Shared with the
    # pack tests' fake npx so the two cannot drift.
    return str(write_python_shim(tmp_path, "codex_fake", _FAKE_CODEX))


def test_read_rate_limits_real_subprocess_roundtrip(tmp_path):
    fake = _write_fake_codex(tmp_path)
    home = tmp_path / ".codex"
    home.mkdir()
    exit_file = tmp_path / "fake-exited"
    run_env = dict(os.environ)
    run_env["JACKED_TEST_CHILD_EXIT_FILE"] = str(exit_file)
    result = asyncio.run(
        cu.read_codex_rate_limits(home=home, codex_bin=fake, env=run_env)
    )
    norm = cu.normalize_rate_limits(result)
    assert norm["five_hour"]["utilization"] == 7
    assert norm["seven_day"]["utilization"] == 33
    assert exit_file.read_text(encoding="utf-8").isdigit()


def test_read_rate_limits_missing_binary_raises(tmp_path):
    home = tmp_path / ".codex"
    home.mkdir()
    with pytest.raises(cu.CodexUsageError):
        asyncio.run(
            cu.read_codex_rate_limits(home=home, codex_bin=str(tmp_path / "nope"))
        )


def _b64url(o):
    return base64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()


def _root_auth(account_id, email):
    payload = {"email": email, "exp": 9999999999,
               "https://api.openai.com/auth": {"chatgpt_account_id": account_id}}
    sig = base64.urlsafe_b64encode(b"sig").rstrip(b"=").decode()
    jwt = f"{_b64url({'alg': 'RS256'})}.{_b64url(payload)}.{sig}"
    return {
        "OPENAI_API_KEY": None, "auth_mode": "chatgpt",
        "tokens": {"id_token": jwt, "access_token": "a", "refresh_token": "r",
                   "account_id": account_id},
        "last_refresh": "2026-06-27T00:00:00Z",
    }


def test_fetch_usage_dispatches_live_but_skips_missing_slot(db, tmp_path, monkeypatch):
    """Only the live account can use the root when there is no saved login."""
    from jacked.web import auth as webauth

    webauth._account_usage_state.clear()  # avoid cross-test pacing residue
    home = tmp_path / ".codex"
    home.mkdir()
    a = db.create_account("a@x.com", "codex-managed", 9999999999,
                          provider="codex", organization_uuid="acct-A")
    b = db.create_account("b@x.com", "codex-managed", 9999999999,
                          provider="codex", organization_uuid="acct-B")
    (home / "auth.json").write_text(json.dumps(_root_auth("acct-A", "a@x.com")))
    monkeypatch.setenv("CODEX_HOME", str(home))

    called = []

    async def fake_fetch(account_id, db_, state=None):
        called.append(account_id)
        return {"ok": True}

    monkeypatch.setattr("jacked.codex.usage.fetch_codex_usage", fake_fetch)

    # B has no saved login. Never read A's usage for B.
    assert asyncio.run(webauth.fetch_usage(b["id"], db)) == {"_cached": True}
    assert b["id"] not in called
    # Active A (live in the root) → delegated to the Codex leaf.
    assert asyncio.run(webauth.fetch_usage(a["id"], db)) == {"ok": True}
    assert called == [a["id"]]


@pytest.fixture
def saved_logins(db, tmp_path, monkeypatch):
    from jacked.codex.switching import codex_account_home
    from jacked.web import auth

    monkeypatch.setattr(auth, "_account_usage_state", {})
    root = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(root))
    live = db.create_account("a@example.com", "managed", 9999999999,
                             provider="codex", organization_uuid="W")
    saved = db.create_account("b@example.com", "managed", 9999999999,
                              provider="codex", organization_uuid="W")
    slot = codex_account_home(saved["id"], root)
    slot.mkdir(parents=True)
    for home, row in ((root, live), (slot, saved)):
        auth = _root_auth("W", row["email"])
        auth["tokens"]["refresh_token"] = f"refresh-{row['id']}"
        (home / "auth.json").write_text(json.dumps(auth))
        (home / "config.toml").write_text('cli_auth_credentials_store = "file"\n')
    db.set_active_account_id(live["id"], provider="codex")
    return live["id"], saved["id"], root, slot


def test_cancelled_live_read_keeps_lock_through_the_slot_write(db, saved_logins, monkeypatch):
    import threading

    from jacked.codex import switching

    live, _, root, _ = saved_logins
    started = threading.Event()
    finish = threading.Event()
    lock = root / ".jacked-codex-swap.lock"
    order = []

    def write(path, auth):
        started.set()
        finish.wait(timeout=5)
        order.append(("write", lock.is_dir()))

    async def read(**kwargs):
        return RECORDED_RESULT

    async def run():
        task = asyncio.create_task(cu.fetch_codex_usage(live, db))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=0.1)
            assert not done and lock.is_dir()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        order.append(("released", lock.is_dir()))

    monkeypatch.setattr(cu, "read_codex_rate_limits", read)
    monkeypatch.setattr(switching, "_atomic_write_json", write)
    asyncio.run(run())
    assert order == [("write", True), ("released", False)]


def test_external_switch_preserves_both_logins_on_the_next_usage_read(db, saved_logins, monkeypatch):
    """The CLI can rotate B and switch back to A before the next timer tick."""
    from jacked.codex.switching import codex_slot_auth_path

    a, b, root, slot_b = saved_logins
    live = root / "auth.json"
    original = live.read_bytes()
    slot_a = codex_slot_auth_path(a, root)
    external = json.loads((slot_b / "auth.json").read_text())
    external["last_refresh"] = "2026-07-01T00:00:00Z"
    external["tokens"]["refresh_token"] = "rotated-b"

    async def read(*, home, **kwargs):
        assert (root / ".jacked-codex-swap.lock").is_dir()
        if home == root:
            return WEEKLY_ONLY_RESULT
        assert home == slot_b and json.loads((home / "auth.json").read_text()) == external
        return RECORDED_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", read)
    assert asyncio.run(cu.fetch_codex_usage(a, db)) == WEEKLY_ONLY_RESULT
    live.write_text(json.dumps(external))
    assert asyncio.run(cu.fetch_codex_usage(b, db)) == WEEKLY_ONLY_RESULT
    assert db.get_active_account_id("codex") == b
    assert json.loads(slot_a.read_text()) == json.loads(original)
    live.write_bytes(original)
    assert asyncio.run(cu.fetch_codex_usage(a, db)) == WEEKLY_ONLY_RESULT
    assert asyncio.run(cu.fetch_codex_usage(b, db)) == RECORDED_RESULT
    assert db.get_active_account_id("codex") == a
    assert live.read_bytes() == original


@pytest.mark.parametrize("failed", [False, True])
def test_external_switch_during_live_read_cannot_change_the_old_card(
    db, saved_logins, monkeypatch, failed
):
    from jacked.codex.switching import codex_slot_auth_path

    a, _, root, slot = saved_logins

    async def read(**kwargs):
        (root / "auth.json").write_bytes((slot / "auth.json").read_bytes())
        if failed:
            raise cu.CodexUsageError("wrong login")
        return RECORDED_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", read)
    assert asyncio.run(cu.fetch_codex_usage(a, db)) == {"_cached": True}
    row = db.get_account(a)
    assert row["usage_cached_at"] is None and row["last_error"] is None
    assert not codex_slot_auth_path(a, root).exists()


def test_refresh_live_and_saved_logins_together(db, saved_logins, monkeypatch):
    """Refresh All runs concurrently. Each reader needs the shared swap lock."""
    from jacked.web.auth import fetch_usage

    live, saved, root, slot = saved_logins
    before = (root / "auth.json").read_bytes()

    async def read(*, home, **kwargs):
        assert (root / ".jacked-codex-swap.lock").is_dir()
        home = home or cu.codex_home()
        assert home in (root, slot)
        await asyncio.sleep(0.1)  # overlap the other refresh attempt
        return RECORDED_RESULT if home == slot else WEEKLY_ONLY_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", read)

    async def refresh():
        return await asyncio.gather(
            fetch_usage(saved, db, manual=True), fetch_usage(live, db, manual=True)
        )

    assert asyncio.run(refresh()) == [RECORDED_RESULT, WEEKLY_ONLY_RESULT]
    assert db.get_account(saved)["cached_usage_7d"] == 26
    assert db.get_account(saved)["usage_cached_at"]
    assert db.get_account(live)["cached_usage_5h"] is None
    assert db.get_active_account_id(provider="codex") == live
    assert (root / "auth.json").read_bytes() == before


@pytest.mark.parametrize("email,org", [("a@example.com", "W"), ("b@example.com", "other")])
def test_saved_login_must_match_seat_and_workspace(
    db, saved_logins, monkeypatch, email, org
):
    from jacked.web.auth import fetch_usage

    _, saved, _, slot = saved_logins
    (slot / "auth.json").write_text(json.dumps(_root_auth(org, email)))

    async def wrong_login(**kwargs):
        pytest.fail("never start Codex with another account's login")

    monkeypatch.setattr(cu, "read_codex_rate_limits", wrong_login)
    asyncio.run(fetch_usage(saved, db, manual=True))
    assert db.get_account(saved)["usage_cached_at"] is None


def test_usage_from_a_replaced_slot_does_not_reach_the_card(db, saved_logins, monkeypatch):
    from jacked.web.auth import fetch_usage

    _, saved, _, slot = saved_logins

    async def read(**kwargs):
        (slot / "auth.json").write_text(json.dumps(_root_auth("W", "a@example.com")))
        return RECORDED_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", read)
    assert asyncio.run(fetch_usage(saved, db, manual=True)) is None
    row = db.get_account(saved)
    assert row["usage_cached_at"] is None
    assert "login changed" in row["last_error"]


def test_read_rate_limits_passes_codex_home_env(tmp_path):
    # A fake that echoes CODEX_HOME back as the plan, proving env wiring.
    script = write_python_shim(
        tmp_path,
        "echo_home",
        "import sys, json, os\n"
        "for line in sys.stdin:\n"
        "    line=line.strip()\n"
        "    if not line: continue\n"
        "    m=json.loads(line); mid=m.get('id')\n"
        "    if m.get('method')=='initialize':\n"
        "        print(json.dumps({'id':mid,'result':{}}), flush=True)\n"
        "    elif m.get('method')=='account/rateLimits/read':\n"
        "        print(json.dumps({'id':mid,'result':{'rateLimits':{'planType':os.environ.get('CODEX_HOME','')}}}), flush=True)\n",
    )
    home = tmp_path / "my-codex-home"
    home.mkdir()
    result = asyncio.run(cu.read_codex_rate_limits(home=home, codex_bin=str(script)))
    assert result["rateLimits"]["planType"] == str(home)


def test_fetch_codex_usage_syncs_plan_change(db, tmp_path, monkeypatch):
    """A ChatGPT plan change (Plus -> Pro) must update subscription_type on
    the next usage fetch — the plan is otherwise only captured at add time."""
    acct = db.create_account(
        "dev@example.com", "tok", cu.time.time() + 99999,
        provider="codex", subscription_type="plus",
    )

    async def fake_read(**kwargs):
        return RECORDED_RESULT  # carries planType "pro"

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert db.get_account(acct["id"])["subscription_type"] == "pro"


def test_fetch_codex_usage_plan_unchanged_no_write(db, tmp_path, monkeypatch):
    acct = db.create_account(
        "dev@example.com", "tok", cu.time.time() + 99999,
        provider="codex", subscription_type="pro",
    )

    async def fake_read(**kwargs):
        return RECORDED_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    assert db.get_account(acct["id"])["subscription_type"] == "pro"


# --------------------------------------------------------------------------
# Usage-failure visibility: validation must not wipe the usage fetch's error
# --------------------------------------------------------------------------

def test_failed_fetch_survives_validation_until_a_fetch_succeeds(db, tmp_path, monkeypatch):
    """A signed-in auth.json proves the credential, not that usage is
    readable. Validation used to reset last_error and consecutive_failures,
    so the dashboard showed a 7-week-old cache as current (counter at 6 after
    thousands of failures). Only a successful fetch may clear them."""
    from jacked.codex.switching import codex_slot_auth_path
    from jacked.web.auth import validate_account

    base = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(base))
    acct = db.create_account("dev@example.com", "codex-managed", 9999999999,
                             provider="codex", organization_uuid="acct-xyz")
    slot = codex_slot_auth_path(acct["id"], base)
    slot.parent.mkdir(parents=True, exist_ok=True)
    slot.write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": "t"}}))

    async def boom(**kwargs):
        raise cu.CodexUsageError("the `codex` CLI is not installed or not on PATH")

    monkeypatch.setattr(cu, "read_codex_rate_limits", boom)
    for _ in range(2):
        assert asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=base)) is None

    assert asyncio.run(validate_account(acct["id"], db)) == {"valid": True, "error": None}
    row = db.get_account(acct["id"])
    assert row["validation_status"] == "valid"
    assert row["last_validated_at"]
    assert row["last_error"] == "the `codex` CLI is not installed or not on PATH"
    assert row["last_error_at"] is not None
    assert row["consecutive_failures"] == 2

    async def ok(**kwargs):
        return RECORDED_RESULT

    monkeypatch.setattr(cu, "read_codex_rate_limits", ok)
    assert asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=base)) is not None
    row = db.get_account(acct["id"])
    assert row["last_error"] is None
    assert row["last_error_at"] is None
    assert row["consecutive_failures"] == 0


# --------------------------------------------------------------------------
# Under the service PATH: codex in ~/.local/bin is found and run
# --------------------------------------------------------------------------

_DARWIN_SERVICE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX shim + permission bits")


def _install_home_codex(home):
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    return write_python_shim(local_bin, "codex", _FAKE_CODEX)


def _service_path_env(monkeypatch, home):
    import shutil
    from functools import partial

    from jacked import findbin
    from jacked.service.environment import _SAFE_PATHS

    assert _SAFE_PATHS["darwin"] == _DARWIN_SERVICE_PATH  # pin the service PATH
    if shutil.which("codex", path=_DARWIN_SERVICE_PATH):
        pytest.skip("a real codex sits on the system PATH; fallback not exercised")
    monkeypatch.setenv("PATH", _DARWIN_SERVICE_PATH)
    monkeypatch.delenv("UV_TOOL_BIN_DIR", raising=False)
    monkeypatch.delenv("XDG_BIN_HOME", raising=False)
    # An explicit home excludes the real Codex.app after a refused shim.
    monkeypatch.setattr(cu, "find_bin", partial(findbin.find_bin, home=str(home)))


@posix_only
def test_read_rate_limits_finds_home_codex_under_the_service_path(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    shim = _install_home_codex(home)
    _service_path_env(monkeypatch, home)
    codex_home_dir = tmp_path / ".codex"
    codex_home_dir.mkdir()

    assert cu.find_bin("codex") == str(shim)
    result = asyncio.run(cu.read_codex_rate_limits(home=codex_home_dir, env=dict(os.environ)))
    norm = cu.normalize_rate_limits(result)
    assert norm["five_hour"]["utilization"] == 7
    assert norm["seven_day"]["utilization"] == 33


@posix_only
def test_read_rate_limits_refuses_home_codex_in_world_writable_dir(tmp_path, monkeypatch):
    home = tmp_path / "home"
    shim = _install_home_codex(home)
    _service_path_env(monkeypatch, home)
    codex_home_dir = tmp_path / ".codex"
    codex_home_dir.mkdir()
    shim.parent.chmod(0o777)
    try:
        with pytest.raises(cu.CodexUsageError, match="not installed or not on PATH"):
            asyncio.run(cu.read_codex_rate_limits(home=codex_home_dir, env=dict(os.environ)))
    finally:
        shim.parent.chmod(0o755)


# --------------------------------------------------------------------------
# fetch_codex_usage runs its jacked.db work off the event loop (#162)
# --------------------------------------------------------------------------

def _record_db_threads(db, names, seen):
    """Wrap each named Database method so it records the thread it ran on."""
    for name in names:
        real = getattr(db, name)

        def _wrapped(*args, _real=real, _name=name, **kwargs):
            seen.setdefault(_name, []).append(threading.get_ident())
            return _real(*args, **kwargs)

        setattr(db, name, _wrapped)


def test_fetch_codex_usage_success_does_db_work_off_the_loop(db, tmp_path, monkeypatch):
    """The identity re-check, the cache write, the plan sync and the error
    clear all run in a worker thread; the cache write, plan sync and clear
    share ONE hop (they ran back to back on the loop)."""
    home = tmp_path / ".codex"
    home.mkdir()
    acct = db.create_account(
        "dev@example.com", "tok", cu.time.time() + 99999,
        provider="codex", subscription_type="plus",
    )
    (home / "auth.json").write_text(json.dumps(_root_auth("", "dev@example.com")))
    seen: dict = {}
    _record_db_threads(
        db,
        ["list_accounts", "update_account_usage_cache", "get_account",
         "update_account", "clear_account_errors"],
        seen,
    )

    async def fake_read(**kwargs):
        return RECORDED_RESULT  # planType "pro": the plan sync writes

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)

    async def scenario():
        loop_tid = threading.get_ident()
        result = await cu.fetch_codex_usage(acct["id"], db, home=home)
        return loop_tid, result

    loop_tid, result = asyncio.run(scenario())
    assert result is not None
    for name in ("list_accounts", "update_account_usage_cache", "get_account",
                 "update_account", "clear_account_errors"):
        assert seen.get(name), f"{name} was never called"
        assert loop_tid not in seen[name], f"{name} ran on the event loop thread"
    persist = {seen[n][-1] for n in ("update_account_usage_cache", "clear_account_errors")}
    assert len(persist) == 1, "cache write and error clear split across thread hops"
    assert db.get_account(acct["id"])["subscription_type"] == "pro"


def test_fetch_codex_usage_failure_records_error_off_the_loop(db, tmp_path, monkeypatch):
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    seen: dict = {}
    _record_db_threads(db, ["record_account_error"], seen)

    async def boom(**kwargs):
        raise cu.CodexUsageError("app-server exploded")

    async def empty(**kwargs):
        return {"rateLimits": {}}

    async def scenario(reader):
        monkeypatch.setattr(cu, "read_codex_rate_limits", reader)
        loop_tid = threading.get_ident()
        result = await cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex")
        return loop_tid, result

    for reader in (boom, empty):
        loop_tid, result = asyncio.run(scenario(reader))
        assert result is None
    assert len(seen["record_account_error"]) == 2
    assert loop_tid not in seen["record_account_error"]
    assert db.get_account(acct["id"])["last_error"] == "codex app-server returned no rate limits"


# --------------------------------------------------------------------------
# A usedPercent that is not a finite number is no reading (#231i)
# --------------------------------------------------------------------------

NON_FINITE_VALUES = [
    pytest.param(json.loads("1e999"), None, id="1e999"),
    pytest.param(float("nan"), None, id="nan"),
    pytest.param("Infinity", None, id="Infinity-string"),
    pytest.param(float("-inf"), None, id="-inf"),
    pytest.param("92", 92.0, id="numeric-string"),
]


def _two_windows(five_pct, seven_pct=26):
    return {"rateLimits": {
        "primary": {"usedPercent": five_pct, "windowDurationMins": 300, "resetsAt": 1782683811},
        "secondary": {"usedPercent": seven_pct, "windowDurationMins": 10080,
                      "resetsAt": 1783199300},
        "planType": "pro",
    }}


@pytest.mark.parametrize("value,expected", NON_FINITE_VALUES)
def test_normalize_reads_only_a_finite_used_percent(value, expected):
    cu._warned_shapes.clear()
    norm = cu.normalize_rate_limits(_two_windows(value, value))
    assert norm["five_hour"]["utilization"] == expected
    assert norm["seven_day"]["utilization"] == expected
    # The windows are still reported: a window without a reading is no
    # evidence that the window is gone.
    assert norm["five_hour"]["reported"] and norm["seven_day"]["reported"]
    json.dumps({k: norm[k] for k in ("five_hour", "seven_day")}, allow_nan=False)


@pytest.mark.parametrize("value", [json.loads("1e999"), float("nan"), "Infinity", float("-inf")])
def test_fetch_never_caches_a_used_percent_that_is_not_a_finite_number(
    db, tmp_path, monkeypatch, value
):
    cu._warned_shapes.clear()
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(
        acct["id"], five_hour=40.0, five_hour_resets_at="2026-07-28T19:14:54+00:00"
    )

    async def fake_read(**kwargs):
        return _two_windows(value)

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    assert asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    row = db.get_account(acct["id"])
    # The window has no reading: the last known value and its reset stay.
    assert (row["cached_usage_5h"], row["cached_5h_resets_at"]) == (
        40.0, "2026-07-28T19:14:54+00:00")
    assert row["cached_usage_7d"] == 26


@pytest.mark.parametrize(
    "value", [json.loads("1e999"), float("nan"), "Infinity", float("-inf"), None]
)
def test_fetch_never_pairs_the_last_weekly_percent_with_the_next_reset(
    db, tmp_path, monkeypatch, value
):
    """M6 W1, Codex side: a weekly rollover read whose usedPercent is null or
    not a finite number keeps the last weekly pair, so the walls see no wall.
    A reset travels only with its percent."""
    cu._warned_shapes.clear()
    now = datetime.now(timezone.utc)
    expired = (now - timedelta(hours=1)).isoformat()
    next_week = int((now + timedelta(days=7)).timestamp())
    acct = db.create_account("dev@example.com", "tok", cu.time.time() + 99999, provider="codex")
    db.update_account_usage_cache(acct["id"], seven_day=100.0, seven_day_resets_at=expired)

    async def fake_read(**kwargs):
        return {"rateLimits": {
            "primary": {"usedPercent": 4, "windowDurationMins": 300,
                        "resetsAt": int(now.timestamp()) + 3600},
            "secondary": {"usedPercent": value, "windowDurationMins": 10080,
                          "resetsAt": next_week},
            "planType": "pro",
        }}

    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    assert asyncio.run(cu.fetch_codex_usage(acct["id"], db, home=tmp_path / ".codex"))
    row = db.get_account(acct["id"])
    assert (row["cached_usage_7d"], row["cached_7d_resets_at"]) == (100.0, expired)
    assert walled_reason(row, now) is None
    # Not vacuous: the last weekly percent beside the next reset is a wall.
    next_iso = datetime.fromtimestamp(next_week, timezone.utc).isoformat()
    assert walled_reason({**row, "cached_7d_resets_at": next_iso}, now).startswith(
        "weekly critical"
    )


def test_an_unreadable_used_percent_warns_once_without_its_value(caplog):
    import logging

    cu._warned_shapes.clear()
    with caplog.at_level(logging.DEBUG, logger=cu.logger.name):
        for _ in range(3):
            cu.normalize_rate_limits(_two_windows("Infinity"))
    ours = [r for r in caplog.records if "usedPercent" in r.getMessage()]
    assert [r.levelno for r in ours] == [logging.WARNING, logging.DEBUG, logging.DEBUG]
    assert "five_hour" in ours[0].getMessage() and "str" in ours[0].getMessage()
    assert "the cache keeps the last reading and reset" in ours[0].getMessage()
    assert all("Infinity" not in r.getMessage() for r in ours)

@pytest.mark.parametrize("recovered", [True, False])
def test_saved_401_renews_once_in_place_or_explains_reauth(db, saved_logins, monkeypatch, recovered):
    """A 401 inside -32603 is recoverable. The body may contain a credential."""
    from jacked.api.routes.auth import _account_to_response
    from jacked.codex import usage_rpc
    from jacked.web.auth import fetch_usage

    live, saved, root, slot = saved_logins
    before = (root / "auth.json").read_bytes()
    sent = []

    async def fake_send(proc, msg):
        sent.append(msg)
        if "id" not in msg:
            return
        mid = msg["id"]
        reply = {"id": mid, "result": {}}
        if mid == 2:
            reply["error"] = {"code": -32603, "message": "HTTP 401 Unauthorized body sensitive"}
        if mid == 3:
            assert msg["params"] == {"refreshToken": True}
            reply["result"] = {"account": {"type": "chatgpt"} if recovered else None}
        if mid == 4:
            reply["result"] = RECORDED_RESULT
        proc.stdout.feed_data((json.dumps(reply) + "\n").encode())

    async def fake_read(*, home, renew_saved, **kwargs):
        from types import SimpleNamespace

        assert (root / ".jacked-codex-swap.lock").is_dir()
        return await usage_rpc.drive(SimpleNamespace(stdout=asyncio.StreamReader()), "1", renew_saved)

    monkeypatch.setattr(usage_rpc, "_send", fake_send)
    monkeypatch.setattr(cu, "read_codex_rate_limits", fake_read)
    state = {}
    result = asyncio.run(cu.fetch_codex_usage(saved, db, state=state))
    if recovered:
        assert result == RECORDED_RESULT and db.get_account(saved)["last_error"] is None
        assert sent[-1]["method"] == "account/rateLimits/read"
    else:
        assert result is None and db.get_account(saved)["last_error"] == usage_rpc.REAUTH
        assert _account_to_response(db.get_account(saved)).validation_status == "invalid"
        assert asyncio.run(cu.fetch_codex_usage(saved, db, state=state)) is None
    assert asyncio.run(fetch_usage(live, db, manual=True)) is None
    assert [m["method"] for m in sent].count("account/read") == 1
    assert (root / "auth.json").read_bytes() == before


@pytest.mark.parametrize("renewal, dead", [
    ({"result": {"account": None}}, True),
    ({"result": {"account": {"type": "chatgpt"}}}, False),
    ({"error": {"code": -32603, "message": "connection reset"}}, False),
], ids=["refused-for-good", "no-answer-from-openai", "app-server-error"])
def test_only_a_refused_renewal_calls_a_saved_login_revoked(db, saved_logins, monkeypatch, renewal, dead):
    """REVOKED blocks a switch and stops the reads. The access token's 401 says
    "revoked" too, but a login whose renewal lost its connection can be good.
    The replies have the shape of codex 0.180.0 (account_processor, provider.rs)."""
    from types import SimpleNamespace

    from jacked.codex import usage_rpc

    _, saved, _, _ = saved_logins
    denied = {"error": {"code": -32603, "message": "401 Unauthorized: token_revoked, revoked"}}
    replies = {1: {"result": {}}, 2: denied, 3: renewal, 4: denied}

    async def fake_send(proc, msg):
        if "id" in msg:
            proc.stdout.feed_data((json.dumps({"id": msg["id"], **replies[msg["id"]]}) + "\n").encode())

    async def read(*, renew_saved, **kwargs):
        return await usage_rpc.drive(SimpleNamespace(stdout=asyncio.StreamReader()), "1", renew_saved)

    monkeypatch.setattr(usage_rpc, "_send", fake_send)
    monkeypatch.setattr(cu, "read_codex_rate_limits", read)
    state = {}
    for _ in range(2):  # the second read may not renew again
        assert asyncio.run(cu.fetch_codex_usage(saved, db, state=state)) is None
        assert db.get_account(saved)["last_error"] == (usage_rpc.REVOKED if dead else usage_rpc.REAUTH)


def test_revocation_during_a_new_sign_in_does_not_invalidate_the_replacement(
    db, saved_logins, monkeypatch
):
    from jacked.codex.usage_rpc import REVOKED

    _, saved, _, slot = saved_logins

    async def read(**kwargs):
        (slot / "auth.json").write_text(json.dumps(_root_auth("W", "b@example.com")))
        raise cu.CodexUsageError(REVOKED)

    monkeypatch.setattr(cu, "read_codex_rate_limits", read)
    state = {}
    assert asyncio.run(cu.fetch_codex_usage(saved, db, state=state)) == {"_cached": True}
    assert db.get_account(saved)["last_error"] is None
    assert "codex_revoked_login" not in state


def test_revoked_saved_session_waits_for_a_new_login(db, saved_logins, monkeypatch):
    from types import SimpleNamespace

    from jacked.codex import usage_rpc
    from jacked.web.provider_usage import provider_usage_failed_message, usage_validation_status

    _, saved, root, slot = saved_logins
    live = (root / "auth.json").read_bytes()
    state = {}
    calls = []

    async def fake_send(proc, msg):
        if "id" not in msg:
            return
        mid = msg["id"]
        reply = {"id": mid, "result": {}}
        if mid == 2:
            reply["error"] = {"message": "401 Unauthorized: token_invalidated, revoked secret"}
        if mid == 3:
            reply["error"] = {"message": "refresh token was revoked"}
        proc.stdout.feed_data((json.dumps(reply) + "\n").encode())

    async def read(*, home, renew_saved, **kwargs):
        assert home == slot
        calls.append(home)
        if len(calls) > 1:
            return RECORDED_RESULT
        proc = SimpleNamespace(stdout=asyncio.StreamReader())
        return await usage_rpc.drive(proc, "1", renew_saved)

    monkeypatch.setattr(usage_rpc, "_send", fake_send)
    monkeypatch.setattr(cu, "read_codex_rate_limits", read)
    db.update_account_usage_cache(saved, seven_day=23.0)
    for _ in range(2):
        assert asyncio.run(cu.fetch_codex_usage(saved, db, state=state)) is None
    row = db.get_account(saved)
    assert row["cached_usage_7d"] == 23 and row["consecutive_failures"] == 1
    assert usage_validation_status(row) == "invalid"
    assert provider_usage_failed_message(row) == usage_rpc.REVOKED
    assert len(calls) == 1
    (slot / "auth.json").write_text(json.dumps(_root_auth("W", "b@example.com")))
    assert asyncio.run(cu.fetch_codex_usage(saved, db, state=state)) == RECORDED_RESULT
    assert db.get_account(saved)["last_error"] is None
    assert (root / "auth.json").read_bytes() == live
