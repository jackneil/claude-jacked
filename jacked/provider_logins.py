"""Resolve the CLI logins displayed in Accounts and the quick controls."""

from __future__ import annotations

import logging

from jacked.providers import ANTIGRAVITY, CODEX, GROK, provider_of

logger = logging.getLogger(__name__)


def _live_id(db, provider: str) -> int | None:
    if provider == CODEX:
        from jacked.codex.credentials import live_chatgpt_identity
        from jacked.codex.accounts import exact_codex_account_id

        identity = live_chatgpt_identity()
        return exact_codex_account_id(db, identity) if identity and identity.email else None
    if provider == GROK:
        from jacked.grok.accounts import live_grok_account_id

        return live_grok_account_id(db)
    if provider == ANTIGRAVITY:
        from jacked.antigravity.accounts import live_antigravity_account_id

        return live_antigravity_account_id(db, include_inactive=True)
    return None


def active_ids_by_provider(db, rows: list[dict], claude_id: int | None) -> dict[str, int | None]:
    """Resolve each represented provider once, including sign-ins outside Jacked.

    Claude has its own credential resolver. A saved selection alone cannot
    establish who owns the current CLI login after a sign-out or rotation.
    """
    ids = {"claude": claude_id}
    for provider in {provider_of(row) for row in rows if row} - {"claude"}:
        try:
            ids[provider] = _live_id(db, provider)
        except Exception as exc:  # noqa: BLE001 - isolate unreadable stores, never log credentials
            logger.debug("Active %s account unreadable (%s)", provider, type(exc).__name__)
    return ids
