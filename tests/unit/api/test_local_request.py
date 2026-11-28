"""Every authorization site asks one question: is this request local?

``jacked.api.remote_access.request_is_local`` answers it from the
connection: no forwarding header, and a client host that is a loopback IP
address. These tests walk each site through the proxy-header step of the app
(``jacked.api.security.SocketPeerMiddleware``), the path of the real server,
with the same trusted proxy (``jacked.api.serving.PROXY_TRUSTED_HOSTS``).

The sites and their probes:

- the app-wide write gate and its audit (``mutation_gate.mutation_decision``):
  here;
- the remote-access grant (``settings_remote._is_loopback_client``): here;
- the OAuth manual mode and activation (``auth._manual_oauth``): here;
- the account switch, its rate limit and its attribution (``auth.use_account``):
  ``tests/unit/test_use_account.py``;
- the debug routes (``routes.debug.require_loopback_client``):
  ``tests/unit/test_debug_routes_loopback.py``.

A raw TCP forward of ``tailscale serve`` (``jacked.service.serve_forward``)
makes every request not local, at each site: here, and in the two files
above.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from jacked.api.main import app
from jacked.api.routes import auth as routes_auth
from jacked.web import oauth as oauth_mod
from jacked.web.database import Database

PACKAGE = Path(__file__).resolve().parents[3] / "jacked"
TAILNET_IP = "100.64.47.72"

# Each way a request that is not local can reach the service. All refused.
NOT_LOCAL = {
    "tailnet peer": ((TAILNET_IP, 50000), {}),
    "relayed 127.0.0.1": (("127.0.0.1", 50000), {"X-Forwarded-For": "127.0.0.1"}),
    "relayed ::1": (("127.0.0.1", 50000), {"X-Forwarded-For": "::1"}),
    "relayed localhost": (("127.0.0.1", 50000), {"X-Forwarded-For": "localhost"}),
    "relayed 127.0.0.2": (("127.0.0.1", 50000), {"X-Forwarded-For": "127.0.0.2"}),
    "Forwarded header": (("127.0.0.1", 50000), {"Forwarded": "for=127.0.0.1"}),
    # tailscale serve sets X-Forwarded-Host on every proxied request, and
    # X-Forwarded-For only when it has its serve context (serve.go,
    # addProxyForwardedHeaders). Either header alone is enough to refuse.
    "X-Forwarded-Host only": (("127.0.0.1", 50000), {"X-Forwarded-Host": "studio.tailnet-example.ts.net"}),
    "X-Forwarded-Proto only": (("127.0.0.1", 50000), {"X-Forwarded-Proto": "https"}),
    # Review L2: a proxy that sets only Via or X-Real-IP is a proxy too.
    "Via only": (("127.0.0.1", 50000), {"Via": "1.1 tinyproxy (tinyproxy/1.11.1)"}),
    "X-Real-IP only": (("127.0.0.1", 50000), {"X-Real-IP": "127.0.0.1"}),
}
LOCAL = (("127.0.0.1", 50000), {})


def _client(peer, headers) -> TestClient:
    """A client whose socket peer is ``peer``. The app runs the proxy-header step itself."""
    return TestClient(app, client=peer, headers=headers)


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "jacked.db"))
    sentinel = object()
    previous = getattr(app.state, "db", sentinel)
    app.state.db = database
    yield database
    if previous is sentinel:
        app.state._state.pop("db", None)
    else:
        app.state.db = previous
    database.close()


def _remote_access(db, enabled, scope="tailscale"):
    db.set_setting("remote_access_enabled", "true" if enabled else "false")
    db.set_setting("remote_access_scope", scope)


# --- The TestClient default (tests/conftest.py) --------------------------------


def test_a_test_client_with_no_client_connects_as_127_0_0_1():
    """tests/conftest.py: Starlette's default host is the name "testclient"."""
    seen = []

    async def _app(scope, receive, send):
        seen.append(scope["client"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    TestClient(_app).get("/")
    TestClient(_app, client=(TAILNET_IP, 7)).get("/")
    TestClient(_app, client=("testclient", 9)).get("/")

    assert [tuple(c) for c in seen] == [
        ("127.0.0.1", 50000),
        (TAILNET_IP, 7),
        ("testclient", 9),
    ]


def test_a_test_client_never_changes_the_headers_dict_that_it_gets():
    """tests/conftest.py: Starlette adds its own headers to the dict in place."""

    async def _app(scope, receive, send):
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": 1000})
            return
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    shared = {"X-A": "1"}
    client = TestClient(_app, headers=shared)
    client.get("/")
    with client.websocket_connect("/ws", headers=shared):
        pass
    positional = {"X-B": "2"}
    TestClient(_app, "http://testserver", True, "", "asyncio", None, None, positional)

    assert shared == {"X-A": "1"}
    assert positional == {"X-B": "2"}


# --- The write gate and its audit (mutation_gate) ----------------------------

HOOK = {
    "content": {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "id"}]}]}},
    "confirm_overwrite": True,
}


@pytest.fixture
def settings_writes(monkeypatch):
    from jacked.api.routes import features

    calls = []
    monkeypatch.setattr(features, "_write_settings_json", lambda data: calls.append(data))
    return calls


@pytest.mark.parametrize("variant", sorted(NOT_LOCAL))
def test_the_write_gate_refuses_each_request_that_is_not_local(
    db, settings_writes, caplog, variant
):
    _remote_access(db, False)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*NOT_LOCAL[variant]).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    # Review L12: a loopback client behind a proxy gets the copy of a direct
    # connection on the host, not "turn on remote access".
    peer_is_remote = variant in ("tailnet peer", "relayed localhost")
    assert response.json()["error"]["code"] == ("REMOTE_ACCESS_OFF" if peer_is_remote else "NOT_DIRECT")
    assert settings_writes == []
    # The audit treats it as remote, so the refusal is on the record. A
    # request that came through a proxy says so, with the header names only.
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1
    headers = NOT_LOCAL[variant][1]
    for name in headers:
        assert name.lower() in denied[0]
    if not headers:
        assert "forwarded" not in denied[0]


SERVE_ONLY = (("127.0.0.1", 50000), {"X-Forwarded-Host": "studio.tailnet-example.ts.net"})


def test_a_serve_only_write_is_not_direct(db, settings_writes, caplog):
    """Remote access on, scope tailscale: the request is remote, and its
    client 127.0.0.1 is not a tailnet address. jacked cannot see the client
    behind the proxy, so the copy is not_direct (review L12), never "widen
    the scope", and nothing is written."""
    _remote_access(db, True, "tailscale")
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*SERVE_ONLY).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "NOT_DIRECT"
    assert settings_writes == []
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1
    assert "for client 127.0.0.1: not_direct" in denied[0]
    assert "forwarded: x-forwarded-host" in denied[0]


def test_a_serve_only_write_under_scope_all_is_allowed_as_remote(db, settings_writes, caplog):
    """Scope all allows every address, so the write goes through, and the
    audit records it as a remote action by 127.0.0.1."""
    _remote_access(db, True, "all")
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*SERVE_ONLY).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    allowed = [r.getMessage() for r in caplog.records if "ALLOWED" in r.getMessage()]
    assert allowed == [
        "Remote credential mutation ALLOWED (PUT /api/claude-settings/raw) for client "
        "127.0.0.1 (remote access on, scope=all)"
    ]


def test_the_write_gate_allows_a_plain_local_request(db, settings_writes, caplog):
    _remote_access(db, False)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*LOCAL).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    assert not [r for r in caplog.records if "credential mutation" in r.getMessage()]


# --- The remote-access grant (settings_remote) -------------------------------


@pytest.mark.parametrize("variant", sorted(NOT_LOCAL))
def test_the_remote_access_grant_refuses_each_request_that_is_not_local(db, variant):
    # Remote access is on for the whole tailnet: the grant stays local only.
    _remote_access(db, True, "all")
    client = _client(*NOT_LOCAL[variant])

    assert client.get("/api/settings/remote-access").json()["editable"] is False
    response = client.put(
        "/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"}
    )

    assert response.status_code == 403, response.text
    assert db.get_setting("remote_access_enabled") == "true"
    assert db.get_setting("remote_access_scope") == "all"


def test_the_remote_access_grant_allows_a_plain_local_request(db):
    _remote_access(db, True, "all")
    client = _client(*LOCAL)

    assert client.get("/api/settings/remote-access").json()["editable"] is True
    response = client.put(
        "/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"}
    )

    assert response.status_code == 200, response.text
    assert db.get_setting("remote_access_enabled") == "false"


# --- OAuth manual mode and activation (auth._manual_oauth) -------------------


@pytest.fixture
def started_flows(monkeypatch):
    created = []

    class _StubFlow:
        def __init__(self, db, purpose="primary", target_account_id=None, manual=False,
                     allow_credential_activation=True):
            self.manual = manual
            self.allow_credential_activation = allow_credential_activation
            created.append(self)

        async def start(self):
            return {"flow_id": "stub", "auth_url": "https://example.invalid/", "mode": "manual" if self.manual else "browser"}

    monkeypatch.setattr(routes_auth, "OAuthFlow", _StubFlow)
    monkeypatch.setattr(oauth_mod, "OAuthFlow", _StubFlow)
    return created


@pytest.mark.parametrize("variant", sorted(NOT_LOCAL))
def test_an_oauth_flow_that_is_not_local_is_manual_with_no_activation(
    db, started_flows, variant
):
    _remote_access(db, False)

    response = _client(*NOT_LOCAL[variant]).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "manual"
    assert started_flows[0].manual is True
    assert started_flows[0].allow_credential_activation is False


def test_a_plain_local_oauth_flow_uses_the_browser_and_may_activate(db, started_flows):
    _remote_access(db, False)

    response = _client(*LOCAL).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "browser"
    assert started_flows[0].manual is False
    assert started_flows[0].allow_credential_activation is True
