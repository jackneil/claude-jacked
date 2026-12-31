"""Account routes for the providers whose CLI owns the login: Codex and Grok.

``jacked.api.routes.auth`` calls these for a non-Claude account. They are
here because that module is over its size budget (module size ratchet).

Codex and Grok rotate their own refresh tokens. jacked never calls their
token endpoints. It switches an account by swapping the CLI's auth.json
under a lock, after it captures the outgoing login into its slot.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
from pathlib import Path
from typing import Callable, Iterator, Optional

from fastapi import status
from fastapi.responses import JSONResponse

from jacked.providers import ANTIGRAVITY, CLAUDE, CODEX, GROK, provider_of

logger = logging.getLogger(__name__)

_GROK_LOGIN_ON_HOST = (
    "Run `grok login` on the computer that runs jacked. Then add the Grok "
    "account again."
)
_CODEX_SIGN_IN_ON_HOST = (
    "To sign in to Codex, open the jacked dashboard on the computer that runs jacked. "
    "Do not run `codex login` for this: it kills the login that Codex has now."
)
_CODEX_STOP_ON_HOST = (
    "jacked stops Codex only from the computer that runs it, because that ends the Codex "
    "work running there. Open the jacked dashboard on that computer, or run "
    "`codex app-server daemon stop` there."
)


def _error(code: str, message: str, http_status: int = status.HTTP_400_BAD_REQUEST,
           **extra) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"error": {"message": message, "code": code}, **extra},
    )


def grok_login_required(message: str) -> JSONResponse:
    """The 400 that tells the user to sign in to Grok on the jacked computer."""
    return _error("GROK_LOGIN_REQUIRED", message, needs_login=True, command="grok login")


def codex_login_required(message: str, code: str = "CODEX_LOGIN_REQUIRED") -> JSONResponse:
    """The 400 that tells the user to run ``codex login`` on the jacked computer."""
    return _error(code, message, needs_login=True, command="codex login")


async def _start_codex_login(db, account: dict, target_id: Optional[int], notify, *, app=None):
    """Start isolated ``codex login --device-auth`` for ``account``."""
    from jacked.api.antigravity_accounts import schedule_initial_usage_fetch_threadsafe
    from jacked.codex.login_import import finish_login, new_login_name, prepare_login_env
    from jacked.web.external_login import (
        LoginInProgressError,
        LoginStartError,
        start_provider_login,
    )

    name = new_login_name()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    def _on_code(url: str, code: str) -> None:
        if notify is not None:
            notify(
                "provider_login_code",
                {"provider": CODEX, "account_id": target_id,
                 "verification_url": url, "user_code": code},
            )

    def _on_exit(outcome: str) -> None:
        payload = finish_login(db, outcome, target_id=target_id, name=name)
        if payload.get("ok") and payload.get("account_id"):
            schedule_initial_usage_fetch_threadsafe(app, db, payload["account_id"], loop)
        if notify is not None:
            notify("provider_login_finished", payload)

    try:
        return await asyncio.to_thread(
            start_provider_login,
            CODEX,
            account,
            db,
            prepare=lambda: prepare_login_env(name=name),
            on_exit=_on_exit,
            on_code=_on_code,
            wait_for_code_seconds=5.0,
        )
    except LoginInProgressError as exc:
        return _error("CODEX_LOGIN_IN_PROGRESS", exc.public_message, status.HTTP_409_CONFLICT)
    except LoginStartError as exc:
        return _error("CODEX_SIGN_IN_FAILED", exc.public_message)


async def add_codex(
    db,
    remote: bool = False,
    notify=None,
    app=None,
    new_login: bool = False,
):
    """Import the current login, including a previously saved account.

    Only an explicit new login can start device authorization. The import
    has no pending browser profile to adopt.
    """
    from jacked.api.antigravity_accounts import schedule_initial_usage_fetch
    from jacked.codex.accounts import CodexImportError, add_codex_account
    from jacked.web.pending_profile import pending_login_account

    if not new_login:
        try:
            acct = await asyncio.to_thread(
                add_codex_account, db, run_login=False, make_active=True
            )
        except CodexImportError as exc:
            logger.info("Codex add refused: code=%s", exc.code)
            if exc.code == "CODEX_IMPORT_CONFLICT":
                return _error(exc.code, exc.public_message, status.HTTP_409_CONFLICT)
            return codex_login_required(exc.public_message, code=exc.code)
        schedule_initial_usage_fetch(app, db, acct["id"])
        return {
            "provider": CODEX,
            "imported": True,
            "account_id": acct["id"],
            "email": acct["email"],
            "plan": acct.get("subscription_type"),
        }

    if remote:
        return _error("CODEX_SIGN_IN_ON_HOST", _CODEX_SIGN_IN_ON_HOST)
    started = await _start_codex_login(
        db, pending_login_account(CODEX), None, notify, app=app
    )
    if isinstance(started, JSONResponse):
        return started
    started["needs_login"] = True
    return started


async def reauth_codex(db, account: dict, remote: bool, notify=None, app=None):
    """Open an isolated Codex device-auth sign-in for ``account``."""
    if remote:
        return _error("CODEX_SIGN_IN_ON_HOST", _CODEX_SIGN_IN_ON_HOST)
    return await _start_codex_login(db, account, account["id"], notify, app=app)


def ws_notifier(app) -> Optional[Callable[[str, dict], None]]:
    """A thread-safe sender of one WebSocket event to the dashboard, or None.

    The login watcher runs on its own thread. The sender schedules the
    broadcast on the event loop of this request. A loop that has stopped
    (the tray restarted the server) drops the event, and the next dashboard
    load shows the new state.
    """
    registry = getattr(app.state, "ws_registry", None)
    if registry is None:
        return None
    loop = asyncio.get_running_loop()

    def _notify(topic: str, payload: dict) -> None:
        # The registry keeps the device code to dashboards on this machine
        # (websocket.LOCAL_ONLY_TOPICS).
        try:
            asyncio.run_coroutine_threadsafe(registry.broadcast(topic, payload), loop)
        except RuntimeError:
            logger.debug("Dropped the %s event: the server loop has stopped", topic)

    return _notify


async def add_grok(db, remote: bool, notify=None, new_login: bool = False, *, app=None):
    """Import is idempotent. Only explicit new sign-ins can start a browser."""
    from jacked.api.antigravity_accounts import schedule_initial_usage_fetch
    from jacked.grok.accounts import GrokAccountError, import_grok_account
    from jacked.web.pending_profile import pending_login_account

    if not new_login:
        try:
            acct = await asyncio.to_thread(import_grok_account, db, make_active=True)
        except GrokAccountError as exc:
            hint = _GROK_LOGIN_ON_HOST if remote else "Choose Sign in to a new account to open Grok."
            return grok_login_required(f"{exc.public_message} {hint}")
        schedule_initial_usage_fetch(app, db, acct["id"])
        return {
            "provider": GROK,
            "imported": True,
            "account_id": acct["id"],
            "email": acct["email"],
        }
    if remote:
        return grok_login_required(_GROK_LOGIN_ON_HOST)
    started = await _start_grok_login(db, pending_login_account(GROK), None, notify, app=app)
    if isinstance(started, JSONResponse):
        return started
    started["needs_login"] = True
    return started


async def _start_grok_login(db, account: dict, target_id: Optional[int], notify, *, app=None):
    """Start ``grok login`` in an isolated home for ``account``.

    When the CLI exits, the login is stored for ``target_id`` (a re-auth) or
    for the account it signs in (Add Account), and ``notify`` sends the result
    to the dashboard. A start failure is a 400. A sign-in that still runs is
    a 409.
    """
    from jacked.api.antigravity_accounts import schedule_initial_usage_fetch_threadsafe
    from jacked.grok.login_import import finish_login, new_login_name, prepare_login_env
    from jacked.web.external_login import (
        LoginInProgressError,
        LoginStartError,
        start_provider_login,
    )

    # This sign-in's own private home: the cleanup of another sign-in never
    # removes it.
    name = new_login_name()
    loop = asyncio.get_running_loop()

    def _on_exit(outcome: str) -> None:
        payload = finish_login(db, outcome, target_id=target_id, name=name)
        if payload.get("ok") and payload.get("account_id"):
            schedule_initial_usage_fetch_threadsafe(app, db, payload["account_id"], loop)
        if notify is not None:
            notify("provider_login_finished", payload)

    def _on_code(url: str, code: str) -> None:
        if notify is not None:
            notify(
                "provider_login_code",
                {"provider": GROK, "account_id": target_id,
                 "verification_url": url, "user_code": code},
            )

    try:
        return await asyncio.to_thread(
            start_provider_login, GROK, account, db,
            prepare=lambda: prepare_login_env(name=name), on_exit=_on_exit,
            on_code=_on_code, wait_for_code_seconds=5.0,
        )
    except LoginInProgressError as exc:
        return _error("GROK_LOGIN_IN_PROGRESS", exc.public_message, status.HTTP_409_CONFLICT)
    except LoginStartError as exc:
        return grok_login_required(f"{exc.public_message} {_GROK_LOGIN_ON_HOST}")


async def reauth_grok(db, account: dict, remote: bool, notify=None, *, app=None):
    """Open the Grok sign-in for ``account`` in its browser profile.

    The sign-in runs in an isolated home, so it never replaces the live login
    of a different account. The new login replaces the live file only when
    ``account`` is the live account.
    """
    if remote:
        return grok_login_required(_GROK_LOGIN_ON_HOST)
    return await _start_grok_login(db, account, account["id"], notify, app=app)


def no_browser_reauth(account: dict) -> JSONResponse:
    """The 400 for a re-auth that jacked cannot run in a browser (Codex)."""
    if provider_of(account) == CODEX:
        return _error(
            "CODEX_NOT_OAUTH",
            "Codex accounts re-authenticate with `codex login`, then Add Account > Codex.",
        )
    return _error("NOT_OAUTH", "jacked cannot re-authenticate this account in a browser.")


async def switch(db, account: dict, app=None, request=None) -> JSONResponse:
    """Make a Codex or Grok ``account`` the live login of its CLI.

    The swap is SYNC and its file lock sleeps up to seconds. The Codex lock is
    shared with the async usage poll, so a swap on the event loop would
    freeze every coroutine (the lock-holding poll too) and deadlock. Both run
    in a worker thread, as the Claude swap path does (usage_monitor).

    Codex keeps its login in a background service. ``codex_daemon`` in the
    answer says what that service is after the swap. ``?restart_codex=1`` on
    ``request`` is the person's yes to jacked's question: it stops that
    service and writes no login. It counts only from this computer, because
    it ends the Codex work that runs here.
    """
    account_id = account["id"]
    provider = provider_of(account)
    if provider == CODEX:
        from jacked.api.remote_access import request_is_local
        from jacked.codex.daemon import swap_and_sync
        from jacked.codex.switch_message import daemon_is_stale, switch_message
        from jacked.codex.switching import CodexSwapError

        restart = request is not None and request.query_params.get("restart_codex") == "1"
        if restart and not await asyncio.to_thread(request_is_local, request):
            logger.info("Codex stop refused: the request did not come from this computer")
            return _error("CODEX_STOP_ON_HOST", _CODEX_STOP_ON_HOST, status.HTTP_403_FORBIDDEN)
        try:
            result, daemon = await asyncio.to_thread(
                swap_and_sync, db, account_id, restart, restart_only=restart
            )
        except CodexSwapError as exc:
            return _error("CODEX_SWAP_FAILED", exc.public_message)
        if result.signed_out_id is not None:
            from jacked.api import antigravity_accounts

            # The read marks a revoked login on its card now, not at the next poll.
            antigravity_accounts.schedule_initial_usage_fetch(app, db, result.signed_out_id)
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "success": True,
                "provider": CODEX,
                "account_id": account_id,
                "restart_required": result.restart_required,
                "signed_out_account_id": result.signed_out_id,
                "codex_daemon": daemon,
                "codex_daemon_stale": daemon_is_stale(daemon),
                "message": await asyncio.to_thread(
                    switch_message, db, account_id, result.signed_out_id, daemon
                ),
            },
        )
    if provider == GROK:
        from jacked.grok.accounts import GrokAccountError, swap_grok_account

        try:
            result = await asyncio.to_thread(swap_grok_account, db, account_id)
        except GrokAccountError as exc:
            return _error("GROK_SWAP_FAILED", exc.public_message)
        return JSONResponse(status_code=status.HTTP_200_OK, content=result)
    if provider == ANTIGRAVITY:
        from jacked.api.antigravity_accounts import switch_antigravity

        return await switch_antigravity(db, account_id)
    return _error("PROVIDER_NOT_SWITCHABLE", "jacked cannot switch this kind of account.")


def forget_slot(db, account: dict) -> None:
    """Remove the credential files of a deleted account.

    A Claude account: its ``~/.claude/accounts/<id>`` directory. A Codex or
    Grok account: its active pointer and its auth slot. The slot holds a live
    refresh token, so it must not outlive the row. Call this after the row is
    deleted. The removal holds the switch lock of the provider: the timer copy
    writes the slot under that lock, so it cannot write the slot again after
    the removal.
    """
    account_id = account["id"]
    provider = provider_of(account)
    if provider == CLAUDE:
        acct_dir = Path.home() / ".claude" / "accounts" / str(account_id)
        if acct_dir.exists() and acct_dir.is_dir() and not acct_dir.is_symlink():
            shutil.rmtree(acct_dir, ignore_errors=True)
        return
    if provider not in (CODEX, GROK, ANTIGRAVITY):
        return
    try:
        with _slot_lock(provider):
            _forget_provider_slot(db, provider, account_id)
    except Exception:
        # A lock that cannot be taken must not keep a refresh token on disk.
        logger.warning("The %s switch lock was not free; removing the slot anyway", provider)
        _forget_provider_slot(db, provider, account_id)


@contextlib.contextmanager
def _slot_lock(provider: str) -> Iterator[None]:
    """The lock that the switch and the timer copy of ``provider`` hold.

    A missing provider folder holds no slot, so the lock is not made there.
    """
    if provider == CODEX:
        from jacked.codex.credentials import codex_home
        from jacked.codex.switching import _codex_swap_lock

        base = codex_home()
        if not base.is_dir():
            yield
            return
        with _codex_swap_lock(base) as locked:
            if not locked:
                raise RuntimeError("the Codex swap lock is busy")
            yield
        return
    if provider == ANTIGRAVITY:
        from jacked.antigravity.accounts import _switch_lock as _agy_lock
        from jacked.antigravity.store import antigravity_cli_dir

        base = antigravity_cli_dir()
        if not (base / "jacked-accounts").is_dir():
            yield
            return
        with _agy_lock(base):
            yield
        return
    from jacked.grok.accounts import _switch_lock, grok_home

    home = grok_home()
    if not (home / "jacked-accounts").is_dir():
        yield
        return
    with _switch_lock(home):
        yield


def _forget_provider_slot(db, provider: str, account_id: int) -> None:
    try:
        if db.get_active_account_id(provider) == account_id:
            db.delete_setting(db.active_account_setting_key(provider))
    except Exception:
        logger.debug("clearing the %s active pointer failed", provider, exc_info=True)
    try:
        if provider == CODEX:
            from jacked.codex.switching import codex_account_home

            slot = codex_account_home(account_id)
        elif provider == ANTIGRAVITY:
            from jacked.antigravity.credentials import slots_dir

            slot = slots_dir() / str(int(account_id))
        else:
            from jacked.grok.accounts import grok_home, slot_dir

            slot = slot_dir(account_id, grok_home())
        if slot.exists() and slot.is_dir() and not slot.is_symlink():
            shutil.rmtree(slot, ignore_errors=True)
    except Exception:
        logger.debug("removing the %s slot dir failed", provider, exc_info=True)
