"""Installer and uninstaller for Google Antigravity artifacts."""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

from jacked.agent_catalog import keep_recorded_if_damaged
from jacked.agent_catalog import wanted_files as wanted_agent_files
from jacked.antigravity._generate import (
    antigravity_agent_md,
    antigravity_rules_body,
    command_to_antigravity_skill,
)
from jacked.antigravity._managed import (
    merge_antigravity_hooks,
    merge_antigravity_mcp_config,
    remove_antigravity_hooks,
    remove_antigravity_mcp_config,
    remove_gemini_md_rules,
    upsert_gemini_md_rules,
)
from jacked.antigravity.store import antigravity_root
from jacked.codex._fsutil import (
    _atomic_write_text,
    _copy_tree,
    _is_safe_name,
    _sha_dir,
    _sha_text,
    _write_solo_skill,
    agents_skills_dir,
    manifest_path as codex_manifest_path,
)
from jacked.codex._generate import _is_jacked_owned
from jacked.codex._policy_files import command_skill_parts, dir_skill_parts
from jacked.codex.installer import (
    _CLAUDE_ONLY_COMMANDS,
    _CLAUDE_ONLY_SKILLS,
    _install_codex_skill_dir,
)
from jacked.findbin import find_bin

logger = logging.getLogger("jacked.antigravity.installer")

_DATA_ROOT = Path(__file__).resolve().parent.parent / "data"
MANIFEST_FILENAME = ".jacked-manifest.json"


def antigravity_present(home: Path | None = None) -> bool:
    """Return True if ``agy`` is installed or ``~/.gemini`` already exists."""
    return bool(find_bin("agy") or antigravity_root(home).exists())


def _skills_target(home: Path | None = None) -> Path:
    if home is not None:
        return Path(home) / ".agents" / "skills"
    return agents_skills_dir()


def _manifest_path(home: Path | None = None) -> Path:
    return antigravity_root(home) / MANIFEST_FILENAME


def _read_manifest(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _codex_claimed_skills(home: Path | None = None) -> set[str]:
    cdx_path = (
        Path(home) / ".codex" / "jacked-codex-manifest.json"
        if home is not None
        else codex_manifest_path()
    )
    codex_manifest = _read_manifest(cdx_path)
    if not codex_manifest:
        return set()
    skills = codex_manifest.get("skills")
    return set(skills.keys()) if isinstance(skills, dict) else set()


def _default_qa_hook_command() -> str:
    try:
        from jacked.cli import _build_hook_command

        return f"{_build_hook_command('qa_suggest')} --runtime antigravity"
    except Exception:
        return "jacked _hook qa_suggest --runtime antigravity"


def install_for_antigravity(
    *,
    dry_run: bool = False,
    force: bool = False,
    mode: str = "autoConnect",
    home: Path | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Install jacked skills, agents, GEMINI.md rules, chrome-devtools MCP, and hook."""
    data = data_root or _DATA_ROOT
    gem_root = antigravity_root(home)
    skills_root = _skills_target(home)
    agents_dir = gem_root / "config" / "agents"
    rules_path = gem_root / "GEMINI.md"
    mcp_path = gem_root / "config" / "mcp_config.json"
    hooks_path = gem_root / "config" / "hooks.json"
    manifest_file = _manifest_path(home)

    prior: dict[str, Any] = {} if force else (_read_manifest(manifest_file) or {})

    new_skills: dict[str, str] = {}
    written_this_run: dict[str, str] = {}
    new_agents: dict[str, str] = {}
    preserved: list[str] = []
    skipped: list[str] = []

    if not dry_run:
        skills_root.mkdir(parents=True, exist_ok=True)
        agents_dir.mkdir(parents=True, exist_ok=True)

    # 1. Directory skills -> ~/.agents/skills/<name>/
    skills_src = data / "skills"
    if skills_src.is_dir():
        for src in sorted(skills_src.iterdir()):
            if (
                not src.is_dir()
                or not _is_safe_name(src.name)
                or src.name in _CLAUDE_ONLY_SKILLS
                or not (src / "SKILL.md").is_file()
            ):
                continue
            expected, copy = dir_skill_parts(src, data, lambda *a: _copy_tree(*a))
            target = skills_root / src.name
            if dry_run:
                new_skills[src.name] = expected
                written_this_run[src.name] = expected
                continue
            outcome = _install_codex_skill_dir(
                src, target, src.name, prior, preserved,
                expected=expected, copy=copy,
            )
            if outcome.error is not None:
                logger.warning("Skipping Antigravity skill %s: %s", src.name, outcome.error)
                skipped.append(src.name)
                prev = (prior.get("skills") or {}).get(src.name)
                if prev:
                    new_skills[src.name] = prev
                continue
            new_skills[src.name] = expected
            written_this_run[src.name] = expected

    # 2. Command-derived skills -> ~/.agents/skills/<stem>/ (overrides step-1 wrapper)
    commands_src = data / "commands"
    if commands_src.is_dir():
        for cmd in sorted(commands_src.glob("*.md")):
            if not _is_safe_name(cmd.stem) or cmd.name in _CLAUDE_ONLY_COMMANDS:
                continue
            content = command_to_antigravity_skill(cmd)
            target = skills_root / cmd.stem
            if dry_run:
                new_skills[cmd.stem] = _sha_text(content)
                continue
            expected, copy = command_skill_parts(cmd, content, lambda *a: _write_solo_skill(*a))
            outcome = _install_codex_skill_dir(
                None,
                target,
                cmd.stem,
                prior,
                preserved,
                expected=expected,
                copy=copy,
                this_run=written_this_run,
            )
            if outcome.error is not None:
                logger.warning("Skipping Antigravity command skill %s: %s", cmd.stem, outcome.error)
                skipped.append(cmd.stem)
                prev = (prior.get("skills") or {}).get(cmd.stem)
                if prev:
                    new_skills[cmd.stem] = prev
                continue
            new_skills[cmd.stem] = _sha_dir(target)

    # 3. Custom agents -> ~/.gemini/config/agents/<name>.md
    prior_agents = prior.get("agents") or {}
    for agent_file in wanted_agent_files(data, home):
        if not _is_safe_name(agent_file.stem):
            continue
        rendered = antigravity_agent_md(agent_file)
        dest = agents_dir / agent_file.name
        if not dry_run:
            if dest.exists():
                existing_sha = _sha_text(dest.read_text(encoding="utf-8"))
                expected_sha = prior_agents.get(agent_file.name)
                if expected_sha and existing_sha != expected_sha and not force:
                    preserved.append(str(dest))
                    new_agents[agent_file.name] = expected_sha
                    continue
            _atomic_write_text(dest, rendered)
        new_agents[agent_file.name] = _sha_text(rendered)

    # An agent that left the set. The new manifest forgets it, so a file left
    # here now would stay forever. Reads the manifest again: `force` blanks `prior`.
    agents_removed: list[str] = []
    recorded_agents = (_read_manifest(manifest_file) or {}).get("agents") or {}
    keep_recorded_if_damaged(new_agents, recorded_agents, home)
    for filename, recorded_sha in recorded_agents.items():
        dest = agents_dir / filename
        if filename in new_agents or not _is_safe_name(filename) or not dest.is_file():
            continue
        if _sha_text(dest.read_text(encoding="utf-8")) != recorded_sha:
            preserved.append(str(dest))
            continue
        if not dry_run:
            dest.unlink()
        agents_removed.append(dest.stem)

    # 4. GEMINI.md rules block
    rules_src = data / "rules" / "jacked_behaviors.md"
    rules_status = "missing"
    if rules_src.is_file():
        adapted = antigravity_rules_body(rules_src.read_text(encoding="utf-8"))
        rules_status = upsert_gemini_md_rules(rules_path, adapted, dry_run=dry_run)

    # 5. mcp_config.json (chrome-devtools only)
    mcp_status = merge_antigravity_mcp_config(mcp_path, mode=mode, dry_run=dry_run)

    # 6. hooks.json (jacked-qa-suggest only; PasserJack untouched)
    hooks_status = merge_antigravity_hooks(
        hooks_path, command=_default_qa_hook_command(), dry_run=dry_run
    )

    if not dry_run:
        manifest_data = {
            "version": 1,
            "skills": new_skills,
            "agents": new_agents,
        }
        _atomic_write_text(manifest_file, json.dumps(manifest_data, indent=2) + "\n")

    return {
        "skills": len(new_skills),
        "agents": len(new_agents),
        "agents_removed": agents_removed,
        "rules": rules_status,
        "mcp": mcp_status,
        "hooks": hooks_status,
        "preserved": preserved,
        "skipped": skipped,
    }


def uninstall_for_antigravity(
    *,
    dry_run: bool = False,
    home: Path | None = None,
) -> dict[str, Any]:
    """Remove jacked Antigravity artifacts while preserving user & Codex & PasserJack files."""
    gem_root = antigravity_root(home)
    skills_root = _skills_target(home)
    agents_dir = gem_root / "config" / "agents"
    rules_path = gem_root / "GEMINI.md"
    mcp_path = gem_root / "config" / "mcp_config.json"
    hooks_path = gem_root / "config" / "hooks.json"
    manifest_file = _manifest_path(home)

    manifest = _read_manifest(manifest_file) or {}
    codex_claims = _codex_claimed_skills(home)

    removed_skills = 0
    preserved_skills: list[str] = []
    for name in (manifest.get("skills") or {}):
        if not _is_safe_name(name):
            continue
        if name in codex_claims:
            preserved_skills.append(name)
            continue
        target = skills_root / name
        if not target.exists():
            continue
        if _is_jacked_owned(name, manifest, target=target):
            if not dry_run:
                shutil.rmtree(target, ignore_errors=True)
            removed_skills += 1
        else:
            preserved_skills.append(name)

    removed_agents = 0
    for filename, recorded_sha in (manifest.get("agents") or {}).items():
        if not _is_safe_name(filename):
            continue
        dest = agents_dir / filename
        if not dest.is_file():
            continue
        current_sha = _sha_text(dest.read_text(encoding="utf-8"))
        if current_sha == recorded_sha:
            if not dry_run:
                dest.unlink()
            removed_agents += 1

    rules_status = remove_gemini_md_rules(rules_path, dry_run=dry_run)
    mcp_status = remove_antigravity_mcp_config(mcp_path, dry_run=dry_run)
    hooks_status = remove_antigravity_hooks(hooks_path, dry_run=dry_run)

    if not dry_run and manifest_file.exists():
        manifest_file.unlink()

    return {
        "skills_removed": removed_skills,
        "skills_preserved": preserved_skills,
        "agents_removed": removed_agents,
        "rules": rules_status,
        "mcp": mcp_status,
        "hooks": hooks_status,
    }
