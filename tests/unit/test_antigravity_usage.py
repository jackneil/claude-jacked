"""Tests for Antigravity usage normalization, TOCTOU guard, and per-model pills."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest

from jacked.antigravity import accounts, store, usage
from jacked.service.per_model import parse_per_model
from jacked.usage_plans.view import account_view
from jacked.web.database import Database


def _tok(email: str, rt: str = "1//r") -> str:
    return json.dumps({"access_token": "ya29.at", "refresh_token": rt, "email": email})


def _agy_payload(gem_5h=0.85, gem_7d=0.60, cg_5h=0.50, cg_7d=0.30) -> dict:
    return {
        "status": "SUCCESS",
        "command": {
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"window": "5h", "remaining_fraction": gem_5h, "reset_time": "2026-12-10T18:00:00Z"},
                            {"window": "weekly", "remaining_fraction": gem_7d, "reset_time": "2026-12-16T00:00:00Z"},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"window": "5h", "remaining_fraction": cg_5h, "reset_time": "2026-12-10T19:00:00Z"},
                            {"window": "weekly", "remaining_fraction": cg_7d, "reset_time": "2026-12-17T00:00:00Z"},
                        ],
                    },
                ]
            }
        },
    }


def test_normalize_antigravity_usage_extracts_gemini_and_claude_gpt():
    norm = usage.normalize_antigravity_usage(_agy_payload(gem_5h=0.85, gem_7d=0.60, cg_5h=0.50, cg_7d=0.25))
    assert norm["five_hour"]["utilization"] == 15.0
    assert norm["seven_day"]["utilization"] == 40.0
    assert norm["five_hour_resets_at"] == "2026-12-10T18:00:00Z"
    assert norm["seven_day_resets_at"] == "2026-12-16T00:00:00Z"

    models = parse_per_model(norm["raw"])
    assert len(models) == 1
    assert models[0]["label"] == "Claude & GPT"
    assert models[0]["utilization"] == 75.0


def test_normalize_rejects_bad_status_and_empty_groups():
    with pytest.raises(ValueError, match="FAILED"):
        usage.normalize_antigravity_usage({"status": "FAILED"})
    with pytest.raises(ValueError, match="no quota groups"):
        usage.normalize_antigravity_usage({"status": "SUCCESS", "command": {"data": {"groups": []}}})


def test_fetch_usage_skips_inactive_and_discards_on_concurrent_swap(tmp_path):
    db = Database(str(tmp_path / "jacked.db"))
    try:
        store.write_live_token_raw(_tok("a1@gmail.com", "1//r1"))
        a1, _ = accounts.import_live_antigravity(db)
        a2, _ = accounts.upsert_antigravity_slot(
            db, email="a2@gmail.com", raw_json=_tok("a2@gmail.com", "1//r2"),
            make_active=False,
        )

        # Non-live slot returns _cached without invoking agy.
        with patch.object(usage, "find_bin", return_value="/bin/agy") as fb:
            res2 = asyncio.run(usage.fetch_antigravity_usage(a2["id"], db))
        assert res2 == {"_cached": True}
        fb.assert_not_called()

        # Concurrent swap during `agy usage --json` discards the read.
        def _swap_during_usage(_bin, _timeout):
            store.write_live_token_raw(_tok("a2@gmail.com", "1//r2"))
            db.set_active_account_id(a2["id"], provider="antigravity")
            return _agy_payload(gem_5h=0.20, gem_7d=0.10)

        with patch.object(usage, "find_bin", return_value="/bin/agy"), \
                patch.object(usage, "_run_agy_usage", side_effect=_swap_during_usage):
            res_race = asyncio.run(usage.fetch_antigravity_usage(a1["id"], db))
        assert res_race is None
        assert db.get_account(a1["id"])["cached_usage_5h"] is None

        # Normal active fetch persists cached usage + raw per-model breakdown.
        with patch.object(usage, "find_bin", return_value="/bin/agy"), \
                patch.object(usage, "_run_agy_usage", return_value=_agy_payload(gem_5h=0.75, gem_7d=0.50)):
            res_ok = asyncio.run(usage.fetch_antigravity_usage(a2["id"], db))
        assert res_ok["five_hour"]["utilization"] == 25.0
        row = db.get_account(a2["id"])
        assert row["cached_usage_5h"] == 25.0
        assert row["cached_usage_7d"] == 50.0
        view = account_view(row)
        assert view.session.state == "present"
        assert view.weekly_state == "present"
    finally:
        db.close()
