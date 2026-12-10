"""Tests for jacked.antigravity.plugins (list, toggle, PasserJack, import)."""

from __future__ import annotations

import json
import types
from unittest.mock import patch

import pytest

from jacked.antigravity import plugins


def test_list_scans_filesystem_plugins_and_passerjack_hooks(tmp_path):
    cfg_dir = tmp_path / ".gemini" / "config"
    p1 = cfg_dir / "plugins" / "passerjack"
    p1.mkdir(parents=True)
    (p1 / "plugin.json").write_text(
        json.dumps({"name": "PasserJack", "description": "Memory bridge"}),
        encoding="utf-8",
    )
    (p1 / "hooks.json").write_text("{}", encoding="utf-8")

    p2 = cfg_dir / "plugins" / "disabled-by-cfg"
    (p2 / ".antigravity-plugin").mkdir(parents=True)
    (p2 / ".antigravity-plugin" / "plugin.json").write_text(
        json.dumps({"name": "Sample Plugin"}), encoding="utf-8"
    )
    (cfg_dir / "config.json").write_text(
        json.dumps({"plugins": {"disabled-by-cfg": {"enabled": False}}}),
        encoding="utf-8",
    )
    (cfg_dir / "hooks.json").write_text(
        json.dumps({"passerjack": {"enabled": True, "SessionStart": [], "Stop": []}}),
        encoding="utf-8",
    )

    res = plugins.list_antigravity_plugins(home=tmp_path, include_cli=False)
    assert res["available"] is True
    by_id = {p["id"]: p for p in res["plugins"]}
    assert by_id["passerjack"]["enabled"] is True
    assert by_id["passerjack"]["has_hooks"] is True
    assert by_id["disabled-by-cfg"]["enabled"] is False
    assert res["passerjack"]["hooks_present"] is True
    assert res["passerjack"]["hooks_enabled"] is True
    assert set(res["passerjack"]["hooks_events"]) == {"SessionStart", "Stop"}
    assert res["passerjack"]["plugin_installed"] is True


def test_set_plugin_enabled_updates_config_and_rejects_bad_names(tmp_path):
    cfg_dir = tmp_path / ".gemini" / "config"
    p1 = cfg_dir / "plugins" / "alpha"
    p1.mkdir(parents=True)
    (p1 / "plugin.json").write_text(json.dumps({"name": "Alpha"}), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid"):
        plugins.set_antigravity_plugin_enabled("../escape", True, home=tmp_path)
    with pytest.raises(KeyError, match="not found"):
        plugins.set_antigravity_plugin_enabled("missing-plugin", True, home=tmp_path)

    out = plugins.set_antigravity_plugin_enabled("alpha", False, home=tmp_path)
    assert out == {"ok": True, "id": "alpha", "enabled": False, "via": "config"}
    cfg = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert cfg["plugins"]["alpha"]["enabled"] is False


def test_import_claude_plugins_explicit_dry_run_and_cli_exec():
    with patch.object(plugins, "find_bin", return_value=None):
        res = plugins.import_claude_plugins()
        assert res["ok"] is False

    with patch.object(plugins, "find_bin", return_value="/bin/agy"):
        dry = plugins.import_claude_plugins(dry_run=True)
        assert dry["ok"] is True and dry["dry_run"] is True
        with patch.object(
            plugins.subprocess,
            "run",
            return_value=types.SimpleNamespace(returncode=0, stdout="Imported 2 plugins", stderr=""),
        ) as run_mock:
            live = plugins.import_claude_plugins()
    run_mock.assert_called_once()
    assert live["ok"] is True and "Imported 2" in live["output"]
