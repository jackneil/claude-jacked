"""Switch the active OpenAI Codex account — guardrailed.

Codex assumes a single account: the live credential is ``$CODEX_HOME/auth.json``
and Codex rotates its single-use refresh token in place. So switching is NOT a
clean clone of jacked's Claude swap. Two mechanisms, both file-based:

1. Per-account ``CODEX_HOME`` isolation — each account gets its own home dir
   (``$CODEX_HOME/accounts/<id>``) holding its auth.json + a file-store config,
   so ``jacked codex launch <id>`` runs Codex on that account without ever
   touching the shared root (no refresh-token race).
2. In-place active swap — point the shared root ``$CODEX_HOME/auth.json`` at a
   chosen account for the stock Codex CLI / IDE / app, with hard guardrails:
     - force file storage (``cli_auth_credentials_store="file"``)
     - CAPTURE the live root into the outgoing account's slot FIRST, so Codex's
       rotated tokens aren't lost (the #15502 hazard)
     - write the incoming slot field-complete (keep ``auth_mode`` +
       ``last_refresh`` — a partial auth.json breaks Codex, cockpit-tools#666)
     - REFUSE replaying a stale snapshot over a newer live one for the same
       account (would invalidate the rotated refresh token), and a snapshot
       with a different refresh token that is not provably newer
     - REFUSE a keyring store (or "auto" with no credential in auth.json):
       jacked switches only file-stored credentials
     - REFUSE a login that Codex revoked, until a new sign-in replaces it
     - every refusal runs before the first write, so a refused swap changes
       no file (the rules live in ``swap_guards``)
     - single-writer lock; a restart is required (stock Codex caches auth at
       startup)

Per-account slots double as the per-account homes: ``accounts/<id>/auth.json``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Iterator, Mapping, Optional

from jacked import pid_lockdir
from jacked.atomic_io import atomic_write_text
from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.service.process import process_liveness

from .credentials import codex_home, ensure_file_storage, extract_identity

# CodexSwapError is re-exported: callers import it from this module.
from .swap_guards import (
    UNREADABLE_ROOT_REFUSAL,
    CodexSwapError,
    refuse_revoked_slot,
    refuse_stale_replay,
    refuse_unswitchable_store,
    signed_out_account_id,
    slot_copy_allowed,
    slot_is_newer,
    validate_field_complete,
    verify_slot_owner,
)

logger = logging.getLogger(__name__)


@dataclass
class CodexSwapResult:
    ok: bool
    target_id: int
    outgoing_id: Optional[int]
    restart_required: bool
    captured_outgoing: bool
    signed_out_id: Optional[int] = None  # its saved login is probably dead: check it


# ---------------------------------------------------------------------------
# Per-account home / slot layout
# ---------------------------------------------------------------------------

def codex_account_home(
    account_id: int, base: Optional[Path] = None, env: Optional[Mapping[str, str]] = None
) -> Path:
    """Per-account CODEX_HOME: ``$CODEX_HOME/accounts/<id>``."""
    base = base or codex_home(env)
    return base / "accounts" / str(account_id)


def codex_slot_auth_path(
    account_id: int, base: Optional[Path] = None, env: Optional[Mapping[str, str]] = None
) -> Path:
    """The account's stored auth.json (its slot == its per-account home)."""
    return codex_account_home(account_id, base, env) / "auth.json"


def _atomic_write_json(path: Path, data: dict) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    # Lock down per-account slot dirs AND the accounts/ container (mkdir creates
    # the container at umask, ~0755). Leave the shared CODEX_HOME root alone —
    # those are Codex's own perms, not jacked's to change.
    if parent.parent.name == "accounts":
        for d in (parent, parent.parent):
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass
    # The shared writer retries the replace while Codex holds the file open
    # on Windows.
    atomic_write_text(path, json.dumps(data, indent=2), mode=0o600)


def _read_json(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def seed_codex_slot(
    account_id: int, base: Optional[Path] = None, env: Optional[Mapping[str, str]] = None
) -> bool:
    """Capture the live root auth.json into ``account_id``'s slot.

    Called when an account is added/active so its slot holds the latest tokens.
    Returns ``True`` if it wrote a slot, ``False`` if there's nothing to capture.
    """
    base = base or codex_home(env)
    root = _read_json(base / "auth.json")
    if not root:
        return False
    _atomic_write_json(codex_slot_auth_path(account_id, base), root)
    return True


# ---------------------------------------------------------------------------
# Single-writer lock (mirrors the Claude proper-lockfile approach, codex-scoped)
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _codex_swap_lock(base: Path, retries: int = 340) -> Iterator[bool]:
    # Default budget ≈ 17s (340 × 0.05s) so a user swap (run off the event loop
    # via asyncio.to_thread) outlasts a usage poll's WORST-CASE lock hold —
    # _APP_SERVER_TIMEOUT (12s) plus the ~3s app-server terminate tail — and
    # acquires once it finishes instead of failing. The usage poll itself passes
    # retries=1 (non-blocking skip). The stale and release rules are in
    # jacked.pid_lockdir (a lock with no pid is stale only when it is old).
    lock_dir = base / ".jacked-codex-swap.lock"
    acquired = False
    for _ in range(retries):
        base.mkdir(parents=True, exist_ok=True)
        try:
            acquired = pid_lockdir.try_acquire(lock_dir)
        except OSError:
            logger.warning("Could not write the Codex swap lock; the lock is not taken")
            break
        if acquired:
            break
        if pid_lockdir.is_stale(lock_dir, process_liveness):
            shutil.rmtree(lock_dir, ignore_errors=True)
            continue
        time.sleep(0.05)
    try:
        yield acquired
    finally:
        if acquired:
            pid_lockdir.release(lock_dir)


def _log_late_release_failure(release: asyncio.Future) -> None:
    """Log a late release of the swap lock that failed.

    The lock then stays until the stale-pid rule of ``pid_lockdir`` frees it.
    """
    if not release.cancelled() and (exc := release.exception()) is not None:
        logger.warning("The late release of the Codex swap lock failed: %s", exc)


@contextlib.asynccontextmanager
async def _codex_swap_lock_off_loop(base: Path, retries: int = 340) -> AsyncIterator[bool]:
    """Take ``_codex_swap_lock`` from a coroutine, with its file work in a worker thread.

    The lock makes a folder, writes and reads a pid file, and can wait. On the
    event loop, that work stops every route. This wrapper runs the acquire and
    the release in worker threads and gives the same ``acquired`` flag.

    A task that is cancelled while the acquire runs does not leave the lock
    taken: when the acquire ends, a worker thread releases it. A late release
    that fails, or that cannot start because the loop shuts down, goes to the
    log; the stale-pid rule frees the lock after this process ends.
    """
    lock = _codex_swap_lock(base, retries=retries)
    loop = asyncio.get_running_loop()
    acquire = asyncio.ensure_future(asyncio.to_thread(lock.__enter__))
    try:
        acquired = await asyncio.shield(acquire)
    except asyncio.CancelledError:
        def release_late(done: asyncio.Future) -> None:
            if done.cancelled() or done.exception() is not None:
                return
            try:
                release = loop.run_in_executor(None, lock.__exit__, None, None, None)
            except RuntimeError as exc:  # the loop's executor is shut down
                logger.warning("The late release of the Codex swap lock did not start: %s", exc)
                return
            release.add_done_callback(_log_late_release_failure)

        acquire.add_done_callback(release_late)
        raise
    try:
        yield acquired
    finally:
        # The release thread runs to its end even when this task is cancelled.
        await asyncio.to_thread(lock.__exit__, None, None, None)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

def _read_live_root(root_path: Path) -> Optional[dict]:
    """The live root auth.json, or None when there is no file.

    A file that exists but does not parse (a Codex write in progress, or a
    damaged file) is a refusal: without it the swap can neither save the
    outgoing tokens nor run the stale-replay check.
    """
    if not root_path.exists():
        return None
    live = _read_json(root_path)
    if live is None:
        raise CodexSwapError(UNREADABLE_ROOT_REFUSAL, reason="live_root_unreadable")
    return live


def find_codex_account_id(db, identity) -> Optional[int]:
    """Match a decoded Codex identity to a stored Codex account id.

    The rule lives in ``row_match``: the same email and workspace first, then
    a legacy row with no workspace on one side. Another seat of the same
    workspace, or the same email in another workspace, is not a match: either
    would capture one account's single-use tokens into another's slot. A
    disabled row counts: it still owns its slot, so a swap must capture its
    live login and the timer copy must keep its slot current.
    """
    from .row_match import pick_codex_row

    rows = [a for a in db.list_accounts(include_inactive=True) if a.get("provider") == "codex"]
    row = pick_codex_row(
        rows, identity.email, identity.account_id,
        key=lambda a: (a.get("email"), a.get("organization_uuid")),
    )
    return row["id"] if row else None


# ---------------------------------------------------------------------------
# Timer copy of the live login into the active slot
# ---------------------------------------------------------------------------

def sync_active_slot_from_live(
    db,
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """Capture a known login even when Codex changed accounts outside jacked."""
    base = base or codex_home(env)
    if not (base / "auth.json").is_file():
        return False
    with _codex_swap_lock(base, retries=1) as locked:
        if not locked:
            return False
        try:
            refuse_unswitchable_store(base, env)
            live = _read_live_root(base / "auth.json")
        except CodexSwapError:
            return False
        return bool(live and sync_live_login_locked(db, base, live))


def sync_live_login_locked(db, base: Path, live: dict) -> bool:
    """Mirror a verified file login under the swap lock. Return whether we copied.

    The CLI can switch without jacked. The previous active setting is not
    evidence of who owns the new tokens. Never auto-import a legacy match.
    """
    from .accounts import exact_codex_account_id

    tokens = live.get("tokens")
    if not isinstance(tokens, dict) or not live.get("auth_mode"):
        return False
    if not tokens.get("access_token") or not tokens.get("refresh_token"):
        return False
    owner = exact_codex_account_id(db, extract_identity(live))
    if owner is None:
        return False
    active = db.get_active_account_id(provider="codex")
    if owner != active:
        row = db.get_account(owner)
        if not row or not row["is_active"]:
            return False
    path = codex_slot_auth_path(owner, base)
    slot = _read_json(path)
    if _read_json(base / "auth.json") != live:
        return False
    if owner != active:
        db.set_active_account_id(owner, provider="codex")
        logger.info("Detected a live Codex account change to %s", owner)
    if slot == live or (slot is None and path.exists()) or not slot_copy_allowed(slot, live):
        return False
    try:
        _atomic_write_json(path, live)
    except OSError:
        logger.warning("Could not save the live Codex login for account %s", owner)
        return False
    logger.info("Copied the live Codex login into the slot of account %s", owner)
    return True


def _refresh_token_of(auth: dict) -> Optional[str]:
    tokens = auth.get("tokens")
    return tokens.get("refresh_token") if isinstance(tokens, dict) else None


# ---------------------------------------------------------------------------
# The swap
# ---------------------------------------------------------------------------

def swap_codex_account(
    db,
    target_id: int,
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    *,
    lock: bool = True,
) -> CodexSwapResult:
    """Make ``target_id`` the active Codex account in the shared root.

    Runs every refusal check before the first write, so a refused swap leaves
    config.toml and every auth.json unchanged. Captures the outgoing account's
    live tokens first, refuses a stale replay, writes the target
    field-complete, updates the per-provider active setting, and reports that
    a Codex restart is required.
    """
    base = base or codex_home(env)
    try:
        outgoing_id, captured, signed_out = _swap_root(db, target_id, base, env, lock)
    except CodexSwapError as exc:
        # Values-free: the account id and a reason code, never a token or email.
        logger.warning("Codex swap to account %s refused: %s", target_id, exc.reason)
        raise

    logger.info(
        "Swapped active Codex account -> %s (outgoing=%s, captured=%s, signed_out=%s)",
        target_id, outgoing_id, captured, signed_out,
    )
    from jacked import usage_events
    usage_events.bump()  # wake the menu-bar pill's in-process watcher
    return CodexSwapResult(
        ok=True,
        target_id=target_id,
        outgoing_id=outgoing_id,
        restart_required=True,
        captured_outgoing=captured,
        signed_out_id=signed_out,
    )


def _swap_root(
    db, target_id: int, base: Path, env: Optional[Mapping[str, str]], lock: bool
) -> tuple[Optional[int], bool, Optional[int]]:
    """Run every refusal check, then write the shared root.

    Returns ``(outgoing_id, captured, signed_out_id)``. The first write
    (config.toml) comes after the last check, so a refused swap changes nothing.

    The store check runs twice: before the lock, so a keyring user does not
    wait ~17 s for a refusal, and right before the first write, because a
    ``codex login`` or a config.toml edit can change the store meanwhile.
    Codex does not take this lock, so the second check cannot close the gap.
    """
    refuse_unswitchable_store(base, env)
    lock_cm = _codex_swap_lock(base) if lock else contextlib.nullcontext(True)
    with lock_cm as locked:
        if lock and not locked:
            raise CodexSwapError(
                "could not acquire the Codex swap lock (another swap or usage "
                "poll is in progress). Retry in a moment.",
                reason="lock_busy",
            )
        # A saved-login usage read can rotate the incoming slot while we wait.
        target_data = _read_json(codex_slot_auth_path(target_id, base))
        validate_field_complete(target_data)
        refuse_revoked_slot(db, target_id, target_data)
        root_path = base / "auth.json"
        # Read the live root INSIDE the lock: a concurrent usage poll boots
        # `codex app-server` against the root and can rotate the refresh token,
        # so reading pre-lock risked snapshotting a stale token and losing the
        # rotation (#15502). The usage poll takes this same lock.
        live = _read_live_root(root_path)
        # The outgoing account is whoever the LIVE root belongs to, by org OR
        # email (personal/empty-org accounts, an out-of-band `codex login`).
        outgoing_id = find_codex_account_id(db, extract_identity(live)) if live else None
        refuse_stale_replay(target_data, live)
        # The last refusal, right before the first write: the store as it is
        # now, not as it was before the lock wait.
        refuse_unswitchable_store(base, env)
        # An unknown identity has no slot to capture into, and replacing it
        # would lose its single-use refresh token. Refuse before any write.
        if outgoing_id is None and live and (live.get("tokens") or live.get("OPENAI_API_KEY")):
            raise CodexSwapError(
                "The live Codex login belongs to an account that jacked does not "
                "track. Add it first (Add Account, then Codex), then switch.",
                reason="unknown_live_login",
            )

        verify_slot_owner(db, target_id, target_data, live)
        signed_out = signed_out_account_id(db, outgoing_id)
        ensure_file_storage(base, env)
        # 1. CAPTURE the live root into the outgoing account's slot FIRST, so
        #    the tokens Codex rotated while it was active are not lost.
        #    A slot that a `jacked codex launch` rotated is newer: keep it.
        captured = False
        if live and outgoing_id is not None and outgoing_id != target_id:
            outgoing_slot = codex_slot_auth_path(outgoing_id, base)
            if not slot_is_newer(_read_json(outgoing_slot), live):
                _atomic_write_json(outgoing_slot, live)
                captured = True
        # 2. Write the target field-complete into the shared root.
        _atomic_write_json(root_path, target_data)
        db.set_active_account_id(target_id, provider="codex")
    return outgoing_id, captured, signed_out


# ---------------------------------------------------------------------------
# Per-account CODEX_HOME launch
# ---------------------------------------------------------------------------

def prepare_codex_account_home(
    account_id: int, base: Optional[Path] = None, env: Optional[Mapping[str, str]] = None
) -> Path:
    """Ensure the per-account home has the account's auth.json + file-store config.

    Returns the home path to export as ``CODEX_HOME``.
    """
    base = base or codex_home(env)
    home = codex_account_home(account_id, base, env)
    home.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(home, 0o700)
    except OSError:
        pass
    slot = codex_slot_auth_path(account_id, base)
    if not slot.exists():
        # Seed it from the shared root if this account is the one currently live.
        if not seed_codex_slot(account_id, base, env) or not slot.exists():
            raise CodexSwapError(
                f"no stored credentials for Codex account {account_id}. "
                "Add it (`jacked codex add`) while it is logged in first."
            )
    ensure_file_storage(home, env)
    return home


def build_codex_launch_env(
    account_id: int,
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> dict:
    """Environment for launching Codex isolated on ``account_id`` (CODEX_HOME set)."""
    home = prepare_codex_account_home(account_id, base, env)
    out = dict(env if env is not None else os.environ)
    out["CODEX_HOME"] = str(home)
    return out


def launch_codex(
    account_id: int,
    codex_args=(),
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    codex_bin: Optional[str] = None,
) -> None:
    """Replace this process with ``codex`` running isolated on ``account_id``
    (its own ``CODEX_HOME``), so the shared root account is never touched."""
    codex = codex_bin or find_bin("codex")
    if not codex:
        raise CodexSwapError("the `codex` CLI is not installed or not on PATH")
    run_env = build_codex_launch_env(account_id, base, build_cli_env(codex, env))
    argv = cli_exec_argv(codex, *codex_args)
    if sys.platform == "win32":
        # MSVC _wexecvpe joins argv unquoted; subprocess.run quotes paths/args via CreateProcess.
        raise SystemExit(subprocess.run(argv, env=run_env).returncode)
    os.execvpe(argv[0], argv, run_env)
