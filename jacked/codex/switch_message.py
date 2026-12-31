"""What the dashboard and ``jacked codex use`` say after a Codex switch."""

from __future__ import annotations

from typing import Optional

from .daemon import CURRENT, FAILED, NEEDS_RESTART, RESTARTED, STOPPED, UNVERIFIED

_STOP_BY_HAND = "close every Codex window, then run `codex app-server daemon stop`"

# The first sentences, by what Codex's background service is after the switch.
# With no service running the plain "Restart Codex" line is true: the next
# Codex window reads the new login.
_HEADS = {
    CURRENT: (
        "Switched the Codex account. Codex's background service already answers as this "
        "account. If its app or IDE is open, restart that."
    ),
    NEEDS_RESTART: (
        "Switched the saved Codex login, but Codex still runs the login it started with: its "
        "background service keeps a login until it stops. To stop it, run "
        "`jacked codex use {id} --restart` on the computer that runs Codex. That ends Codex "
        "work that is running."
    ),
    STOPPED: (
        "Switched the Codex account and stopped Codex's background service. The next Codex "
        "window starts on this account. Restart its app or IDE too."
    ),
    RESTARTED: (
        "Switched the Codex account. Codex's background service started again, and it now "
        "answers as this account. Open your Codex windows again, and restart its app or IDE."
    ),
    UNVERIFIED: (
        "Switched the saved Codex login, but jacked could not confirm which login Codex runs. "
        "Open Codex and check /status. If it shows the old account, " + _STOP_BY_HAND + "."
    ),
    FAILED: (
        "Switched the saved Codex login, but Codex's background service did not stop, so Codex "
        "still runs the login it started with. To fix it, " + _STOP_BY_HAND + "."
    ),
}


def daemon_is_stale(daemon: Optional[str]) -> bool:
    """True when Codex may still run as the old account after the switch.

    >>> daemon_is_stale("needs_restart"), daemon_is_stale("restarted"), daemon_is_stale(None)
    (True, False, False)
    """
    return daemon in (NEEDS_RESTART, UNVERIFIED, FAILED)


def switch_message(
    db, target_id: int, signed_out_id: Optional[int], daemon: Optional[str] = None
) -> str:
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
    >>> "`jacked codex use 7 --restart`" in switch_message(db, 7, None, "needs_restart")
    True
    >>> switch_message(db, 7, None, "stopped").startswith("Switched the Codex account and stopped")
    True
    >>> "Restart Codex" in switch_message(db, 7, a, "stopped")
    False
    """
    head = _HEADS.get(daemon, "").format(id=target_id)
    if signed_out_id is None:
        return (
            (head or "Switched the Codex account. Restart Codex (or its app or IDE) to pick it up.")
            + " To switch, do not sign out of Codex or run `codex login`: both kill the saved login."
        )
    head = head or "Switched the Codex account. Restart Codex to pick it up."
    if signed_out_id == target_id:
        return (
            head + " Codex had signed out of this "
            "account. If you did not use Re-auth after that, its saved login is probably dead: "
            "choose Re-auth for it in the jacked dashboard."
        )
    row = db.get_account(signed_out_id) or {}
    plan = f" ({row['subscription_type']})" if row.get("subscription_type") else ""
    return (
        head + " Codex had signed out of "
        f"{row.get('email') or 'the last account'}{plan}, so that saved login is probably dead. "
        "If its card in the jacked dashboard says Re-auth, sign in again there."
    )
