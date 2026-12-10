"""Antigravity plugin inspection, enable/disable, and PasserJack status."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from jacked.antigravity.store import antigravity_root
from jacked.codex._fsutil import _atomic_write_text, _is_safe_name
from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.winproc import NO_WINDOW

_MANIFEST_REL_PATHS = (
    "plugin.json",
    ".antigravity-plugin/plugin.json",
    ".gemini-plugin/plugin.json",
)


def _config_json_path(home: Path | None = None) -> Path:
    return antigravity_root(home) / "config" / "config.json"


def _plugins_dir(home: Path | None = None) -> Path:
    return antigravity_root(home) / "config" / "plugins"


def _hooks_json_path(home: Path | None = None) -> Path:
    return antigravity_root(home) / "config" / "hooks.json"


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            return {}
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _find_plugin_manifest(plugin_dir: Path) -> Path | None:
    for rel in _MANIFEST_REL_PATHS:
        candidate = plugin_dir / rel
        if candidate.is_file():
            return candidate
    return None


def passerjack_hooks_present(home: Path | None = None) -> dict[str, Any]:
    """Inspect ``~/.gemini/config/hooks.json`` for PasserJack hooks."""
    hooks_data = _read_json_dict(_hooks_json_path(home))
    pj = hooks_data.get("passerjack")
    if not isinstance(pj, dict):
        return {"present": False, "enabled": False, "events": []}
    events = [k for k in pj.keys() if k != "enabled"]
    enabled = pj.get("enabled", True) is not False
    return {"present": True, "enabled": enabled, "events": events}


def _scan_filesystem_plugins(home: Path | None = None) -> dict[str, dict[str, Any]]:
    plugins_root = _plugins_dir(home)
    cfg = _read_json_dict(_config_json_path(home))
    cfg_plugins = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}

    found: dict[str, dict[str, Any]] = {}
    if not plugins_root.is_dir():
        return found

    for entry in sorted(plugins_root.iterdir()):
        if not entry.is_dir():
            continue
        manifest_path = _find_plugin_manifest(entry)
        if manifest_path is None:
            continue
        manifest = _read_json_dict(manifest_path)
        key = entry.name
        display_name = str(manifest.get("name") or key).strip()
        default_enabled = not bool(manifest.get("disabled", False))
        override = cfg_plugins.get(key)
        if isinstance(override, dict) and "enabled" in override:
            enabled = bool(override["enabled"])
        else:
            enabled = default_enabled

        author_val = manifest.get("author")
        if isinstance(author_val, dict):
            author_str = str(author_val.get("name") or "")
        else:
            author_str = str(author_val or "")

        found[key] = {
            "id": key,
            "name": display_name,
            "description": str(manifest.get("description") or ""),
            "version": str(manifest.get("version") or ""),
            "author": author_str,
            "enabled": enabled,
            "has_hooks": (entry / "hooks.json").is_file(),
            "has_mcp": (entry / "mcp_config.json").is_file(),
            "has_skills": (entry / "skills").is_dir(),
            "has_rules": (entry / "rules").is_dir(),
            "path": str(entry),
            "source": "filesystem",
        }
    return found


def _cli_plugins_list(timeout: float = 10.0) -> list[dict[str, Any]] | None:
    agy_bin = find_bin("agy")
    if not agy_bin:
        return None
    try:
        proc = subprocess.run(
            cli_exec_argv(agy_bin, "plugin", "list", "--json"),
            env=build_cli_env(agy_bin),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict):
        items = ((data.get("command") or {}).get("data") or {}).get("plugins") or data.get("plugins")
        return items if isinstance(items, list) else None
    return data if isinstance(data, list) else None


def list_antigravity_plugins(
    home: Path | None = None,
    *,
    include_cli: bool = True,
) -> dict[str, Any]:
    """List installed Antigravity plugins and PasserJack hook integration status."""
    plugins_map = _scan_filesystem_plugins(home)
    source = "filesystem"

    if include_cli and home is None:
        cli_items = _cli_plugins_list()
        if cli_items is not None:
            source = "cli"
            for item in cli_items:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("id") or item.get("name") or "").strip()
                if not key:
                    continue
                existing = plugins_map.get(key, {})
                plugins_map[key] = {
                    "id": key,
                    "name": str(item.get("name") or existing.get("name") or key),
                    "description": str(item.get("description") or existing.get("description") or ""),
                    "version": str(item.get("version") or existing.get("version") or ""),
                    "author": str(existing.get("author") or ""),
                    "enabled": bool(item.get("enabled", existing.get("enabled", True))),
                    "has_hooks": bool(existing.get("has_hooks")),
                    "has_mcp": bool(existing.get("has_mcp")),
                    "has_skills": bool(existing.get("has_skills")),
                    "has_rules": bool(existing.get("has_rules")),
                    "path": str(existing.get("path") or item.get("path") or ""),
                    "source": "cli",
                }

    pj_hooks = passerjack_hooks_present(home)
    pj_plugin = any(
        "passerjack" in p["id"].lower() or "passerjack" in p["name"].lower()
        for p in plugins_map.values()
    )
    available = bool(find_bin("agy") or antigravity_root(home).exists())
    return {
        "available": available,
        "source": source,
        "plugins": sorted(plugins_map.values(), key=lambda p: p["id"].lower()),
        "passerjack": {
            "hooks_present": pj_hooks["present"],
            "hooks_enabled": pj_hooks["enabled"],
            "hooks_events": pj_hooks["events"],
            "plugin_installed": pj_plugin,
        },
    }


def set_antigravity_plugin_enabled(
    name: str,
    enabled: bool,
    *,
    home: Path | None = None,
) -> dict[str, Any]:
    """Enable or disable an Antigravity plugin cleanly."""
    clean_name = name.strip()
    if not _is_safe_name(clean_name):
        raise ValueError("Invalid Antigravity plugin name")

    plugins_map = _scan_filesystem_plugins(home)
    agy_bin = find_bin("agy") if home is None else None

    if agy_bin and (clean_name in plugins_map or _cli_plugins_list() is not None):
        subcmd = "enable" if enabled else "disable"
        try:
            proc = subprocess.run(
                cli_exec_argv(agy_bin, "plugin", subcmd, clean_name),
                env=build_cli_env(agy_bin),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                creationflags=NO_WINDOW,
            )
            if proc.returncode == 0:
                return {"ok": True, "id": clean_name, "enabled": enabled, "via": "cli"}
        except (OSError, subprocess.SubprocessError):
            pass

    if clean_name not in plugins_map:
        raise KeyError(f"Antigravity plugin '{clean_name}' not found")

    cfg_path = _config_json_path(home)
    cfg = _read_json_dict(cfg_path)
    plugins_cfg = dict(cfg.get("plugins") or {}) if isinstance(cfg.get("plugins"), dict) else {}
    entry = dict(plugins_cfg.get(clean_name) or {}) if isinstance(plugins_cfg.get(clean_name), dict) else {}
    entry["enabled"] = bool(enabled)
    plugins_cfg[clean_name] = entry
    cfg["plugins"] = plugins_cfg
    _atomic_write_text(cfg_path, json.dumps(cfg, indent=2) + "\n")
    return {"ok": True, "id": clean_name, "enabled": enabled, "via": "config"}


def import_claude_plugins(*, dry_run: bool = False) -> dict[str, Any]:
    """Explicitly import compatible Claude Code plugins into Antigravity."""
    agy_bin = find_bin("agy")
    if not agy_bin:
        return {"ok": False, "error": "Antigravity CLI (`agy`) was not found on PATH.", "output": ""}
    if dry_run:
        return {"ok": True, "dry_run": True, "command": f"{agy_bin} plugin import claude", "output": ""}
    try:
        proc = subprocess.run(
            cli_exec_argv(agy_bin, "plugin", "import", "claude"),
            env=build_cli_env(agy_bin),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"Failed to run agy plugin import: {type(exc).__name__}", "output": ""}

    output = "\n".join(part.strip() for part in (proc.stdout, proc.stderr) if part and part.strip())
    if proc.returncode != 0:
        return {"ok": False, "error": output or f"agy plugin import exited {proc.returncode}", "output": output}
    return {"ok": True, "error": None, "output": output}
