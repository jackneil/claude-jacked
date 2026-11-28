"""The socket peer of a request, kept before the proxy-header step.

Ruling R3-d of Task 7b fix round 3 (N4): under a raw TCP forward, an audit
line names a client "relayed" only when the socket peer is this machine,
because only then could the client have chosen the forwarded value. A direct
tailnet peer keeps its real socket address, which it cannot choose.

uvicorn cannot show the app the socket peer after its own proxy-header step,
so jacked runs that step in the app (``security.SocketPeerMiddleware``), and
``SERVER_SETTINGS`` turns off the uvicorn step. The live test serves the real
app on a loopback socket under a throwaway HOME.
"""

from __future__ import annotations

import logging
import threading
import time
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

from jacked.api.main import app
from jacked.api.serving import SERVER_SETTINGS
from tests.unit.api.test_local_request import (  # noqa: F401 - fixtures
    HOOK,
    TAILNET_IP,
    _remote_access,
    db,
    settings_writes,
)
from tests.unit.api.test_local_request_forward import RAW_TCP_FORWARDS
from tests.unit.service.test_multi_socket_serving import (  # noqa: F401 - fixture
    _bind_ephemeral_loopback,
    _isolate_home,
)

CHOSEN = "198.51.100.9"


def _client(peer, headers) -> TestClient:
    return TestClient(app, client=peer, headers=headers)


def _denied(caplog):
    return [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]


def test_a_direct_peer_with_a_chosen_header_keeps_its_real_address(db, settings_writes, caplog, tailscale_serve_config):  # noqa: F811
    """N4: a direct tailnet peer adds any forwarding header. It cannot choose
    its socket address, so the DENIED line names that address."""
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, "tailscale")
    caplog.set_level(logging.INFO)

    response = _client((TAILNET_IP, 50000), {"X-Forwarded-For": CHOSEN}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    denied = _denied(caplog)
    assert len(denied) == 1 and f"for client {TAILNET_IP}:" in denied[0]
    assert CHOSEN not in denied[0]
    assert settings_writes == []


def test_a_peer_on_this_machine_with_a_header_is_relayed(db, settings_writes, caplog, tailscale_serve_config):  # noqa: F811
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, "all")
    caplog.set_level(logging.INFO)

    response = _client(("127.0.0.1", 50000), {"X-Forwarded-For": CHOSEN}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403
    denied = _denied(caplog)
    assert len(denied) == 1 and "for client relayed:" in denied[0]
    assert CHOSEN not in denied[0]


def test_the_app_runs_the_proxy_header_step_once(db, caplog):  # noqa: F811
    """HTTP mode: tailscale serve proxies from 127.0.0.1 and writes the tailnet
    source in X-Forwarded-For. The app (not uvicorn) puts it in request.client."""
    _remote_access(db, False, "tailscale")
    caplog.set_level(logging.INFO)

    response = _client(("127.0.0.1", 50000), {"X-Forwarded-For": TAILNET_IP}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403
    denied = _denied(caplog)
    assert len(denied) == 1 and f"for client {TAILNET_IP}:" in denied[0]


def test_the_peer_step_is_the_outermost_app_layer():
    from jacked.api.security import SocketPeerMiddleware

    assert app.user_middleware[0].cls is SocketPeerMiddleware
    assert [m.cls for m in app.user_middleware].count(SocketPeerMiddleware) == 1


# --- R4-i (TEST-1): the trusted set of the app step, and forged headers ---------

LAN_PEER = "192.168.42.5"


def test_the_app_step_trusts_only_127_0_0_1_whatever_the_environment(monkeypatch):
    """forwarded_allow_ips is inert now (proxy_headers=False). The set that
    counts is the one of SocketPeerMiddleware, and no environment widens it."""
    from jacked.api import serving
    from jacked.api.security import SocketPeerMiddleware

    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    trusted = SocketPeerMiddleware(app).app.trusted_hosts

    assert serving.PROXY_TRUSTED_HOSTS == "127.0.0.1"
    assert "127.0.0.1" in trusted
    for other in ("::1", TAILNET_IP, LAN_PEER):
        assert other not in trusted, other


def test_a_forged_header_from_a_peer_that_is_not_trusted_is_not_applied(db, settings_writes, caplog, monkeypatch):  # noqa: F811
    """A LAN peer writes an in-scope tailnet address in X-Forwarded-For. The app
    step does not apply it, so scope tailscale refuses the LAN peer."""
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    _remote_access(db, True, "tailscale")
    caplog.set_level(logging.INFO)

    response = _client((LAN_PEER, 1), {"X-Forwarded-For": TAILNET_IP}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    assert settings_writes == []
    denied = _denied(caplog)
    assert len(denied) == 1 and f"for client {LAN_PEER}: outside_scope" in denied[0]


def test_the_same_header_from_127_0_0_1_is_applied_once(db, settings_writes, caplog):  # noqa: F811
    """HTTP mode of tailscale serve: from the trusted loopback proxy, the header
    names the client, and scope tailscale allows that tailnet client."""
    _remote_access(db, True, "tailscale")
    caplog.set_level(logging.INFO)

    response = _client(("127.0.0.1", 1), {"X-Forwarded-For": TAILNET_IP}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    allowed = [r.getMessage() for r in caplog.records if "ALLOWED" in r.getMessage()]
    assert len(allowed) == 1 and f"for client {TAILNET_IP}" in allowed[0]


def test_the_middleware_stack_keeps_its_order():
    """R4-j: middleware_stack.install adds every layer. Index 0 is the outermost."""
    from fastapi.middleware.cors import CORSMiddleware
    from starlette.middleware.base import BaseHTTPMiddleware

    from jacked.api import middleware_stack
    from jacked.api.security import HostValidationMiddleware, SocketPeerMiddleware

    layers = [(m.cls, m.kwargs.get("dispatch")) for m in app.user_middleware]

    assert layers == [
        (SocketPeerMiddleware, None),
        (BaseHTTPMiddleware, middleware_stack.document_security_headers),
        (BaseHTTPMiddleware, middleware_stack.no_cache_static),
        (HostValidationMiddleware, None),
        (CORSMiddleware, None),
    ]


def test_uvicorn_runs_no_proxy_header_step_of_its_own():
    """A second step outside the app would rewrite the peer before jacked keeps it."""
    assert SERVER_SETTINGS["proxy_headers"] is False


def test_a_websocket_handshake_keeps_its_peer_too():
    from jacked.api.security import SOCKET_PEER_KEY, SocketPeerMiddleware

    seen = []

    async def inner(scope, receive, send):
        seen.append((scope.get(SOCKET_PEER_KEY), scope.get("client")))

    import asyncio

    scope = {"type": "websocket", "client": ("127.0.0.1", 1), "headers": [(b"x-forwarded-for", TAILNET_IP.encode())]}
    asyncio.run(SocketPeerMiddleware(inner)(scope, None, None))

    assert seen == [(("127.0.0.1", 1), (TAILNET_IP, 0))]


def test_a_forged_header_on_a_websocket_from_a_peer_that_is_not_trusted_is_not_applied():
    """R5-e: the WebSocket origin gate and the scope decisions read
    websocket.client, so a LAN peer must not choose it with X-Forwarded-For."""
    import asyncio

    from jacked.api.security import SOCKET_PEER_KEY, SocketPeerMiddleware

    seen = []

    async def inner(scope, receive, send):
        seen.append((scope.get(SOCKET_PEER_KEY), scope.get("client")))

    scope = {"type": "websocket", "client": (LAN_PEER, 1), "headers": [(b"x-forwarded-for", TAILNET_IP.encode())]}
    asyncio.run(SocketPeerMiddleware(inner)(scope, None, None))

    assert seen == [((LAN_PEER, 1), (LAN_PEER, 1))]


# --- The real server ---------------------------------------------------------------

uvicorn = pytest.importorskip("uvicorn")


def _put(port, forwarded_for):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/claude-settings/raw",
        data=b"{}",
        method="PUT",
        headers={"Content-Type": "application/json", "X-Forwarded-For": forwarded_for, "Host": f"127.0.0.1:{port}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def test_a_real_server_keeps_the_loopback_peer_and_rewrites_once(_isolate_home, caplog, tailscale_serve_config):  # noqa: F811
    """SERVER_SETTINGS on a real uvicorn: the app sees the socket peer
    127.0.0.1 (no uvicorn rewrite), and its own step rewrites the client once."""
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    sock, port = _bind_ephemeral_loopback()
    server = uvicorn.Server(uvicorn.Config("jacked.api.main:app", log_level="warning", **SERVER_SETTINGS))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and not getattr(server, "started", False):
            time.sleep(0.1)
        assert getattr(server, "started", False), "uvicorn did not start"

        tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
        assert _put(port, CHOSEN) == 403
        tailscale_serve_config({})
        assert _put(port, TAILNET_IP) == 403
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=5)
        sock.close()

    denied = _denied(caplog)
    assert len(denied) == 2, denied
    assert "for client relayed:" in denied[0] and CHOSEN not in denied[0]
    assert f"for client {TAILNET_IP}:" in denied[1]
