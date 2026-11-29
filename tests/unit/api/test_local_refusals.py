"""Each refusal of a request that is not local: its audit line, its copy and its signals.

- V3 of the PR-2 review: a refused change of the remote-access setting
  writes the same values-free DENIED line as every other refusal, with the
  cause (the header names, the raw TCP forward or the Host rule).
- V7 / L6: under the raw TCP forward lock, the debug 403 names the lock and
  where its fix is, not "only on the host machine" to an operator on the host.
- L1: a page of another site in the browser on the host cannot send a debug
  request (the memory census with a no-cors GET): the gate refuses a request
  that the browser marks as cross-site or same-site, or that carries a
  foreign Origin.
- L2: a proxy that sets only Via, X-Real-IP or another common forwarding
  header is a proxy too.
"""

from __future__ import annotations

import logging

import pytest
from starlette.testclient import TestClient

from jacked.api import loop_switches, memory_report
from jacked.api.main import app
from jacked.api.routes import debug
from tests.unit.api.test_local_request import _remote_access, db  # noqa: F401 - fixture

PEER = ("127.0.0.1", 50000)
FORWARD = {"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}}}
GRANT = ("PUT", "/api/settings/remote-access")
RESTART = ("POST", "/api/settings/remote-access/restart")
CENSUS = "/api/admin/debug/memory?census=1"


@pytest.fixture(autouse=True)
def _clean():
    yield
    loop_switches.reset()
    memory_report.stop_trace()


def _denied(caplog):
    return [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]


def _send(client, method, path):
    body = {"enabled": True, "scope": "all"} if method == "PUT" else None
    return client.request(method, path, json=body)


# --- V3: the remote-access setting writes an audit line for each refusal ---------


@pytest.mark.parametrize(("method", "path"), [GRANT, RESTART], ids=["PUT", "restart"])
def test_a_forwarded_settings_change_is_refused_with_an_audit_line(db, caplog, method, path):  # noqa: F811
    _remote_access(db, False)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    client = TestClient(app, client=PEER, headers={"X-Forwarded-For": "127.0.0.1"})

    assert _send(client, method, path).status_code == 403
    lines = _denied(caplog)
    assert len(lines) == 1
    assert lines[0].startswith(f"Remote remote-access setting change DENIED ({method} {path}) for client 127.0.0.1: forwarded")
    assert "(forwarded: x-forwarded-for)" in lines[0]


@pytest.mark.parametrize(("method", "path"), [GRANT, RESTART], ids=["PUT", "restart"])
def test_a_settings_change_under_a_forward_names_the_forward(db, caplog, tailscale_serve_config, method, path):  # noqa: F811
    _remote_access(db, False)
    tailscale_serve_config(FORWARD)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    assert _send(TestClient(app, client=PEER), method, path).status_code == 403
    lines = _denied(caplog)
    assert len(lines) == 1
    assert "for client 127.0.0.1: raw_tcp_forward (raw tcp forward from tailscale serve)" in lines[0]


def test_a_settings_change_by_a_name_that_is_not_loopback_names_the_host_rule(db, caplog, monkeypatch):  # noqa: F811
    _remote_access(db, False)
    from jacked.api import security

    monkeypatch.setenv("JACKED_HOST", "0.0.0.0")  # the dashboard serves its network names
    monkeypatch.setattr(security, "own_host_names", lambda: frozenset({"studio"}))
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")
    client = TestClient(app, base_url="http://studio.local:8321", client=PEER)

    assert _send(client, *GRANT).status_code == 403
    lines = _denied(caplog)
    assert len(lines) == 1
    assert "host_not_loopback (host not loopback)" in lines[0]
    assert "studio.local" not in lines[0]  # values-free: the line never names the Host


def test_a_local_settings_change_writes_no_audit_line(db, caplog):  # noqa: F811
    _remote_access(db, False)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    assert _send(TestClient(app, client=PEER), "PUT", GRANT[1]).status_code == 200
    assert _denied(caplog) == []


# --- V7 / L6: the debug 403 copy under the lock ----------------------------------


def test_the_debug_refusal_under_a_forward_names_the_lock(tailscale_serve_config):
    tailscale_serve_config(FORWARD)
    response = TestClient(app, client=PEER).get("/api/admin/debug/memory")

    assert response.status_code == 403
    lock_text = getattr(debug, "DEBUG_LOCK_TEXT", None)
    assert response.json() == {"detail": lock_text}
    assert "Settings > Advanced" in lock_text
    assert "only on the host machine" not in lock_text
    assert "\N{EM DASH}" not in lock_text


def test_a_debug_refusal_of_a_tailnet_peer_keeps_the_host_only_text():
    response = TestClient(app, client=("100.64.0.9", 50000)).get("/api/admin/debug/memory")
    assert response.json() == {"detail": debug.LOOPBACK_ONLY_TEXT}


# --- L1: a page of another site cannot send a debug request ----------------------

CROSS_SITE = {
    "no-cors image, cross-site": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"},
    "fetch, same-site": {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors"},
    "foreign Origin": {"Origin": "https://evil.example"},
}
STILL_LOCAL = {
    "curl": {},
    "address bar": {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"},
    "the dashboard": {"Sec-Fetch-Site": "same-origin", "Origin": "http://127.0.0.1:8321"},
}


@pytest.mark.parametrize("shape", sorted(CROSS_SITE))
def test_a_cross_site_debug_request_is_refused_before_it_runs(caplog, monkeypatch, shape):
    ran = []
    monkeypatch.setattr(memory_report, "report", lambda **kwargs: ran.append(kwargs) or {})
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = TestClient(app, client=PEER, headers=CROSS_SITE[shape]).get(CENSUS)

    assert response.status_code == 403
    assert ran == []
    lines = _denied(caplog)
    assert len(lines) == 1 and ": cross_site" in lines[0]


@pytest.mark.parametrize("shape", sorted(STILL_LOCAL))
def test_a_same_origin_or_direct_debug_request_still_answers(monkeypatch, shape):
    monkeypatch.setattr(memory_report, "report", lambda **kwargs: {"rss": 1})
    response = TestClient(app, client=PEER, headers=STILL_LOCAL[shape]).get(CENSUS)
    assert response.status_code == 200


def test_a_cross_site_post_to_a_debug_write_is_refused():
    headers = {"Sec-Fetch-Site": "cross-site"}
    response = TestClient(app, client=PEER, headers=headers).post("/api/admin/debug/loops/token_refresh/pause")
    assert response.status_code == 403
    assert loop_switches.paused() == []


# --- L2: the common forwarding headers of proxies ---------------------------------

PROXY_HEADERS = {
    "Via": "1.1 tinyproxy (tinyproxy/1.11.1)",
    "X-Real-IP": "127.0.0.1",
    "X-Forwarded-Server": "studio",
    "X-Forwarded-Port": "443",
    "X-Forwarded-Prefix": "/jacked",
    "CF-Connecting-IP": "127.0.0.1",
    "True-Client-IP": "127.0.0.1",
}


@pytest.mark.parametrize("header", sorted(PROXY_HEADERS))
def test_a_proxy_that_sets_only_one_common_header_is_not_local(header):
    client = TestClient(app, client=PEER, headers={header: PROXY_HEADERS[header]})
    assert client.post("/api/admin/debug/loops/token_refresh/pause").status_code == 403
    assert loop_switches.paused() == []
