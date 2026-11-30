"""The test governor hook: a subagent may not run a whole suite; nothing else is ever blocked.

Each case is a way the hook could hurt more than it helps: blocking the main
session, failing closed on an error (every subagent Bash call would stop),
refusing a deliberate list of files, a sub-package's own run, a heredoc or a
commit message that only holds the word pytest or quotes a gate, reading a
network path before the permission check, or missing a whole suite that
PowerShell or Git Bash spells its own way. The repository is built on disk because the rule counts
test files.
"""

from __future__ import annotations

import doctest
import fnmatch
import io
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from jacked.data.hooks import suite_governor
from jacked.testdiet import suite_size
from jacked.testdiet.runners import HOOK_WORDS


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


DENIED = [
    "uv run python -m pytest -n auto",
    "pytest tests/unit -q 2>&1 | tail -5",  # 10 of 15 files: most of the suite
    "cd tests && pytest unit",
    "jacked tests run --kind full -- pytest tests/unit/test_0.py",  # a full gate is a whole suite
    f'& "{sys.executable}" -m pytest -n auto',  # PowerShell's call operator and a quoted interpreter
]


@pytest.mark.parametrize("command", DENIED)
def test_a_subagent_whole_suite_is_denied(repo, command):
    assert _ask(repo, command) == suite_governor.REASON
    assert _ask(repo, command, tool="PowerShell") == suite_governor.REASON


@pytest.mark.skipif(sys.platform != "win32", reason="Git Bash paths exist on Windows only")
def test_a_git_bash_path_is_read_as_windows_reads_it(repo):
    msys = "/" + repo.drive[0].lower() + repo.as_posix()[2:]
    assert _ask(repo, f"pytest {msys}/tests/unit -q") == suite_governor.REASON


@pytest.mark.parametrize("command", [
    "pytest tests/unit/test_0.py tests/unit/test_1.py",
    "pytest tests/integration",
    "pytest -n auto -k slot",
    "uv run --directory apps/export pytest tests",
    "cd apps/export && pytest -q",  # a bare run in a sub-package runs that sub-package: 2 of 15
    "jacked tests affected -- uv run python -m pytest -q",  # affected chooses, and refuses a whole suite itself
    'grep -E "FAIL|pytest |ok" log.txt',
    "git commit -m 'run pytest later'",
    "cat > notes.txt <<'EOF'\npytest -n auto\nEOF",
    "git commit -F - <<'EOF'\nfix the hook\n\nuv run python -m pytest tests\nEOF",
    "cat <<\\EOF\npytest -n auto\nEOF",
    'grep -rn "jacked tests run --kind full -- pytest" docs/',  # quoting a gate is not running one
    # Claude Code's own commit form, with a code span that starts with a quote: escapes are never read.
    'git commit -m "$(cat <<\'EOF\'\nfix: the `"auto"` value\n\nuv run python -m pytest -n auto\nEOF\n)"',
    'echo "C:\\\\repo\\\\"; git commit -m "note; pytest -n auto"',
])
def test_a_subagent_targeted_run_or_a_mention_is_allowed(repo, command):
    assert _ask(repo, command) is None


def test_a_suite_under_ten_files_is_never_refused(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "tests").mkdir()
    for i in range(suite_size.MIN_FILES - 1):
        (tmp_path / "tests" / f"test_{i}.py").write_text("", encoding="utf-8")
    assert _ask(tmp_path, "pytest -n auto") is None


def test_a_network_path_is_never_read(repo, monkeypatch):
    # The hook runs before the permission check: reading \\host\share would reach the network first.
    def read(*_args):
        raise AssertionError("the hook read a network path")

    def guarded(real):
        def call(self, *args, **kwargs):
            if suite_size.is_remote(str(self)):
                raise AssertionError(f"the hook read {self}")
            return real(self, *args, **kwargs)
        return call

    monkeypatch.setattr(suite_size, "count_test_files", read)
    monkeypatch.setattr(suite_size, "repo_root", read)
    monkeypatch.setattr(Path, "is_dir", guarded(Path.is_dir))
    monkeypatch.setattr(Path, "exists", guarded(Path.exists))
    assert _ask(repo, "pytest //198.51.100.7/share/tests -n auto") is None
    assert _ask(repo, "cd //198.51.100.7/share && pytest") is None
    assert _ask(repo, "pytest '/\\198.51.100.7\\share\\tests' -n auto") is None  # Windows reads /\ as \\


def test_every_run_the_hook_judges_starts_the_hook():
    # Claude Code starts the hook only when an if condition matches: a runner form with no pattern is never judged.
    forms = [*DENIED, "yarn run test:unit", "bun run test", "pnpm exec vitest run", "py -3.12 -m pytest",
             "npm test", "go test ./...", "cargo nextest run", "npx playwright test"]
    patterns = [f"*{word}*" for word in HOOK_WORDS]
    for command in forms:
        assert any(fnmatch.fnmatchcase(command, pattern) for pattern in patterns), command


def test_the_main_session_is_never_denied(repo):
    assert _ask(repo, "pytest -n auto", agent=False) is None


def test_the_hook_doctests_pass():
    # tests/unit/test_module_doctests.py skips jacked.data, where the hook lives.
    assert doctest.testmod(suite_governor).failed == 0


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
    from jacked.testdiet.governor import set_governor, state

    foreign = [{"matcher": "*", "hooks": [{"type": "command", "command": "/x/phi_guard_hook.py"}]},
               {"matcher": "Bash", "hooks": [{"type": "command", "command": "/x/my_bash_check.sh"}]}]
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hooks": {"PreToolUse": foreign}, "env": {"A": "1"}}), encoding="utf-8")
    command = '"C:/b/jacked.EXE" _hook suite_governor'
    with patch("jacked.findbin.find_bin", return_value="C:/b/jacked.EXE"):
        assert set_governor(path, True) is True
        assert set_governor(path, True) is False  # on twice adds nothing
    settings = json.loads(path.read_text(encoding="utf-8"))
    assert state(settings, command) == "on" and settings["env"] == {"A": "1"}
    added = settings["hooks"]["PreToolUse"][2:]
    assert [e["matcher"] for e in added] == ["Bash", "PowerShell"]
    assert added[0]["hooks"][0] == {"type": "command", "if": "Bash(*pytest*)", "command": command, "timeout": 30}

    assert set_governor(path, False) is True
    settings = json.loads(path.read_text(encoding="utf-8"))
    assert settings["hooks"]["PreToolUse"] == foreign and state(settings, command) == "off"


def test_install_brings_an_older_jackeds_entries_up_to_date():
    from jacked.testdiet.governor import entries, refresh, state

    old = entries('"C:/old/jacked.EXE" _hook suite_governor')
    old[0]["hooks"] = old[0]["hooks"][:3]  # fewer runner patterns than this version knows
    settings = {"hooks": {"PreToolUse": old}}
    with patch("jacked.findbin.find_bin", return_value="C:/b/jacked.EXE"):
        assert refresh(settings) is True
        assert state(settings, '"C:/b/jacked.EXE" _hook suite_governor') == "on"
        assert refresh({}) is False  # a governor that is off stays off
