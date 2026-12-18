"""Account route helpers for Google Antigravity."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import status
from fastapi.responses import JSONResponse

from jacked.providers import ANTIGRAVITY, CODEX, GROK, provider_of

logger = logging.getLogger(__name__)
_usage_fetch_tasks: set[asyncio.Task] = set()

_ANTIGRAVITY_LOGIN_ON_HOST = (
    "Run `agy login` on the computer that runs jacked, then add Antigravity again."
)


def _error(
    code: str,
    message: str,
    http_status: int = status.HTTP_400_BAD_REQUEST,
    **extra,
) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"error": {"message": message, "code": code}, **extra},
    )


def antigravity_login_required(message: str) -> JSONResponse:
    """Return 400 telling the user to sign in via ``agy login`` on the host."""
    return _error(
        "ANTIGRAVITY_LOGIN_REQUIRED",
        message,
        needs_login=True,
        command="agy login",
    )


async def _fetch_and_broadcast_usage(app, db, account_id: int) -> None:
    from jacked.web.auth import fetch_usage

    try:
        usage_data = await asyncio.wait_for(
            fetch_usage(account_id, db, manual=True),
            timeout=25.0,
        )
    except Exception:
        logger.debug("Initial usage fetch failed for account %s", account_id, exc_info=True)
        return
    if not isinstance(usage_data, dict) or usage_data.get("_cached"):
        return
    ws = getattr(getattr(app, "state", None), "ws_registry", None)
    if ws is None:
        return
    try:
        from jacked.api.routes.auth import _account_to_response

        def _build_payload():
            row = db.get_account(account_id)
            return _account_to_response(row).model_dump() if row else None

        acct_payload = await asyncio.to_thread(_build_payload)
        if acct_payload is not None:
            await ws.broadcast(
                "usage_poll_updated",
                {"account_id": account_id, "account_data": acct_payload},
            )
    except Exception:
        logger.debug("Initial usage broadcast failed for account %s", account_id, exc_info=True)


def schedule_initial_usage_fetch(app, db, account_id: int | None) -> None:
    """Schedule a best-effort initial usage fetch + WebSocket push on the running loop."""
    if account_id is None:
        return
    coro = _fetch_and_broadcast_usage(app, db, int(account_id))
    try:
        task = asyncio.create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _usage_fetch_tasks.add(task)
    task.add_done_callback(_usage_fetch_tasks.discard)


def schedule_initial_usage_fetch_threadsafe(app, db, account_id: int | None, loop) -> None:
    """Thread-safe variant for OAuth completion callbacks running off the event loop."""
    if account_id is None or loop is None or loop.is_closed():
        return
    coro = _fetch_and_broadcast_usage(app, db, int(account_id))
    try:
        asyncio.run_coroutine_threadsafe(coro, loop)
    except RuntimeError:
        coro.close()
        return


async def add_antigravity(
    db, remote: bool, notify=None, app=None, new_login: bool = False
):
    """Import live ``agy`` sign-in or launch isolated-home Google OAuth sign-in."""
    from jacked.antigravity.accounts import (
        AntigravityAuthError,
        import_live_antigravity,
        live_login_owner,
    )
    from jacked.web.pending_profile import adopt_pending_profile, pending_login_account

    if not new_login:
        signed_in, owner = await asyncio.to_thread(live_login_owner, db)
        if signed_in and owner is None:
            try:
                acct, _ = await asyncio.to_thread(import_live_antigravity, db)
            except AntigravityAuthError as exc:
                return antigravity_login_required(
                    f"{exc.public_message} {_ANTIGRAVITY_LOGIN_ON_HOST}"
                )
            await asyncio.to_thread(adopt_pending_profile, ANTIGRAVITY, acct.get("email") or "")
            schedule_initial_usage_fetch(app, db, acct.get("id"))
            return {
                "provider": ANTIGRAVITY,
                "imported": True,
                "account_id": acct["id"],
                "email": acct["email"],
            }

    if remote:
        logger.info("Antigravity add from remote dashboard: no new live login to import")
        return antigravity_login_required(
            f"jacked found no new Antigravity login to import. {_ANTIGRAVITY_LOGIN_ON_HOST}"
        )

    started = await _start_antigravity_login(
        db, pending_login_account(ANTIGRAVITY), None, notify, app=app
    )
    if isinstance(started, JSONResponse):
        return started
    started["needs_login"] = True
    return started


async def _start_antigravity_login(
    db,
    account: dict,
    target_id: Optional[int],
    notify,
    *,
    app=None,
):
    from jacked.antigravity.login_import import (
        finish_login,
        new_login_name,
        prepare_login_env,
    )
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

    def _on_exit(outcome: str) -> None:
        payload = finish_login(db, outcome, target_id=target_id, name=name)
        if payload.get("ok") and payload.get("live") and payload.get("account_id"):
            schedule_initial_usage_fetch_threadsafe(app, db, payload["account_id"], loop)
        if notify is not None:
            notify("provider_login_finished", payload)

    try:
        return await asyncio.to_thread(
            start_provider_login,
            ANTIGRAVITY,
            account,
            db,
            prepare=lambda: prepare_login_env(name=name),
            on_exit=_on_exit,
        )
    except LoginInProgressError as exc:
        return _error("ANTIGRAVITY_LOGIN_IN_PROGRESS", exc.public_message, status.HTTP_409_CONFLICT)
    except LoginStartError as exc:
        return antigravity_login_required(f"{exc.public_message} {_ANTIGRAVITY_LOGIN_ON_HOST}")


async def reauth_antigravity(db, account: dict, remote: bool, notify=None, app=None):
    """Launch isolated-home Google re-auth for an existing Antigravity account."""
    if remote:
        return antigravity_login_required(_ANTIGRAVITY_LOGIN_ON_HOST)
    return await _start_antigravity_login(db, account, account["id"], notify, app=app)


async def switch_antigravity(db, account_id: int) -> JSONResponse:
    """Switch the live Antigravity CLI credential to ``account_id``."""
    from jacked.antigravity.accounts import (
        AntigravityAuthError,
        switch_to_antigravity_slot,
    )

    try:
        acct = await asyncio.to_thread(switch_to_antigravity_slot, db, account_id)
    except AntigravityAuthError as exc:
        return _error("ANTIGRAVITY_SWAP_FAILED", exc.public_message)
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "success": True,
            "provider": ANTIGRAVITY,
            "account_id": account_id,
            "email": acct.get("email"),
            "restart_required": False,
            "message": "Switched active Antigravity account.",
        },
    )


async def add_provider_account(
    provider: str, db, request, remote: bool, new_login: bool = False
):
    """Dispatch non-Claude account add requests."""
    from jacked.api import provider_accounts

    app = getattr(request, "app", None)
    notify = provider_accounts.ws_notifier(app) if app is not None else None
    if provider == CODEX:
        return await provider_accounts.add_codex(
            db, remote=remote, notify=notify, app=app, new_login=new_login
        )
    if provider == GROK:
        return await provider_accounts.add_grok(
            db, remote, notify, new_login=new_login, app=app
        )
    return await add_antigravity(
        db, remote, notify, app=app, new_login=new_login
    )


async def reauth_non_claude(account: dict, db, request, remote: bool):
    """Dispatch non-Claude re-auth requests."""
    from jacked.api import provider_accounts

    provider = provider_of(account)
    if provider in (CODEX, GROK, ANTIGRAVITY):
        app = getattr(request, "app", None)
        notify = provider_accounts.ws_notifier(app) if app is not None else None
        if provider == CODEX:
            return await provider_accounts.reauth_codex(db, account, remote, notify, app=app)
        if provider == GROK:
            return await provider_accounts.reauth_grok(db, account, remote, notify, app=app)
        return await reauth_antigravity(db, account, remote, notify, app=app)
    return provider_accounts.no_browser_reauth(account)
