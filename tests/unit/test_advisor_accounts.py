"""The advisory budget belongs to the exact subscription the child will use."""

import json
from types import SimpleNamespace

from jacked.advisor.accounts import matches_login, selected_row
from jacked.web.database import Database


def test_preview_reads_only_selected_account_without_initializing_db(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    path = tmp_path / ".claude" / "jacked.db"
    assert selected_row("claude") is None
    assert not path.exists()
    db = Database(str(path))
    try:
        first = db.create_account("a@example.org", "dummy", 9999999999)["id"]
        second = db.create_account("b@example.org", "dummy", 9999999999)["id"]
        db.set_setting("active_account_id", str(first))
        db.set_setting("desired_account_id", str(second))
        db.set_setting("active_account_id_grok", str(first))
        row = selected_row("claude")
        assert row["id"] == second and "access_token" not in row
        assert selected_row("grok") is None
    finally:
        db.close()


def test_claude_must_be_the_expected_home_and_active_account(tmp_path, monkeypatch):
    from jacked.api import credential_helpers

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    db = Database(str(tmp_path / ".claude" / "jacked.db"))
    try:
        row = db.create_account("a@example.org", "primary", 9999999999)
        db.update_account(row["id"], cc_access_token="published")
    finally:
        db.close()
    monkeypatch.setattr(credential_helpers, "read_active_account_id", lambda: row["id"])
    oauth = {"accessToken": "published"}
    live = {"_jackedAccountId": row["id"], "claudeAiOauth": oauth}
    monkeypatch.setattr(credential_helpers, "read_platform_credentials", lambda: live)
    assert matches_login(row)
    assert not matches_login(dict(row, id=5))
    oauth["accessToken"] = "another-login-with-the-same-stamp"
    assert not matches_login(row)
    oauth["accessToken"] = "primary"
    assert matches_login(row)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "another-directory")
    assert not matches_login(row)


def test_codex_requires_chatgpt_and_matching_workspace(monkeypatch, tmp_path):
    from jacked.codex import credentials

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    row = {"provider": "codex", "email": "test@example.org", "organization_uuid": "A"}
    ident = SimpleNamespace(email=row["email"], account_id="A", auth_mode="chatgpt")
    monkeypatch.setattr(credentials, "extract_identity", lambda auth: ident)
    path = tmp_path / "auth.json"
    auth = {
        "auth_mode": "chatgpt",
        "tokens": {"access_token": "fake", "id_token": "fake"},
    }
    path.write_text(json.dumps(auth))
    assert matches_login(row)
    assert not matches_login(dict(row, organization_uuid="B"))
    path.write_text(json.dumps({**auth, "OPENAI_API_KEY": "fake"}))
    assert not matches_login(row)
    path.write_text(json.dumps({"tokens": {"id_token": "fake"}}))
    assert not matches_login(row)
    path.write_text(json.dumps(auth))
    monkeypatch.setenv("CODEX_HOME", "relative")
    assert not matches_login(row)


def test_grok_never_substitutes_a_saved_login_or_key(tmp_path, monkeypatch):
    from jacked.grok.accounts import slot_auth_path

    monkeypatch.setenv("GROK_HOME", str(tmp_path))
    row = {
        "provider": "grok",
        "id": 1,
        "email": "g@example.org",
        "organization_uuid": "G",
    }
    record = {
        "email": row["email"],
        "user_id": "G",
        "key": "fake",
        "refresh_token": "test",
    }
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"https://auth.x.ai": record}))
    saved = slot_auth_path(row["id"], tmp_path)
    saved.parent.mkdir(parents=True)
    saved.write_bytes(path.read_bytes())
    assert matches_login(row)
    assert not matches_login(dict(row, organization_uuid="other"))
    record["key"] = "xai-fake"
    path.write_text(json.dumps({"https://auth.x.ai": record}))
    assert not matches_login(row)
    path.unlink()
    assert not matches_login(row)


def test_antigravity_uses_live_identity(monkeypatch):
    from jacked.antigravity import credentials, store

    monkeypatch.setattr(store, "read_live_token_raw", lambda: "fixture")
    monkeypatch.setattr(credentials, "load_slot_token", lambda slot: None)
    monkeypatch.setattr(
        credentials, "extract_token_fields", lambda raw: {"email": "a@example.org"}
    )
    row = {"provider": "antigravity", "id": 1, "email": "a@example.org"}
    assert matches_login(row)
    assert not matches_login(dict(row, email="b@example.org"))
