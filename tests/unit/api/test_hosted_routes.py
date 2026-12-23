"""The API of a hosted service (``jacked webux --hosted``).

The parent app ships and restarts jacked, so a hosted service says so in
``/api/version`` and refuses every write that its two pages do not need.
"""

import re
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from jacked import hosted
from jacked.api import remote_access, write_gate
from jacked.api.main import WEB_DIR, app
from jacked.api.mutation_gate import denial_message
from jacked.api.routes import settings_remote, system

# What the Accounts and Analytics pages, the command palette and /panel write.
# A route that joins this list is a decision: a new route is refused by default.
ALLOWED = {
    ("POST", "/api/auth/accounts/add"),
    ("POST", "/api/auth/accounts/{account_id}/reauth"),
    ("POST", "/api/auth/accounts/{account_id}/authorize-cc"),
    ("POST", "/api/auth/accounts/{account_id}/use"),
    ("PATCH", "/api/auth/accounts/{account_id}"),
    ("DELETE", "/api/auth/accounts/{account_id}"),
    ("POST", "/api/auth/accounts/reorder"),
    ("POST", "/api/auth/accounts/{account_id}/refresh"),
    ("POST", "/api/auth/accounts/{account_id}/refresh-usage"),
    ("POST", "/api/auth/accounts/refresh-all-usage"),
    ("POST", "/api/auth/accounts/{account_id}/validate"),
    ("POST", "/api/auth/flow/{flow_id}/code"),
    ("POST", "/api/auth/flow/{flow_id}/open"),
    ("PUT", "/api/settings/swap-settings"),
    ("POST", "/api/settings/swap-pause"),
    ("POST", "/api/settings/swap-resume"),
    ("POST", "/api/analytics/usage-flag-dismiss/{flag_id}"),
    ("POST", "/api/analytics/usage-flag-snooze/{flag_type}"),
}


@pytest.fixture
def client(monkeypatch):
    # No version lookup leaves the machine.
    monkeypatch.setattr("jacked.version_check.check_version_cached", lambda *a, **k: None)
    return TestClient(app)


@pytest.fixture
def hosted_mode(monkeypatch):
    monkeypatch.setattr(hosted, "_hosted", True)


def test_the_version_answer_carries_the_hosted_flag(client, monkeypatch):
    # A stray variable in the user's environment must not make a normal tray
    # refuse its upgrades: only run_hosted sets the flag.
    monkeypatch.setenv("JACKED_HOSTED", "1")
    assert client.get("/api/version").json()["hosted"] is False

    monkeypatch.setattr(hosted, "_hosted", True)
    assert client.get("/api/version").json()["hosted"] is True


def _write_routes():
    return [
        (method, route)
        for route in app.routes if isinstance(route, APIRoute)
        for method in sorted(set(route.methods) & write_gate.UNSAFE_METHODS)
    ]


def _gate_refuses(method, route):
    """Whether the central gate refuses a hosted write, asked with no handler in reach."""
    conn = SimpleNamespace(scope={"type": "http", "method": method, "route": route})
    try:
        write_gate.require_mutation_access(conn)
    except HTTPException as exc:
        assert (exc.status_code, exc.detail) == (409, hosted.HOSTED_REFUSAL)
        return True
    return False


def test_a_hosted_service_refuses_each_write_that_its_pages_do_not_need(client, hosted_mode, monkeypatch):
    monkeypatch.setattr(write_gate, "mutation_decision", lambda *_a, **_k: (True, None, "127.0.0.1"))
    routes = _write_routes()

    # First with no request at all: a hole must fail here, not run a handler.
    passed = {(method, route.path) for method, route in routes if not _gate_refuses(method, route)}
    assert passed == ALLOWED

    for method, route in routes:
        if (method, route.path) in ALLOWED:
            continue
        path = route.path_format
        for name in route.param_convertors:
            path = path.replace("{" + name + "}", "1")
        resp = client.request(method, path)
        assert resp.status_code == 409, (method, route.path, resp.text)
        assert resp.json() == {"detail": hosted.HOSTED_REFUSAL}
        assert resp.headers["cache-control"] == "no-store"


def test_a_hosted_service_still_runs_a_write_of_the_accounts_page(client, hosted_mode, monkeypatch, tmp_path):
    from jacked.web.database import Database

    db = Database(str(tmp_path / "jacked.db"))
    monkeypatch.setattr(app.state, "db", db, raising=False)

    assert client.post("/api/settings/swap-pause?minutes=30").json()["minutes"] == 30
    db.close()


@pytest.mark.parametrize("path", ["/api/upgrade", "/api/settings/remote-access/restart"])
def test_the_routes_that_replace_the_process_also_refuse_on_their_own(client, hosted_mode, monkeypatch, path):
    """A second guard, on the route: an entry added to the allow-list by
    mistake must not let a hosted service replace its own process."""
    replaced = []

    async def upgrade(*_args):
        replaced.append("upgrade")

    class Thread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            replaced.append("restart")
            settings_remote._restart_lock.release()

    monkeypatch.setattr(system, "_do_upgrade", upgrade)
    monkeypatch.setattr(settings_remote.threading, "Thread", Thread)
    monkeypatch.setattr(write_gate, "HOSTED_WRITE_PREFIXES", ("/api/",))

    resp = client.post(path)

    assert resp.status_code == 409
    assert list(resp.json()) == ["detail"]
    assert "another app" in resp.json()["detail"] and "\u2014" not in resp.json()["detail"]
    assert replaced == []


@pytest.mark.parametrize("path", ["/", "/index.html", "/accounts"])
def test_only_a_hosted_dashboard_page_carries_the_mark(client, monkeypatch, path):
    """app.js reads the mark before /api/version answers. The rest of the page
    and its security headers are the ones of the normal page."""
    on_disk = (WEB_DIR / "index.html").read_bytes()
    normal = client.get(path)
    monkeypatch.setattr(hosted, "_hosted", True)
    marked = client.get(path)

    assert normal.content == on_disk
    assert re.search(rb'<html [^>]*data-hosted="1"', marked.content)
    assert marked.content.replace(b' data-hosted="1"', b"", 1) == on_disk
    for name in ("content-type", "content-security-policy", "x-frame-options"):
        assert marked.headers[name] == normal.headers[name], name
    assert marked.headers["cache-control"] == "no-cache, must-revalidate"


@pytest.mark.parametrize("path", ["/panel", "/update.html", "/js/app.js"])
def test_a_hosted_service_serves_every_other_file_unchanged(client, hosted_mode, path):
    name = "panel.html" if path == "/panel" else path.lstrip("/")

    assert client.get(path).content == (WEB_DIR / name).read_bytes()


def test_no_hosted_refusal_points_to_the_settings_page(monkeypatch):
    """A hosted dashboard hides Settings, so "under Settings > Advanced" would
    leave the user with no way on. The normal copy stays as it was."""
    table = write_gate.MUTATION_DENIED_MESSAGES
    remote = (remote_access.REASON_REMOTE_ACCESS_OFF, remote_access.REASON_OUTSIDE_SCOPE)
    forward = remote_access.REASON_RAW_TCP_FORWARD
    assert [denial_message(reason, table) for reason in remote] == [table[reason] for reason in remote]
    assert denial_message(forward, table) == remote_access.RAW_TCP_FORWARD_MESSAGE

    monkeypatch.setattr(hosted, "_hosted", True)
    copies = {reason: denial_message(reason, table) for reason in (*remote, forward, remote_access.REASON_NOT_DIRECT)}

    assert {copies[reason] for reason in remote} == {"Make this change in the app on the computer that runs jacked."}
    assert not any("Settings" in text or "\u2014" in text for text in copies.values())
    # Both relays that the lock counts, and what a check needs to clear it.
    for part in ("TCP forward of tailscale serve", "without userspace-networking mode", "Tailscale must be running"):
        assert part in copies[forward]
