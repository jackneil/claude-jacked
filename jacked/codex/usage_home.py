"""Choose a verified Codex login for a usage read under the shared swap lock."""

from __future__ import annotations

import asyncio
from pathlib import Path

from .credentials import credential_store_mode, detect_codex_account, extract_identity
from .switching import _read_json, _refresh_token_of, codex_account_home, find_codex_account_id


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


async def finish_live_read(db, account_id: int, root: Path, *, capture: bool) -> bool:
    """Keep the swap lock until the worker has finished any credential write."""
    task = asyncio.create_task(asyncio.to_thread(_finish_live_read, db, account_id, root, capture))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _finish_live_read(db, account_id: int, root: Path, capture: bool) -> bool:
    """Check who still owns the root. A CLI sign-in ignores jacked's lock."""
    from .switching import sync_live_login_locked

    auth = _read_json(root / "auth.json")
    if not auth or credential_store_mode(root) == "keyring":
        return False
    identity = extract_identity(auth)
    if find_codex_account_id(db, identity) != account_id:
        return False
    if capture:
        sync_live_login_locked(db, root, auth)
    return True


def login_stamp(home: Path) -> tuple | None:
    """Identify an unchanged saved file without retaining credential data."""
    try:
        stat = (home / "auth.json").stat()
    except OSError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


def renewal_guard(db, account_id, root: Path, selected: Path, state):
    """Allow one recovery per saved credential, never rotate the live file.

    Called off the event loop, inside the same swap lock as the initial
    read. A switch or an external login can change which file is safe.
    """
    if selected == root:
        return None

    def authorize():
        if usage_home(db, account_id, root, explicit=False) != selected:
            return False
        stamp = login_stamp(selected)
        if stamp is None:
            return False
        refresh = _refresh_token_of(_read_json(selected / "auth.json") or {})
        if not refresh or refresh == _refresh_token_of(_read_json(root / "auth.json") or {}):
            return False
        if state is not None:
            if state.get("codex_renewal_attempt") == stamp:
                return False
            state["codex_renewal_attempt"] = stamp
        return True

    return authorize
