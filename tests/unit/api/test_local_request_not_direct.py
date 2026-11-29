"""A request that came through a proxy or by a name that is not loopback gets its own copy (review L12).

A reverse proxy on the host (Caddy sets X-Forwarded-For, -Host and -Proto)
makes the host's own browser remote: jacked cannot tell where a proxied
request comes from. At 2dcaf344 the refusal said "Turn on remote access",
and with remote access on it said "Widen the scope", which only scope
"all" (a bind on 0.0.0.0, a dashboard with no login on the LAN) satisfied.
Now such a refusal has the reason ``not_direct``, and its copy tells the
owner to open the dashboard at its localhost address with no proxy between.
A tailnet viewer whose address the proxy forwards keeps its scope answer.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from jacked.api.main import app
from tests.unit.api.test_local_request import HOOK, _remote_access, db, settings_writes  # noqa: F401 - fixtures

PEER = ("127.0.0.1", 50000)
CADDY = {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Host": "jacked.home.example", "X-Forwarded-Proto": "https"}
ROOT = Path(__file__).resolve().parents[3]


def _write(headers=None, **options):
    return TestClient(app, client=PEER, headers=headers or {}, **options).put("/api/claude-settings/raw", json=HOOK)


@pytest.mark.parametrize(("enabled", "scope"), [(False, "tailscale"), (True, "tailscale")], ids=["off", "tailnet scope"])
def test_a_write_through_a_proxy_on_the_host_is_refused_as_not_direct(db, settings_writes, enabled, scope):  # noqa: F811
    _remote_access(db, enabled, scope)
    response = _write(CADDY)

    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "NOT_DIRECT"
    assert "localhost" in error["message"] and "proxy" in error["message"]
    assert "Turn on remote access" not in error["message"]
    assert "Widen" not in error["message"]
    assert settings_writes == []


def test_a_write_by_a_name_that_is_not_loopback_is_refused_as_not_direct(db, settings_writes, monkeypatch):  # noqa: F811
    from jacked.api import security

    _remote_access(db, False)
    monkeypatch.setenv("JACKED_HOST", "0.0.0.0")
    monkeypatch.setattr(security, "own_host_names", lambda: frozenset({"studio"}))
    response = _write(base_url="http://studio.local:8321")

    assert response.json()["error"]["code"] == "NOT_DIRECT"


def test_a_tailnet_viewer_behind_the_proxy_keeps_its_scope_answer(db, settings_writes):  # noqa: F811
    _remote_access(db, False)
    response = _write({"X-Forwarded-For": "100.64.47.72", "X-Forwarded-Host": "studio.tailnet-example.ts.net"})

    assert response.json()["error"]["code"] == "REMOTE_ACCESS_OFF"


def test_the_switch_status_says_not_direct(db):  # noqa: F811
    _remote_access(db, False)
    data = TestClient(app, client=PEER, headers=CADDY).get("/api/auth/active-credential").json()
    assert data["credential_activation_reason"] == "not_direct"


def test_the_settings_refusal_through_a_proxy_names_the_direct_address(db):  # noqa: F811
    _remote_access(db, False)
    response = TestClient(app, client=PEER, headers=CADDY).put(
        "/api/settings/remote-access", json={"enabled": True, "scope": "all"}
    )

    message = response.json()["error"]["message"]
    assert response.status_code == 403
    assert "http://localhost:8321" in message and "proxy" in message


def test_the_switch_hint_of_not_direct_names_the_direct_address():
    hints = (ROOT / "jacked/data/web/js/components/account-switch-hint.js").read_text(encoding="utf-8")
    hint = re.search(r'not_direct: "([^"]*)"', hints)
    assert hint is not None
    assert "localhost" in hint.group(1) and "proxy" in hint.group(1)
    assert "Widen" not in hint.group(1) and "\N{EM DASH}" not in hint.group(1)


def test_the_readme_says_that_a_proxied_request_is_remote():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Behind a reverse proxy, jacked counts every request as remote" in readme


def test_the_card_state_through_a_proxy_carries_the_refusal_text(db):  # noqa: F811
    """QA P1: the card told a proxied viewer on the host to open the dashboard on the host.

    GET /api/settings/remote-access now sends the 403 text of the same
    viewer, and only to a viewer that can be on the host.
    """
    _remote_access(db, False)
    proxied = TestClient(app, client=PEER, headers=CADDY)
    state = proxied.get("/api/settings/remote-access").json()
    refusal = proxied.put("/api/settings/remote-access", json={"enabled": True, "scope": "all"}).json()

    assert state["editable"] is False
    assert state["not_direct_message"] == refusal["error"]["message"]
    assert TestClient(app, client=PEER).get("/api/settings/remote-access").json()["not_direct_message"] is None
    tailnet = TestClient(app, client=("100.64.47.72", 1)).get("/api/settings/remote-access").json()
    assert tailnet["editable"] is False and tailnet["not_direct_message"] is None
