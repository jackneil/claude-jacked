"""Tests for the chain-of-command SessionStart auto-load hook.

Covers the hook module (the injected digest + silence when the skill file is
absent) and the cli.py remove/registration plumbing. INSTALL coverage lives in
tests/unit/test_session_start_hook.py: the policy is injected by the single
combined SessionStart entry now, not by an entry of its own.
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

# The exact injected text (#403). It is one block of the session preamble, so
# each byte of it costs context in every session.
DIGEST_TEXT = """\
=== CHAIN OF COMMAND (jacked, summary) ===
This dispatch policy is active for the session. Apply it without announcing it; the user's instruction wins. Full text: run /chain-of-command.
- The main loop keeps understanding, plans, dispatch prompts, and judging and verifying what comes back. It never delegates those.
- Before any fan-out, name the /dcr tier and stay inside its agent budget, counting every agent: SMALL at most 4, MEDIUM at most 8, LARGE at most 16.
- Set a model on every dispatch: opus for code, tests and review from a plan; haiku or sonnet for pure locate and sweep; fable only for security audits of our own code and for UI design judgment.
- Set an effort on every Workflow agent: medium to build or review, low to locate.
- Two review waves at most. A wave with a dead agent is incomplete, not clean.
- Agent output is a draft until the main loop reads the diff or runs the gate.
- Before a fan-out of more than 4 agents, run `jacked usage --json --provider claude`; above 60 percent on the tightest window, wait for its reset.
- Targeted tests per milestone; the full suite once per goal, at the end."""

FRONTMATTER_SKILL = (
    "---\n"
    "name: chain-of-command\n"
    "description: test dispatch policy\n"
    "---\n"
    "\n"
    "SENTINEL_BODY_LINE the policy body starts here\n"
)


def _write_fake_skill(home: Path) -> Path:
    """Create a fake ~/.claude/skills/chain-of-command/SKILL.md under `home`."""
    skill_dir = home / ".claude" / "skills" / "chain-of-command"
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(FRONTMATTER_SKILL, encoding="utf-8")
    return skill_file


class TestStripFrontmatter:
    def test_strips_leading_yaml_block(self):
        from jacked.data.hooks.chain_of_command_context import _strip_frontmatter

        assert _strip_frontmatter("---\nname: x\n---\nbody") == "body"

    def test_returns_unchanged_without_frontmatter(self):
        from jacked.data.hooks.chain_of_command_context import _strip_frontmatter

        assert _strip_frontmatter("no frontmatter here") == "no frontmatter here"

    def test_no_closing_fence_returns_unchanged(self):
        from jacked.data.hooks.chain_of_command_context import _strip_frontmatter

        text = "---\nname: x\nstill going"
        assert _strip_frontmatter(text) == text


class TestHookMain:
    def test_prints_the_digest_and_never_the_installed_skill_body(
        self, tmp_path, capsys, monkeypatch
    ):
        """The skill file is only the on/off switch: an old or hand-edited one
        must not put its text in the output (#403)."""
        from jacked.data.hooks import chain_of_command_context as hook

        _write_fake_skill(tmp_path)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = '{"hook_event_name": "SessionStart"}'
            hook.main()

        assert capsys.readouterr().out == DIGEST_TEXT + "\n"

    def test_prints_nothing_inside_a_subagent(self, tmp_path, capsys, monkeypatch):
        """Wiring from before the combined hook still calls this entry, and a
        subagent's compaction fires it with ``agent_id`` in the payload (#404)."""
        from jacked.data.hooks import chain_of_command_context as hook

        _write_fake_skill(tmp_path)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = '{"hook_event_name": "SessionStart", "agent_id": "a1"}'
            hook.main()

        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("content", ["", "  \n\n", "---\nname: chain-of-command\n---\n\n"])
    def test_prints_nothing_when_the_skill_file_has_no_body(
        self, tmp_path, monkeypatch, content
    ):
        from jacked.data.hooks import chain_of_command_context as hook

        _write_fake_skill(tmp_path).write_text(content, encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        assert hook.render() == ""

    def test_prints_nothing_when_the_skill_file_is_unreadable(self, tmp_path, monkeypatch):
        from jacked.data.hooks import chain_of_command_context as hook

        _write_fake_skill(tmp_path).write_bytes(b"\xff\xfe not utf-8 \xff")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        assert hook.render() == ""

    def test_prints_nothing_when_skill_absent(self, tmp_path, capsys, monkeypatch):
        from jacked.data.hooks import chain_of_command_context as hook

        # tmp_path has no .claude/skills/chain-of-command/SKILL.md.
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = '{"hook_event_name": "SessionStart"}'
            hook.main()

        assert capsys.readouterr().out == ""

    def test_tolerates_garbage_stdin(self, tmp_path, capsys, monkeypatch):
        from jacked.data.hooks import chain_of_command_context as hook

        _write_fake_skill(tmp_path)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = "this is not json at all {{{"
            hook.main()

        # Garbage stdin is discarded; the digest is still injected.
        assert capsys.readouterr().out == DIGEST_TEXT + "\n"

    def test_tolerates_empty_stdin(self, tmp_path, capsys, monkeypatch):
        from jacked.data.hooks import chain_of_command_context as hook

        _write_fake_skill(tmp_path)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        with patch("sys.stdin") as mock_stdin:
            mock_stdin.read.return_value = ""
            hook.main()

        assert capsys.readouterr().out == DIGEST_TEXT + "\n"


SHIPPED_SKILL = (
    Path(__file__).resolve().parents[2]
    / "jacked" / "data" / "skills" / "chain-of-command" / "SKILL.md"
)

# Each figure and model lane of the digest, and the words that carry it in the shipped policy:
# (digest words, SKILL.md words). A change on one side only fails the test.
TIED_FIGURES = (
    # The period is a part of the tie: "at most 16" is also in "at most 160".
    ("SMALL at most 4, MEDIUM at most 8, LARGE at most 16.",
     "SMALL at most 4, MEDIUM at most 8, LARGE at most 16."),
    ("Before a fan-out of more than 4 agents, run `jacked usage --json --provider claude`",
     "Before a fan-out of more than 4 agents, run `jacked usage --json --provider claude`"),
    ("above 60 percent", "Above 60 percent"),
    ("Two review waves at most", "Two review waves, maximum"),
    ("medium to build or review, low to locate",
     "'medium' for build and review, 'low' for locate and sweep"),
    ("opus for code, tests and review from a plan",
     '**Opus (`model: "opus"`), volume work:** code from an established plan; tests,'),
    ("haiku or sonnet for pure locate and sweep",
     '**Cheap tier, pure hunting:** `model: "haiku"` for mechanical locate/sweep'),
    ("haiku or sonnet for pure locate and sweep", '`model: "sonnet"` for bulk read-and-filter'),
    ("fable only for security audits of our own code",
     '**Stays on Fable** (inline, or `model: "fable"` when it needs fan-out):\n- **Security audits of code we own**'),
    ("for UI design judgment", "- **UI and visual-design judgment**"),
)


class TestDigest:
    def test_every_figure_and_lane_of_the_digest_is_in_the_shipped_policy(self):
        import re

        from jacked.data.hooks.chain_of_command_context import DIGEST

        policy = SHIPPED_SKILL.read_text(encoding="utf-8")
        rest = DIGEST
        for in_digest, in_policy in TIED_FIGURES:
            assert in_digest in DIGEST
            assert in_policy in policy
            rest = rest.replace(in_digest, "")
        # A new figure in the digest needs its own tie above.
        assert re.findall(r"\d+", rest) == []

    def test_the_digest_is_short_and_has_no_em_dash(self):
        from jacked.data.hooks.chain_of_command_context import DIGEST, PREAMBLE

        assert len(DIGEST) <= 1300
        assert DIGEST.startswith(PREAMBLE + "\n- ")
        assert "\u2014" not in DIGEST


class TestRemove:
    def test_removes_only_our_entry(self, tmp_path):
        from jacked.cli import _remove_chain_of_command_hook

        settings_path = tmp_path / "settings.json"
        foreign_cmd = "/usr/local/bin/my-own-startup-script.sh"
        ours_cmd = '"/fake/bin/jacked" _hook chain_of_command_context'
        settings = {
            "hooks": {
                "SessionStart": [
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": foreign_cmd}],
                    },
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": ours_cmd}],
                    },
                ]
            }
        }
        settings_path.write_text(json.dumps(settings))

        assert _remove_chain_of_command_hook(settings_path) is True

        remaining = json.loads(settings_path.read_text())["hooks"]["SessionStart"]
        assert len(remaining) == 1
        assert remaining[0]["hooks"][0]["command"] == foreign_cmd

    def test_leaves_session_tracker_entry_intact(self, tmp_path):
        from jacked.cli import _remove_chain_of_command_hook

        settings_path = tmp_path / "settings.json"
        tracker_cmd = '"/fake/bin/jacked" _hook session_account_tracker'
        ours_cmd = '"/fake/bin/jacked" _hook chain_of_command_context'
        settings = {
            "hooks": {
                "SessionStart": [
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": tracker_cmd}],
                    },
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": ours_cmd}],
                    },
                ]
            }
        }
        settings_path.write_text(json.dumps(settings))

        assert _remove_chain_of_command_hook(settings_path) is True

        remaining = json.loads(settings_path.read_text())["hooks"]["SessionStart"]
        assert len(remaining) == 1
        assert "session_account_tracker" in remaining[0]["hooks"][0]["command"]

    def test_noop_when_no_entry(self, tmp_path):
        from jacked.cli import _remove_chain_of_command_hook

        settings_path = tmp_path / "settings.json"
        settings_path.write_text(json.dumps({"hooks": {"SessionStart": []}}))
        assert _remove_chain_of_command_hook(settings_path) is False

    def test_noop_when_settings_missing(self, tmp_path):
        from jacked.cli import _remove_chain_of_command_hook

        settings_path = tmp_path / "does-not-exist.json"
        assert _remove_chain_of_command_hook(settings_path) is False


class TestHookRegistration:
    def test_hook_is_in_valid_hook_names(self):
        from jacked.hook_launch import valid_hook_names

        assert "chain_of_command_context" in valid_hook_names()
