"""Codex and Antigravity install/uninstall orchestration helpers for ``jacked.cli``."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("jacked.provider_install")


def detect_agents_skills_runtime() -> bool:
    """True when Codex or Antigravity is present so packs target ``~/.agents/skills``."""
    detected = False
    try:
        from jacked.codex import installer as _cdx

        detected = bool(_cdx.codex_present())
    except Exception:
        logger.debug("Codex detection for skill packs failed", exc_info=True)
    if detected:
        return True
    try:
        from jacked.antigravity import installer as _agy

        return bool(_agy.antigravity_present())
    except Exception:
        logger.debug("Antigravity detection for skill packs failed", exc_info=True)
        return False


def run_provider_installs(
    pkg_root: Path,
    version: str,
    now_iso: str,
    *,
    no_codex: bool,
    no_antigravity: bool,
) -> dict[str, Any]:
    """Run auto-detected Codex and Antigravity install passes (best-effort)."""
    codex_summary = None
    codex_failed = False
    codex_detected = False
    if not no_codex:
        try:
            from jacked.codex import installer as _cdx

            if _cdx.codex_present():
                codex_detected = True
                codex_summary = _cdx.install_codex(
                    pkg_root,
                    version=version,
                    now_iso=now_iso,
                )
        except Exception:
            logger.exception("Codex install pass failed (Claude install unaffected)")
            codex_failed = True

    agy_summary = None
    agy_failed = False
    agy_detected = False
    if not no_antigravity:
        try:
            from jacked.antigravity import installer as _agy

            if _agy.antigravity_present():
                agy_detected = True
                agy_summary = _agy.install_for_antigravity(data_root=pkg_root)
        except Exception:
            logger.exception("Antigravity install pass failed (Claude install unaffected)")
            agy_failed = True

    return {
        "codex_summary": codex_summary,
        "codex_failed": codex_failed,
        "codex_detected": codex_detected,
        "agy_summary": agy_summary,
        "agy_failed": agy_failed,
        "agy_detected": agy_detected,
    }


def attach_provider_json(record: dict[str, Any], info: dict[str, Any]) -> None:
    """Attach Codex and Antigravity install summaries to ``--json`` output."""
    cs = info["codex_summary"]
    if cs is not None:
        record["codex"] = {
            "skills": cs.skills,
            "prompts": cs.prompts,
            "agents": cs.agents,
            "rules": cs.rules,
            "hooks": cs.hooks,
            "mcp": cs.mcp,
            "removed": cs.removed,
            "preserved": cs.preserved,
            "changed": cs.changed,
        }
    elif info["codex_failed"]:
        record["codex"] = {"failed": True}

    ag = info["agy_summary"]
    if ag is not None:
        record["antigravity"] = ag
    elif info["agy_failed"]:
        record["antigravity"] = {"failed": True}


def render_provider_install_summary(console, info: dict[str, Any]) -> None:
    """Print terminal summaries for Codex and Antigravity install passes."""
    cs = info["codex_summary"]
    if cs is not None:
        mcp = cs.mcp
        if mcp in ("added", "updated"):
            mcp_suffix = ", chrome-devtools MCP -> config.toml"
        elif mcp == "preexisting":
            mcp_suffix = ", chrome-devtools MCP (kept your existing entry)"
        elif mcp == "skipped-unparseable":
            mcp_suffix = ", chrome-devtools MCP skipped (config.toml unparseable)"
        else:
            mcp_suffix = ""
        console.print(
            f"[green][OK][/green] Codex: {len(cs.skills)} skills "
            f"-> ~/.agents/skills, {len(cs.prompts)} prompts "
            f"-> ~/.codex/prompts, {len(cs.agents)} agents "
            f"-> ~/.codex/agents, rules -> AGENTS.md{mcp_suffix}"
        )
        if cs.removed:
            console.print(
                f"[green][OK][/green] Codex: removed "
                f"{len(cs.removed)} that jacked no longer installs: "
                + ", ".join(cs.removed)
            )
        for item in cs.preserved:
            console.print(
                f"[yellow][!][/yellow] Codex: preserved your existing "
                f"~/.agents/{item} under ~/.agents/jacked-backups/skills/"
            )
        if cs.hooks_added:
            console.print(
                "[yellow][!][/yellow] Codex requires one-time hook trust - "
                "run /hooks inside Codex to approve the jacked QA hook."
            )
    elif info["codex_failed"]:
        console.print(
            "[yellow][WARN][/yellow] Codex pass failed (see logs); "
            "Claude install unaffected."
        )

    ag = info["agy_summary"]
    if ag is not None:
        console.print(
            f"[green][OK][/green] Antigravity: {ag['skills']} skills "
            f"-> ~/.agents/skills, {ag['agents']} agents "
            f"-> ~/.gemini/config/agents, rules -> GEMINI.md "
            f"(MCP: {ag['mcp']}, hooks: {ag['hooks']})"
        )
        if ag["agents_removed"]:
            console.print(
                f"[green][OK][/green] Antigravity: removed {len(ag['agents_removed'])} agent(s) "
                "that jacked no longer installs: " + ", ".join(ag["agents_removed"])
            )
    elif info["agy_failed"]:
        console.print(
            "[yellow][WARN][/yellow] Antigravity pass failed (see logs); "
            "Claude install unaffected."
        )


def run_provider_uninstalls(console) -> None:
    """Remove Codex and Antigravity jacked artifacts (best-effort)."""
    try:
        from jacked.codex import installer as _cdx

        cdx_out = _cdx.uninstall_codex()
        cdx_removed = cdx_out.get("removed", [])
        cdx_kept = cdx_out.get("skipped", [])
        if cdx_removed:
            console.print(f"[green][OK][/green] Removed {len(cdx_removed)} Codex artifacts")
        if cdx_kept:
            console.print(
                f"[yellow][!][/yellow] Kept {len(cdx_kept)} Codex skill dir(s) you "
                f"modified: {', '.join(cdx_kept)}"
            )
    except Exception:
        logger.exception("Codex uninstall pass failed")

    try:
        from jacked.antigravity import installer as _agy

        agy_out = _agy.uninstall_for_antigravity()
        total = int(agy_out.get("skills_removed", 0)) + int(agy_out.get("agents_removed", 0))
        if total or agy_out.get("hooks") == "removed" or agy_out.get("mcp") == "removed":
            console.print(
                f"[green][OK][/green] Removed Antigravity artifacts "
                f"({agy_out.get('skills_removed', 0)} skills, "
                f"{agy_out.get('agents_removed', 0)} agents, "
                f"hooks: {agy_out.get('hooks')}, MCP: {agy_out.get('mcp')})"
            )
    except Exception:
        logger.exception("Antigravity uninstall pass failed")
