"""Exercise one advice request without using a model or a real login."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from jacked.advisor import runner


@pytest.fixture(autouse=True)
def _default_advisor_settings(monkeypatch):
    monkeypatch.delenv("JACKED_ADVISOR_CHILD", raising=False)
    for provider in ("CLAUDE", "CODEX", "ANTIGRAVITY", "GROK"):
        for tier in ("QUICK", "DEEP"):
            monkeypatch.delenv(f"JACKED_ADVISOR_{provider}_{tier}_MODEL", raising=False)


@pytest.mark.parametrize(
    "provider,tier,required,home",
    [
        ("claude", "quick", {"--safe-mode", "--tools", "", "haiku", "-p"}, None),
        ("claude", "deep", {"--no-session-persistence", "opus"}, None),
        (
            "codex",
            "quick",
            {
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "cli_auth_credentials_store=file",
                "read-only",
                "model_reasoning_effort=low",
                "-",
            },
            "CODEX_HOME",
        ),
        (
            "grok",
            "deep",
            {
                "--single",
                "--max-turns",
                "1",
                "--no-subagents",
                "--no-memory",
                "--disable-web-search",
                "high",
            },
            "GROK_HOME",
        ),
        (
            "antigravity",
            "quick",
            {
                "--prompt",
                "--disable-slash-commands",
                "--no-server",
                "--sandbox",
                "plan",
                "low",
            },
            "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
        ),
    ],
)
def test_one_isolated_request(monkeypatch, tmp_path, provider, tier, required, home):
    """Neither a shell shim nor another provider should see user input in argv or env."""
    overrides = {
        "CODEX_HOME": str(tmp_path / "codex"),
        "GROK_HOME": str(tmp_path / "grok"),
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
    }
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    for key in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "XAI_API_KEY",
        "GEMINI_API_KEY",
        "NODE_OPTIONS",
        "UNRELATED_SECRET",
    ):
        monkeypatch.setenv(key, "private")
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: None)
    brief = "Check the confirmation step & $(fake) %PATH%\nSecond line"
    binary = str(tmp_path / "with spaces" / "stub.cmd")

    def fake(argv, **kwargs):
        assert Path(kwargs["cwd"]).is_dir() and not list(Path(kwargs["cwd"]).iterdir())
        assert kwargs["stdin"].read().decode("utf-8") == brief
        return subprocess.CompletedProcess(argv, 0, "  Safer flow\n", "private")

    run = Mock(side_effect=fake)
    monkeypatch.setattr(runner, "run_tree", run)
    assert runner.run_advisor(binary, provider, tier, brief) == "Safer flow"
    run.assert_called_once()
    (argv,) = run.call_args.args
    opts = run.call_args.kwargs
    assert required <= set(argv)
    assert binary in argv and brief not in " ".join(argv) and "--bare" not in argv
    assert opts["stdin"].closed and opts["capture"] and 0 < opts["timeout"] <= 300
    assert not Path(opts["cwd"]).exists()
    env = opts["env"]
    assert env["JACKED_ADVISOR_CHILD"] == "1"
    if provider == "claude":
        assert env["JACKED_MEMORY_TRIAGE"] == "1"
        assert {"--strict-mcp-config", "mcp__*", '{"disableAllHooks": true}'} <= set(
            argv
        )
    assert "private" not in env.values()
    assert {key: env[key] for key in overrides if key in env} == (
        {home: overrides[home]} if home else {}
    )


@pytest.mark.parametrize(
    "result,error",
    [
        (None, subprocess.TimeoutExpired(["stub"], 2, output="private")),
        (None, OSError("private")),
        (subprocess.CompletedProcess([], 1, "private", "private"), None),
        (subprocess.CompletedProcess([], 0, " \n", "private"), None),
    ],
)
def test_failure_never_retries_or_prints_diagnostics(monkeypatch, result, error):
    run = Mock(return_value=result, side_effect=error)
    monkeypatch.setattr(runner, "run_tree", run)
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: None)
    with pytest.raises(runner.AdvisorError) as exc:
        runner.run_advisor(sys.executable, "codex", "deep", "private")
    run.assert_called_once()
    assert str(exc.value) and "private" not in str(exc.value)


def test_model_choices_are_scoped_and_never_become_cli_options(monkeypatch):
    monkeypatch.setenv("JACKED_ADVISOR_CODEX_QUICK_MODEL", "small-v2.1")
    quick = runner._arguments("codex", "quick")
    assert quick[quick.index("--model") + 1] == "small-v2.1"
    assert "small-v2.1" not in runner._arguments("codex", "deep")
    assert "small-v2.1" not in runner._arguments("grok", "quick")
    monkeypatch.setenv("JACKED_ADVISOR_GROK_DEEP_MODEL", "--unsafe & other")
    with pytest.raises(runner.AdvisorError):
        runner._arguments("grok", "deep")
    with pytest.raises(runner.AdvisorError, match="shim"):
        runner.run_advisor("a&b.cmd", "claude", "deep", "question")


def test_capture_delivers_utf8_to_stdin(monkeypatch):
    """A real, local Python stub reads a full brief without a model call."""
    script = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    monkeypatch.setattr(runner, "_arguments", lambda *_: ["-I", "-c", script])
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: None)
    brief = "Café ☕\n" + "🌍" * 3992
    assert runner.run_advisor(sys.executable, "grok", "quick", brief) == brief


def test_forbidden_requests_stop_before_launch(monkeypatch):
    run = Mock()
    monkeypatch.setattr(runner, "run_tree", run)
    for provider, tier, prompt in (
        ("unknown", "deep", "question"),
        ("claude", "unknown", "question"),
        ("codex", "quick", "  "),
    ):
        with pytest.raises(runner.AdvisorError):
            runner.run_advisor(sys.executable, provider, tier, prompt)
    monkeypatch.setenv("JACKED_ADVISOR_CHILD", "1")
    with pytest.raises(runner.AdvisorError):
        runner.run_advisor(sys.executable, "grok", "quick", "question")
    run.assert_not_called()
