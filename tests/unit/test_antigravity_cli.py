"""Tests for `jacked antigravity` / `jacked agy` and `jacked usage --provider antigravity`."""

from __future__ import annotations

import json
from unittest.mock import patch

from click.testing import CliRunner

from jacked.antigravity import store
from jacked.cli import main
from jacked.web.database import Database


def test_antigravity_cli_add_list_use_and_usage():
    from pathlib import Path

    runner = CliRunner()
    tok1 = json.dumps({"access_token": "at1", "refresh_token": "rt1", "email": "one@gmail.com"})
    tok2 = json.dumps({"access_token": "at2", "refresh_token": "rt2", "email": "two@gmail.com"})

    # Add live first slot into the isolated home.
    store.write_live_token_raw(tok1)
    res_add = runner.invoke(main, ["antigravity", "add"])
    assert res_add.exit_code == 0, res_add.output
    assert "one@gmail.com" in res_add.output

    # Test alias `jacked agy list --json`.
    res_list = runner.invoke(main, ["agy", "list", "--json"])
    assert res_list.exit_code == 0, res_list.output
    listed = json.loads(res_list.output)
    assert len(listed["accounts"]) == 1
    assert listed["accounts"][0]["email"] == "one@gmail.com"
    assert listed["accounts"][0]["live"] is True

    # Add second account directly to DB slot then test `agy use`.
    db_path = Path.home() / ".claude" / "jacked.db"
    db = Database(str(db_path))
    try:
        from jacked.antigravity import accounts as agy_accounts

        a2, _ = agy_accounts.upsert_antigravity_slot(
            db, email="two@gmail.com", raw_json=tok2, make_active=False
        )
    finally:
        db.close()

    res_use = runner.invoke(main, ["agy", "use", str(a2["id"])])
    assert res_use.exit_code == 0, res_use.output
    assert "two@gmail.com" in res_use.output
    assert json.loads(store.read_live_token_raw())["email"] == "two@gmail.com"

    # `jacked usage --provider antigravity --json`
    res_usage = runner.invoke(main, ["usage", "--provider", "antigravity", "--json"])
    assert res_usage.exit_code == 0, res_usage.output
    usage_json = json.loads(res_usage.output)
    assert usage_json["available"] is True
    assert usage_json["provider"] == "antigravity"
    assert len(usage_json["accounts"]) == 2


def test_antigravity_cli_plugins_commands():
    from pathlib import Path

    cfg_dir = Path.home() / ".gemini" / "config"
    p1 = cfg_dir / "plugins" / "pj"
    p1.mkdir(parents=True)
    (p1 / "plugin.json").write_text(json.dumps({"name": "PJ"}), encoding="utf-8")
    (cfg_dir / "hooks.json").write_text(
        json.dumps({"passerjack": {"enabled": True, "SessionStart": []}}), encoding="utf-8"
    )

    runner = CliRunner()
    with patch("jacked.antigravity.plugins.find_bin", return_value=None):
        res = runner.invoke(main, ["agy", "plugins", "list", "--json"])
        assert res.exit_code == 0, res.output
        payload = json.loads(res.output)
        assert payload["passerjack"]["hooks_present"] is True
        assert payload["plugins"][0]["id"] == "pj"

        assert runner.invoke(main, ["antigravity", "plugins", "disable", "pj"]).exit_code == 0
        assert runner.invoke(main, ["antigravity", "plugins", "enable", "pj"]).exit_code == 0

    with patch("jacked.antigravity.plugins.find_bin", return_value="/bin/agy"):
        dry = runner.invoke(main, ["agy", "plugins", "import-claude", "--dry-run"])
    assert dry.exit_code == 0 and "plugin import claude" in dry.output
