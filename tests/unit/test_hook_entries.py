"""jacked install keeps one entry for each jacked hook and event (#362).

The installers upgraded the first entry they owned and never removed the
copies that older installs left, so a machine collected 8 tracker entries on
each of four events and 7 qa_suggest entries on Stop. The tracker installer
also claimed any jacked entry with its matcher, so on Stop it could replace
the qa_suggest entry. This seeds both shapes next to foreign hooks, and an
entry that mixes a jacked handler with the user's own.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from jacked.cli import _install_qa_hook, _install_session_tracker_hook


def _jacked(name: str, exe: str = "jacked.EXE") -> dict:
    return {"matcher": "", "hooks": [{"type": "command", "command": f'"C:/b/{exe}" _hook {name}', "async": True}]}


FOREIGN = {"matcher": "", "hooks": [{"type": "command", "command": "/usr/local/bin/notify-me"}]}
MIXED = {"matcher": "", "hooks": [{"type": "command", "command": '"C:/b/jacked.EXE" _hook session_account_tracker'},
                                  {"type": "command", "command": "/usr/local/bin/also-mine"}]}


def _commands(entries: list) -> list[str]:
    return [h["command"].split()[-1] for e in entries for h in e["hooks"]]


def _install(existing: dict, settings_path) -> None:
    with patch("jacked.findbin.find_bin", return_value="C:/b/jacked.EXE"):
        _install_session_tracker_hook(existing, settings_path)
        _install_qa_hook(existing, settings_path)


def test_install_collapses_duplicates_and_keeps_siblings_foreign_and_user_handlers(tmp_path):
    settings_path = tmp_path / "settings.json"
    existing = {"hooks": {
        "Stop": [_jacked("session_account_tracker", "jacked.exe"), _jacked("qa_suggest", "jacked.exe"),
                 _jacked("session_account_tracker"), _jacked("qa_suggest"), FOREIGN,
                 _jacked("session_account_tracker"), MIXED, _jacked("qa_suggest")],
        "UserPromptSubmit": [_jacked("session_account_tracker")] * 3 + [FOREIGN],
    }}
    _install(existing, settings_path)

    stop = existing["hooks"]["Stop"]
    assert _commands(stop) == ["session_account_tracker", "qa_suggest", "/usr/local/bin/notify-me",
                               "/usr/local/bin/also-mine"]
    assert existing["hooks"]["UserPromptSubmit"] == [_jacked("session_account_tracker"), FOREIGN]
    assert json.loads(settings_path.read_text(encoding="utf-8")) == existing

    with patch("jacked.cli._write_settings_atomic") as write:
        _install(existing, settings_path)
    write.assert_not_called()  # a clean layout is not written again


def test_an_upgrade_keeps_the_keys_the_user_added(tmp_path):
    old = _jacked("qa_suggest", "old/jacked.exe")
    old["hooks"][0]["timeout"] = 30
    existing = {"hooks": {"Stop": [old]}}
    _install(existing, tmp_path / "settings.json")
    qa = [e for e in existing["hooks"]["Stop"] if "qa_suggest" in e["hooks"][0]["command"]]
    assert qa == [{"matcher": "", "hooks": [{"type": "command", "command": '"C:/b/jacked.EXE" _hook qa_suggest',
                                             "async": True, "timeout": 30}]}]
