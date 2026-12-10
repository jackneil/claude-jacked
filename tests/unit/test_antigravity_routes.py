"""Tests for Antigravity API routes (accounts + plugins + write-gate)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from jacked.antigravity import accounts as agy_accounts, store as agy_store
from jacked.api.routes import antigravity_plugins, auth as auth_routes
from jacked.api.write_gate import (
    MutationRefused,
    mutation_refused_handler,
    require_mutation_access,
)
from jacked.providers import ANTIGRAVITY
from jacked.web.database import Database


@pytest.fixture
def client_and_db(tmp_path):
    db = Database(str(tmp_path / "jacked.db"))
    app = FastAPI(dependencies=[Depends(require_mutation_access)])
    app.add_exception_handler(MutationRefused, mutation_refused_handler)
    app.include_router(auth_routes.router, prefix="/api/auth")
    app.include_router(antigravity_plugins.router, prefix="/api")
    app.state.db = db
    try:
        yield app, db
    finally:
        db.close()


def test_antigravity_account_add_use_and_refresh_usage_routes(client_and_db):
    app, db = client_and_db
    local = TestClient(app)

    tok1 = json.dumps({"access_token": "at1", "refresh_token": "rt1", "email": "u1@gmail.com"})
    tok2 = json.dumps({"access_token": "at2", "refresh_token": "rt2", "email": "u2@gmail.com"})
    agy_store.write_live_token_raw(tok1)

    # Imports untracked live account directly.
    resp_add = local.post("/api/auth/accounts/add?provider=antigravity")
    assert resp_add.status_code == 200, resp_add.text
    body = resp_add.json()
    assert body["provider"] == ANTIGRAVITY and body["imported"] is True
    id1 = body["account_id"]

    # When live account is already tracked, add starts isolated browser login.
    with patch(
        "jacked.web.external_login.start_provider_login",
        return_value={"profile_login": True, "provider": "antigravity", "message": "ok"},
    ) as sp:
        resp_add2 = local.post("/api/auth/accounts/add?provider=antigravity")
    assert resp_add2.status_code == 200, resp_add2.text
    assert resp_add2.json()["needs_login"] is True
    assert sp.call_args.args[0] == ANTIGRAVITY

    # Add second account in DB then switch via /use.
    a2, _ = agy_accounts.upsert_antigravity_slot(db, email="u2@gmail.com", raw_json=tok2, make_active=False)
    resp_use = local.post(f"/api/auth/accounts/{a2['id']}/use")
    assert resp_use.status_code == 200, resp_use.text
    assert resp_use.json()["provider"] == ANTIGRAVITY
    assert json.loads(agy_store.read_live_token_raw())["email"] == "u2@gmail.com"

    # Refresh usage for active Antigravity account.
    usage_payload = {
        "status": "SUCCESS",
        "command": {
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [{"window": "5h", "remaining_fraction": 0.6}],
                    }
                ]
            }
        },
    }
    with patch("jacked.antigravity.usage.find_bin", return_value="/bin/agy"), \
            patch("jacked.antigravity.usage._run_agy_usage", return_value=usage_payload):
        resp_u = local.post(f"/api/auth/accounts/{a2['id']}/refresh-usage")
    assert resp_u.status_code == 200, resp_u.text
    assert resp_u.json()["cached_usage_5h"] == 40.0
    assert db.get_account(id1)["email"] == "u1@gmail.com"


def test_antigravity_plugins_routes_and_remote_write_gate(client_and_db):
    from pathlib import Path

    app, db = client_and_db
    cfg_dir = Path.home() / ".gemini" / "config"
    p1 = cfg_dir / "plugins" / "pj-demo"
    p1.mkdir(parents=True)
    (p1 / "plugin.json").write_text(json.dumps({"name": "PJ Demo"}), encoding="utf-8")
    (cfg_dir / "hooks.json").write_text(
        json.dumps({"passerjack": {"enabled": True, "Stop": []}}), encoding="utf-8"
    )

    local = TestClient(app)
    with patch("jacked.antigravity.plugins.find_bin", return_value=None):
        res_get = local.get("/api/antigravity/plugins")
        assert res_get.status_code == 200
        assert res_get.json()["passerjack"]["hooks_present"] is True
        assert res_get.json()["plugins"][0]["id"] == "pj-demo"

        res_toggle = local.post("/api/antigravity/plugins/pj-demo/toggle", json={"enabled": False})
        assert res_toggle.status_code == 200 and res_toggle.json()["enabled"] is False
        assert local.post("/api/antigravity/plugins/nope/toggle", json={"enabled": True}).status_code == 404

    with patch(
        "jacked.api.routes.antigravity_plugins.import_claude_plugins",
        return_value={"ok": True, "output": "done"},
    ):
        res_imp = local.post("/api/antigravity/plugins/import-claude")
    assert res_imp.status_code == 200 and res_imp.json()["ok"] is True

    # Remote write access off -> gated endpoints refuse with 403.
    db.set_setting("remote_access_enabled", "false")
    remote = TestClient(app, client=("192.168.1.99", 5000))
    assert remote.post("/api/antigravity/plugins/pj-demo/toggle", json={"enabled": True}).status_code == 403
    assert remote.post("/api/antigravity/plugins/import-claude").status_code == 403
