"""Tests for jacked.antigravity.installer, _managed, _generate, and qa_suggest."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from jacked import agent_catalog
from jacked.antigravity import _managed, installer


def test_install_handles_zero_byte_mcp_preserves_passerjack_and_is_idempotent(tmp_path):
    cfg_dir = tmp_path / ".gemini" / "config"
    cfg_dir.mkdir(parents=True)
    # Real Antigravity fresh install creates a 0-byte mcp_config.json!
    (cfg_dir / "mcp_config.json").write_text("", encoding="utf-8")
    (cfg_dir / "hooks.json").write_text(
        json.dumps({"passerjack": {"enabled": True, "SessionStart": [{"command": "pj"}]}}),
        encoding="utf-8",
    )
    (tmp_path / ".gemini" / "GEMINI.md").write_text("# My Personal Rules\nKeep it simple.\n", encoding="utf-8")

    summary = installer.install_for_antigravity(home=tmp_path)
    assert summary["skills"] > 0
    assert summary["agents"] == len(agent_catalog.CORE_AGENTS)
    assert summary["rules"] == "updated"
    assert summary["mcp"] == "created"
    assert summary["hooks"] == "updated"
    assert summary["skipped"] == []

    # GEMINI.md preserves user rules + rewrites CLAUDE.md references.
    gem_md = (tmp_path / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
    assert "Keep it simple." in gem_md
    assert _managed.BEHAVIOR_START in gem_md
    assert "Antigravity runtime adapter" in gem_md

    # Agent files strip Claude-only model:/tools: frontmatter.
    reviewer_md = (cfg_dir / "agents" / "double-check-reviewer.md").read_text(encoding="utf-8")
    assert "model:" not in reviewer_md.split("---", 2)[1]
    assert "tools:" not in reviewer_md.split("---", 2)[1]

    # Claude-only skills are excluded.
    assert not (tmp_path / ".agents" / "skills" / "chain-of-command").exists()
    assert not (tmp_path / ".agents" / "skills" / "recover").exists()

    # hooks.json keeps PasserJack untouched and installs flat PostInvocation handler.
    hooks_data = json.loads((cfg_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "passerjack" in hooks_data
    assert hooks_data["passerjack"]["enabled"] is True
    assert isinstance(hooks_data["jacked-qa-suggest"]["PostInvocation"], list)
    assert "type" in hooks_data["jacked-qa-suggest"]["PostInvocation"][0]

    # Second run is idempotent.
    second = installer.install_for_antigravity(home=tmp_path)
    assert second["rules"] == "unchanged"
    assert second["mcp"] == "unchanged"
    assert second["hooks"] == "unchanged"


def test_an_agent_that_is_turned_off_leaves_unless_the_user_edited_it(tmp_path):
    """The new manifest forgets an agent that left the set, so a file that this
    install does not delete stays forever. ``force`` must not hide it either."""
    names = ["readme-maintainer", "test-coverage-engineer"]
    for name in names:
        agent_catalog.set_enabled(tmp_path, name, True)
    installer.install_for_antigravity(home=tmp_path)
    agents = tmp_path / ".gemini" / "config" / "agents"
    assert {f.stem for f in agents.glob("*.md")} == set(agent_catalog.CORE_AGENTS) | set(names)

    (agents / "test-coverage-engineer.md").write_text("my edit\n", encoding="utf-8")
    for name in names:
        agent_catalog.set_enabled(tmp_path, name, False)
    summary = installer.install_for_antigravity(home=tmp_path, force=True)

    assert summary["agents_removed"] == ["readme-maintainer"]
    assert {f.stem for f in agents.glob("*.md")} == set(agent_catalog.CORE_AGENTS) | {"test-coverage-engineer"}
    assert (agents / "test-coverage-engineer.md").read_text(encoding="utf-8") == "my edit\n"


def test_a_damaged_choices_file_removes_no_agent(tmp_path):
    """The default set in its place deleted the agents that the user had turned
    on. The manifest still lists them, so an install after the repair can."""
    agent_catalog.set_enabled(tmp_path, "readme-maintainer", True)
    installer.install_for_antigravity(home=tmp_path)
    state = tmp_path / ".claude" / agent_catalog.STATE_PATH_NAME
    state.write_text("[damaged", encoding="utf-8")

    assert installer.install_for_antigravity(home=tmp_path, force=True)["agents_removed"] == []
    assert (tmp_path / ".gemini" / "config" / "agents" / "readme-maintainer.md").is_file()

    state.unlink()
    assert installer.install_for_antigravity(home=tmp_path)["agents_removed"] == ["readme-maintainer"]


def test_uninstall_preserves_codex_skills_user_edits_and_passerjack(tmp_path):
    installer.install_for_antigravity(home=tmp_path)
    cfg_dir = tmp_path / ".gemini" / "config"
    # Add a user MCP server and PasserJack hook.
    mcp_data = json.loads((cfg_dir / "mcp_config.json").read_text(encoding="utf-8"))
    mcp_data["mcpServers"]["custom-srv"] = {"command": "custom"}
    (cfg_dir / "mcp_config.json").write_text(json.dumps(mcp_data), encoding="utf-8")
    hooks_data = json.loads((cfg_dir / "hooks.json").read_text(encoding="utf-8"))
    hooks_data["passerjack"] = {"enabled": True, "Stop": []}
    (cfg_dir / "hooks.json").write_text(json.dumps(hooks_data), encoding="utf-8")

    # Claim one skill in Codex's manifest and modify another user skill.
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(parents=True)
    (codex_dir / "jacked-codex-manifest.json").write_text(
        json.dumps({"skills": {"dcr": "sha256:abc"}}), encoding="utf-8"
    )
    user_skill_file = tmp_path / ".agents" / "skills" / "pr" / "SKILL.md"
    user_skill_file.write_text("user customized", encoding="utf-8")

    un = installer.uninstall_for_antigravity(home=tmp_path)
    assert un["skills_removed"] > 0
    assert "dcr" in un["skills_preserved"]
    assert "pr" in un["skills_preserved"]
    assert (tmp_path / ".agents" / "skills" / "dcr" / "SKILL.md").is_file()
    assert user_skill_file.read_text(encoding="utf-8") == "user customized"
    assert "custom-srv" in json.loads((cfg_dir / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]
    assert "chrome-devtools" not in json.loads((cfg_dir / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]
    assert "passerjack" in json.loads((cfg_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "jacked-qa-suggest" not in json.loads((cfg_dir / "hooks.json").read_text(encoding="utf-8"))


def test_malformed_gemini_markers_refuse_mutation(tmp_path):
    gem_md = tmp_path / "GEMINI.md"
    gem_md.write_text(f"User content\n{_managed.BEHAVIOR_START}\nunclosed", encoding="utf-8")
    assert _managed.upsert_gemini_md_rules(gem_md, "new body") == "skipped-malformed"
    assert _managed.remove_gemini_md_rules(gem_md) == "skipped-malformed"


def test_qa_suggest_antigravity_protojson_and_noop():
    hook_path = Path(__file__).resolve().parents[2] / "jacked" / "data" / "hooks" / "qa_suggest.py"
    proc = subprocess.run(
        [sys.executable, str(hook_path), "--runtime", "antigravity"],
        input=json.dumps({"hookEventName": "PostInvocation", "conversationId": "", "cwd": ""}),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout.strip()) == {}


def test_qa_suggest_antigravity_injects_steps_on_ui_change(capsys, monkeypatch, tmp_path):
    from jacked.data.hooks import qa_suggest

    monkeypatch.setattr(qa_suggest, "DEDUP_DIR", str(tmp_path))
    monkeypatch.setattr(qa_suggest, "_should_suggest", lambda *_a: True)
    qa_suggest._handle_stop("conv-123", str(tmp_path), runtime="antigravity")
    out = json.loads(capsys.readouterr().out.strip())
    assert "injectSteps" in out
    msg = out["injectSteps"][0]["systemMessage"]
    assert msg["systemMessage"] == ""
    assert "/qa" in msg["metadata"]["user_markdown"]
