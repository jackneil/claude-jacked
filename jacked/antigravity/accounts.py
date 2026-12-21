"""Antigravity multi-account import, slot switching, sync, and validation."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Iterator, Mapping

from jacked import pid_lockdir
from jacked.antigravity.credentials import (
    extract_token_fields,
    load_slot_token,
    remove_slot_token,
    save_slot_token,
    token_fingerprint,
)
from jacked.antigravity.store import (
    FORCE_FILE_ENV,
    antigravity_cli_dir,
    read_live_token_raw,
    write_live_token_raw,
)
from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.providers import ANTIGRAVITY, provider_of
from jacked.public_errors import PublicError
from jacked.winproc import NO_WINDOW

logger = logging.getLogger("jacked.antigravity.accounts")

_SIGNED_IN_RE = re.compile(r"Signed in as\s+([^\s()]+)", re.IGNORECASE)
_LOCK_TIMEOUT_SECONDS = 10.0
_MANAGED_TOKEN = "__antigravity_managed__"
ANTIGRAVITY_EXPIRES_SENTINEL = 2147483647


class AntigravityAuthError(PublicError):
    """Safe user-facing error raised by Antigravity account workflows."""


def _lock_dir(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else antigravity_cli_dir()
    return base / "jacked-switch.lock"


@contextlib.contextmanager
def _switch_lock(root: Path | None = None, timeout: float = _LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Serialize live Antigravity credential reads/writes across processes."""
    lock = _lock_dir(root)
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    acquired = False
    while time.monotonic() < deadline:
        if pid_lockdir.try_acquire(lock):
            acquired = True
            break
        if pid_lockdir.is_stale(lock):
            pid_lockdir.release(lock)
            continue
        time.sleep(0.05)
    if not acquired:
        raise AntigravityAuthError("Antigravity account switch is busy; try again in a moment.")
    try:
        yield
    finally:
        pid_lockdir.release(lock)


@contextlib.asynccontextmanager
async def _switch_lock_off_loop(root: Path | None = None):
    lock = _lock_dir(root)
    acquired = await asyncio.to_thread(_acquire_blocking, lock, _LOCK_TIMEOUT_SECONDS)
    if not acquired:
        raise AntigravityAuthError("Antigravity account switch is busy; try again in a moment.")
    try:
        yield
    finally:
        await asyncio.to_thread(pid_lockdir.release, lock)


def _acquire_blocking(lock: Path, timeout: float) -> bool:
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_lockdir.try_acquire(lock):
            return True
        if pid_lockdir.is_stale(lock):
            pid_lockdir.release(lock)
            continue
        time.sleep(0.05)
    return False


def build_isolated_env(home: Path | None = None, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build an environment dict pointing ``agy`` at ``home`` with file storage."""
    env = dict(os.environ if base_env is None else base_env)
    if home is not None:
        home_str = str(home)
        env["HOME"] = home_str
        env["USERPROFILE"] = home_str
        env[FORCE_FILE_ENV] = "1"
    return env


def probe_agy_login_status(
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 10.0,
) -> str | None:
    """Return the signed-in email reported by ``agy login --status``, or None."""
    agy_bin = find_bin("agy")
    if not agy_bin:
        return None
    proc_env = build_cli_env(agy_bin, build_isolated_env(home, env))
    try:
        proc = subprocess.run(
            cli_exec_argv(agy_bin, "login", "--status"),
            env=proc_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    match = _SIGNED_IN_RE.search(combined)
    if not match:
        return None
    return match.group(1).strip().lower() or None


def resolve_live_email(
    raw_json: str,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve Google email from token JSON first, then ``agy login --status``."""
    try:
        fields = extract_token_fields(raw_json)
    except ValueError:
        return None
    if fields.get("email"):
        return str(fields["email"])
    return probe_agy_login_status(home=home, env=env)


def find_matching_slot(
    db,
    email: str | None,
    raw_json: str | None = None,
    root: Path | None = None,
    *,
    include_inactive: bool = False,
) -> dict | None:
    """Locate an existing Antigravity account slot by fingerprint or email."""
    fp = token_fingerprint(raw_json)
    accounts = [
        a for a in db.list_accounts(include_inactive=include_inactive) if provider_of(a) == ANTIGRAVITY
    ]
    if fp:
        for acct in accounts:
            slot_fp = token_fingerprint(load_slot_token(acct["id"], root))
            if slot_fp and slot_fp == fp:
                return acct
    if email:
        norm = email.strip().lower()
        for acct in accounts:
            if (acct.get("email") or "").strip().lower() == norm:
                return acct
    return None


def live_antigravity_account_id(
    db,
    *,
    root: Path | None = None,
    home: Path | None = None,
    include_inactive: bool = False,
) -> int | None:
    """Return the DB account id matching the live Antigravity credential, or None."""
    raw = read_live_token_raw(home=home)
    if not raw:
        return None
    fp = token_fingerprint(raw)
    if not fp:
        return None

    active_id = db.get_active_account_id(provider=ANTIGRAVITY)
    if active_id is not None:
        acct = db.get_account(active_id)
        if acct and provider_of(acct) == ANTIGRAVITY:
            if token_fingerprint(load_slot_token(active_id, root)) == fp:
                return int(active_id)

    try:
        email = extract_token_fields(raw).get("email")
    except ValueError:
        email = None
    matched = find_matching_slot(db, email, raw, root=root, include_inactive=include_inactive)
    return int(matched["id"]) if matched else None


def capture_live_to_slot(
    slot_id: int,
    *,
    root: Path | None = None,
    home: Path | None = None,
) -> bool:
    """Snapshot the live credential back into ``slot_id`` if present and valid."""
    raw = read_live_token_raw(home=home)
    if not raw:
        return False
    try:
        save_slot_token(slot_id, raw, root=root)
    except ValueError:
        return False
    return True


def upsert_antigravity_slot(
    db,
    *,
    email: str,
    raw_json: str,
    root: Path | None = None,
    make_active: bool = True,
) -> tuple[dict, bool]:
    """Create or update an Antigravity slot in DB + disk from ``raw_json``."""
    extract_token_fields(raw_json)
    norm_email = email.strip().lower()
    existing = find_matching_slot(db, norm_email, raw_json, root=root)
    is_new = existing is None
    acct = db.create_account(
        email=norm_email,
        access_token=_MANAGED_TOKEN,
        expires_at=ANTIGRAVITY_EXPIRES_SENTINEL,
        refresh_token=None,
        organization_uuid="",
        provider=ANTIGRAVITY,
    )
    save_slot_token(acct["id"], raw_json, root=root)
    db.clear_account_errors(acct["id"])
    db.mark_account_validated(acct["id"])
    if make_active:
        db.set_active_account_id(acct["id"], provider=ANTIGRAVITY)
    return db.get_account(acct["id"]) or acct, is_new


def live_login_owner(
    db,
    *,
    root: Path | None = None,
    home: Path | None = None,
) -> tuple[bool, dict | None]:
    """Return ``(signed_in, owning_slot_or_none)`` for the live Antigravity store."""
    raw = read_live_token_raw(home=home)
    if not raw:
        return False, None
    try:
        email = extract_token_fields(raw).get("email")
    except ValueError:
        return False, None
    if not email:
        email = probe_agy_login_status(home=home)
    matched = find_matching_slot(db, email, raw, root=root)
    return True, matched


def import_live_antigravity(
    db,
    *,
    root: Path | None = None,
    home: Path | None = None,
    email_hint: str | None = None,
) -> tuple[dict, bool]:
    """Import the currently signed-in live Antigravity credential into a slot."""
    with _switch_lock(root):
        raw = read_live_token_raw(home=home)
        if not raw:
            raise AntigravityAuthError(
                "No signed-in Antigravity account found. Run `agy login` or sign in via Add Account > Antigravity."
            )
        try:
            fields = extract_token_fields(raw)
        except ValueError as exc:
            raise AntigravityAuthError(
                "Antigravity credential could not be parsed. Re-sign in with `agy login`."
            ) from exc

        email = (
            (email_hint.strip().lower() if email_hint and email_hint.strip() else None)
            or fields.get("email")
            or probe_agy_login_status(home=home)
        )
        if not email:
            raise AntigravityAuthError(
                "Could not determine Google account email for Antigravity credential. Run `agy login --status` to verify sign-in."
            )
        return upsert_antigravity_slot(db, email=email, raw_json=raw, root=root, make_active=True)


def switch_to_antigravity_slot(
    db,
    target_id: int,
    *,
    root: Path | None = None,
    home: Path | None = None,
) -> dict:
    """Switch the live Antigravity CLI credential to ``target_id``."""
    with _switch_lock(root):
        target = db.get_account(target_id)
        if not target or provider_of(target) != ANTIGRAVITY:
            raise AntigravityAuthError("Antigravity account not found.")
        target_raw = load_slot_token(target_id, root=root)
        if not target_raw:
            raise AntigravityAuthError(
                "Stored credentials for this Antigravity account are missing. Re-auth required."
            )

        live_raw = read_live_token_raw(home=home)
        if live_raw:
            try:
                live_email = extract_token_fields(live_raw).get("email")
            except ValueError:
                live_email = None
            live_slot = find_matching_slot(db, live_email, live_raw, root=root)
            if live_slot is None:
                raise AntigravityAuthError(
                    "An untracked Antigravity account is currently signed in live. "
                    "Import it first with Add Account > Antigravity before switching."
                )
            if int(live_slot["id"]) != int(target_id):
                capture_live_to_slot(int(live_slot["id"]), root=root, home=home)

        write_live_token_raw(target_raw, home=home)
        db.set_active_account_id(target_id, provider=ANTIGRAVITY)
        return db.get_account(target_id) or target


def sync_active_slot_from_live(
    db,
    *,
    root: Path | None = None,
    home: Path | None = None,
) -> int | None:
    """Sync the active Antigravity slot pointer in DB to match live CLI creds."""
    with _switch_lock(root):
        raw = read_live_token_raw(home=home)
        current_active = db.get_active_account_id(provider=ANTIGRAVITY)
        if not raw:
            if current_active is not None:
                db.delete_setting(db.active_account_setting_key(ANTIGRAVITY))
            return None
        try:
            email = extract_token_fields(raw).get("email")
        except ValueError:
            return current_active
        matched = find_matching_slot(db, email, raw, root=root)
        if matched is None:
            return current_active
        matched_id = int(matched["id"])
        capture_live_to_slot(matched_id, root=root, home=home)
        if current_active != matched_id:
            db.set_active_account_id(matched_id, provider=ANTIGRAVITY)
        return matched_id


def forget_antigravity_slot(
    db,
    slot_id: int,
    *,
    root: Path | None = None,
) -> None:
    """Delete per-slot token files and clear active pointer if it referenced ``slot_id``."""
    remove_slot_token(slot_id, root=root)
    if db.get_active_account_id(provider=ANTIGRAVITY) == int(slot_id):
        db.delete_setting(db.active_account_setting_key(ANTIGRAVITY))


def validate_antigravity_account(
    account_id: int,
    db,
    *,
    root: Path | None = None,
    home: Path | None = None,
) -> dict:
    """Validate stored slot creds and live CLI state without overwriting unrelated live auth."""
    acct = db.get_account(account_id)
    if not acct or provider_of(acct) != ANTIGRAVITY:
        return {"valid": False, "error": "Account not found"}
    slot_raw = load_slot_token(account_id, root=root)
    if not slot_raw:
        err = "Stored Antigravity credentials missing; re-auth required."
        db.record_account_error(account_id, err, increment_failures=False)
        return {"valid": False, "error": err}
    try:
        extract_token_fields(slot_raw)
    except ValueError:
        err = "Stored Antigravity credentials are invalid; re-auth required."
        db.record_account_error(account_id, err, increment_failures=False)
        return {"valid": False, "error": err}

    if live_antigravity_account_id(db, root=root, home=home) == int(account_id):
        status_email = probe_agy_login_status(home=home)
        expected_email = (acct.get("email") or "").strip().lower()
        if status_email and expected_email and status_email != expected_email:
            err = f"Live agy session is signed in as {status_email}, expected {expected_email}."
            db.record_account_error(account_id, err, increment_failures=False)
            return {"valid": False, "error": err}

    db.clear_account_errors(account_id)
    db.mark_account_validated(account_id)
    return {"valid": True, "error": None}
