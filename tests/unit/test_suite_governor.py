"""The test governor hook: a subagent may not run a whole suite; nothing else is ever blocked.

Each case is a way the hook could hurt more than it helps: blocking the main
session, failing closed on an error (every subagent Bash call would stop),
refusing a deliberate list of files, or misreading a sub-app folder or a
quoted pipe as a full suite. The repository is built on disk because the
rule counts test files.
"""

from __future__ import annotations

import io
import json

import pytest

from jacked.data.hooks import suite_governor


@pytest.fixture
def repo(tmp_path):
    (tmp_path / ".git").mkdir()
    for folder, count in (("tests/unit", 10), ("tests/integration", 3), ("apps/export/tests", 2)):
        (tmp_path / folder).mkdir(parents=True)
        for i in range(count):
            (tmp_path / folder / f"test_{i}.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    return tmp_path


def _ask(repo, command, *, agent=True, tool="Bash"):
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(repo)}
    if agent:
        payload["agent_id"] = "a1"
    return suite_governor.decide(payload)


@pytest.mark.parametrize("command", [
    "uv run python -m pytest -n auto",
    "pytest tests/unit -q 2>&1 | tail -5",  # 10 of 15 files: most of the suite
    "cd tests && pytest unit",
    "jacked tests run --kind full -- pytest tests/unit/test_0.py",
])
def test_a_subagent_whole_suite_is_denied(repo, command):
    assert _ask(repo, command).startswith("jacked test governor:")
    assert _ask(repo, command, tool="PowerShell") is not None


@pytest.mark.parametrize("command", [
    "pytest tests/unit/test_0.py tests/unit/test_1.py",
    "pytest tests/integration",
    "pytest -n auto -k slot",
    "uv run --directory apps/export pytest tests",
    'grep -E "FAIL|pytest |ok" log.txt',
    "git commit -m 'run pytest later'",
])
def test_a_subagent_targeted_run_or_a_mention_is_allowed(repo, command):
    assert _ask(repo, command) is None


def test_the_main_session_is_never_denied(repo):
    assert _ask(repo, "pytest -n auto", agent=False) is None


def test_main_prints_a_deny_decision_and_fails_open(repo, monkeypatch, capsys):
    payload = {"agent_id": "a1", "tool_name": "Bash", "tool_input": {"command": "pytest"}, "cwd": str(repo)}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    suite_governor.main()
    decision = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert (decision["hookEventName"], decision["permissionDecision"]) == ("PreToolUse", "deny")

    for stdin in ("not json", "[1, 2]"):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        suite_governor.main()
        assert capsys.readouterr().out == ""

    def boom(_payload):
        raise RuntimeError("broken governor")

    monkeypatch.setattr(suite_governor, "decide", boom)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    suite_governor.main()  # an error allows the call: no output, no raise, exit 0
    assert capsys.readouterr().out == ""


def test_the_switch_adds_and_removes_only_its_own_entries(tmp_path):
    from unittest.mock import patch

    from jacked.testdiet.governor import is_on, set_governor

    foreign = [{"matcher": "*", "hooks": [{"type": "command", "command": "/x/phi_guard_hook.py"}]},
               {"matcher": "Bash", "hooks": [{"type": "command", "command": "/x/my_bash_check.sh"}]}]
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hooks": {"PreToolUse": foreign}, "env": {"A": "1"}}), encoding="utf-8")
    with patch("jacked.findbin.find_bin", return_value="C:/b/jacked.EXE"):
        assert set_governor(path, True) is True
        assert set_governor(path, True) is False  # on twice adds nothing
    settings = json.loads(path.read_text(encoding="utf-8"))
    assert is_on(settings) and settings["env"] == {"A": "1"}
    added = settings["hooks"]["PreToolUse"][2:]
    assert [e["matcher"] for e in added] == ["Bash", "PowerShell"]
    assert added[0]["hooks"][0]["if"] == "Bash(*pytest*)"
    assert added[0]["hooks"][0]["command"] == '"C:/b/jacked.EXE" _hook suite_governor'

    assert set_governor(path, False) is True
    settings = json.loads(path.read_text(encoding="utf-8"))
    assert settings["hooks"]["PreToolUse"] == foreign and not is_on(settings)
