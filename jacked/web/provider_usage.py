"""Non-Claude provider usage fetching extracted from ``jacked.web.auth``."""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any

from jacked.providers import ANTIGRAVITY, CODEX, GROK, provider_of


@lru_cache(maxsize=1)
def _codex_queue(loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
    """Serialize Refresh All on the current loop. Tray restarts replace the loop."""
    return asyncio.Lock()


async def fetch_non_claude_usage(
    account: dict[str, Any],
    account_id: int,
    db,
    *,
    allow_refresh: bool,
    state=None,
) -> dict[str, Any] | None:
    """Dispatch usage fetch for non-Claude providers (Codex, Antigravity, Grok)."""
    provider = provider_of(account)
    if provider == CODEX:
        from jacked.codex.switching import codex_slot_auth_path
        from jacked.codex.usage import fetch_codex_usage, live_codex_account_id

        if not allow_refresh:
            return {"_cached": True}
        # The cross-process swap lock is non-blocking for polls. Queue the
        # dashboard's own reads so one poll doesn't cancel all its siblings.
        async with _codex_queue(asyncio.get_running_loop()):
            if not await asyncio.to_thread(codex_slot_auth_path(account_id).is_file):
                if await asyncio.to_thread(live_codex_account_id, db) != account_id:
                    return {"_cached": True}
            return await fetch_codex_usage(account_id, db, state=state)

    if provider == ANTIGRAVITY:
        from jacked.antigravity.usage import (
            fetch_antigravity_usage,
            live_antigravity_account_id,
        )

        # `agy usage --json` reports whichever Google account is active live.
        if not allow_refresh or await asyncio.to_thread(live_antigravity_account_id, db) != account_id:
            return {"_cached": True}
        return await fetch_antigravity_usage(account_id, db, state=state)

    if provider == GROK and allow_refresh:
        from jacked.grok.usage import fetch_grok_usage

        return await fetch_grok_usage(account, db)

    return {"_cached": True}


def usage_validation_status(row: dict) -> str:
    """An existing CLI file alone cannot contradict an explicit 401."""
    if row.get("last_error") and provider_of(row) in (CODEX, GROK):
        from jacked.codex.usage_rpc import REAUTH as codex_reauth, REVOKED
        from jacked.grok.usage import REAUTH as grok_reauth

        errors = (codex_reauth, REVOKED) if provider_of(row) == CODEX else (grok_reauth,)
        if row["last_error"] in errors:
            return "invalid"
    return row.get("validation_status", "unknown")


def provider_usage_failed_message(account: dict[str, Any] | None) -> str:
    """Human-readable error when live usage refresh returns None."""
    provider = provider_of(account) if account else "claude"
    if provider == GROK:
        from jacked.grok.usage import REAUTH, UNAVAILABLE

        return REAUTH if account.get("last_error") == REAUTH else UNAVAILABLE
    if provider == CODEX:
        from jacked.codex.usage_rpc import REAUTH, REVOKED

        if account.get("last_error") in (REAUTH, REVOKED):
            return account["last_error"]
        return "Failed to read Codex usage. Make sure `codex` is installed and signed in."
    if provider == ANTIGRAVITY:
        return "Failed to read Antigravity usage. Make sure `agy` is installed and signed in."
    return "Failed to fetch usage from Anthropic API"
