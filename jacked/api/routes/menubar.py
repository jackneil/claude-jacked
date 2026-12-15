"""Menu-bar summary route.

The one summary every quick surface reads: the macOS status item and its
/panel popover, the Windows and Linux tray tooltip and usage tint, and the
Windows Mini-HUD pill and flyout. The pill tracks the **active** account (the
one selected in Claude Code), resolved with the same 3-layer logic as
``/api/auth/active-credential``; ``worst`` (worst across all accounts) is
included for a fleet-wide glance. ``jacked.service.menubar_context`` adds the
quick-control context (accounts, auto-swap, pill mode, overlay switches and
whether this browser may switch accounts). Pure summary helpers live in
``jacked.service.menubar_summary`` (no rumps/pyobjc here).
"""

import asyncio
import logging

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from jacked.service.menubar_context import build_menubar_context
from jacked.service.menubar_summary import (
    compute_active_account_summary,
    compute_worst_account_summary,
)

router = APIRouter()
logger = logging.getLogger(__name__)
_failing: set[str] = set()  # failures already logged at WARNING


def _note_failure(what: str, exc: Exception) -> None:
    """WARNING once per failure kind (the route is polled), DEBUG while it repeats."""
    if what not in _failing:
        _failing.add(what)
        logger.warning("Menu-bar summary: %s failed (%s)", what, type(exc).__name__)
    logger.debug("Menu-bar summary: %s failed", what, exc_info=True)


@router.get("/menubar-summary")
async def menubar_summary(request: Request):
    """Active-account usage summary plus the quick-control context.

    Returns ``{"active": {...}|null, "active_account_id": N|null,
    "worst": {...}|null, "account_count": N}`` plus the keys of
    ``build_menubar_context``: ``auto_swap``, ``accounts``, ``pill_mode``,
    ``overlay_enabled``, ``alerts_enabled`` and ``remote_locked``. ``active``
    is what the pill renders; it's null when no active account is detected or
    it has no usage yet. ``remote_locked`` is True when this browser may not
    switch accounts, so the quick controls render their buttons disabled; it
    is also True when that cannot be worked out. A missing DB yields 503 so
    the agent can show a degraded pill rather than a wrong number.
    """
    db = getattr(request.app.state, "db", None)
    if db is None:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"error": {"message": "Database unavailable", "code": "DB_UNAVAILABLE"}},
        )

    rows = await asyncio.to_thread(db.list_accounts, include_inactive=False)
    active_id, remote_locked = await _active_and_lock(request)
    active = compute_active_account_summary(rows, active_id)
    if active is not None:
        _attach_next_refresh(active, rows, request.app.state)
    worst = compute_worst_account_summary(rows)
    summary = {
        "active": active,
        "active_account_id": active_id,
        "worst": worst,
        "account_count": len(rows),
    }
    try:
        ctx = await asyncio.to_thread(
            build_menubar_context, db, rows, active_id, remote_locked=remote_locked
        )
        _failing.discard("quick-control context")
    except Exception as exc:  # noqa: BLE001 - the pill numbers still answer
        _note_failure("quick-control context", exc)
        ctx = {"remote_locked": True}
    return {**summary, **ctx}


async def _active_and_lock(request: Request) -> tuple:
    """(active account id or None, remote_locked).

    The SAME 3-layer matching the active-credential route uses (stamp, token,
    email+org), so the pill and the dashboard never disagree on which account
    is active. That route also decides, unaudited (it is polled), whether this
    browser may switch. Any failure answers (None, True): locked.
    """
    try:
        from jacked.api.routes.auth import get_active_credential

        cred = await get_active_credential(request)
    except Exception as exc:  # noqa: BLE001 - the summary still renders, locked
        _note_failure("active credential", exc)
        return None, True
    _failing.discard("active credential")
    return getattr(cred, "account_id", None), getattr(cred, "allow_credential_activation", False) is not True


def _attach_next_refresh(active: dict, rows: list, state) -> None:
    """Annotate the active-account summary with when its usage will next refresh
    (unix seconds) + the poll interval/tier, so the panel can show a countdown.

    Preferred source is the REAL schedule the active-poll loop publishes to
    app.state (exact interval, incl. clamps/burn). Falls back to a tier-table
    estimate (compute_urgency_tier — same _TIER_INTERVALS, no hardcoding) when
    the loop hasn't ticked yet this process. The estimate is plan-aware like
    the loop's own tier (``usage_monitor.urgency_inputs``): an account
    without a 5-hour window follows its weekly and model-weekly windows.
    """
    next_at = interval = tier = None
    acct_id = active.get("account_id")

    if getattr(state, "active_poll_account_id", None) == acct_id:
        at = getattr(state, "active_poll_at", None)
        iv = getattr(state, "active_poll_interval", None)
        if at and iv:
            next_at, interval, tier = at + iv, iv, getattr(state, "active_poll_tier", None)

    if next_at is None:
        row = next((r for r in rows if r.get("id") == acct_id), None)
        cached_at = row.get("usage_cached_at") if row else None
        if cached_at:
            try:
                from jacked.api.usage_monitor import urgency_inputs
                from jacked.web.auth import compute_urgency_tier

                tier, interval = compute_urgency_tier(
                    **urgency_inputs(row), burn_rate_5h=0.0
                )
                next_at = cached_at + interval
            except Exception:
                pass

    active["next_refresh_at"] = next_at
    active["poll_interval"] = interval
    active["poll_tier"] = tier
