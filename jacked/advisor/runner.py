"""One non-interactive advisor turn using the already checked CLI login."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from jacked.findbin import build_cli_env, cli_exec_argv
from jacked.proctree import run_tree
from jacked.public_errors import PublicError
from jacked.winproc import system_root


class AdvisorError(PublicError):
    """A fixed message, safe to return even if the CLI printed private data."""


# No project settings, external tools, or saved threads for a text-only question.
_CODEX_EXEC = (
    "exec",
    "--ignore-user-config",
    "--ephemeral",
    "--skip-git-repo-check",
    "--sandbox",
    "read-only",
    "--no-subagents",
    "--disable",
    "apps",
    "--disable",
    "shell_tool",
    "--disable",
    "unified_exec",
    "-c",
    "web_search=disabled",
    "-c",
    "forced_login_method=chatgpt",
    "-c",
    "cli_auth_credentials_store=file",
)


def model_for(provider: str, tier: str) -> str | None:
    """An optional subscription model ID, safe also for Windows command shims."""
    key = f"JACKED_ADVISOR_{provider.upper()}_{tier.upper()}_MODEL"
    model = os.getenv(key)
    if model is not None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", model):
            raise AdvisorError(f"Invalid model ID in {key}.")
        return model
    if provider == "claude":
        return "opus" if tier == "deep" else "haiku"
    return None


def _arguments(provider: str, tier: str) -> list[str]:
    # Version-independent model aliases where available. Otherwise retain the
    # CLI's supported model and adjust effort without probing it with a turn.
    effort = "high" if tier == "deep" else "low"
    model = model_for(provider, tier)
    choice = ["--model", model] if model else []
    if provider == "codex":
        return [*_CODEX_EXEC, *choice, "-c", f"model_reasoning_effort={effort}", "-"]
    if provider == "grok":
        return [
            "--no-memory",
            "--no-subagents",
            "--disable-web-search",
            "--permission-mode",
            "dontAsk",
            "--tools",
            "",
            "--max-turns",
            "1",
            *choice,
            "--reasoning-effort",
            effort,
            "--single",
        ]
    if provider == "antigravity":
        return [
            "--no-server",
            "--sandbox",
            "--mode",
            "plan",
            "--disable-slash-commands",
            *choice,
            "--effort",
            effort,
            "--prompt",
        ]
    raise AdvisorError("Unsupported advisor.")


_LOGIN_ENV = {
    "claude": (),
    "codex": ("CODEX_HOME",),
    "grok": ("GROK_HOME",),
    "antigravity": ("AGY_CLI_FORCE_FILE_TOKEN_STORAGE",),
}


def _environment(binary: str, provider: str) -> dict[str, str]:
    # Forward only OS essentials and the same provider home as the login check.
    # In particular, never carry API keys, provider overrides or NODE_OPTIONS.
    keys = (
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TEMP",
        "TMP",
        "TMPDIR",
        "DBUS_SESSION_BUS_ADDRESS",
        "XDG_RUNTIME_DIR",
        "APPDATA",
        "LOCALAPPDATA",
        *_LOGIN_ENV[provider],
    )
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(HOME=str(Path.home()), JACKED_ADVISOR_CHILD="1")
    if provider == "claude":
        from jacked.memory.capture import TRIAGE_ENV

        env[TRIAGE_ENV] = "1"
    if sys.platform == "win32":
        root = system_root()
        env.update(
            USERPROFILE=env["HOME"],
            SystemRoot=root,
            WINDIR=root,
            PATH=str(Path(root) / "System32"),
        )
    else:
        env["PATH"] = os.defpath
    return build_cli_env(binary, base_env=env)


def run_advisor(binary: str, provider: str, tier: str, prompt: str) -> str:
    """Run a single trusted CLI in a fresh directory. Never retry or relay stderr."""
    if os.environ.get("JACKED_ADVISOR_CHILD"):
        raise AdvisorError("Nested advisor calls are disabled.")
    if tier not in ("quick", "deep") or not prompt.strip():
        raise AdvisorError("Invalid advisor request.")
    if binary.lower().endswith((".cmd", ".bat")) and re.search(
        r'[&|<>^%!"\r\n]', binary
    ):
        raise AdvisorError("Unsupported command shim path.")

    if provider == "claude":
        from jacked.memory.capture import call_claude

        # Safe mode retains subscription login. Bare mode disables it.
        def launch(args: list[str], text: str) -> str:
            return _run(binary, provider, tier, ["--safe-mode", *args], text)

        model = model_for(provider, tier)
        assert model is not None  # Claude always has a tier alias.
        answer, _ = call_claude(prompt, model, launch=launch)
        if not answer:
            raise AdvisorError("The advisor returned no advice.")
        return answer
    return _run(binary, provider, tier, _arguments(provider, tier), prompt)


def _run(binary: str, provider: str, tier: str, args: list[str], prompt: str) -> str:
    try:
        argv = cli_exec_argv(binary, *args)
        # On Windows communicate(input) can block writing before its timeout
        # starts if the child never reads. Hand off a ready, delete-on-close
        # stream so the timeout covers even a CLI stalled during startup.
        with (
            tempfile.TemporaryDirectory(prefix="jacked-advisor-") as work,
            tempfile.TemporaryFile() as question,
        ):
            question.write(prompt.encode("utf-8"))
            question.seek(0)
            completed = run_tree(
                argv,
                cwd=work,
                env=_environment(binary, provider),
                capture=True,
                stdin=question,
                timeout=180 if tier == "deep" else 90,
            )
    except subprocess.TimeoutExpired:
        raise AdvisorError("The advisor timed out.") from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise AdvisorError("Could not run the advisor CLI.") from None
    if completed.returncode:
        raise AdvisorError("The advisor CLI failed.")
    answer = completed.stdout.strip()
    if not answer:
        raise AdvisorError("The advisor returned no advice.")
    return answer
