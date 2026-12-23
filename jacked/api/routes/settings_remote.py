"""API routes for the remote-access (network bind) setting.

Flipping remote access changes WHERE the unauthenticated dashboard listens, so
it is a security decision. It persists to the settings DB, the single source of
truth that ``resolve_bind`` reads at every boot/restart. Saving (PUT) and
applying (POST restart) are deliberately separate, mirroring the upgrade
endpoint: the DB write is cheap and reversible, the restart is the disruptive
part the client stages behind its own confirm + overlay.
"""

import asyncio
import logging
import os
import threading
import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from jacked.api.remote_access import read_enabled_scope, request_is_local
from jacked.hosted import refuse_when_hosted

logger = logging.getLogger(__name__)

router = APIRouter()

# Guards the "already restarting" window. A plain threading.Lock, NOT an
# asyncio.Lock: the actual restart runs on a daemon thread (off the event
# loop), so an asyncio primitive bound to the request's loop would be the wrong
# tool. Unlike system.py's _upgrade_lock — an asyncio.Lock the lifespan must
# rebind via reset_locks() on every tray restart because the tray spins up a
# NEW event loop each time — a threading.Lock has no loop affinity. It survives
# loop churn untouched, so it needs no reset_locks() wiring at all.
_restart_lock = threading.Lock()


class RemoteAccessSettings(BaseModel):
    enabled: bool
    scope: Literal["tailscale", "all"]


def _get_db(request: Request):
    return getattr(request.app.state, "db", None)


# The reader moved to jacked/api/remote_access.py when the credential-mutation
# gate started reading the same setting. resolve_bind() calls it too, so the
# bind decision and the switching decision cannot diverge. Kept under the old
# module-local name because this module's own call sites (and their tests)
# resolve it as a module global.
_read_enabled_scope = read_enabled_scope


# This setting is a live authorization bit, not a preference: read_enabled_scope
# is consulted on every credential-mutation request, so flipping it on grants
# remote credential control immediately, and flipping it off does NOT revoke
# reachability until the service restarts and rebinds. Both windows mean a
# remote peer that could write it would own the host's credentials. So writes
# are loopback-only, whatever the setting currently says.
_SETTINGS_LOCAL_ONLY_MESSAGE = (
    "Remote access settings can only be changed from the machine running "
    "jacked. Open the dashboard on the host to change them."
)


# The 403 message while a raw TCP forward of tailscale serve goes to this port.
# Then the browser on the host is refused too, so the usual message is wrong for
# it. HTTP mode is a second step: it does not lift the lock.
_TCP_FORWARD_MESSAGE = (
    "jacked counts a raw TCP forward to this dashboard (tailscale serve in TCP mode, or "
    "tailscaled in userspace-networking mode), so it cannot tell a tailnet device from "
    "this machine. Settings > Advanced shows the steps that remove the lock in this state. "
    "Then, to keep remote access, use HTTP mode."
)


def _is_loopback_client(request: Request) -> bool:
    """Whether this request came from the machine running jacked.

    See ``jacked.api.remote_access.request_is_local``: a forwarded request
    or a client name is never local.
    """
    return request_is_local(request)


def _settings_local_only(request: Request) -> JSONResponse:
    """403 for a write attempted from anywhere but the host, with its audit line.

    ``raw_tcp_forward`` tells the page when a raw TCP forward of tailscale
    serve exists. A request that came in through this machine under such a
    forward gets the forward message, because the host's own browser is
    refused too (``mutation_gate.raw_tcp_forward_relay``), and
    ``raw_tcp_forward_relayed`` is True.

    The audit line reads the machine's own addresses (a bind test, and a
    file read on Linux), so a coroutine calls this function in a thread.
    """
    from jacked.api.mutation_gate import audit_client, local_denial, log_denial, not_direct, raw_tcp_forward_relay
    from jacked.api.remote_access import NOT_DIRECT_MESSAGE
    from jacked.service.serve_fix import raw_tcp_forward_fix
    from jacked.service.serve_forward import service_port

    # One values-free audit line, folded like every other refusal (review V3).
    reason, detail = local_denial(request) or ("not_loopback", "")
    route = request.scope.get("route")
    action = f"{request.method} {getattr(route, 'path', request.url.path)}"
    log_denial(action, audit_client(request), reason, detail, subject="remote-access setting change")
    fix = raw_tcp_forward_fix()
    relayed = fix is not None and raw_tcp_forward_relay(request)
    message = _TCP_FORWARD_MESSAGE if relayed else _SETTINGS_LOCAL_ONLY_MESSAGE
    if not relayed and not_direct(request):
        # A proxy or a name on the host: the owner is on the host (review L12).
        message = NOT_DIRECT_MESSAGE.format(port=service_port())
    return JSONResponse(
        status_code=403,
        content={
            "error": {
                "message": message,
                "code": "REMOTE_ACCESS_SETTINGS_LOCAL_ONLY",
            },
            "raw_tcp_forward": fix is not None,
            "raw_tcp_forward_fix": fix,
            "raw_tcp_forward_relayed": relayed,
        },
        headers={"Cache-Control": "no-store"},
    )


def _read_state(db) -> dict:
    """Assemble the GET/PUT response body from the DB + the live BindPlan.

    ``effective`` is the plan the server actually bound (published by the
    serving path), or an honest ``'unknown'`` when nothing is registered
    (TestClient, ``webux --reload``) — we never fabricate a live mode.

    ``raw_tcp_forward`` is True while a raw TCP forward of tailscale serve
    goes to this port (``jacked.service.serve_forward``). Then jacked cannot
    tell a tailnet device from this machine, so it refuses every change that
    comes in through this machine, and the page says why.
    ``raw_tcp_forward_kept`` is True when the last check could not read the
    config, so jacked keeps the last answer (``raw_tcp_forward_fix`` holds
    the reason in the card's words).
    """
    from jacked.service.bind import get_active_plan
    from jacked.service.serve_fix import raw_tcp_forward_fix

    enabled, scope = _read_enabled_scope(db)
    fix = raw_tcp_forward_fix()

    plan = get_active_plan()
    if plan is not None:
        effective = plan.as_effective()
    else:
        effective = {
            "mode": "unknown",
            "addresses": [os.environ.get("JACKED_HOST") or "127.0.0.1"],
            "tailscale_ip": None,
            "fallback_reason": None,
        }
    return {
        "enabled": enabled,
        "scope": scope,
        "effective": effective,
        "raw_tcp_forward": fix is not None,
        "raw_tcp_forward_fix": fix,
        "raw_tcp_forward_kept": bool(fix and fix["kept"]),
    }


@router.get("/remote-access")
def get_remote_access(request: Request):
    """Current remote-access setting plus the live effective bind state.

    Readable from anywhere the dashboard is reachable: a remote viewer may see
    the policy that applies to it. ``editable`` tells that viewer whether it
    may CHANGE it, so the UI can disable the controls instead of offering a
    toggle that 403s. ``raw_tcp_forward_relayed`` is True when a raw TCP
    forward exists and this request came in through this machine: only then
    is the forward fix for this viewer (a direct tailnet browser can never
    change the setting).

    ``not_direct_message`` is the text of the 403 that a change from this
    viewer gets when the viewer can be on the host: a proxy on this machine
    or a name that is not loopback (``mutation_gate.not_direct``). The card
    shows it in place of the local-only note. It is None for every other
    viewer.
    """
    from jacked.api.mutation_gate import not_direct
    from jacked.api.remote_access import NOT_DIRECT_MESSAGE
    from jacked.service.serve_forward import service_port

    # Every field of the fix is a constant of the code, so every viewer gets the
    # same fix (ruling R5-i of Task 7b fix round 5).
    editable = _is_loopback_client(request)
    relayed = _relayed(request)
    near = not editable and not relayed and not_direct(request)
    return {
        **_read_state(_get_db(request)),
        "editable": editable,
        "raw_tcp_forward_relayed": relayed,
        "not_direct_message": NOT_DIRECT_MESSAGE.format(port=service_port()) if near else None,
    }


def _relayed(request: Request) -> bool:
    from jacked.api.mutation_gate import raw_tcp_forward_relay

    return raw_tcp_forward_relay(request)


@router.put("/remote-access")
async def update_remote_access(request: Request, body: RemoteAccessSettings):
    """Persist the remote-access setting. Does NOT restart — the client calls
    POST /remote-access/restart to apply, so save and apply stay distinct.

    The save sends ``remote_access_changed`` with no value. The scope decides
    which remote pages may switch accounts, and that answer depends on the
    address of each page, so each page refetches
    ``/api/auth/active-credential``. The other writers of the setting (the
    ``--host`` start option and the service migration) run when the service
    starts, and a page refetches every value when its socket opens again.

    Loopback only: see ``_settings_local_only``."""
    if not _is_loopback_client(request):
        return await asyncio.to_thread(_settings_local_only, request)
    db = _get_db(request)
    if db is not None:
        # One transaction: a credential gate reading in between must never
        # see the new flag with the old scope.
        await asyncio.to_thread(db.set_settings, {
            "remote_access_enabled": "true" if body.enabled else "false",
            "remote_access_scope": body.scope,
        })
        await _restart_broadcast(
            getattr(request.app.state, "ws_registry", None),
            "remote_access_changed",
            {},
        )
    return {**(await asyncio.to_thread(_read_state, db)), "editable": True, "raw_tcp_forward_relayed": _relayed(request)}


async def _restart_broadcast(ws_registry, event: str, payload: dict) -> None:
    if ws_registry:
        try:
            await ws_registry.broadcast(event, payload)
        except Exception:
            logger.exception("Failed to broadcast %s", event)


@router.post("/remote-access/restart", dependencies=[Depends(refuse_when_hosted)])
async def restart_remote_access(request: Request):
    """Broadcast a restart notice, then restart the service to apply the new
    bind. Mirrors POST /api/upgrade: 409 if one is already in flight, a WS
    ``restart_started`` event, then a delayed restart on a daemon thread.

    Loopback only, like the PUT: applying is what makes a saved setting real,
    and it tears the process down."""
    if not _is_loopback_client(request):
        # Checked before the lock, so a refused remote call can never wedge a
        # later local apply behind a 409.
        return await asyncio.to_thread(_settings_local_only, request)

    # Capture the lock instance so the daemon thread releases exactly the one
    # it acquired, even if the module global is later rebound.
    lock = _restart_lock
    if not lock.acquire(blocking=False):
        return JSONResponse(
            status_code=409, content={"detail": "Restart already in progress"}
        )

    # Everything between acquire() and a SUCCESSFUL Thread.start() must release
    # the lock on any failure, or the lock leaks permanently and every future
    # restart returns 409 forever until the process is restarted. The DB read
    # (a sqlite "database is locked" is possible right after the preceding PUT
    # writer) and Thread.start() (thread exhaustion) can both raise.
    try:
        # Include the just-saved settings so every client can decide how to
        # react: a remote browser that sees enabled=false knows this page will
        # not reconnect (loopback-only re-bind) and shows a terminal message
        # instead of health-polling forever. Read from the DB so the payload
        # reflects what was actually persisted by the preceding PUT.
        enabled, scope = await asyncio.to_thread(
            _read_enabled_scope, _get_db(request)
        )
        ws_registry = getattr(request.app.state, "ws_registry", None)
        await _restart_broadcast(
            ws_registry,
            "restart_started",
            {
                "message": "Applying network settings...",
                "enabled": enabled,
                "scope": scope,
            },
        )

        def _do_restart():
            try:
                # Let the WS frame + this HTTP response flush before we tear down.
                time.sleep(1.5)
                from jacked.service.restart import restart_service_now

                restart_service_now()
            finally:
                # Reached only if restart_service_now RETURNED — the tray handler
                # path (in-process restart). Release so a later apply can run. The
                # execv path never returns, so the lock stays held for that
                # process's brief remaining life, which is fine.
                lock.release()

        threading.Thread(
            target=_do_restart, name="jacked-remote-access-restart", daemon=True
        ).start()
    except BaseException:
        # The daemon thread never started (or the body raised before it did),
        # so its finally-release will never run — release here so the endpoint
        # doesn't wedge on a stuck lock.
        lock.release()
        raise
    return {"status": "started"}
