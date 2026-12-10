"""Key-safe managed config helpers for Antigravity.

Jacked strictly scopes its mutations in shared Antigravity files:
- ``~/.gemini/GEMINI.md``: manages only the ``JACKED_BEHAVIORS_START..END`` block.
- ``~/.gemini/config/mcp_config.json``: treats empty/0-byte file as ``{}``;
  manages only ``mcpServers["chrome-devtools"]``.
- ``~/.gemini/config/hooks.json``: manages only top-level key
  ``"jacked-qa-suggest"``, preserving ``"passerjack"`` and all user keys.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jacked.codex._fsutil import _atomic_write_text, _extract_block, _marker_line_count

BEHAVIOR_START = "<!-- JACKED_BEHAVIORS_START -->"
BEHAVIOR_END = "<!-- JACKED_BEHAVIORS_END -->"
HOOK_KEY = "jacked-qa-suggest"
MCP_KEY = "chrome-devtools"
MCP_PACKAGE_FALLBACK = "chrome-devtools-mcp@latest"
MCP_MODES_FALLBACK: dict[str, list[str]] = {
    "autoConnect": ["--autoConnect"],
    "browserUrl": ["--browserUrl", "http://127.0.0.1:9222"],
    "launch": [],
    "headless": ["--headless"],
}


def _mcp_package_and_modes() -> tuple[str, dict[str, list[str]]]:
    try:
        from jacked.cli import CHROME_DEVTOOLS_MODES, CHROME_DEVTOOLS_NPX_PACKAGE

        return CHROME_DEVTOOLS_NPX_PACKAGE, CHROME_DEVTOOLS_MODES
    except Exception:
        return MCP_PACKAGE_FALLBACK, MCP_MODES_FALLBACK


def _read_json_or_empty(path: Path) -> tuple[dict[str, Any] | None, str]:
    """Read a JSON object file; returns (None, 'skipped-unparseable') on invalid JSON.

    Treats missing, 0-byte, or whitespace-only files as an empty dict ``{}``
    because fresh Antigravity installations leave ``mcp_config.json`` empty.
    """
    if not path.exists():
        return {}, "missing"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None, "skipped-unreadable"
    if not text.strip():
        return {}, "empty"
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None, "skipped-unparseable"
    if not isinstance(parsed, dict):
        return None, "skipped-unparseable"
    return parsed, "ok"


def upsert_gemini_md_rules(path: Path, body: str, *, dry_run: bool = False) -> str:
    """Insert or update jacked's managed rules block inside ``GEMINI.md``."""
    block = f"{BEHAVIOR_START}\n{body.strip()}\n{BEHAVIOR_END}"
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    extracted = _extract_block(existing, BEHAVIOR_START, BEHAVIOR_END)
    if extracted is not None:
        before, current, after = extracted
        if current.strip() == block.strip():
            return "unchanged"
        new_text = f"{before}{block}\n{after}"
    elif (
        _marker_line_count(existing, BEHAVIOR_START) > 0
        or _marker_line_count(existing, BEHAVIOR_END) > 0
    ):
        return "skipped-malformed"
    elif existing.strip():
        new_text = existing.rstrip("\n") + "\n\n" + block + "\n"
    else:
        new_text = "# Antigravity User Rules\n\n" + block + "\n"

    if not dry_run:
        _atomic_write_text(path, new_text)
    return "updated" if existing.strip() else "created"


def remove_gemini_md_rules(path: Path, *, dry_run: bool = False) -> str:
    """Remove only jacked's managed rules block from ``GEMINI.md``."""
    if not path.is_file():
        return "absent"
    existing = path.read_text(encoding="utf-8")
    extracted = _extract_block(existing, BEHAVIOR_START, BEHAVIOR_END)
    if extracted is None:
        if (
            _marker_line_count(existing, BEHAVIOR_START) > 0
            or _marker_line_count(existing, BEHAVIOR_END) > 0
        ):
            return "skipped-malformed"
        return "absent"
    before, _current, after = extracted

    remaining = (before.rstrip("\n") + "\n\n" + after.lstrip("\n")).strip()
    if remaining in ("", "# Antigravity User Rules"):
        if not dry_run:
            path.unlink()
        return "removed-file"

    if not dry_run:
        _atomic_write_text(path, remaining + "\n")
    return "removed-block"


def _chrome_devtools_entry(mode: str) -> dict[str, Any]:
    pkg, modes = _mcp_package_and_modes()
    flags = modes.get(mode, modes.get("autoConnect", ["--autoConnect"]))
    return {
        "command": "npx",
        "args": ["-y", pkg, *flags],
    }


def _is_jacked_mcp_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    args = entry.get("args") or []
    return any("chrome-devtools-mcp" in str(a) for a in args)


def merge_antigravity_mcp_config(
    path: Path,
    *,
    mode: str = "autoConnect",
    dry_run: bool = False,
) -> str:
    """Add or update ONLY ``mcpServers["chrome-devtools"]`` in ``mcp_config.json``."""
    data, status = _read_json_or_empty(path)
    if data is None:
        return status
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
    elif not isinstance(servers, dict):
        return "skipped-unparseable"

    desired = _chrome_devtools_entry(mode)
    if servers.get(MCP_KEY) == desired:
        return "unchanged"

    new_servers = dict(servers)
    new_servers[MCP_KEY] = desired
    new_data = dict(data)
    new_data["mcpServers"] = new_servers

    if not dry_run:
        _atomic_write_text(path, json.dumps(new_data, indent=2) + "\n")
    return "updated" if path.exists() and status != "empty" else "created"


def remove_antigravity_mcp_config(path: Path, *, dry_run: bool = False) -> str:
    """Remove ONLY jacked's ``chrome-devtools`` entry from ``mcp_config.json``."""
    data, status = _read_json_or_empty(path)
    if data is None or status in ("missing", "empty"):
        return "absent"
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or MCP_KEY not in servers:
        return "absent"
    if not _is_jacked_mcp_entry(servers[MCP_KEY]):
        return "preserved"

    new_servers = {k: v for k, v in servers.items() if k != MCP_KEY}
    new_data = dict(data)
    new_data["mcpServers"] = new_servers
    if not dry_run:
        _atomic_write_text(path, json.dumps(new_data, indent=2) + "\n")
    return "removed"


def merge_antigravity_hooks(
    path: Path,
    *,
    command: str,
    dry_run: bool = False,
) -> str:
    """Add or update ONLY top-level key ``"jacked-qa-suggest"`` in ``hooks.json``.

    Never alters ``"passerjack"`` or any other user/plugin hook group.
    """
    data, status = _read_json_or_empty(path)
    if data is None:
        return status

    desired = {
        "enabled": True,
        "PostInvocation": [
            {
                "type": "command",
                "command": command,
                "timeout": 10,
            }
        ],
    }
    if data.get(HOOK_KEY) == desired:
        return "unchanged"

    new_data = dict(data)
    new_data[HOOK_KEY] = desired
    if not dry_run:
        _atomic_write_text(path, json.dumps(new_data, indent=2) + "\n")
    return "updated" if path.exists() and status != "empty" else "created"


def remove_antigravity_hooks(path: Path, *, dry_run: bool = False) -> str:
    """Remove ONLY ``"jacked-qa-suggest"`` from ``hooks.json``, leaving others intact."""
    data, status = _read_json_or_empty(path)
    if data is None or status in ("missing", "empty") or HOOK_KEY not in data:
        return "absent"
    new_data = {k: v for k, v in data.items() if k != HOOK_KEY}
    if not dry_run:
        _atomic_write_text(path, json.dumps(new_data, indent=2) + "\n")
    return "removed"
