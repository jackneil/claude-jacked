"""Every /api/admin/debug route answers loopback clients only.

With remote access on, ``tailscale serve`` proxies the dashboard from
127.0.0.1 and puts the tailnet address of its client in X-Forwarded-For.
uvicorn trusts that header from 127.0.0.1 only (``jacked.api.serving``).
These tests wrap the service app in the same ProxyHeadersMiddleware, so a
request walks the same path as on the real server.
"""

from __future__ import annotations

import logging
import tracemalloc

import pytest
from fastapi.routing import APIRoute
from starlette.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from jacked.api import loop_switches, memory_report
from jacked.api.routes.debug import LOOPBACK_ONLY_TEXT, require_loopback_client
from jacked.api.serving import SERVER_SETTINGS

DEBUG_PREFIX = "/api/admin/debug"
TAILNET_CLIENT = "100.101.102.103"
LOOPBACK_PEER = ("127.0.0.1", 50000)


class _RemoteAccessOn:
    """A settings DB with remote access on for the whole tailnet."""

    def get_settings(self, keys):
        values = {"remote_access_enabled": "true", "remote_access_scope": "tailscale"}
        return {key: values.get(key) for key in keys}


@pytest.fixture
def service_app():
    """The service app with remote access on. No lifespan runs."""
    from jacked.api.main import app

    sentinel = object()
    previous = getattr(app.state, "db", sentinel)
    was_tracing = tracemalloc.is_tracing()
    app.state.db = _RemoteAccessOn()
    try:
        yield app
    finally:
        if previous is sentinel:
            app.state._state.pop("db", None)
        else:
            app.state.db = previous
        if not was_tracing:
            memory_report.stop_trace()
        loop_switches.reset()


def _behind_the_proxy(app, peer):
    """A client whose socket peer is ``peer``, through uvicorn's proxy step."""
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=SERVER_SETTINGS["forwarded_allow_ips"])
    return TestClient(proxied, client=peer)


# One request for each kind of debug route: a read, the memory report, and
# two writes that the app-wide write gate allows for an in-scope tailnet
# client when remote access is on.
DEBUG_REQUESTS = [
    ("GET", f"{DEBUG_PREFIX}/tasks"),
    ("GET", f"{DEBUG_PREFIX}/memory"),
    ("POST", f"{DEBUG_PREFIX}/memory/trace"),
    ("POST", f"{DEBUG_PREFIX}/loops/token_refresh/pause"),
]


def _gate_calls(dependant) -> list:
    calls = []
    for sub in dependant.dependencies:
        calls.append(sub.call)
        calls.extend(_gate_calls(sub))
    return calls


def test_every_debug_route_is_behind_the_loopback_dependency():
    from jacked.api.main import app

    debug_routes = [
        route for route in app.routes if getattr(route, "path", "").startswith(DEBUG_PREFIX)
    ]
    found = set()
    for route in debug_routes:
        assert isinstance(route, APIRoute), f"{route.path} is not an API route"
        assert require_loopback_client in _gate_calls(route.dependant), (
            f"{sorted(route.methods)} {route.path} does not run require_loopback_client"
        )
        found.update((method, route.path) for method in route.methods)
    assert {
        ("GET", f"{DEBUG_PREFIX}/identity-watcher"),
        ("GET", f"{DEBUG_PREFIX}/tasks"),
        ("GET", f"{DEBUG_PREFIX}/memory"),
        ("POST", f"{DEBUG_PREFIX}/memory/trace"),
        ("DELETE", f"{DEBUG_PREFIX}/memory/trace"),
        ("POST", f"{DEBUG_PREFIX}/loops/{{name}}/pause"),
        ("POST", f"{DEBUG_PREFIX}/loops/{{name}}/resume"),
    } <= found


@pytest.mark.parametrize(("method", "path"), DEBUG_REQUESTS)
def test_a_tailnet_client_through_the_proxy_gets_403(service_app, method, path):
    client = _behind_the_proxy(service_app, LOOPBACK_PEER)

    response = client.request(method, path, headers={"X-Forwarded-For": TAILNET_CLIENT})

    assert response.status_code == 403
    assert response.json() == {"detail": LOOPBACK_ONLY_TEXT}
    assert response.headers["cache-control"] == "no-store"
    # The refused writes changed nothing.
    assert not tracemalloc.is_tracing()
    assert loop_switches.paused() == []


@pytest.mark.parametrize(("method", "path"), DEBUG_REQUESTS)
def test_a_loopback_peer_with_no_forwarded_header_gets_200(service_app, method, path):
    client = _behind_the_proxy(service_app, LOOPBACK_PEER)

    response = client.request(method, path)

    assert response.status_code == 200, response.text


@pytest.mark.parametrize("forwarded", ["localhost", "127.0.0.1", "::1"])
def test_a_forwarded_localhost_from_a_remote_peer_is_not_trusted(service_app, forwarded):
    # A tailnet peer that reaches the bound port directly: uvicorn does not
    # trust its X-Forwarded-For, so the client stays the tailnet address.
    direct = _behind_the_proxy(service_app, (TAILNET_CLIENT, 50000))
    response = direct.get(f"{DEBUG_PREFIX}/tasks", headers={"X-Forwarded-For": forwarded})
    assert response.status_code == 403

    # The tailnet client sends its own X-Forwarded-For through the trusted
    # proxy, which adds the real address. The real address is the client.
    proxied = _behind_the_proxy(service_app, LOOPBACK_PEER)
    response = proxied.get(
        f"{DEBUG_PREFIX}/tasks", headers={"X-Forwarded-For": f"{forwarded}, {TAILNET_CLIENT}"}
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "header",
    [
        {"X-Forwarded-For": "::1"},
        {"X-Forwarded-For": "127.0.0.2"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"Forwarded": "for=127.0.0.1"},
        # tailscale serve: X-Forwarded-Host on every request, X-Forwarded-For
        # only with its serve context (serve.go, addProxyForwardedHeaders).
        {"X-Forwarded-Host": "studio.tailnet-example.ts.net"},
        {"X-Forwarded-Proto": "https"},
    ],
)
def test_a_loopback_address_relayed_by_the_proxy_is_refused(service_app, header):
    """uvicorn makes the relayed value the client, and here it is loopback.

    A proxy on this host can forward the value that its own client sent,
    so a request that came through a proxy is refused by its header alone.
    """
    proxied = _behind_the_proxy(service_app, LOOPBACK_PEER)

    response = proxied.get(f"{DEBUG_PREFIX}/tasks", headers=header)

    assert response.status_code == 403
    assert response.json() == {"detail": LOOPBACK_ONLY_TEXT}


def test_a_name_relayed_by_the_trusted_proxy_is_not_loopback(service_app):
    """uvicorn copies a forwarded name into request.client as it is.

    The gate accepts only a loopback address, so the name ``localhost`` (or
    the TestClient name ``testclient``) does not pass, from any peer.
    """
    proxied = _behind_the_proxy(service_app, LOOPBACK_PEER)
    for name in ("localhost", "testclient"):
        response = proxied.get(f"{DEBUG_PREFIX}/tasks", headers={"X-Forwarded-For": name})
        assert response.status_code == 403, name

    # Starlette's own default host. tests/conftest.py changes the default to
    # 127.0.0.1, so this test names "testclient" on purpose.
    named_client = TestClient(service_app, client=("testclient", 50000))
    assert named_client.get(f"{DEBUG_PREFIX}/tasks").status_code == 403


# --- The audit line of a refused debug request -------------------------------

DEBUG_WRITES = [
    ("POST", f"{DEBUG_PREFIX}/memory/trace"),
    ("DELETE", f"{DEBUG_PREFIX}/memory/trace"),
    ("POST", f"{DEBUG_PREFIX}/loops/token_refresh/pause"),
    ("POST", f"{DEBUG_PREFIX}/loops/token_refresh/resume"),
]


def _audit_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "jacked.api.mutation_gate"]


@pytest.mark.parametrize(("method", "path"), [*DEBUG_WRITES, ("GET", f"{DEBUG_PREFIX}/tasks")])
def test_a_refused_debug_request_is_audited_as_denied_and_never_as_allowed(
    service_app, caplog, method, path
):
    """Remote access is on and the tailnet client is in scope, so the app-wide
    write gate would allow it. The debug gate refuses it, and the audit says
    so: one DENIED line that names why, and no ALLOWED line."""
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    client = _behind_the_proxy(service_app, LOOPBACK_PEER)

    response = client.request(
        method, path, headers={"X-Forwarded-For": f"localhost, {TAILNET_CLIENT}"}
    )

    assert response.status_code == 403
    lines = _audit_lines(caplog)
    assert [line for line in lines if "ALLOWED" in line] == []
    denied = [line for line in lines if "DENIED" in line]
    assert len(denied) == 1, lines
    assert f"({method} " in denied[0]
    assert f"for client {TAILNET_CLIENT}: forwarded" in denied[0]
    assert "x-forwarded-for" in denied[0]
    # Values-free: the header value that the client wrote is not in the line.
    assert "localhost" not in denied[0]


@pytest.mark.parametrize("header", ["X-Forwarded-Host", "X-Forwarded-Proto"])
def test_a_tailscale_serve_header_alone_is_audited_by_name(service_app, caplog, header):
    """tailscale serve sets X-Forwarded-Host on every proxied request and
    X-Forwarded-For only with its serve context (serve.go,
    addProxyForwardedHeaders): the header alone refuses, and the line says so."""
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    proxied = _behind_the_proxy(service_app, LOOPBACK_PEER)

    response = proxied.post(
        f"{DEBUG_PREFIX}/loops/token_refresh/pause", headers={header: "https"}
    )

    assert response.status_code == 403
    assert loop_switches.paused() == []
    denied = [line for line in _audit_lines(caplog) if "DENIED" in line]
    assert len(denied) == 1
    assert f"for client 127.0.0.1: forwarded (forwarded: {header.lower()})" in denied[0]


def test_a_direct_remote_peer_is_audited_as_not_loopback(service_app, caplog):
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    direct = _behind_the_proxy(service_app, (TAILNET_CLIENT, 50000))

    assert direct.get(f"{DEBUG_PREFIX}/tasks").status_code == 403

    denied = [line for line in _audit_lines(caplog) if "DENIED" in line]
    assert len(denied) == 1
    assert f"for client {TAILNET_CLIENT}: not_loopback" in denied[0]


def test_a_local_debug_request_writes_no_audit_line(service_app, caplog):
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    local = _behind_the_proxy(service_app, LOOPBACK_PEER)

    for method, path in DEBUG_WRITES:
        assert local.request(method, path).status_code == 200, (method, path)

    assert _audit_lines(caplog) == []


# --- A raw TCP forward of tailscale serve --------------------------------------

RAW_TCP_FORWARD = {"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}}}


@pytest.mark.parametrize(("method", "path"), DEBUG_REQUESTS)
def test_a_raw_tcp_forward_refuses_every_debug_route(
    service_app, caplog, tailscale_serve_config, method, path
):
    """`tailscale serve --tcp=8321` relays raw TCP with no header: a tailnet
    device connects as a plain 127.0.0.1 peer. The gate refuses it, and the
    audit line says why."""
    tailscale_serve_config(RAW_TCP_FORWARD)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    client = _behind_the_proxy(service_app, LOOPBACK_PEER)

    response = client.request(method, path)

    assert response.status_code == 403
    assert response.json() == {"detail": LOOPBACK_ONLY_TEXT}
    assert not tracemalloc.is_tracing()
    assert loop_switches.paused() == []
    denied = [line for line in _audit_lines(caplog) if "DENIED" in line]
    assert len(denied) == 1
    assert (
        "for client 127.0.0.1: raw_tcp_forward (raw tcp forward from tailscale serve)"
        in denied[0]
    )
