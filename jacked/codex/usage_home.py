"""Choose a verified Codex login for a usage read under the shared swap lock."""

from __future__ import annotations

from pathlib import Path

from .credentials import detect_codex_account
from .switching import codex_account_home, find_codex_account_id


def usage_home(db, account_id: int, root: Path, *, explicit: bool) -> Path | None:
    """Prefer the live login. Never seed an absent slot from a different login.

    The app server can rotate credentials in place. Only use a saved login
    when its seat and workspace identify the requested row and it cannot be
    a second copy of the live credential. An explicit home is root-only.
    """
    live = detect_codex_account(root)
    if live.swappable and live.identity:
        if find_codex_account_id(db, live.identity) == account_id:
            return root
    elif (root / "auth.json").exists():
        return None  # an unreadable live file might be mid-rotation
    if explicit:
        return root if not live.present else None

    slot = codex_account_home(account_id, root)
    return slot if slot_matches(db, account_id, slot) else None


def slot_matches(db, account_id: int, slot: Path) -> bool:
    """Token rotation is fine as long as the same seat still owns the login."""
    saved = detect_codex_account(slot)
    identity = saved.identity
    if not saved.swappable or not identity or not identity.email:
        return False
    return find_codex_account_id(db, identity) == account_id
