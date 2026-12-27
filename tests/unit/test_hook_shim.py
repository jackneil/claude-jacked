"""Tests for `jacked _hook <name>`: the click command, and the fast path of ``jacked/__main__.py``."""

import errno
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest
from click.testing import CliRunner

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(params=["click command", "program entry"])
def run_hook(request, capsys):
    """Run ``_hook <args>`` through one of its two paths. Returns (exit code, stderr)."""
    from jacked import __main__ as entry
    from jacked import cli

    def run(*args):
        if request.param == "click command":
            result = CliRunner().invoke(cli.main, ["_hook", *args], input="{}")
            return result.exit_code, result.stderr
        # A closed pipe replaces both streams. Put them back here: capsys closes
        # its own streams before a fixture's undo would run.
        with pytest.MonkeyPatch.context() as m, pytest.raises(SystemExit) as stop:
            m.setattr(sys, "argv", ["jacked", "_hook", *args])
            m.setattr(sys, "stdout", sys.stdout)
            m.setattr(sys, "stderr", sys.stderr)
            entry.main()
        return stop.value.code, capsys.readouterr().err

    return run


class TestHookShim:
    def test_dispatches_to_named_hook_module(self, run_hook):
        mock_module = MagicMock()
        with patch("importlib.import_module", return_value=mock_module) as mock_import:
            run_hook("qa_suggest")
        mock_import.assert_called_once_with("jacked.data.hooks.qa_suggest")
        mock_module.main.assert_called_once()

    def test_forwards_extra_argv_to_hook_main(self, run_hook):
        """`jacked _hook qa_suggest --runtime codex` must reach the hook's
        main() as argv (the Codex QA hook reads --runtime)."""
        mock_module = MagicMock()
        with patch("importlib.import_module", return_value=mock_module):
            code, err = run_hook("qa_suggest", "--runtime", "codex")
        assert code == 0, err
        mock_module.main.assert_called_once_with(["--runtime", "codex"])

    def test_no_extra_argv_calls_main_with_no_args(self, run_hook):
        """Hooks invoked without extra argv are still called as main() (no args),
        so no-parameter hook mains keep working."""
        mock_module = MagicMock()
        with patch("importlib.import_module", return_value=mock_module):
            run_hook("session_account_tracker")
        mock_module.main.assert_called_once_with()

    @pytest.mark.parametrize("name", ["nonexistent_xyz", "security_gatekeeper", "../etc"])
    def test_a_name_off_the_list_fails_open_without_import(self, run_hook, name):
        """Retired/unknown hook names must exit 0 (allow) — a stale
        settings.json entry (e.g. the removed security_gatekeeper wired as
        PreToolUse) must never block the user's tool calls. A path never
        becomes a module name."""
        with patch("importlib.import_module") as mock_import:
            code, err = run_hook(name)
        assert code == 0
        assert f"Unknown hook: {name} " in err
        mock_import.assert_not_called()

    @pytest.mark.parametrize(
        ("loaded", "expected"),
        [
            pytest.param(MagicMock(**{"main.return_value": 5}), 0, id="a return value is not an exit code"),
            pytest.param(MagicMock(**{"main.side_effect": SystemExit(3)}), 3, id="the hook exits"),
            pytest.param(MagicMock(**{"main.side_effect": KeyboardInterrupt()}), 1, id="ctrl-c"),
            pytest.param(MagicMock(**{"main.side_effect": BrokenPipeError(errno.EPIPE, "closed")}), 1, id="closed pipe"),
            pytest.param(ImportError("a module is missing"), 1, id="the hook does not import"),
        ],
    )
    def test_the_exit_code_of_a_hook_is_the_same_on_both_paths(self, run_hook, loaded, expected):
        """click turns some of these into an exit code itself. An agent reads exit 2
        as "deny", so the path without click must not invent its own codes, and a
        broken install must not read as a decision."""
        with patch("importlib.import_module", side_effect=[loaded]):  # returns the module, or raises the error
            code, err = run_hook("qa_suggest")
        assert code == expected
        assert "Traceback" not in err

    def test_known_hook_names_accepted(self):
        from jacked.hook_launch import valid_hook_names
        names = valid_hook_names()
        assert "security_gatekeeper" not in names  # retired in 0.70.0
        assert "session_account_tracker" in names
        assert "qa_suggest" in names


def test_a_broken_fast_path_leaves_the_hook_to_the_cli(monkeypatch):
    """The fast path runs on every turn of every user: an error while it reads
    the command line must cost time, never the hook."""
    from jacked import __main__ as entry
    from jacked import hook_launch

    monkeypatch.setattr(hook_launch, "parse_launch", MagicMock(side_effect=RuntimeError("broken")))
    monkeypatch.setattr(sys, "argv", ["jacked", "_hook", "qa_suggest"])
    mock_module = MagicMock()
    with patch("importlib.import_module", return_value=mock_module), pytest.raises(SystemExit) as stop:
        entry.main()
    assert stop.value.code == 0
    mock_module.main.assert_called_once_with()


def test_a_hook_that_started_never_runs_twice(monkeypatch):
    """The CLI must not get a hook that failed on its own: stdin is read, and
    what the hook wrote is written."""
    from jacked import __main__ as entry

    monkeypatch.setattr(sys, "argv", ["jacked", "_hook", "qa_suggest"])
    mock_module = MagicMock(**{"main.side_effect": RuntimeError("a bug in the hook")})
    with patch("importlib.import_module", return_value=mock_module), pytest.raises(RuntimeError, match="a bug"):
        entry.main()
    mock_module.main.assert_called_once_with()


def _console_script() -> str:
    """What the ``jacked`` console script does, from the target that pyproject.toml names."""
    scripts = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    module, function = scripts["jacked"].split(":")
    return f"import sys; from {module} import {function}; sys.exit({function}())"


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(
            lambda: "import runpy; runpy.run_module('jacked', run_name='__main__', alter_sys=True)",
            id="python -m jacked (the native launchers)",
        ),
        pytest.param(_console_script, id="console script"),
    ],
)
def test_a_hook_launch_does_not_import_the_cli(entry, tmp_path):
    """One import added to the fast path, or an entry that goes around it, costs
    0.4 s of CPU in every hook process, and no other test sees it (#466).

    ``session_start`` is the hook that a new session waits for, and its steps
    import most of what the other hooks import. Its output proves that the
    script ran to the end of a step, so an early exit cannot pass as "imported
    nothing". The child prints ``sys.modules`` as it exits: ``-X importtime``
    does not see what ``importlib.import_module`` loads.
    """
    skill = Path.home() / ".claude" / "skills" / "chain-of-command" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("the policy text\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    report = "import atexit, json, sys; atexit.register(lambda: print(json.dumps(list(sys.modules)), file=sys.stderr)); "
    proc = subprocess.run(
        [sys.executable, "-c", report + entry(), "_hook", "session_start"],
        input=json.dumps({"cwd": str(tmp_path)}), capture_output=True, encoding="utf-8", errors="replace",
        timeout=120, cwd=tmp_path, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    imported = set(json.loads(proc.stderr.splitlines()[-1]))
    # The step prints the skill file, or the fixed summary that #403 puts in its place.
    assert "the policy text" in proc.stdout or "CHAIN OF COMMAND (jacked, summary)" in proc.stdout
    assert "jacked.data.hooks.session_start" in imported
    assert not {"jacked.cli", "rich", "click"} & imported


@pytest.mark.skipif(sys.platform != "win32", reason="the encoding rule is for the cp1252 pipes of Windows")
def test_a_hook_that_prints_past_cp1252_still_gets_its_output_out(tmp_path):
    """Under an agent on Windows a hook writes to a cp1252 pipe. Without the
    encoding rule of the launch, one character outside cp1252 kills the hook
    and the session gets none of its output, with no error to read.

    The hook is a stand-in under a real hook name, so the test does not
    depend on what a shipped hook prints: the startup hook stopped printing
    the skill file (#403), and a check that planted a character there went
    blind.
    """
    stand_in = (
        "import sys, types; hook = types.ModuleType('jacked.data.hooks.qa_suggest'); "
        "hook.main = lambda: print('before \\u2192 after'); "
        "sys.modules['jacked.data.hooks.qa_suggest'] = hook; "
    )
    proc = subprocess.run(
        [sys.executable, "-c", stand_in + _console_script(), "_hook", "qa_suggest"],
        input="{}", capture_output=True, encoding="cp1252", errors="replace", timeout=120,
        cwd=tmp_path,  # -c puts the current folder first on the path: never another checkout
        env={**os.environ, "PYTHONPATH": str(REPO), "PYTHONIOENCODING": "cp1252"},
    )
    assert proc.returncode == 0, proc.stderr
    assert "before" in proc.stdout and "after" in proc.stdout
