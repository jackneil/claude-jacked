"""Grok usage is read-only and must never cross accounts or cache a bill."""

import asyncio
import json

import httpx
import pytest

from jacked.api.routes.auth import _account_to_response
from jacked.grok import usage
from jacked.grok.accounts import import_grok_account, slot_auth_path
from jacked.web.database import Database
from jacked.web.provider_usage import fetch_non_claude_usage

PERIOD = {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": "2027-01-01T10:35:17Z"}
CONFIG = {"currentPeriod": PERIOD, "creditUsagePercent": 7, "prepaidBalance": {"val": 123}}


@pytest.mark.parametrize("field, value", [
    ("creditUsagePercent", None), ("creditUsagePercent", True),
    ("creditUsagePercent", -1), ("creditUsagePercent", 101),
    ("currentPeriod", dict(PERIOD, type="monthly")), ("currentPeriod", dict(PERIOD, end="bad")),
])
def test_malformed_or_nonweekly_readings_are_never_zero_usage(field, value):
    assert usage.weekly_usage({"config": {**CONFIG, field: value}}) is None


def _login(user):
    return {"https://auth.x.ai::cli": {
        "user_id": user, "email": f"{user}@example.com",
        "key": f"access-{user}", "refresh_token": f"refresh-{user}",
    }}


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setenv("GROK_HOME", str(tmp_path))
    db = Database(str(tmp_path / "j.db"))
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(_login("a")))
    row = import_grok_account(db, make_active=True)
    yield db, row, path
    db.close()


def test_grok_reads_only_matching_slot_and_preserves_cache_on_401(account, monkeypatch, caplog):
    db, row, path = account
    aid = row["id"]
    path.write_text(json.dumps(_login("b")))
    calls = []
    client = httpx.AsyncClient

    def handle(request):
        assert str(request.url) == "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
        assert request.headers["authorization"] == "Bearer access-a"
        assert request.headers["x-xai-token-auth"] == "xai-grok-cli"
        calls.append(request.method)
        if len(calls) > 1:
            return httpx.Response(401, text="private details")
        return httpx.Response(200, json={"config": CONFIG})

    def make_client(**kwargs):
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    assert asyncio.run(fetch_non_claude_usage(row, aid, db, allow_refresh=False)) == {"_cached": True}
    result = asyncio.run(fetch_non_claude_usage(row, aid, db, allow_refresh=True))
    assert result == {"source": "grok_usage", "seven_day": {
        "utilization": 7, "resets_at": "2027-01-01T10:35:17+00:00",
    }}
    cached = db.get_account(aid)
    assert cached["cached_usage_7d"] == 7 and cached["cached_usage_5h"] is None
    assert json.loads(cached["cached_usage_raw"]) == result
    assert _account_to_response(cached).windows.five_hour.state == "absent"
    assert asyncio.run(usage.fetch_grok_usage(row, db)) is None
    after = db.get_account(aid)
    assert after["usage_cached_at"] == cached["usage_cached_at"] and after["last_error"] == usage.REAUTH
    assert _account_to_response(after).validation_status == "invalid"
    assert calls == ["GET", "GET"]
    assert "private details" not in caplog.text and "access-a" not in caplog.text


def test_replaced_grok_login_discards_the_inflight_read(account, monkeypatch):
    db, row, path = account

    async def replace(key):
        path.write_text(json.dumps(_login("b")))
        slot_auth_path(row["id"], path.parent).write_text(json.dumps(_login("b")))
        return usage.weekly_usage({"config": CONFIG})

    monkeypatch.setattr(usage, "_read", replace)
    assert asyncio.run(usage.fetch_grok_usage(row, db)) == {"_cached": True}
    assert not db.get_account(row["id"])["usage_cached_at"]
