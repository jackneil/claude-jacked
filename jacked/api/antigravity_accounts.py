"""Account route helpers for Google Antigravity."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import status
from fastapi.responses import JSONResponse

from jacked.providers import ANTIGRAVITY, CODEX, GROK, provider_of

logger = logging.getLogger(__name__)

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


async def add_antigravity(db, remote: bool, notify=None):
    """Import live ``agy`` sign-in or launch isolated-home Google OAuth sign-in."""
    from jacked.antigravity.accounts import (
        AntigravityAuthError,
        import_live_antigravity,
        live_login_owner,
    )
    from jacked.web.pending_profile import adopt_pending_profile, pending_login_account

    signed_in, owner = await asyncio.to_thread(live_login_owner, db)
    if signed_in and owner is None:
        try:
            acct, _ = await asyncio.to_thread(import_live_antigravity, db)
        except AntigravityAuthError as exc:
            return antigravity_login_required(
                f"{exc.public_message} {_ANTIGRAVITY_LOGIN_ON_HOST}"
            )
        await asyncio.to_thread(adopt_pending_profile, ANTIGRAVITY, acct.get("email") or "")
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
        db, pending_login_account(ANTIGRAVITY), None, notify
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

    def _on_exit(outcome: str) -> None:
        payload = finish_login(db, outcome, target_id=target_id, name=name)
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


async def reauth_antigravity(db, account: dict, remote: bool, notify=None):
    """Launch isolated-home Google re-auth for an existing Antigravity account."""
    if remote:
        return antigravity_login_required(_ANTIGRAVITY_LOGIN_ON_HOST)
    return await _start_antigravity_login(db, account, account["id"], notify)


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


async def add_provider_account(provider: str, db, request, remote: bool):
    """Dispatch non-Claude account add requests."""
    from jacked.api import provider_accounts

    if provider == CODEX:
        return await provider_accounts.add_codex(db)
    notify = provider_accounts.ws_notifier(request.app)
    if provider == GROK:
        return await provider_accounts.add_grok(db, remote, notify)
    return await add_antigravity(db, remote, notify)


async def reauth_non_claude(account: dict, db, request, remote: bool):
    """Dispatch non-Claude re-auth requests."""
    from jacked.api import provider_accounts

    provider = provider_of(account)
    if provider in (GROK, ANTIGRAVITY):
        notify = provider_accounts.ws_notifier(request.app)
        if provider == GROK:
            return await provider_accounts.reauth_grok(db, account, remote, notify)
        return await reauth_antigravity(db, account, remote, notify)
    return provider_accounts.no_browser_reauth(account)
