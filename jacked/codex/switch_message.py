"""What the dashboard and ``jacked codex use`` say after a Codex switch."""

from __future__ import annotations

from typing import Optional


def switch_message(db, target_id: int, signed_out_id: Optional[int]) -> str:
    """The next step after a switch, and the login that Codex probably killed.

    >>> from jacked.web.database import Database
    >>> db = Database(":memory:")
    >>> a = db.create_account("a@x.com", "t", 9999999999, provider="codex", subscription_type="team")["id"]
    >>> switch_message(db, 7, None).startswith("Switched the Codex account. Restart Codex")
    True
    >>> "had signed out of a@x.com (team)" in switch_message(db, 7, a)
    True
    >>> "had signed out of this account" in switch_message(db, a, a)
    True
    """
    if signed_out_id is None:
        return (
            "Switched the Codex account. Restart Codex (or its app or IDE) to pick it up. "
            "To switch, do not sign out of Codex or run `codex login`: both kill the saved login."
        )
    if signed_out_id == target_id:
        return (
            "Switched the Codex account. Restart Codex to pick it up. Codex had signed out of this "
            "account. If you did not use Re-auth after that, its saved login is probably dead: "
            "choose Re-auth for it in the jacked dashboard."
        )
    row = db.get_account(signed_out_id) or {}
    plan = f" ({row['subscription_type']})" if row.get("subscription_type") else ""
    return (
        "Switched the Codex account. Restart Codex to pick it up. Codex had signed out of "
        f"{row.get('email') or 'the last account'}{plan}, so that saved login is probably dead. "
        "If its card in the jacked dashboard says Re-auth, sign in again there."
    )
