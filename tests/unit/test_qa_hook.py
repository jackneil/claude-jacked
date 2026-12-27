"""Tests for QA suggestion Stop hook (qa_suggest.py)."""

import json
import os
import subprocess
from unittest.mock import patch

import pytest


class TestHasUiChanges:
    """Test _has_ui_changes() file filtering logic."""

    def test_detects_js_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["src/app.js"]) is True

    def test_detects_tsx_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["components/Button.tsx"]) is True

    def test_detects_css_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["styles/main.css"]) is True

    def test_detects_html_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["index.html"]) is True

    def test_detects_vue_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["App.vue"]) is True

    def test_detects_svelte_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["Page.svelte"]) is True

    def test_detects_scss_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["theme.scss"]) is True

    def test_detects_jinja_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["templates/base.jinja2"]) is True

    def test_ignores_python_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["server.py"]) is False

    def test_ignores_markdown_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["README.md"]) is False

    def test_ignores_yaml_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["config.yaml"]) is False

    def test_empty_list(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes([]) is False

    def test_excludes_node_modules(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["node_modules/react/index.js"]) is False

    def test_excludes_dist(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["dist/bundle.js"]) is False

    def test_excludes_build(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["build/static/app.css"]) is False

    def test_excludes_test_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["Button.test.tsx"]) is False

    def test_excludes_spec_files(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["Button.spec.js"]) is False

    def test_excludes_pycache(self):
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["__pycache__/template.js"]) is False

    def test_mixed_files_with_one_ui(self):
        """Returns True if at least one file is a non-excluded UI file."""
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert _has_ui_changes(["server.py", "README.md", "app.jsx"]) is True

    def test_all_excluded_ui_files(self):
        """All UI-extension files are in excluded dirs."""
        from jacked.data.hooks.qa_suggest import _has_ui_changes

        assert (
            _has_ui_changes(["node_modules/x.js", "dist/y.css", "z.test.tsx"]) is False
        )


class TestShouldSuggest:
    """Test _should_suggest() gating logic."""

    def test_returns_true_with_ui_changes(self, tmp_path):
        """Suggests when UI changes exist and no dedup file."""
        from jacked.data.hooks.qa_suggest import _should_suggest

        cwd = str(tmp_path)
        # Create a fake .git dir
        (tmp_path / ".git").mkdir()

        # Explicitly clear subagent env vars to prevent flakes in CI
        env_clear = {
            "CLAUDE_CODE_PARENT_SESSION_ID": "",
            "CLAUDE_CODE_AGENT_TYPE": "",
        }
        with patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ), patch.dict(os.environ, env_clear, clear=False):
            # Remove keys (empty string still passes the `or` check, so pop them)
            os.environ.pop("CLAUDE_CODE_PARENT_SESSION_ID", None)
            os.environ.pop("CLAUDE_CODE_AGENT_TYPE", None)
            assert _should_suggest("test-session", cwd, tmp_path / "dedup") is True

    def test_returns_false_when_no_git_dir(self, tmp_path):
        """Early-exits when cwd has no .git directory."""
        from jacked.data.hooks.qa_suggest import _should_suggest

        cwd = str(tmp_path)
        # No .git dir

        result = _should_suggest("test-session", cwd, tmp_path / "dedup")
        assert result is False

    def test_returns_false_when_dedup_file_exists(self, tmp_path):
        """Skips when already suggested this session."""
        from jacked.data.hooks.qa_suggest import _should_suggest

        cwd = str(tmp_path)
        (tmp_path / ".git").mkdir()
        dedup_path = tmp_path / "dedup"
        dedup_path.write_text("already suggested")

        with patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ):
            assert _should_suggest("test-session", cwd, dedup_path) is False

    def test_returns_false_for_subagent(self, tmp_path):
        """Suppresses for subagents (CLAUDE_CODE_PARENT_SESSION_ID set)."""
        from jacked.data.hooks.qa_suggest import _should_suggest

        cwd = str(tmp_path)
        (tmp_path / ".git").mkdir()

        with patch.dict(
            os.environ, {"CLAUDE_CODE_PARENT_SESSION_ID": "parent-123"}
        ), patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ):
            assert _should_suggest("test-session", cwd, tmp_path / "dedup") is False

    def test_returns_false_for_agent_type(self, tmp_path):
        """Suppresses for subagents (CLAUDE_CODE_AGENT_TYPE set)."""
        from jacked.data.hooks.qa_suggest import _should_suggest

        cwd = str(tmp_path)
        (tmp_path / ".git").mkdir()

        with patch.dict(os.environ, {"CLAUDE_CODE_AGENT_TYPE": "reviewer"}), patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ):
            assert _should_suggest("test-session", cwd, tmp_path / "dedup") is False

    def test_a_subagent_payload_gets_no_suggestion(self, tmp_path, monkeypatch, capsys):
        """``agent_id`` in the hook input suppresses it with no env var set (#404).
        Through main(), so the payload must reach the check."""
        from jacked.data.hooks import qa_suggest

        (tmp_path / ".git").mkdir()
        monkeypatch.setattr(qa_suggest, "DEDUP_DIR", str(tmp_path))
        monkeypatch.setattr(qa_suggest, "_get_changed_files", lambda cwd: ["src/app.js"])
        payload = {"hook_event_name": "Stop", "session_id": "s1", "cwd": str(tmp_path), "agent_id": "a1"}

        with patch("sys.stdin") as stdin:
            stdin.read.return_value = json.dumps(payload)
            qa_suggest.main([])

        assert capsys.readouterr().out == ""

    def test_returns_false_when_no_ui_changes(self, tmp_path):
        """No suggestion when only non-UI files changed."""
        from jacked.data.hooks.qa_suggest import _should_suggest

        cwd = str(tmp_path)
        (tmp_path / ".git").mkdir()

        with patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["server.py", "README.md"],
        ):
            assert _should_suggest("test-session", cwd, tmp_path / "dedup") is False


class TestGetChangedFiles:
    """Test _get_changed_files() handling of the diff calls.

    The git_guard config read is stubbed here (its own tests are in
    test_git_guard.py and TestChangedFilesInAnUntrustedRepo), and
    ``run_git`` is replaced, so the fake sees only the diff calls.
    """

    @pytest.fixture(autouse=True)
    def _guard_env(self, monkeypatch):
        from jacked.data.hooks import qa_suggest

        monkeypatch.setattr(qa_suggest, "guarded_git_env", lambda *a, **k: {"GIT_OPTIONAL_LOCKS": "0"})

    @staticmethod
    def _fake(monkeypatch, *results):
        """Replace run_git: each call takes the next (exit code, stdout) or raises it."""
        from jacked.data.hooks import qa_suggest

        calls = []
        queue = list(results)

        def run(argv, *, name, env, timeout, consumer, cwd=None):
            calls.append({"argv": list(argv), "timeout": timeout, "cwd": cwd})
            result = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(result, BaseException):
                raise result
            code, stdout = result
            if stdout and not consumer.feed(stdout):
                return -9
            consumer.close()
            return code

        monkeypatch.setattr(qa_suggest, "run_git", run)
        return calls

    def test_returns_file_list(self, tmp_path, monkeypatch):
        from jacked.data.hooks.qa_suggest import _get_changed_files

        calls = self._fake(monkeypatch, (0, b"src/app.js\nstyles/main.css\n"))
        files = _get_changed_files(str(tmp_path))

        assert files == ["src/app.js", "styles/main.css"]
        assert calls[0]["timeout"] == 5
        assert calls[0]["cwd"] == str(tmp_path)

    def test_returns_empty_on_subprocess_error(self, tmp_path, monkeypatch):
        from jacked.data.hooks.qa_suggest import _get_changed_files

        self._fake(monkeypatch, subprocess.TimeoutExpired(cmd="git", timeout=5))
        assert _get_changed_files(str(tmp_path)) == []

    def test_returns_empty_on_nonzero_exit(self, tmp_path, monkeypatch):
        from jacked.data.hooks.qa_suggest import _get_changed_files

        # Both HEAD and --cached fail
        self._fake(monkeypatch, (128, b""))
        assert _get_changed_files(str(tmp_path)) == []

    def test_falls_back_to_cached_on_head_failure(self, tmp_path, monkeypatch):
        """When HEAD doesn't exist (zero-commit repo), falls back to --cached."""
        from jacked.data.hooks.qa_suggest import _get_changed_files

        calls = self._fake(monkeypatch, (128, b""), (0, b"src/index.tsx\n"))
        files = _get_changed_files(str(tmp_path))

        assert files == ["src/index.tsx"]
        assert len(calls) == 2
        assert "--cached" in calls[1]["argv"]

    def test_a_list_over_the_output_limit_keeps_its_complete_lines(
        self, tmp_path, monkeypatch, caplog
    ):
        import logging

        from jacked import git_guard
        from jacked.data.hooks.qa_suggest import _get_changed_files

        monkeypatch.setattr(git_guard, "OUTPUT_LIMIT", 20)
        self._fake(monkeypatch, (0, b"src/a.js\nsrc/b.css\nsrc/c.tsx\n"))
        caplog.set_level(logging.DEBUG, logger="jacked.data.hooks.qa_suggest")

        assert _get_changed_files(str(tmp_path)) == ["src/a.js", "src/b.css"]
        assert any("cut at 20 bytes" in r.getMessage() for r in caplog.records)


class TestSuggestionMessageRuntime:
    """Test the runtime-specific systemMessage wording (Claude vs Codex)."""

    def test_default_message_unchanged(self):
        """The default (Claude) message keeps the /qa slash-command wording."""
        from jacked.data.hooks.qa_suggest import _suggestion_message

        msg = _suggestion_message("claude")
        assert msg == (
            "UI files were modified in this session. "
            "Run /qa to browser-test the changes, "
            "or /qa <url> to specify the app URL."
        )

    def test_codex_message_uses_dollar_qa_not_slash_qa(self):
        """Codex has no /qa slash command; skills are invoked as $qa."""
        from jacked.data.hooks.qa_suggest import _suggestion_message

        msg = _suggestion_message("codex")
        assert "$qa" in msg
        assert "/qa" not in msg
        assert msg == (
            "UI files were modified in this session. "
            "Run the $qa skill to browser-test the changes "
            "(or pass the app URL as its argument)."
        )

    def test_unknown_runtime_falls_back_to_claude(self):
        from jacked.data.hooks.qa_suggest import _suggestion_message

        assert _suggestion_message("codex") != _suggestion_message("borg")
        assert "/qa" in _suggestion_message("borg")


class TestParseRuntime:
    """Test --runtime argv parsing (tolerant, never crashes the hook)."""

    def test_parses_codex(self):
        from jacked.data.hooks.qa_suggest import _parse_runtime

        assert _parse_runtime(["--runtime", "codex"]) == "codex"

    def test_defaults_to_claude(self):
        from jacked.data.hooks.qa_suggest import _parse_runtime

        assert _parse_runtime([]) == "claude"

    def test_ignores_unknown_extra_argv(self):
        """The shim may forward stray tokens; unknowns are ignored, not fatal."""
        from jacked.data.hooks.qa_suggest import _parse_runtime

        assert _parse_runtime(["_hook", "qa_suggest", "--runtime", "codex"]) == "codex"
        assert _parse_runtime(["_hook", "qa_suggest"]) == "claude"

    def test_unrecognized_value_falls_back_to_claude(self):
        from jacked.data.hooks.qa_suggest import _parse_runtime

        assert _parse_runtime(["--runtime", "nonsense"]) == "claude"


class TestMainEndToEnd:
    """Test main() with mocked stdin and stdout."""

    @pytest.fixture(autouse=True)
    def _clear_subagent_env(self):
        """Prevent flakes when tests run inside a Claude Code subagent."""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLAUDE_CODE_PARENT_SESSION_ID", None)
            os.environ.pop("CLAUDE_CODE_AGENT_TYPE", None)
            yield

    def test_emits_suggestion_on_ui_changes(self, tmp_path, capsys):
        from jacked.data.hooks.qa_suggest import main

        input_data = json.dumps(
            {
                "hook_event_name": "Stop",
                "session_id": "test-session-e2e",
                "cwd": str(tmp_path),
            }
        )
        (tmp_path / ".git").mkdir()
        dedup_dir = tmp_path / "dedup_dir"
        dedup_dir.mkdir()

        with patch("sys.stdin") as mock_stdin, patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ), patch(
            "jacked.data.hooks.qa_suggest.DEDUP_DIR", str(dedup_dir)
        ):
            mock_stdin.read.return_value = input_data
            main()

        captured = capsys.readouterr()
        output = json.loads(captured.out)
        assert "systemMessage" in output
        assert "/qa" in output["systemMessage"]

    def test_emits_codex_message_with_runtime_flag(self, tmp_path, capsys):
        """main(["--runtime", "codex"]) emits the $qa (Codex) wording."""
        from jacked.data.hooks.qa_suggest import main

        input_data = json.dumps(
            {
                "hook_event_name": "Stop",
                "session_id": "test-session-codex",
                "cwd": str(tmp_path),
            }
        )
        (tmp_path / ".git").mkdir()
        dedup_dir = tmp_path / "dedup_dir"
        dedup_dir.mkdir()

        with patch("sys.stdin") as mock_stdin, patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ), patch(
            "jacked.data.hooks.qa_suggest.DEDUP_DIR", str(dedup_dir)
        ):
            mock_stdin.read.return_value = input_data
            main(["--runtime", "codex"])

        output = json.loads(capsys.readouterr().out)
        assert "$qa" in output["systemMessage"]
        assert "/qa" not in output["systemMessage"]

    def test_dedup_prevents_second_suggestion(self, tmp_path, capsys):
        """Second call with same session ID should not emit suggestion."""
        from jacked.data.hooks.qa_suggest import main

        input_data = json.dumps(
            {
                "hook_event_name": "Stop",
                "session_id": "test-dedup-session",
                "cwd": str(tmp_path),
            }
        )
        (tmp_path / ".git").mkdir()
        dedup_dir = tmp_path / "dedup_dir"
        dedup_dir.mkdir()

        with patch("sys.stdin") as mock_stdin, patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ), patch(
            "jacked.data.hooks.qa_suggest.DEDUP_DIR", str(dedup_dir)
        ):
            # First call — should emit
            mock_stdin.read.return_value = input_data
            main()

        first = capsys.readouterr()
        assert json.loads(first.out)["systemMessage"]

        with patch("sys.stdin") as mock_stdin, patch(
            "jacked.data.hooks.qa_suggest._get_changed_files",
            return_value=["src/app.js"],
        ), patch(
            "jacked.data.hooks.qa_suggest.DEDUP_DIR", str(dedup_dir)
        ):
            # Second call — dedup file exists, should NOT emit
            mock_stdin.read.return_value = input_data
            main()

        second = capsys.readouterr()
        assert second.out.strip() == ""

    def test_ignores_non_stop_events(self, tmp_path, capsys):
        from jacked.data.hooks.qa_suggest import main

        input_data = json.dumps(
            {
                "hook_event_name": "SessionStart",
                "session_id": "test-session-ignore",
                "cwd": str(tmp_path),
            }
        )

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = input_data
            main()

        captured = capsys.readouterr()
        assert captured.out.strip() == ""

    def test_handles_empty_stdin(self, capsys):
        from jacked.data.hooks.qa_suggest import main

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = ""
            main()

        captured = capsys.readouterr()
        assert captured.out.strip() == ""

    def test_handles_invalid_json(self, capsys):
        from jacked.data.hooks.qa_suggest import main

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = "not json"
            main()

        captured = capsys.readouterr()
        assert captured.out.strip() == ""


# --------------------------------------------------------------------------- #
# _get_changed_files() reads an untrusted checkout through jacked.git_guard
# --------------------------------------------------------------------------- #

requires_git = pytest.mark.skipif(
    __import__("shutil").which("git") is None, reason="drives the real git binary"
)


@pytest.fixture
def git_root(tmp_path, monkeypatch):
    """A folder for throwaway repos, with a hermetic git config."""
    (tmp_path / "gitconfig").write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{key}_NAME", "test")
        monkeypatch.setenv(f"{key}_EMAIL", "test@example.com")
    return tmp_path


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo_with(root, files):
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


@requires_git
class TestChangedFilesInAnUntrustedRepo:
    def test_a_real_ui_change_is_found(self, git_root):
        from jacked.data.hooks.qa_suggest import _get_changed_files

        repo = _repo_with(git_root, {"app.js": "one\n", "server.py": "x\n"})
        (repo / "app.js").write_text("two\n", encoding="utf-8")
        assert _get_changed_files(str(repo)) == ["app.js"]

    def test_a_repo_with_no_commits_lists_the_staged_files(self, git_root):
        from jacked.data.hooks.qa_suggest import _get_changed_files

        repo = git_root / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        (repo / "new.css").write_text("a{}\n", encoding="utf-8")
        _git(repo, "add", "new.css")
        assert _get_changed_files(str(repo)) == ["new.css"]

    @pytest.mark.skipif(
        __import__("sys").platform == "win32", reason="the fake clean filter is a shebang script"
    )
    def test_a_repo_config_cannot_make_the_diff_run_a_clean_filter(self, git_root):
        from jacked.data.hooks.qa_suggest import _get_changed_files
        from tests._platform import write_python_shim

        repo = _repo_with(git_root, {"app.js": "same\n"})
        marker = git_root / "clean-ran.txt"
        shim = write_python_shim(
            git_root, "fake-clean",
            "import pathlib, shutil, sys\n"
            f"pathlib.Path({str(marker)!r}).write_text('ran', encoding='utf-8')\n"
            "shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer)\n",
        )
        _git(repo, "config", "filter.evil.clean", str(shim))
        _git(repo, "config", "filter.evil.required", "true")
        (repo / ".git" / "info" / "attributes").write_text("* filter=evil\n", encoding="utf-8")
        stamp = os.stat(repo / "app.js").st_mtime + 120
        os.utime(repo / "app.js", (stamp, stamp))  # same content, new mtime
        # Precondition: a plain git diff in this repo runs the filter.
        subprocess.run(
            ["git", "-C", str(repo), "diff", "--name-only", "HEAD"], capture_output=True,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}, check=False, timeout=60,
        )
        assert marker.exists(), "git did not run the filter; the test cannot prove anything"
        marker.unlink()

        assert _get_changed_files(str(repo)) == []
        assert not marker.exists(), "the hook ran the repository's clean filter"

    def test_no_diff_runs_when_the_filter_drivers_cannot_be_read(self, git_root, monkeypatch):
        from jacked.data.hooks import qa_suggest

        repo = _repo_with(git_root, {"app.js": "one\n"})
        (repo / "app.js").write_text("two\n", encoding="utf-8")
        monkeypatch.setattr(qa_suggest, "guarded_git_env", lambda *a, **k: None)
        assert qa_suggest._get_changed_files(str(repo)) == []

    def test_the_diff_carries_the_guard_arguments(self, git_root, monkeypatch):
        from jacked import git_guard
        from jacked.data.hooks import qa_suggest

        repo = _repo_with(git_root, {"app.js": "one\n"})
        seen = []
        real_run = qa_suggest.run_git

        def spy(argv, **kwargs):
            seen.append((list(argv), kwargs.get("env") or {}))
            return real_run(argv, **kwargs)

        monkeypatch.setattr(qa_suggest, "run_git", spy)
        qa_suggest._get_changed_files(str(repo))
        diffs = [(argv, env) for argv, env in seen if "diff" in argv]
        assert diffs
        for argv, env in diffs:
            assert tuple(argv[1:1 + len(git_guard.GIT_CONFIG_OVERRIDE_ARGS)]) == (
                git_guard.GIT_CONFIG_OVERRIDE_ARGS
            )
            assert "--ignore-submodules=dirty" in argv
            assert env.get("GIT_OPTIONAL_LOCKS") == "0"
