"""Tests for enriched menubar context, overlay settings, and tinted tray icons."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jacked.api.routes.menubar import router as menubar_router
from jacked.api.routes.system import router as system_router
from jacked.service import overlay_runtime
from jacked.service.menubar_context import (
    OVERLAY_SETTING_KEYS,
    PILL_MODES,
    apply_overlay_settings,
    read_overlay_settings,
)
from jacked.service.usage_tooltip import select_display_summary
from jacked.web.database import Database


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "jacked.db"))
    yield d
    d.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(menubar_router, prefix="/api")
    app.include_router(system_router, prefix="/api")
    app.state.db = db
    return TestClient(app)


def test_overlay_settings_defaults_validation_and_roundtrip(db):
    defaults = read_overlay_settings(db)
    assert defaults == {
        "menubar_pill_mode": "active",
        "desktop_overlay_enabled": True,
        "desktop_alerts_enabled": True,
    }
    for mode in PILL_MODES:
        updated = apply_overlay_settings(db, {"menubar_pill_mode": mode, "desktop_alerts_enabled": False})
        assert updated["menubar_pill_mode"] == mode
        assert updated["desktop_alerts_enabled"] is False
    with pytest.raises(ValueError):
        apply_overlay_settings(db, {"menubar_pill_mode": "invalid"})
    with pytest.raises(ValueError):
        apply_overlay_settings(db, {"desktop_overlay_enabled": "not-a-bool"})


def test_put_system_setting_validates_overlay_keys_and_publishes(client, db):
    from jacked import desktop_events

    seen = []
    unsub = desktop_events.subscribe(lambda t, p: seen.append((t, p)))
    try:
        bad = client.put("/api/settings/menubar_pill_mode", json={"value": "bogus"})
        assert bad.status_code == 422
        ok = client.put("/api/settings/menubar_pill_mode", json={"value": "worst"})
        assert ok.status_code == 200
        assert any(t == "settings_updated" and p["key"] == "menubar_pill_mode" for t, p in seen)
    finally:
        unsub()


def test_menubar_summary_returns_enriched_context(client, db, monkeypatch):
    a1 = db.create_account("a1@x.com", "at1", 9999999999, provider="claude")
    a2 = db.create_account("a2@x.com", "at2", 9999999999, provider="claude")
    db.update_account(a1["id"], cached_usage_5h=22.0, cached_usage_7d=14.0, validation_status="valid")
    db.update_account(a2["id"], cached_usage_5h=88.0, cached_usage_7d=40.0, validation_status="invalid")
    db.set_active_account_id(a1["id"], provider="claude")
    db.record_session_account("sess-1", account_id=a1["id"], email="a1@x.com", repo_path="/r")
    db.set_setting("auto_swap_enabled", "true")
    client.put("/api/settings/menubar_pill_mode", json={"value": "worst"})

    async def _fake_cred(_req):
        return SimpleNamespace(account_id=a1["id"])

    monkeypatch.setattr("jacked.api.routes.auth.get_active_credential", _fake_cred)

    resp = client.get("/api/menubar-summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["pill_mode"] == "worst"
    assert body["overlay_enabled"] is True
    assert body["alerts_enabled"] is True
    assert body["auto_swap"]["enabled"] is True
    assert len(body["accounts"]) == 2
    row1 = next(a for a in body["accounts"] if a["id"] == a1["id"])
    row2 = next(a for a in body["accounts"] if a["id"] == a2["id"])
    assert row1["is_active_account"] is True
    assert row1["live_session_count"] == 1
    assert row2["needs_reauth"] is True


def test_the_quick_controls_flag_a_codex_login_that_codex_revoked(client, db):
    """The tray offered Use, with no re-auth badge, where the dashboard said invalid."""
    from jacked.codex.usage_rpc import REVOKED

    acct = db.create_account("c@x.com", "managed", 9999999999, provider="codex")
    db.update_account(acct["id"], validation_status="valid")
    db.record_account_error(acct["id"], REVOKED)
    (row,) = client.get("/api/menubar-summary").json()["accounts"]
    assert row["needs_reauth"] is True and row["validation_status"] == "invalid"


@pytest.mark.parametrize(
    "headers, locked",
    [({}, False), ({"X-Forwarded-Host": "studio.example.ts.net"}, True)],
    ids=["this-machine", "through-a-proxy"],
)
def test_the_quick_controls_lock_exactly_where_a_switch_is_refused(client, db, headers, locked):
    """remote_locked comes from the switch gate's own answer
    (allow_credential_activation). It imported a helper from the wrong
    module, swallowed the error and said "unlocked" to every browser."""
    from jacked.credentials.resolver import CredentialIdentity, ResolverObservation, ResolverState

    client.app.state.credential_resolver = lambda: ResolverObservation(
        ResolverState.MISSING, CredentialIdentity(), ()
    )
    body = client.get("/api/menubar-summary", headers=headers).json()
    assert body["remote_locked"] is locked


def test_the_quick_controls_lock_when_the_lock_cannot_be_read(client, monkeypatch):
    async def _broken(_req):
        raise RuntimeError("resolver down")

    monkeypatch.setattr("jacked.api.routes.auth.get_active_credential", _broken)
    body = client.get("/api/menubar-summary").json()
    assert body["remote_locked"] is True and body["active"] is None


def test_select_display_summary_respects_pill_mode():
    data = {
        "pill_mode": "worst",
        "active": {"five_hour": 10.0, "color": "green"},
        "worst": {"five_hour": 92.0, "color": "red"},
    }
    assert select_display_summary(data)["five_hour"] == 92.0
    data["pill_mode"] = "active"
    assert select_display_summary(data)["five_hour"] == 10.0
    data["pill_mode"] = "icon"
    assert select_display_summary(data)["five_hour"] == 10.0


def test_tint_tray_icon_caches_by_color_and_badge():
    img1 = overlay_runtime.tint_tray_icon("green", update_available=False)
    img2 = overlay_runtime.tint_tray_icon("green", update_available=False)
    img3 = overlay_runtime.tint_tray_icon("red", update_available=True)
    assert img1 is img2
    assert img1 is not img3
    assert img1.size == (64, 64)
    assert set(OVERLAY_SETTING_KEYS) == {
        "menubar_pill_mode", "desktop_overlay_enabled", "desktop_alerts_enabled"
    }
