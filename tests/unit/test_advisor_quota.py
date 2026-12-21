"""The advisor can spend quota only when every applicable window permits it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from jacked.advisor.quota import assess
from jacked.antigravity.usage import normalize_antigravity_usage

NOW = datetime(2026, 12, 20, tzinfo=UTC)
STAMP = NOW.timestamp()
SOON = (NOW + timedelta(hours=1)).isoformat()
LATER = (NOW + timedelta(days=2)).isoformat()


def _row(five=12, week=24, *, provider="claude", raw=None):
    if raw is None:
        raw = {
            "five_hour": {"utilization": five, "resets_at": SOON},
            "seven_day": {"utilization": week, "resets_at": LATER},
        }
    return {
        "provider": provider,
        "is_active": 1,
        "validation_status": "valid",
        "usage_cached_at": int(STAMP),
        "cached_5h_read_at": STAMP if five is not None else None,
        "cached_7d_read_at": STAMP if week is not None else None,
        "cached_usage_5h": five,
        "cached_usage_7d": week,
        "cached_5h_resets_at": SOON if five is not None else None,
        "cached_7d_resets_at": LATER if week is not None else None,
        "cached_usage_raw": json.dumps(raw),
    }


def test_each_window_gets_its_own_reserve_and_reset():
    assert assess(_row(99, 89), NOW)[0] == 99
    score, reason = assess(_row(99, 90), NOW)
    assert score is None and "7d" in reason
    assert assess(_row(100, 1), NOW)[0] is None
    for reset in (None, "bad", (NOW + timedelta(seconds=3601)).isoformat()):
        row = _row(90) | {"cached_5h_resets_at": reset}
        assert assess(row, NOW)[0] is None


def test_partial_refresh_does_not_revalidate_other_windows():
    for field in ("usage_cached_at", "cached_5h_read_at", "cached_7d_read_at"):
        for stamp in (None, STAMP + 1, STAMP - 901):
            assert assess(_row() | {field: stamp}, NOW)[0] is None
    assert assess(_row() | {"cached_5h_read_at": STAMP - 900}, NOW)[0] == 24
    expired = _row() | {"cached_5h_resets_at": NOW.isoformat()}
    assert assess(expired, NOW)[0] is None


@pytest.mark.parametrize(
    "changes",
    [
        {"is_active": 0},
        {"is_deleted": 1},
        {"validation_status": "invalid"},
        {"cached_usage_raw": "broken"},
        {"cached_usage_5h": None},
        {"cached_usage_7d": "nan"},
        {"cached_usage_5h": -1},
    ],
)
def test_no_spend_on_unavailable_or_unreadable_rows(changes):
    assert assess(_row() | changes, NOW)[0] is None


def test_explicitly_idle_claude_window_counts_as_zero():
    row = _row(None, 23, raw={"five_hour": None, "seven_day": {"utilization": 23}})
    assert assess(row, NOW)[0] == 23


def test_partial_claude_limits_can_protect_a_recently_underused_account():
    raw = {
        "limits": [
            {"kind": "session", "percent": 12},
            {"kind": "weekly_all", "percent": 98, "resets_at": LATER},
        ]
    }
    assert assess(_row(12, 10, raw=raw), NOW)[0] is None
    raw["limits"][1]["resets_at"] = SOON
    assert assess(_row(12, 10, raw=raw), NOW)[0] == 98
    raw["limits"][0]["percent"] = 100
    assert assess(_row(12, 10, raw=raw), NOW)[0] is None


def test_scoped_limit_can_veto_without_exposing_model_name():
    raw = {
        "limits": [
            {"kind": "weekly_all"},
            {
                "kind": "weekly_scoped",
                "percent": 96,
                "resets_at": LATER,
                "scope": {"model": {"display_name": "PRIVATE"}},
            },
        ],
    }
    row = _row(None, 6, raw=raw)
    score, reason = assess(row, NOW)
    assert score is None and "model" in reason.lower() and "PRIVATE" not in reason


def test_weekly_only_accounts_ignore_absent_session_but_respect_provider_block():
    codex = {
        "rateLimits": {
            "primary": {"usedPercent": 25, "windowDurationMins": 10080},
            "secondary": None,
        },
    }
    grok = {"source": "grok_usage", "seven_day": {"utilization": 25}}
    for provider, raw in (("codex", codex), ("grok", grok)):
        assert assess(_row(100, 25, provider=provider, raw=raw), NOW)[0] == 25
    codex["ordinaryUsageAllowed"] = False
    assert assess(_row(None, 25, provider="codex", raw=codex), NOW)[0] is None


def test_codex_reserve_needs_a_reset_from_the_current_reading():
    # Codex can omit resetsAt. The cache then keeps an unrelated old reset.
    primary = {"usedPercent": 95, "windowDurationMins": 300}
    raw = {
        "rateLimits": {"primary": primary, "secondary": None},
        "rateLimitsByLimitId": {"codex": {"primary": {"usedPercent": 95}}},
    }
    assert assess(_row(95, None, provider="codex", raw=raw), NOW)[0] is None
    # The abbreviated overall duplicate has no reset even on a complete read.
    primary["resetsAt"] = STAMP + 3600
    assert assess(_row(95, None, provider="codex", raw=raw), NOW)[0] == 95


def test_named_codex_short_window_can_veto_despite_low_weekly_use():
    raw = {
        "rateLimits": {
            "primary": {"usedPercent": 12, "windowDurationMins": 300},
            "secondary": {"usedPercent": 24, "windowDurationMins": 10080},
        },
        "rateLimitsByLimitId": {
            "named": {
                "limitName": "Model",
                "primary": {"usedPercent": 96, "resetsAt": STAMP + 7200},
                "secondary": {"usedPercent": 8},
            }
        },
    }
    assert assess(_row(provider="codex", raw=raw), NOW)[0] is None


def test_antigravity_default_can_use_either_group_and_either_window():
    groups = [
        {
            "name": "Gemini",
            "buckets": [{"window": "5h", "remaining_fraction": 0.88}],
        },
        {
            "name": "Claude and GPT",
            "buckets": [
                {"window": "5h", "remaining_fraction": 0.03, "reset_time": LATER},
                {"window": "weekly", "remaining_fraction": 0.80},
            ],
        },
    ]
    raw = normalize_antigravity_usage({"groups": groups})["raw"]
    assert assess(_row(12, None, provider="antigravity", raw=raw), NOW)[0] is None
    groups[1]["buckets"][0]["reset_time"] = SOON
    raw = normalize_antigravity_usage({"groups": groups})["raw"]
    assert assess(_row(12, None, provider="antigravity", raw=raw), NOW)[0] == 97
