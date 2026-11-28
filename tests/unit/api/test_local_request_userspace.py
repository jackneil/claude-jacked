"""Userspace-networking mode refuses every request that comes in through this machine (review V1).

The probe of the validator: tailscaled runs with ``--tun=userspace-networking``
and has no serve config. A tailnet device opens the dashboard, and the
netstack of tailscaled dials 127.0.0.1:8321 itself, so jacked sees a
127.0.0.1 peer with no forwarding header. At 2dcaf344 the debug loop pause
and the remote-access grant both answered 200. Now the lock refuses both,
as it refuses a request under a ``tailscale serve --tcp`` forward.
"""

from __future__ import annotations

import pytest
from starlette.requests import Request
from starlette.testclient import TestClient

from jacked.api import loop_switches, mutation_gate
from jacked.api.main import app
from jacked.api.remote_access import RAW_TCP_FORWARD, request_is_local, why_not_local
from tests.unit.api.test_local_request import _remote_access, db  # noqa: F401 - fixture

PEER = ("127.0.0.1", 50000)
SHAPES = {
    "curl": {},
    "browser": {"Origin": "http://127.0.0.1:8321", "Referer": "http://127.0.0.1:8321/", "Sec-Fetch-Site": "same-origin"},
}


@pytest.fixture(autouse=True)
def _no_pause_leaks():
    yield
    loop_switches.reset()


def _client(headers):
    return TestClient(app, client=PEER, headers=headers)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_userspace_mode_refuses_the_debug_writes_and_the_grant(db, tailscale_serve_config, shape):  # noqa: F811
    _remote_access(db, False)
    tailscale_serve_config({}, tun=False)
    client = _client(SHAPES[shape])

    pause = client.post("/api/admin/debug/loops/token_refresh/pause")
    grant = client.put("/api/settings/remote-access", json={"enabled": True, "scope": "all"})

    assert pause.status_code == 403
    assert grant.status_code == 403
    assert grant.json()["raw_tcp_forward_relayed"] is True
    assert db.get_setting("remote_access_enabled") == "false"


def test_userspace_mode_refuses_a_credential_mutation(db, tailscale_serve_config):  # noqa: F811
    _remote_access(db, True, "all")
    tailscale_serve_config({}, tun=False)
    conn = Request({
        "type": "http", "method": "POST", "path": "/api/auth/accounts/1/use", "app": app,
        "client": PEER, "headers": [(b"host", b"127.0.0.1:8321")],
    })

    assert why_not_local(conn) == RAW_TCP_FORWARD
    assert request_is_local(conn) is False
    allowed, reason, _host = mutation_gate.mutation_decision(conn)
    assert (allowed, reason) == (False, "raw_tcp_forward")


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_tun_device_keeps_the_host_browser_local(db, tailscale_serve_config, shape):  # noqa: F811
    _remote_access(db, False)
    tailscale_serve_config({}, tun=True)
    client = _client(SHAPES[shape])

    assert client.post("/api/admin/debug/loops/token_refresh/pause").status_code == 200
    assert client.put("/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"}).status_code == 200
