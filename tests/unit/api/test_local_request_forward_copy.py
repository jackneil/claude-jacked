"""The refusal copy and the audit lines under a raw TCP forward of tailscale serve.

One copy for a raw_tcp_forward denial at every route, the address test
that fails closed, and audit lines that never name a value that a relayed
client chose. Moved from test_local_request.py.
"""

from __future__ import annotations

import ast
import logging

import pytest

from tests.unit.api.test_local_request import (
    HOOK,
    LOCAL,
    PACKAGE,
    TAILNET_IP,
    _client,
    _remote_access,
    db,  # noqa: F401 - fixture
    settings_writes,  # noqa: F401 - fixture
)
from tests.unit.api.test_local_request_forward import RAW_TCP_FORWARDS


# --- Review M2: one copy for a raw_tcp_forward denial, at every route --------


def _denial_tables_and_lookups():
    tables, lookups = [], []
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE.parent).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                keys = {key.id for key in node.value.keys if isinstance(key, ast.Name)}
                if "REASON_REMOTE_ACCESS_OFF" in keys:
                    tables.append((relative, node.lineno, keys))
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id.endswith("DENIED_MESSAGES")
            ):
                lookups.append(f"{relative}:{node.lineno}")
    return tables, lookups


def test_no_route_indexes_a_denial_table_directly():
    """A raw_tcp_forward denial has no entry in these tables: a direct
    lookup would raise. denied_response and denial_message add its copy."""
    tables, lookups = _denial_tables_and_lookups()

    assert len(tables) >= 6
    assert lookups == [], "use mutation_gate.denial_message(reason, table): " + ", ".join(lookups)
    for relative, line, keys in tables:
        assert {"REASON_REMOTE_ACCESS_OFF", "REASON_OUTSIDE_SCOPE"} <= keys, (relative, line)


def test_under_a_forward_by_name_a_client_at_any_address_of_this_machine_is_relayed(
    db, settings_writes, tailscale_serve_config, monkeypatch  # noqa: F811
):
    """Ruling V2: a name is not resolved, so jacked cannot list the address a
    relayed connection comes from. tailscaled dials from this machine, so a
    client at any address of this machine is relayed (a bind test)."""
    from jacked.service import serve_config

    lan = "192.0.2.44"
    tailscale_serve_config({"TCP": {"443": {"TCPForward": "studio.tailnet-example.ts.net:8321"}}})
    monkeypatch.setattr(serve_config, "is_own_address", lambda ip: ip == lan)
    _remote_access(db, True, "all")

    relayed = _client((lan, 50000), {}).put("/api/claude-settings/raw", json=HOOK)
    direct = _client((TAILNET_IP, 50000), {}).put("/api/claude-settings/raw", json=HOOK)

    assert relayed.status_code == 403, relayed.text
    assert relayed.json()["error"]["code"] == "RAW_TCP_FORWARD"
    assert direct.status_code == 200, direct.text
    assert len(settings_writes) == 1


# --- Fix round 2: the address test fails closed (S-F2, L-F9) and the fixture ---
# --- never reads the host's own interfaces (L-F8) --------------------------------


def test_the_serve_config_fixture_never_reads_the_host_interfaces(tailscale_serve_config, monkeypatch):
    """L-F8: under the fixture, the address test is a loopback-only fake,
    whatever addresses this host has. A socket that binds any address (a
    host whose own address is the example one) must not change the answer."""
    from jacked.service import serve_config, serve_forward

    tailscale_serve_config({})
    _patch_sockets(monkeypatch, _AnyAddressSocket)

    assert serve_forward.is_this_machine(TAILNET_IP) is False
    assert serve_forward.is_this_machine("127.0.0.1") is True
    assert serve_config.target_reach(f"{TAILNET_IP}:8321", serve_config.LocalAddresses(any_address=True)) is None


def _patch_sockets(monkeypatch, fake):
    """Replace the socket module that serve_config sees, never the process-wide one."""
    import socket
    from types import SimpleNamespace

    from jacked.service import serve_config

    names = ("AF_INET", "AF_INET6", "SOCK_STREAM", "SOCK_DGRAM")
    monkeypatch.setattr(serve_config, "socket", SimpleNamespace(socket=fake, **{n: getattr(socket, n) for n in names}))


class _AnyAddressSocket:
    def __init__(self, *args):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def bind(self, address):
        pass


def test_a_bind_error_under_a_forward_refuses_a_client_at_a_lan_address(
    db, settings_writes, tailscale_serve_config, monkeypatch  # noqa: F811
):
    """S-F2: the plan is on 0.0.0.0 and a forward names a host. A bind that
    fails with EADDRINUSE (the ephemeral ports are used up) does not prove
    that the client address is foreign, so the request is refused."""
    import errno

    from jacked.service import serve_config

    tailscale_serve_config({"TCP": {"443": {"TCPForward": "studio.tailnet-example.ts.net:8321"}}})
    monkeypatch.setattr(serve_config, "is_own_address", _REAL_IS_OWN_ADDRESS)

    class _BusySocket(_AnyAddressSocket):
        def bind(self, address):
            raise OSError(errno.EADDRINUSE, "Address already in use")

    _patch_sockets(monkeypatch, _BusySocket)
    _remote_access(db, True, "all")

    response = _client(("192.0.2.44", 50000), {}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "RAW_TCP_FORWARD"
    assert settings_writes == []


def _real_is_own_address():
    from jacked.service import serve_config

    return serve_config.is_own_address


_REAL_IS_OWN_ADDRESS = _real_is_own_address()


# --- Fix round 2: the refusal copy is true in every state (L-F3), and the ------
# --- status says whether the viewer came through this machine (L-F6) ----------


def _switch_hint_for_a_forward() -> str:
    import re

    source = (PACKAGE / "data" / "web" / "js" / "components" / "account-switch-hint.js").read_text(encoding="utf-8")
    return re.search(r'raw_tcp_forward: "([^"]*)"', source).group(1)


def test_no_refusal_copy_offers_http_mode_as_an_alternative():
    """HTTP mode does not lift the lock: only removing the TCPForward does. The
    copy also must not say "sends raw TCP", which is false while tailscaled is down."""
    from jacked.api.remote_access import RAW_TCP_FORWARD_MESSAGE
    from jacked.api.routes.settings_remote import _TCP_FORWARD_MESSAGE

    for text in (RAW_TCP_FORWARD_MESSAGE, _TCP_FORWARD_MESSAGE, _switch_hint_for_a_forward()):
        assert "or use HTTP mode" not in text
        assert "Then, to keep remote access, use HTTP mode." in text
        assert "sends raw TCP" not in text
        assert "—" not in text


def test_the_status_says_whether_the_viewer_came_through_this_machine(db, tailscale_serve_config):  # noqa: F811
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    body = {"enabled": False, "scope": "tailscale"}

    relayed = _client(*LOCAL).get("/api/settings/remote-access").json()
    direct = _client((TAILNET_IP, 50000), {}).get("/api/settings/remote-access").json()
    refused = _client(*LOCAL).put("/api/settings/remote-access", json=body)

    assert relayed["raw_tcp_forward_relayed"] is True
    assert direct["raw_tcp_forward"] is True and direct["raw_tcp_forward_relayed"] is False
    assert refused.status_code == 403
    assert refused.json()["raw_tcp_forward_relayed"] is True


def test_with_no_forward_the_status_is_never_relayed(db):  # noqa: F811
    client = _client(*LOCAL)

    assert client.get("/api/settings/remote-access").json()["raw_tcp_forward_relayed"] is False
    saved = client.put("/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"})
    assert saved.status_code == 200 and saved.json()["raw_tcp_forward_relayed"] is False


# --- L-F11: under a raw TCP forward, the audit line never names a value that -----
# --- the relayed client chose -------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "logger_name"),
    [("put", "/api/claude-settings/raw", "jacked.api.mutation_gate"), ("get", "/api/admin/debug/tasks", None)],
    ids=["write gate", "debug gate"],
)
def test_relayed_denials_with_chosen_forwarded_values_fold_into_one_line(
    db, settings_writes, caplog, tailscale_serve_config, method, path, logger_name  # noqa: F811
):
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, "all")
    caplog.set_level(logging.INFO)
    chosen = ["100.64.0.1", "100.64.0.2", "198.51.100.9"]

    for value in chosen:
        client = _client(("127.0.0.1", 50000), {"X-Forwarded-For": value})
        response = getattr(client, method)(path, **({"json": HOOK} if method == "put" else {}))
        assert response.status_code == 403, response.text

    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1, denied
    assert "for client relayed:" in denied[0]
    assert not any(value in denied[0] for value in chosen)
    assert settings_writes == []


def test_with_no_raw_forward_a_proxied_denial_still_names_its_client(db, caplog):  # noqa: F811
    """HTTP mode: tailscaled sets X-Forwarded-For itself, so the value stays."""
    _remote_access(db, False, "tailscale")
    caplog.set_level(logging.INFO)

    response = _client(("127.0.0.1", 50000), {"X-Forwarded-For": TAILNET_IP}).put(
        "/api/claude-settings/raw", json=HOOK
    )

    assert response.status_code == 403
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1 and f"for client {TAILNET_IP}:" in denied[0]
