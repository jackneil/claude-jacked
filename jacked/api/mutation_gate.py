"""The one Request-level gate for remote mutations.

Credential switches, credential-operation status and the service upgrade all
decide "may this client mutate the host" the same way: loopback always may;
a remote client may only when the persisted remote-access setting is on AND
its address is inside the enabled scope. The policy itself lives in
``jacked.api.remote_access``; this module resolves the inputs off the
``Request`` and records the outcome, so no route carries its own copy.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping

from fastapi import Request, status
from fastapi.responses import JSONResponse

from jacked.api.remote_access import (
    ADDRESS_NOT_LOCAL,
    HOST_NAME_NOT_LOCAL,
    HOSTED_REMOTE_MESSAGE,
    NOT_DIRECT_MESSAGE,
    RAW_TCP_FORWARD,
    REASON_NOT_DIRECT,
    REASON_OUTSIDE_SCOPE,
    REASON_RAW_TCP_FORWARD,
    REASON_REMOTE_ACCESS_OFF,
    came_through_this_machine,
    credential_mutation_decision,
    forwarding_header_names,
    is_loopback_address,
    raw_tcp_forward_message,
    read_enabled_scope,
    request_is_local,
    why_not_local,
)
from jacked.hosted import is_hosted

logger = logging.getLogger(__name__)

# A remote peer that is refused keeps being refused; one audit line per action,
# host and reason per minute keeps a denial loop from evicting the dashboard's
# 2,000-line log ring buffer, and the next line carries how many were folded.
# The action is part of the key: a denied upgrade is never hidden by a denied
# switch from the same peer.
DENIAL_LOG_INTERVAL_SECONDS = 60.0
# (action, host, reason, subject) -> (time of the last line, folded count).
_denial_log_state: dict[tuple[str, str, str, str], tuple[float, int]] = {}
# Worker threads write denials, and the 30 s tick of serve_forward flushes them.
_denial_lock = threading.Lock()

CREDENTIAL_MUTATION = "credential mutation"

# The audit name of a client that a relayed client chose (see audit_client).
RELAYED_CLIENT = "relayed"


def reset_denial_throttle() -> None:
    """Forget the denial throttle (the test suite calls this between tests)."""
    with _denial_lock:
        _denial_log_state.clear()


def _take_ended(now: float, keep=None, every: bool = False) -> list[tuple[tuple[str, str, str, str], int]]:
    """Drop each window that has ended (each window, with ``every``) and give its folded count.

    Call it with :data:`_denial_lock` held. ``keep`` is the key of the line
    that the caller writes now.
    """
    ended = []
    for key, (last_at, folded) in list(_denial_log_state.items()):
        if key == keep or (not every and now - last_at < DENIAL_LOG_INTERVAL_SECONDS):
            continue
        _denial_log_state.pop(key, None)
        if folded:
            ended.append((key, folded))
    return ended


def _write_folded(ended) -> None:
    for (audit, host, reason, subject), folded in ended:
        logger.info(
            "Remote %s DENIED (%s) for client %s: %s (%d more after the last line)",
            subject,
            audit,
            host,
            reason,
            folded,
        )


def flush_denial_throttle(*, every: bool = False) -> None:
    """Write the folded count of each window that has ended, or of every window (``every``).

    A peer that stops being refused never reaches the line that would carry
    its folded count, so the count is written here instead of being lost.
    The 30 s tick of ``serve_forward`` calls this, and the app lifespan stop
    calls it with ``every``, as for the bind fold (review L8 of PR-2).
    """
    with _denial_lock:
        ended = _take_ended(time.monotonic(), every=every)
    _write_folded(ended)


def log_denial(
    audit: str, host: str, reason: str, detail: str = "", *, subject: str = CREDENTIAL_MUTATION
) -> None:
    """Write one values-free DENIED line, folded per action, host and reason.

    ``detail`` is a short values-free text for the parentheses (setting
    values, header names). ``subject`` names what was refused. The debug gate
    (``jacked.api.routes.debug``) uses it too, so every refusal of a remote
    client has the same audit line and the same fold.
    """
    now = time.monotonic()
    key = (audit, host, reason, subject)
    with _denial_lock:
        last_at, folded = _denial_log_state.get(key, (None, 0))
        if last_at is not None and now - last_at < DENIAL_LOG_INTERVAL_SECONDS:
            _denial_log_state[key] = (last_at, folded + 1)
            return
        ended = _take_ended(now, keep=key)
        _denial_log_state[key] = (now, 0)
    _write_folded(ended)
    suffix = f" ({folded} more in the last {int(DENIAL_LOG_INTERVAL_SECONDS)} s)" if folded else ""
    logger.info(
        "Remote %s DENIED (%s) for client %s: %s%s%s",
        subject,
        audit,
        host,
        reason,
        f" ({detail})" if detail else "",
        suffix,
    )


def local_denial(conn) -> tuple[str, str] | None:
    """``(reason, detail)`` of the audit line when ``conn`` is not local, else None.

    The one map from the cause of ``remote_access.why_not_local`` to the
    values-free reason and detail of :func:`log_denial`, for each gate that
    refuses a request that is not local (the debug routes and the
    remote-access setting).

    >>> from types import SimpleNamespace as Conn
    >>> local_denial(Conn(client=Conn(host='100.64.0.9'), headers={}))
    ('not_loopback', '')
    >>> local_denial(Conn(client=Conn(host='127.0.0.1'), headers={'via': '1.1 proxy'}))
    ('forwarded', 'forwarded: via')
    >>> local_denial(Conn(client=Conn(host='127.0.0.1'), headers={'host': 'evil.local'}))
    ('host_not_loopback', 'host not loopback')
    """
    cause = why_not_local(conn)
    if cause is None:
        return None
    if cause == ADDRESS_NOT_LOCAL:
        return "not_loopback", ""
    if cause == HOST_NAME_NOT_LOCAL:
        return "host_not_loopback", cause
    if cause == RAW_TCP_FORWARD:
        return "raw_tcp_forward", cause
    return "forwarded", cause


def forwarded_detail(conn) -> str:
    """The values-free reason why a loopback-looking request is not local, else ``""``.

    It is ``forwarded: <header names>`` for a request through a proxy, or the
    raw TCP forward cause of ``remote_access.why_not_local``. A client that is
    not a loopback address needs no detail: its address says it.

    >>> from types import SimpleNamespace as Conn
    >>> forwarded_detail(Conn(client=Conn(host='127.0.0.1'), headers={'x-forwarded-for': '127.0.0.1'}))
    'forwarded: x-forwarded-for'
    >>> forwarded_detail(Conn(client=Conn(host='100.64.0.9'), headers={}))
    ''
    """
    cause = why_not_local(conn)
    return cause if cause and cause != ADDRESS_NOT_LOCAL else ""


def audit_client(conn) -> str:
    """The client to name on an audit line.

    While a raw TCP forward of tailscale serve exists, a relayed client
    writes its own forwarding header, and the proxy-header step copies that
    value into ``conn.client`` with no check when the socket peer is the
    trusted loopback proxy. So a request with a forwarding header whose
    socket peer (``security.socket_peer``) is this machine, or is unknown, is
    named :data:`RELAYED_CLIENT`: the line never names a value that the
    client chose, and the fold per action, client and reason holds. A peer
    that is not this machine is named by its socket address, which it cannot
    choose (ruling R3-d). With no raw forward, the header comes from a proxy
    on this machine (``tailscale serve`` in HTTP mode), and the address stays.
    """
    from jacked.api.security import socket_peer
    from jacked.service.serve_forward import is_this_machine, raw_tcp_forward_found

    client = conn.client
    host = str(client.host if client else None)
    if not (forwarding_header_names(conn) and raw_tcp_forward_found()):
        return host
    peer = socket_peer(conn)
    if peer is None or is_loopback_address(peer) or is_this_machine(peer):
        return RELAYED_CLIENT
    return peer


def raw_tcp_forward_relay(conn) -> bool:
    """Whether a raw TCP forward of tailscale serve exists and ``conn`` came in through this machine.

    Such a request gets no remote authorization from its address, whatever
    the scope: a relayed client chose its forwarding header, and a relayed
    connection with no header comes from this machine
    (``remote_access.came_through_this_machine``).
    """
    from jacked.service.serve_forward import is_this_machine, raw_tcp_forward_found

    # The forward check first: it starts a check, and the address test runs only under a forward.
    return raw_tcp_forward_found() and came_through_this_machine(conn, is_this_machine)


def denial_message(reason: str, messages: Mapping[str, str]) -> str:
    """The copy of a refusal: the action's own sentence, or the copy of the reason.

    A raw_tcp_forward or a not_direct denial has the same fix for every
    action, so each has one copy (``remote_access.raw_tcp_forward_message``
    and ``NOT_DIRECT_MESSAGE``), never "turn on remote access" or "widen the
    scope". Where another app hosts the dashboard there is no Settings page, so
    every other reason has ``HOSTED_REMOTE_MESSAGE``.

    >>> denial_message("raw_tcp_forward", {}).startswith("jacked counts a raw TCP forward")
    True
    >>> denial_message("outside_scope", {"outside_scope": "Widen it."})
    'Widen it.'
    """
    if reason == REASON_RAW_TCP_FORWARD:
        return raw_tcp_forward_message()
    if reason == REASON_NOT_DIRECT:
        from jacked.service.serve_forward import service_port

        return NOT_DIRECT_MESSAGE.format(port=service_port())
    return HOSTED_REMOTE_MESSAGE if is_hosted() else messages[reason]


def not_direct(conn) -> bool:
    """Whether ``conn`` is a loopback client that is not local only because of a proxy or a Host name.

    Then the owner can be on the host, behind a reverse proxy or at a name
    that is not loopback, so the fix of a refusal is a direct connection on
    the host (review L12). It decides only the copy of a refusal, never
    whether to refuse: locality is ``remote_access.why_not_local``.
    """
    cause = why_not_local(conn)
    client = conn.client
    near = cause == HOST_NAME_NOT_LOCAL or (cause or "").startswith("forwarded")
    return near and is_loopback_address(client.host if client else None)


def mutation_decision(
    request: Request, *, audit: str | None = None
) -> tuple[bool, str | None, str | None]:
    """Resolve ``(allowed, reason, client_host)`` for this request.

    Loopback always may. A remote client may only when the persisted
    remote-access setting is on AND its address is inside the enabled scope,
    so the Settings toggle is the one visible switch that hands out mutation
    control. No DB, or a settings DB that will not read, means loopback only.
    While a raw TCP forward of tailscale serve exists, a request that came in
    through this machine is refused (``raw_tcp_forward``), whatever the scope:
    see :func:`raw_tcp_forward_relay`.

    Pass ``audit`` (a short action name) from the routes that mutate or expose
    a mutation: every allowed non-loopback decision then leaves one INFO line
    naming the client, and every denied one is on an INFO line that names the
    action, the client and the reason (repeats of the same three inside
    ``DENIAL_LOG_INTERVAL_SECONDS`` fold into a count on a later line), so a
    remote action is attributable after the fact. Loopback is deliberately
    silent, since the local dashboard acts all day. Only addresses and setting
    values are logged, never tokens or account secrets.
    """
    local = request_is_local(request)
    client = request.client
    host = client.host if client and client.host else None
    enabled, scope = read_enabled_scope(getattr(request.app.state, "db", None))
    if not local and raw_tcp_forward_relay(request):
        allowed, reason = False, REASON_RAW_TCP_FORWARD
    else:
        allowed, reason = credential_mutation_decision(local, host, enabled, scope)
        if not allowed and reason in (REASON_REMOTE_ACCESS_OFF, REASON_OUTSIDE_SCOPE) and not_direct(request):
            reason = REASON_NOT_DIRECT
    if audit and not local:
        if allowed:
            logger.info(
                "Remote credential mutation ALLOWED (%s) for client %s "
                "(remote access on, scope=%s)",
                audit,
                host,
                scope,
            )
        else:
            # A relayed loopback address would read as "the host was refused":
            # the header names say that the request came through a proxy.
            parts = [f"enabled={enabled}, scope={scope}", forwarded_detail(request)]
            if reason == REASON_RAW_TCP_FORWARD and RAW_TCP_FORWARD not in parts:
                parts.append(RAW_TCP_FORWARD)
            detail = ", ".join(part for part in parts if part)
            log_denial(audit, audit_client(request), str(reason), detail)
    return allowed, reason, host


def denied_response(
    reason: str, messages: Mapping[str, str], *, code: str
) -> JSONResponse:
    """The 403 a refused mutation returns: reason-keyed copy, a stable code.

    ``messages`` maps each policy reason to the user-facing sentence for the
    action that was refused; ``code`` is the machine-readable error code the
    dashboard keys on. The response is never cached.
    """
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"error": {"message": denial_message(reason, messages), "code": code}},
        headers={"Cache-Control": "no-store"},
    )
