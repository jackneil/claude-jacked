"""The account switch and the one local-request rule (``remote_access.request_is_local``).

A relayed loopback value, a raw TCP forward of tailscale serve and the
rate limit of a switch that is not local. Moved from test_use_account.py.
"""

import logging
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from jacked.credentials.models import (
    CredentialIdentity,
)
from jacked.credentials.resolver import ResolverObservation, ResolverState
from tests.unit.test_use_account import (
    TAILNET_IP,
    _PAGE_SESSION_HEADERS,
    _proxied_client,
    _scoped_client,
    _set_remote_access,
    _switch_headers,
    app,  # noqa: F401 - fixture
    db,  # noqa: F401 - fixture
)


@pytest.mark.parametrize("forwarded", ["127.0.0.1", "::1", "localhost", "127.0.0.2"])
def test_a_loopback_value_relayed_by_the_proxy_is_not_a_local_switch(app, db, forwarded):  # noqa: F811
    """uvicorn makes the relayed value the client. It is not proof that the
    client is on the host (remote_access.request_is_local), so the switch
    gets the remote rule: remote access is off, so it is refused."""
    _set_remote_access(db, False, "tailscale")

    resp = _proxied_client(app, "127.0.0.1", forwarded).post("/api/auth/accounts/1/use")

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "CREDENTIAL_MUTATION_LOCAL_ONLY"
    app.state.credential_switcher.assert_not_called()


def test_a_forwarded_header_is_not_a_local_switch(app, db):  # noqa: F811
    _set_remote_access(db, False, "tailscale")
    proxied = TestClient(
        app,
        client=("127.0.0.1", 1),
        headers={**_PAGE_SESSION_HEADERS, "Forwarded": "for=127.0.0.1"},
    )

    resp = proxied.post("/api/auth/accounts/1/use")

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "CREDENTIAL_MUTATION_LOCAL_ONLY"
    app.state.credential_switcher.assert_not_called()


@pytest.mark.parametrize(
    "header", [{"X-Forwarded-Host": "studio.tailnet-example.ts.net"}, {"X-Forwarded-Proto": "https"}]
)
def test_a_tailscale_serve_header_alone_is_not_a_local_switch(app, db, header, caplog):  # noqa: F811
    """tailscale serve sets X-Forwarded-Host on every proxied request, and
    X-Forwarded-For only with its serve context (serve.go,
    addProxyForwardedHeaders). With no X-Forwarded-For, uvicorn keeps the
    127.0.0.1 peer as the client, so the header alone must refuse, and the
    audit line names the header."""
    from jacked.api.security import SocketPeerMiddleware

    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    _set_remote_access(db, False, "tailscale")
    proxied = TestClient(
        SocketPeerMiddleware(app),
        client=("127.0.0.1", 1),
        headers={**_PAGE_SESSION_HEADERS, **header},
    )

    resp = proxied.post("/api/auth/accounts/1/use")

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "CREDENTIAL_MUTATION_LOCAL_ONLY"
    app.state.credential_switcher.assert_not_called()
    denied = [r.getMessage() for r in caplog.records if "DENIED (switch)" in r.getMessage()]
    assert len(denied) == 1
    (name,) = header
    assert f"forwarded: {name.lower()}" in denied[0]
    assert header[name] not in denied[0]


def _serve_only_client(app):  # noqa: F811
    """A 127.0.0.1 peer with only X-Forwarded-Host, through the proxy step."""
    from jacked.api.security import SocketPeerMiddleware

    return TestClient(
        SocketPeerMiddleware(app),
        client=("127.0.0.1", 1),
        headers={**_PAGE_SESSION_HEADERS, "X-Forwarded-Host": "studio.tailnet-example.ts.net"},
    )


def test_a_serve_only_switch_is_not_direct(app, db):  # noqa: F811
    """jacked cannot see the client behind the proxy: the copy is not_direct (review L12)."""
    from jacked.api.remote_access import NOT_DIRECT_MESSAGE

    _set_remote_access(db, True, "tailscale")

    resp = _serve_only_client(app).post("/api/auth/accounts/1/use")

    assert resp.status_code == 403
    error = resp.json()["error"]
    assert error["code"] == "CREDENTIAL_MUTATION_LOCAL_ONLY"
    assert error["message"] == NOT_DIRECT_MESSAGE.format(port=8321)
    app.state.credential_switcher.assert_not_called()


def test_a_serve_only_switch_under_scope_all_is_allowed_as_remote(app, db, caplog):  # noqa: F811
    """Scope all allows it, as a remote switch: the audit and the swap
    broadcast name 127.0.0.1."""
    _set_remote_access(db, True, "all")
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    broadcasts = []

    class _Registry:
        async def broadcast(self, event, payload):
            broadcasts.append((event, payload))

    app.state.ws_registry = _Registry()

    with (
        mock.patch("jacked.api.credential_helpers.reconcile_credentials_from_live_store"),
        mock.patch(
            "jacked.api.usage_monitor._read_active_account_id", return_value=None
        ),
        mock.patch("jacked.api.usage_monitor.note_external_swap"),
    ):
        resp = _serve_only_client(app).post("/api/auth/accounts/1/use")

    assert resp.status_code == 200
    allowed = [r.getMessage() for r in caplog.records if "ALLOWED (switch)" in r.getMessage()]
    assert allowed == [
        "Remote credential mutation ALLOWED (switch) for client 127.0.0.1 "
        "(remote access on, scope=all)"
    ]
    reasons = [p["reason"] for e, p in broadcasts if e == "auto_swap_triggered"]
    assert reasons and reasons[0].endswith(" from 127.0.0.1")


def test_a_relayed_loopback_switch_is_metered_and_attributed(app, db):  # noqa: F811
    """With the "all" scope a relayed client may switch, as a remote client:
    the rate limit meters it and the broadcast names its address."""
    _set_remote_access(db, True, "all")
    broadcasts = []

    class _Registry:
        async def broadcast(self, event, payload):
            broadcasts.append((event, payload))

    app.state.ws_registry = _Registry()
    relayed = _proxied_client(app, "127.0.0.1", "127.0.0.1")

    with (
        mock.patch("jacked.api.credential_helpers.reconcile_credentials_from_live_store"),
        mock.patch(
            "jacked.api.usage_monitor._read_active_account_id", return_value=None
        ),
        mock.patch("jacked.api.usage_monitor.note_external_swap"),
    ):
        codes = [
            relayed.post("/api/auth/accounts/1/use", headers=_switch_headers(i)).status_code
            for i in range(7)
        ]

    assert codes == [200] * 6 + [429]
    reasons = [p["reason"] for e, p in broadcasts if e == "auto_swap_triggered"]
    assert reasons and reasons[0].endswith(" from 127.0.0.1")



def test_a_raw_tcp_forward_refuses_a_plain_local_switch(app, db, caplog, tailscale_serve_config):  # noqa: F811
    """`tailscale serve --tcp=8321` relays raw TCP with no header, so a
    tailnet device connects as a plain 127.0.0.1 peer. The switch gets the
    remote rule: remote access is off, so it is refused."""
    tailscale_serve_config({"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}}})
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    _set_remote_access(db, False, "tailscale")

    resp = _scoped_client(app, "127.0.0.1").post("/api/auth/accounts/1/use")

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "CREDENTIAL_MUTATION_LOCAL_ONLY"
    app.state.credential_switcher.assert_not_called()
    denied = [r.getMessage() for r in caplog.records if "DENIED (switch)" in r.getMessage()]
    assert len(denied) == 1
    assert "raw tcp forward from tailscale serve" in denied[0]


_RAW_TCP_FORWARD = {"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}}}
_RELAYED = {"no header": {}, "tailnet X-Forwarded-For": {"X-Forwarded-For": TAILNET_IP}}


def _relayed_client(app, headers):  # noqa: F811
    """A 127.0.0.1 peer through the proxy step, as a raw TCP forward relays it."""
    from jacked.api.security import SocketPeerMiddleware

    return TestClient(
        SocketPeerMiddleware(app),
        client=("127.0.0.1", 1),
        headers={**_PAGE_SESSION_HEADERS, **headers},
    )


@pytest.mark.parametrize("relayed", sorted(_RELAYED))
@pytest.mark.parametrize("scope", ["tailscale", "all"])
def test_a_relayed_switch_under_a_forward_is_refused_whatever_the_scope(
    app, db, caplog, tailscale_serve_config, scope, relayed  # noqa: F811
):
    """Review I1: under a raw TCP forward, the relayed client chose its own
    X-Forwarded-For, and a plain relayed request comes from 127.0.0.1. Before
    the fix, scope tailscale allowed the tailnet value and scope all allowed
    both."""
    from jacked.api.remote_access import RAW_TCP_FORWARD_MESSAGE

    tailscale_serve_config(_RAW_TCP_FORWARD)
    _set_remote_access(db, True, scope)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    resp = _relayed_client(app, _RELAYED[relayed]).post("/api/auth/accounts/1/use")

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "CREDENTIAL_MUTATION_LOCAL_ONLY"
    assert resp.json()["error"]["message"] == RAW_TCP_FORWARD_MESSAGE
    app.state.credential_switcher.assert_not_called()
    denied = [r.getMessage() for r in caplog.records if "DENIED (switch)" in r.getMessage()]
    assert len(denied) == 1
    assert ": raw_tcp_forward" in denied[0]


@pytest.mark.parametrize("relayed", sorted(_RELAYED))
@pytest.mark.parametrize("scope", ["tailscale", "all"])
def test_with_no_serve_config_a_relayed_switch_keeps_todays_answer(app, db, scope, relayed):  # noqa: F811
    _set_remote_access(db, True, scope)
    with (
        mock.patch("jacked.api.credential_helpers.reconcile_credentials_from_live_store"),
        mock.patch("jacked.api.usage_monitor._read_active_account_id", return_value=None),
        mock.patch("jacked.api.usage_monitor.note_external_swap"),
    ):
        resp = _relayed_client(app, _RELAYED[relayed]).post("/api/auth/accounts/1/use")

    assert resp.status_code == 200, resp.text
    app.state.credential_switcher.assert_called_once()


@pytest.mark.parametrize("scope", ["tailscale", "all"])
def test_a_direct_tailnet_switch_under_a_forward_keeps_its_scope_answer(app, db, tailscale_serve_config, scope):  # noqa: F811
    tailscale_serve_config(_RAW_TCP_FORWARD)
    _set_remote_access(db, True, scope)
    with (
        mock.patch("jacked.api.credential_helpers.reconcile_credentials_from_live_store"),
        mock.patch("jacked.api.usage_monitor._read_active_account_id", return_value=None),
        mock.patch("jacked.api.usage_monitor.note_external_swap"),
    ):
        resp = _scoped_client(app, TAILNET_IP).post("/api/auth/accounts/1/use")

    assert resp.status_code == 200, resp.text


def test_the_active_credential_reason_is_raw_tcp_forward(app, db, tailscale_serve_config):  # noqa: F811
    """Review M2: the page words the forward, not "turn on remote access"."""
    tailscale_serve_config(_RAW_TCP_FORWARD)
    _set_remote_access(db, True, "all")
    app.state.credential_resolver = lambda: ResolverObservation(
        ResolverState.RESOLVED, CredentialIdentity(account_id=1), ("authority:ok",)
    )

    data = _relayed_client(app, {}).get("/api/auth/active-credential").json()

    assert data["allow_credential_activation"] is False
    assert data["credential_activation_reason"] == "raw_tcp_forward"
