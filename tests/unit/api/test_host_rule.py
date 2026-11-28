"""The Host guard and the one local rule against DNS rebinding (review V2 of PR-2).

A device on the same LAN answers mDNS for ``evil.local`` (or LLMNR or NBNS
for a single-label name such as ``wpad``) with its own address, serves a
page on port 8321, then answers with 127.0.0.1. The page's same-origin
requests then reach jacked with ``Host: evil.local:8321``, a same-host
Origin and a loopback peer. At 2dcaf344 that request had full local
authority: the remote-access grant, the debug writes and every read.

Two rules close it:

- Local authority needs a loopback Host as well (``remote_access.why_not_local``):
  ``localhost``, a ``*.localhost`` name or a loopback IP literal.
- The Host guard (``security.host_header_allowed``) accepts ``.local`` and
  single-label names only while the dashboard listens beyond loopback,
  where remote access serves those names (MagicDNS short names, mDNS on a
  LAN). On a loopback-only dashboard no client can arrive by such a name,
  so the guard refuses it with 421.

``TABLE`` is the truth table: Host, whether the dashboard listens beyond
loopback, then the answer of a read, of a local-only write and of a debug
route, for a loopback peer with no forwarding header.
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from jacked.api import loop_switches
from jacked.api.main import app
from jacked.api.remote_access import request_is_local
from jacked.api.security import host_header_allowed
from tests.unit.api.test_local_request import _remote_access, db  # noqa: F401 - fixture

PEER = ("127.0.0.1", 50000)
LOCAL, NOT_LOCAL, REFUSED = "local", "not local", "421"

TABLE = [
    # (Host, listens beyond loopback, expected)
    ("127.0.0.1:8321", False, LOCAL),
    ("localhost:8321", False, LOCAL),
    ("LOCALHOST:8321", False, LOCAL),
    ("[::1]:8321", False, LOCAL),
    ("127.0.0.2:8321", False, LOCAL),
    ("app.localhost:8321", False, LOCAL),
    ("evil.local:8321", False, REFUSED),
    ("evil.local.:8321", False, REFUSED),
    ("wpad:8321", False, REFUSED),
    ("studio", False, REFUSED),
    ("evil.example.com:8321", False, REFUSED),
    ("studio.tailnet-example.ts.net", False, NOT_LOCAL),
    ("100.64.12.7:8321", False, NOT_LOCAL),
    ("192.168.1.50:8321", False, NOT_LOCAL),
    ("evil.local:8321", True, NOT_LOCAL),
    ("wpad:8321", True, NOT_LOCAL),
    ("studio:8321", True, NOT_LOCAL),
    ("localhost:8321", True, LOCAL),
    ("evil.example.com:8321", True, REFUSED),
]


@pytest.fixture
def listens(monkeypatch):
    from jacked.service import bind

    monkeypatch.setattr(bind, "_active_plan", None)

    def set_network(network: bool) -> None:
        if network:
            monkeypatch.setenv("JACKED_HOST", "0.0.0.0")
        else:
            monkeypatch.delenv("JACKED_HOST", raising=False)

    return set_network


@pytest.fixture(autouse=True)
def _no_pause_leaks():
    yield
    loop_switches.reset()


@pytest.mark.parametrize(("host", "network", "expected"), TABLE, ids=[f"{h}|{'network' if n else 'loopback'}" for h, n, _ in TABLE])
def test_the_truth_table_of_the_host_rule(db, listens, host, network, expected):  # noqa: F811
    _remote_access(db, False)
    listens(network)
    client = TestClient(app, base_url=f"http://{host}", client=PEER)
    origin = {"Origin": f"http://{host}"}

    read = client.get("/api/version")
    grant = client.put("/api/settings/remote-access", json={"enabled": True, "scope": "all"}, headers=origin)
    debug = client.post("/api/admin/debug/loops/token_refresh/pause", headers=origin)

    if expected == REFUSED:
        assert (read.status_code, grant.status_code, debug.status_code) == (421, 421, 421)
    elif expected == NOT_LOCAL:
        assert read.status_code == 200
        assert (grant.status_code, debug.status_code) == (403, 403)
        assert db.get_setting("remote_access_enabled") == "false"
    else:
        assert (read.status_code, grant.status_code, debug.status_code) == (200, 200, 200)


@pytest.mark.parametrize(
    ("host", "local"),
    [("127.0.0.1:8321", True), ("localhost", True), ("evil.local:8321", False), ("wpad", False), (None, False)],
)
def test_the_local_rule_reads_the_host_header(host, local):
    from types import SimpleNamespace as Conn

    headers = {"host": host} if host is not None else {}
    conn = Conn(client=Conn(host="127.0.0.1"), headers=headers)
    assert request_is_local(conn, raw_tcp_forward=lambda: False) is local


@pytest.mark.parametrize("host", ["studio", "studio:8321", "mymac.local", "box.local.", "studio."])
def test_network_names_are_allowed_only_while_the_dashboard_listens_beyond_loopback(host):
    assert host_header_allowed(host, network_names=True) is True
    assert host_header_allowed(host, network_names=False) is False
