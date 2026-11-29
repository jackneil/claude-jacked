"""POST /api/auth/flow/{id}/open: raising the sign-in window again.

Moved from test_oauth_remote_routes.py (pure move).
"""

from jacked.api.routes import auth as routes_auth
from tests.unit.api.test_oauth_remote_routes import _StubStatusFlow, client, db  # noqa: F401 - fixtures


# ---------------------------------------------------------------------------
# POST /flow/{id}/open: raising the sign-in window again
# ---------------------------------------------------------------------------


def test_reopen_unknown_flow_returns_404(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes_auth, "get_flow", lambda flow_id: None)

    resp = client.post("/api/auth/flow/nope/open")

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_reopen_returns_the_browser_it_opened(client, monkeypatch):  # noqa: F811
    """The banner needs the browser name back: "Bring up the Chrome window"
    is only honest if the reopen actually used Chrome."""
    flow = _StubStatusFlow(
        reopen_result={
            "status": "pending",
            "flow_id": "flow-1",
            "mode": "browser",
            "target_email": "jack@example.com",
            "browser_mode": "profile",
            "browser_name": "Chrome",
        }
    )
    monkeypatch.setattr(routes_auth, "get_flow", lambda flow_id: flow)

    resp = client.post("/api/auth/flow/flow-1/open")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "pending"
    assert body["browser_mode"] == "profile"
    assert body["browser_name"] == "Chrome"
    assert body["target_email"] == "jack@example.com"
    assert body["reopen_error"] is None
    assert flow.reopened == 1


def test_reopen_surfaces_a_refusal_without_failing_the_request(client, monkeypatch):  # noqa: F811
    """A manual or finished flow has nothing to reopen; the UI shows the
    reason and the flow stays exactly as it was."""
    flow = _StubStatusFlow(
        reopen_result={
            "status": "pending",
            "flow_id": "flow-1",
            "mode": "manual",
            "reopen_error": "This flow has no local browser to reopen.",
        }
    )
    monkeypatch.setattr(routes_auth, "get_flow", lambda flow_id: flow)

    resp = client.post("/api/auth/flow/flow-1/open")

    assert resp.status_code == 200
    assert resp.json()["reopen_error"] == "This flow has no local browser to reopen."
    assert resp.json()["status"] == "pending"
