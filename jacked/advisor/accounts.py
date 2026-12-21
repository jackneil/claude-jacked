"""Read only the selected account and verify the login its CLI would use."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path


class _Settings:
    """Use the shared Claude selection rule without initializing a database."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None


def _database():
    path = Path.home() / ".claude" / "jacked.db"
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2))


def selected_row(provider: str) -> dict | None:
    """Never create or migrate a database, or fetch stored credentials."""
    from jacked.web.database import Database, selected_account_id

    try:
        with _database() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            settings = _Settings(conn)
            if provider == "claude":
                account_id = selected_account_id(settings)
            else:
                key = Database.active_account_setting_key(provider)
                account_id = int(settings.get_setting(key) or 0)
            if not account_id:
                return None
            row = conn.execute(
                """SELECT id, provider, email, organization_uuid, is_active, is_deleted,
                          validation_status, subscription_type, rate_limit_tier,
                          usage_cached_at, cached_usage_raw, cached_usage_5h, cached_usage_7d,
                          cached_5h_resets_at, cached_7d_resets_at,
                          cached_5h_read_at, cached_7d_read_at
                     FROM accounts WHERE id = ? AND provider = ?""",
                (account_id, provider),
            ).fetchone()
            return dict(row) if row else None
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        return None


def _claude_matches(account_id: int) -> bool:
    from jacked.api.credential_helpers import read_fresh_active_token

    home = os.getenv("CLAUDE_CONFIG_DIR")
    if home and Path(home) != Path.home() / ".claude":
        return False
    # A CLI sign-in can preserve the old account stamp. Require the access
    # token to match a known publication too, without fetching a profile.
    live = read_fresh_active_token(account_id)
    if not live:
        return False
    with _database() as conn:
        return (
            conn.execute(
                """SELECT 1 FROM accounts WHERE id = ? AND provider = 'claude'
               AND is_active = 1 AND is_deleted = 0
               AND ? IN (cc_access_token, access_token)""",
                (account_id, live),
            ).fetchone()
            is not None
        )


def _codex_matches(row: dict) -> bool:
    from jacked.codex.credentials import (
        credential_store_mode,
        extract_identity,
        read_auth_json,
    )
    from jacked.codex.row_match import EXACT, codex_row_match

    if credential_store_mode() == "keyring":
        return False
    auth = read_auth_json()
    if not auth or auth.get("OPENAI_API_KEY"):
        return False
    access = (auth.get("tokens") or {}).get("access_token")
    if not isinstance(access, str) or not access.strip():
        return False
    identity = extract_identity(auth)
    return (
        identity.auth_mode in (None, "chatgpt")
        and codex_row_match(
            row["email"], row["organization_uuid"], identity.email, identity.account_id
        )
        == EXACT
    )


def _agy_matches(row: dict) -> bool:
    from jacked.antigravity.credentials import (
        extract_token_fields,
        load_slot_token,
        token_fingerprint,
    )
    from jacked.antigravity.store import read_live_token_raw

    live = read_live_token_raw()
    if not live:
        return False
    email = extract_token_fields(live).get("email")
    if email:
        return email.casefold() == row["email"].casefold()
    # Some agy versions only expose an identity through the imported slot.
    fingerprint = token_fingerprint(live)
    return bool(
        fingerprint and fingerprint == token_fingerprint(load_slot_token(row["id"]))
    )


def matches_login(row: dict) -> bool:
    """Reject uncertain identity, including homes relative to the parent's cwd."""
    provider = row["provider"]
    try:
        if provider == "claude":
            return _claude_matches(row["id"])
        if provider == "antigravity":
            return _agy_matches(row)
        override = os.getenv(f"{provider.upper()}_HOME")
        if override and not Path(override).is_absolute():
            return False
        if provider == "codex":
            return _codex_matches(row)
        if provider == "grok":
            from jacked.grok.usage import matches_live_subscription

            return matches_live_subscription(row)
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RuntimeError,
    ):
        # A malformed or inaccessible live store cannot prove subscription ownership.
        return False
    return False
