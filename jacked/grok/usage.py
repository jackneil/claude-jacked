"""Read the weekly limit shown by Grok /usage, including on Windows.

The CLI's standalone usage command needs a background service that is
unavailable on some builds. Use the CLI's read-only credits endpoint.
Grok alone owns refresh. Never transmit a refresh token or an API key.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import httpx

from .accounts import _read_json, grok_home, slot_auth_path

logger = logging.getLogger(__name__)
_BILLING = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
UNAVAILABLE = "Grok did not report a weekly limit. Check /usage in the Grok CLI."
REAUTH = "Grok rejected this login. Open Grok to refresh it or choose Re-auth."


def _login_key(account, *, live_only=False):
    """Use one unambiguous xAI login, matching both the row and its user ID."""
    home = grok_home()
    paths = [home / "auth.json"]
    if not live_only:
        paths.append(slot_auth_path(account["id"], home))
    for path in paths:
        data = _read_json(path)
        if not data or len(data) != 1:
            continue
        issuer, record = next(iter(data.items()))
        if not isinstance(record, dict) or issuer.partition("::")[0] not in (
            "https://auth.x.ai", "https://accounts.x.ai",
        ):
            continue
        if (not account.get("email") or not account.get("organization_uuid")
                or str(record.get("email")).casefold() != account["email"].casefold()
                or record.get("user_id") != account["organization_uuid"]):
            continue
        key = record.get("key")
        if (isinstance(key, str) and key and key.isascii() and key.isprintable()
                and key != record.get("refresh_token") and not key.startswith("xai-")
                and record.get("refresh_token")):
            return key
    return None


def matches_live_subscription(account: dict) -> bool:
    """A child CLI spends the live login, never the saved slot of an account."""
    return _login_key(account, live_only=True) is not None


def weekly_usage(payload):
    """Keep only the validated weekly percentage and reset, never the bill."""
    config = payload.get("config") if isinstance(payload, dict) else None
    if not isinstance(config, dict):
        return None
    period = config.get("currentPeriod")
    if not isinstance(period, dict) or period.get("type") != "USAGE_PERIOD_TYPE_WEEKLY":
        return None
    used = config.get("creditUsagePercent")
    if type(used) not in (float, int) or not 0 <= used <= 100:
        return None
    try:
        reset = datetime.fromisoformat(str(period.get("end")).replace("Z", "+00:00"))
    except ValueError:
        return None
    if reset.tzinfo is None:
        return None
    return {"source": "grok_usage", "seven_day": {"utilization": used, "resets_at": reset.isoformat()}}


async def _read(key):
    async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
        response = await client.get(
            _BILLING, headers={"Authorization": f"Bearer {key}", "X-XAI-Token-Auth": "xai-grok-cli"}
        )
    response.raise_for_status()
    return weekly_usage(response.json())


async def fetch_grok_usage(account, db):
    """Bind both the request and the cache write to the same verified login."""
    account_id = account["id"]
    key = await asyncio.to_thread(_login_key, account)
    if not key:
        return {"_cached": True}
    message = UNAVAILABLE
    result = None
    try:
        result = await asyncio.wait_for(_read(key), timeout=12)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            message = REAUTH
        elif exc.response.status_code == 429:
            message = "Grok is rate limiting usage checks. Try again later."
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError):
        pass  # No provider text, billing data or auth headers in logs or errors.

    def persist():
        row = db.get_account(account_id)
        if not row or row.get("provider") != "grok" or _login_key(row) != key:
            return {"_cached": True}
        if not result:
            logger.warning("Grok usage unavailable for account %s", account_id)
            db.record_account_error(account_id, message, increment_failures=False)
            return None
        window = result["seven_day"]
        db.update_account_usage_cache(
            account_id, seven_day=window["utilization"], seven_day_resets_at=window["resets_at"],
            clear_five_hour=True, raw=result,
        )
        db.clear_account_errors(account_id)
        return result

    return await asyncio.to_thread(persist)
