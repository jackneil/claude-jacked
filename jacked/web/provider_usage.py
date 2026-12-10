"""Non-Claude provider usage fetching extracted from ``jacked.web.auth``."""

from __future__ import annotations

import asyncio
from typing import Any

from jacked.providers import ANTIGRAVITY, CODEX, provider_of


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
        from jacked.codex.usage import fetch_codex_usage, live_codex_account_id

        # Poll only the live ~/.codex account; inactive slots keep cached usage.
        if not allow_refresh or await asyncio.to_thread(live_codex_account_id, db) != account_id:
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

    # Grok has no usage reader; return cached marker.
    return {"_cached": True}


def provider_usage_failed_message(account: dict[str, Any] | None) -> str:
    """Human-readable error when live usage refresh returns None."""
    provider = provider_of(account) if account else "claude"
    if provider == CODEX:
        return "Failed to read Codex usage. Make sure `codex` is installed and signed in."
    if provider == ANTIGRAVITY:
        return "Failed to read Antigravity usage. Make sure `agy` is installed and signed in."
    return "Failed to fetch usage from Anthropic API"
