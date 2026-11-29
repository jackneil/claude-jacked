"""Diagnostic routes under ``/api/admin/debug``. They answer loopback only.

One router-level dependency, :func:`require_loopback_client`, gates each
route of this router. ``jacked.api.routes.system`` includes this router, so
no debug route can skip the gate. ``tests/unit/test_debug_routes_loopback.py``
walks the route table of the service app and fails on a debug route that
does not run the gate.

The gate is ``jacked.api.remote_access.request_is_local``. With remote
access on, ``tailscale serve`` connects from 127.0.0.1 and always sets
``X-Forwarded-Host``, and ``X-Forwarded-For`` when it has its serve context.
A request with any forwarding header came through a proxy, so it is
refused, also when the forwarded address is a loopback address. The remote
access setting does not open these routes.

The answers hold sizes, counts, type names, loop names and file:line
locations. They never hold a value.
"""

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response
from starlette.requests import HTTPConnection

from jacked.api import loop_switches, memory_report, threaded_json
from jacked.api.mutation_gate import audit_client, local_denial, log_denial
from jacked.api.security import build_allowed_origins, origin_allowed
from jacked.service.serve_forward import service_port

logger = logging.getLogger(__name__)

LOOPBACK_ONLY_TEXT = "This diagnostic route answers only on the host machine."
# The copy of a refusal under the raw TCP forward lock (review V7): the
# operator who reads it can be on the host, so it names the lock and the card
# with its steps. No em-dash: the text is user-facing.
DEBUG_LOCK_TEXT = (
    "jacked counts a raw TCP forward to this dashboard (tailscale serve in TCP mode, or "
    "tailscaled in userspace-networking mode), so this diagnostic route refuses every "
    "request, also from this machine. Settings > Advanced shows the steps that remove the lock."
)
# A request by a name that is not loopback (review V2).
LOOPBACK_NAME_TEXT = (
    "This diagnostic route answers only at a loopback address of the host machine, "
    "such as http://127.0.0.1 or http://localhost."
)
# A request that a page of another site sent (review L1).
CROSS_SITE_TEXT = "This diagnostic route refuses a request that a page of another site sends."
_DENIAL_TEXT = {"raw_tcp_forward": DEBUG_LOCK_TEXT, "host_not_loopback": LOOPBACK_NAME_TEXT, "cross_site": CROSS_SITE_TEXT}
# The values of Sec-Fetch-Site that a page of another site gives (Fetch Metadata).
_OTHER_SITE = ("cross-site", "same-site")


def _cross_site(conn: HTTPConnection) -> bool:
    """Whether a browser marks the request as sent by a page of another site.

    Fetch Metadata: ``Sec-Fetch-Site`` is ``cross-site`` or ``same-site`` for
    a request that another page starts, also a no-cors image load. A foreign
    ``Origin`` says the same for a browser that sends no Fetch Metadata. curl
    and a typed address send neither (review L1).
    """
    if conn.headers.get("sec-fetch-site", "").lower() in _OTHER_SITE:
        return True
    origin = conn.headers.get("origin")
    if not origin:
        return False
    allowed = getattr(conn.app.state, "allowed_origins", None) or build_allowed_origins("127.0.0.1", service_port())
    return not origin_allowed(origin, conn.headers.get("host", ""), allowed)


def require_loopback_client(conn: HTTPConnection) -> None:
    """Refuse a request that is not local, or that a page of another site sent, with a 403.

    A plain ``def``: the check and its audit line can read a file (the saved
    forward state), so FastAPI runs it in its thread pool, never on the event
    loop (``tests/unit/api/test_route_file_writes.py``).

    The rule is ``jacked.api.remote_access.request_is_local``, the same rule
    as every other authorization site. A name such as ``localhost`` is
    refused. A request that carries a forwarding header is refused, also when
    the forwarded value is a loopback address: its client is behind a proxy.
    A caller on the host connects direct and sends no forwarding header.
    The routes of this router read, write and run costly work (the census,
    the trace snapshot), so a page of another site in the browser on the host
    must not reach them, also with a no-cors GET (:func:`_cross_site`).
    """
    denial = local_denial(conn) or (("cross_site", "") if _cross_site(conn) else None)
    if denial is None:
        return
    # One values-free audit line, folded like every other refusal: the
    # action, the client, and why (the header names, never their values).
    reason, detail = denial
    route = conn.scope.get("route")
    action = f"{conn.scope.get('method', 'WEBSOCKET')} {getattr(route, 'path', conn.url.path)}"
    log_denial(action, audit_client(conn), reason, detail, subject="debug request")
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=_DENIAL_TEXT.get(reason, LOOPBACK_ONLY_TEXT),
        headers={"Cache-Control": "no-store"},
    )


router = APIRouter(prefix="/admin/debug", dependencies=[Depends(require_loopback_client)])


@router.get("/identity-watcher")
async def debug_identity_watcher(request: Request):
    """Report the Claude config identity watcher and the identity coverage.

    Diagnostic-only, values-free: account row ids, reasons, durations and
    counts. It shows when the watcher cannot repair a config (owner not
    proven, breaker tripped, CLAUDE_CONFIG_DIR set) and how many Claude
    accounts still have no stored profile.
    """
    from jacked.api.session_observer import IDENTITY_WATCHER

    db = getattr(request.app.state, "db", None)
    coverage = None
    if db is not None:
        try:
            coverage = await asyncio.to_thread(db.claude_identity_coverage)
        except Exception as e:  # noqa: BLE001 - diagnostics must still answer
            coverage = {"error": type(e).__name__}
    return {"watcher": IDENTITY_WATCHER.status(), "coverage": coverage}


@router.get("/tasks")
async def debug_tasks(request: Request):
    """Dump every asyncio task on the running event loop.

    Diagnostic-only: returns each task's name, done state, and the
    file:line of its current frame so a wedged task can be pinpointed
    without attaching a debugger. The router gate refuses a client that is
    not a loopback address, also when remote access is on.
    """
    out = []
    for t in asyncio.all_tasks():
        coro = t.get_coro()
        frame = getattr(coro, "cr_frame", None)
        location = None
        if frame is not None:
            location = (
                f"{frame.f_code.co_filename}:{frame.f_lineno} "
                f"in {frame.f_code.co_name}"
            )
        try:
            cancelled = t.cancelled()
        except Exception:
            cancelled = None
        out.append({
            "name": t.get_name(),
            "done": t.done(),
            "cancelled": cancelled,
            "coro_name": getattr(coro, "__qualname__", repr(coro)),
            "location": location,
        })

    # Heartbeat snapshot for the active poll loop — pairs with the task
    # list so the caller can correlate "is the task object alive" with
    # "is the task body actually ticking".
    last_tick = getattr(request.app.state, "active_poll_last_tick_at", None)
    # While the poll loop is paused, the watchdog keeps its heartbeat fresh
    # so that it does not respawn it. The heartbeat then says nothing about
    # the loop: active_poll_paused and paused_loops say that it is paused.
    heartbeat = {
        "active_poll_last_tick_at_monotonic": last_tick,
        "active_poll_heartbeat_age_seconds": (
            time.monotonic() - last_tick if last_tick is not None else None
        ),
        "active_poll_paused": loop_switches.is_paused("active_account_poll"),
    }
    return {
        "count": len(out),
        "tasks": out,
        "heartbeat": heartbeat,
        "paused_loops": loop_switches.paused(),
    }


@router.get("/memory")
def debug_memory(
    top: int = Query(30, ge=1),
    census: bool = Query(False),
) -> Response:
    """Report the memory of the service process.

    ``top`` sets the number of growth lines while tracing is on. ``census=1``
    adds the count of live objects of each type. This is a plain ``def``
    route: FastAPI runs it in a worker thread, so the request is off the
    event loop. That does not make it free. While tracing is on, each request
    takes a full snapshot, and ``tracemalloc.take_snapshot`` and
    ``gc.get_objects`` are each one C call that holds the GIL, so the event
    loop stops for that time and the stall watchdog can log it. That is why
    the census runs only when asked.
    """
    answer = memory_report.report(top=top, with_census=census)
    answer["paused_loops"] = loop_switches.paused()
    return threaded_json.json_response(answer)


@router.post("/memory/trace")
def start_memory_trace() -> Response:
    """Start tracemalloc and take the baseline for the growth lines.

    Tracing stops by itself after ``memory_report.TRACE_LIMIT_SECONDS``.
    """
    return threaded_json.json_response(memory_report.start_trace())


@router.delete("/memory/trace")
def stop_memory_trace() -> Response:
    """Stop the trace that this route started, and drop the baseline.

    A trace that another owner started keeps running, and the answer says
    so with ``held_by_another_owner``.
    """
    return threaded_json.json_response(memory_report.stop_trace())


def _unknown_loop() -> Response:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={
            "error": {"message": "No background loop has this name.", "code": "UNKNOWN_LOOP"},
            "loops": list(loop_switches.LOOPS),
        },
    )


def _switched(name: str, changed: bool) -> Response:
    paused_loops = loop_switches.paused()
    resumes_at = next((p["resumes_at"] for p in paused_loops if p["loop"] == name), None)
    return threaded_json.json_response({
        "loop": name,
        "paused": resumes_at is not None,
        "changed": changed,
        "resumes_at": resumes_at,
        "paused_loops": paused_loops,
    })


PAUSE_RANGE_TEXT = (
    f"Give a pause from {loop_switches.PAUSE_MINUTES_MIN} to "
    f"{loop_switches.PAUSE_MINUTES_MAX} minutes."
)


@router.post("/loops/{name}/pause")
def pause_loop(
    name: str,
    minutes: int = Query(
        loop_switches.PAUSE_MINUTES_DEFAULT,
        description=(
            f"The pause time limit, from {loop_switches.PAUSE_MINUTES_MIN} to "
            f"{loop_switches.PAUSE_MINUTES_MAX} minutes. The loop resumes by itself at the limit."
        ),
    ),
) -> Response:
    """Pause one background loop before its next tick, for ``minutes``.

    A value outside the range is a 422 that names the range. The value is
    never changed to fit. A pause of a paused loop sets a new limit.
    """
    if name not in loop_switches.LOOPS:
        return _unknown_loop()
    if not loop_switches.PAUSE_MINUTES_MIN <= minutes <= loop_switches.PAUSE_MINUTES_MAX:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"error": {"message": PAUSE_RANGE_TEXT, "code": "PAUSE_MINUTES_OUT_OF_RANGE"}},
        )
    return _switched(name, loop_switches.pause(name, minutes))


@router.post("/loops/{name}/resume")
def resume_loop(name: str) -> Response:
    """Resume one paused background loop."""
    if name not in loop_switches.LOOPS:
        return _unknown_loop()
    return _switched(name, loop_switches.resume(name))
