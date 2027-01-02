"""API routes of Keep Awake (``jacked.service.keep_awake``).

GET reads the state and is open to any client that may read the dashboard.
POST and DELETE change what the host computer does. The gate of every write
(``jacked.api.write_gate``) decides them before they run: loopback always
may; a remote client may only while remote access is on and its address is
inside the scope; a dashboard that another app hosts refuses both.
"""

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from jacked.service import keep_awake

logger = logging.getLogger(__name__)

router = APIRouter()


class KeepAwakeRequest(BaseModel):
    """How long to keep the computer awake. No ``minutes`` means until it is turned off.

    >>> KeepAwakeRequest().minutes is None, KeepAwakeRequest(minutes=120).minutes
    (True, 120)

    A field that is not known is refused, so a mistyped ``minutes`` never means no end.
    """

    model_config = ConfigDict(extra="forbid")

    minutes: Optional[int] = Field(default=None, ge=1, le=keep_awake.MAX_MINUTES)


def _error(code: str, message: str, http_status: int) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"error": {"message": message, "code": code}},
        headers={"Cache-Control": "no-store"},
    )


def _publish(request: Request, state: dict) -> None:
    """Tell the open dashboards about the new state. The tray and the menu bar read the keeper."""
    try:
        from jacked.service.menubar_context import _emit_event

        _emit_event(request, "keep_awake_changed", {"active": state["active"], "until": state["until"]})
    except Exception as exc:  # noqa: BLE001 - the change itself worked
        logger.warning("Keep Awake: the change was not published (%s)", type(exc).__name__)


@router.get("/keep-awake")
def get_keep_awake():
    """The state of Keep Awake: ``supported``, ``active``, ``until``, ``screen_on``, ``lid``, ``note``, ``error``.

    ``lid`` is what a closed lid does while Keep Awake is on: ``awake``, ``sleeps``, or ``none`` (no lid,
    or a system where Jacked cannot tell).
    """
    return keep_awake.KEEPER.status()


@router.post("/keep-awake")
async def turn_on_keep_awake(request: Request, body: Optional[KeepAwakeRequest] = None):
    """Keep the host computer awake for ``minutes``, or until DELETE when no minutes are sent."""
    minutes = body.minutes if body is not None else None
    db = getattr(request.app.state, "db", None)
    state = await asyncio.to_thread(keep_awake.KEEPER.turn_on, db, minutes)
    if not state["supported"]:
        return _error("KEEP_AWAKE_NOT_SUPPORTED", keep_awake.NOT_SUPPORTED_TEXT, status.HTTP_409_CONFLICT)
    if not state["active"]:
        return _error("KEEP_AWAKE_FAILED", keep_awake.FAILED_TEXT, status.HTTP_500_INTERNAL_SERVER_ERROR)
    _publish(request, state)
    return state


@router.delete("/keep-awake")
async def turn_off_keep_awake(request: Request):
    """Let the host computer sleep again."""
    db = getattr(request.app.state, "db", None)
    state = await asyncio.to_thread(keep_awake.KEEPER.turn_off, db)
    _publish(request, state)
    return state
