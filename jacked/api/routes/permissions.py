"""Project-level permission management and single-rule add endpoint."""

import asyncio
import json
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

# Import the module (not the symbol) so reset_locks() rebinds in features.py
# are visible at the call site below. `from features import _settings_lock`
# would snapshot the original Lock at import time and miss every subsequent
# rebind — silently reintroducing the "bound to a different event loop" bug
# after the first tray restart. Do NOT auto-tidy this back to a from-import.
from jacked.api import threaded_json
from jacked.api.project_paths import (
    LinkOutsideProject,
    ProjectRefused,
    first_outside_project,
    known_project_path,
    outside_project_response,
    refuse_outside_project,
)
from jacked.api.routes import features as _features_mod
from jacked.api.routes.features import (
    VALID_PERMISSION_MODES,
    _read_settings_json,
    _write_settings_json,
)
from jacked.memory.settings_io import SettingsUnreadableError
from jacked.memory.vault import atomic_write_text

logger = logging.getLogger(__name__)
router = APIRouter()

_project_settings_lock = asyncio.Lock()

# The project paths these routes read and write. A link at either one that
# points outside the project is refused (jacked.api.project_paths).
_PROJECT_SETTINGS_PATHS = (".claude", ".claude/settings.local.json")


def reset_locks() -> None:
    """Rebind to the current event loop — see routes.auth.reset_locks."""
    global _project_settings_lock
    _project_settings_lock = asyncio.Lock()


def _settings_link_error(project: Path) -> JSONResponse | None:
    """The 422 answer when a project settings path links outside ``project``."""
    escaped = first_outside_project(project, *_PROJECT_SETTINGS_PATHS)
    return outside_project_response(escaped) if escaped else None


def _read_project_settings(repo_path: str) -> dict:
    """Read <repo>/.claude/settings.local.json, returning {} if missing."""
    path = Path(repo_path) / ".claude" / "settings.local.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _write_project_settings(repo_path: str, data: dict):
    """Write <repo>/.claude/settings.local.json atomically.

    The shared writer's Windows retry can pause, so a route calls this in a
    worker thread (``await asyncio.to_thread``) with
    ``_project_settings_lock`` held. The link check runs again here, right
    before the write: a link at ``.claude`` made after the route's check
    would move the write outside the project. ``LinkOutsideProject`` is the
    refusal; the route answers it with ``outside_project_response``.
    """
    refuse_outside_project(repo_path, *_PROJECT_SETTINGS_PATHS)
    claude_dir = Path(repo_path) / ".claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(claude_dir / "settings.local.json", json.dumps(data, indent=2))


def _validate_repo_path(repo_path: str | None, db) -> Path:
    """Return the project folder for ``repo_path``, resolved.

    The folder must be a project that jacked recorded
    (``known_project_path``). The check uses the recorded text, not the
    request text, and it does the disk checks only after that match. The
    folder must also be a git project, and not the root folder or the home
    folder: ``.claude`` in the home folder is the user's global settings
    folder.

    Raise ``ProjectRefused`` for each refusal. The route answers it with
    ``ProjectRefused.response``. A route calls this in a worker thread,
    because it reads the database and the disk.
    """
    p = Path(known_project_path(repo_path, db)).resolve()
    if p == Path(p.anchor) or p == Path.home():
        raise ProjectRefused(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "INVALID_REPO_PATH",
            "The dashboard does not write project settings in the root folder "
            "or in the home folder.",
        )
    if not p.is_dir():
        raise ProjectRefused(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "NOT_DIRECTORY",
            f"The project folder {p} does not exist.",
        )
    if not (p / ".git").exists():
        raise ProjectRefused(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "NOT_GIT_REPO",
            f"The project folder {p} is not a git project.",
        )
    return p


# --- Endpoints ---


@router.get("/claude-settings/projects")
def list_recorded_projects(request: Request):
    """List every project that jacked recorded, for the project-permissions list.

    The installations overview gives only the 20 most recent projects. This
    list has no limit. It reads only the database, never a project folder.
    No database, or a read that fails, gives an empty list. An answer that
    cannot be encoded is an error, not an empty list: the encoding is after
    the ``try``.
    """
    from jacked.web.project_activity import list_recorded_projects as _recorded

    db = getattr(request.app.state, "db", None)
    if db is None:
        return {"projects": []}
    try:
        projects = _recorded(db)
    except Exception:
        logger.exception("Could not read the recorded projects")
        return {"projects": []}
    return threaded_json.json_response({"projects": projects})


@router.get("/claude-settings/project-permissions")
def get_project_permissions(repo_path: str, request: Request):
    """Read project-level Claude Code permissions."""
    db = getattr(request.app.state, "db", None)
    try:
        resolved = _validate_repo_path(repo_path, db)
    except ProjectRefused as refused:
        return refused.response()
    link_error = _settings_link_error(resolved)
    if link_error:
        return link_error
    settings = _read_project_settings(str(resolved))
    perms = settings.get("permissions", {})
    return {
        "allow": perms.get("allow", []),
        "deny": perms.get("deny", []),
        "ask": perms.get("ask", []),
        "defaultMode": perms.get("defaultMode", "default"),
    }


class ProjectPermissionsRequest(BaseModel):
    repo_path: str
    allow: list[str] | None = None
    deny: list[str] | None = None
    ask: list[str] | None = None
    defaultMode: str | None = None


@router.put("/claude-settings/project-permissions")
async def set_project_permissions(body: ProjectPermissionsRequest, request: Request):
    """Update project-level Claude Code permissions."""
    if body.defaultMode and body.defaultMode not in VALID_PERMISSION_MODES:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"error": {"message": f"Invalid mode: {body.defaultMode}"}},
        )
    db = getattr(request.app.state, "db", None)
    try:
        resolved = await asyncio.to_thread(_validate_repo_path, body.repo_path, db)
    except ProjectRefused as refused:
        return refused.response()
    link_error = await asyncio.to_thread(_settings_link_error, resolved)
    if link_error:
        return link_error
    # Validate all patterns against the same rules as add_permission_rule —
    # dangerous-patterns blocklist + file-tool depth check. Prevents bypass via bulk PUT.
    for list_name, patterns in [("allow", body.allow), ("deny", body.deny), ("ask", body.ask)]:
        if patterns is None:
            continue
        for pat in patterns:
            stripped = pat.strip()
            if stripped.lower() in _DANGEROUS_PATTERNS_LOWER:
                return JSONResponse(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    content={
                        "error": {
                            "message": f"Pattern '{pat}' in {list_name} list is dangerously broad. It would auto-approve everything."
                        }
                    },
                )
            ft_match = _FILE_TOOL_PREFIX_RE.match(stripped)
            if ft_match and ft_match.group(1) in _FILE_TOOLS:
                segments = [s for s in ft_match.group(2).split("/") if s]
                if len(segments) < 3:
                    return JSONResponse(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        content={
                            "error": {
                                "message": (
                                    f"Pattern '{pat}' in {list_name} list is too broad. "
                                    "The path must have at least 3 directory segments."
                                )
                            }
                        },
                    )

    async with _project_settings_lock:
        settings = await asyncio.to_thread(_read_project_settings, str(resolved))
        if "permissions" not in settings:
            settings["permissions"] = {}
        if body.allow is not None:
            settings["permissions"]["allow"] = body.allow
        if body.deny is not None:
            settings["permissions"]["deny"] = body.deny
        if body.ask is not None:
            settings["permissions"]["ask"] = body.ask
        if body.defaultMode is not None:
            settings["permissions"]["defaultMode"] = body.defaultMode
        try:
            await asyncio.to_thread(_write_project_settings, str(resolved), settings)
        except LinkOutsideProject as escaped:
            return outside_project_response(escaped.relative)
    return {"ok": True}


# Non-exhaustive UX guardrail against obviously-catastrophic blanket rules.
_DANGEROUS_PATTERNS = {
    "Bash(*:*)",
    "Bash(rm:*)",
    "Bash(sudo:*)",
    "Bash(rm -rf:*)",
    "Bash(sh:*)",
    "Bash(bash:*)",
    # File-tool root patterns — would allow access to every file on the system
    "Read(/:*)",
    "Edit(/:*)",
    "Write(/:*)",
    "Grep(/:*)",
    "Glob(/:*)",
    "NotebookEdit(/:*)",
    # Empty-prefix patterns — bypass all path matching
    "Read(:*)",
    "Edit(:*)",
    "Write(:*)",
    "Grep(:*)",
    "Glob(:*)",
    "NotebookEdit(:*)",
    "Bash(:*)",
}
_DANGEROUS_PATTERNS_LOWER = {p.lower() for p in _DANGEROUS_PATTERNS}

_FILE_TOOLS = {"Read", "Edit", "Write", "Grep", "Glob", "NotebookEdit"}
_FILE_TOOL_PREFIX_RE = re.compile(r"^(\w+)\((.+):\*\)$")


class AddRuleRequest(BaseModel):
    pattern: str = Field(..., min_length=1, max_length=500)
    list_name: str = "allow"
    scope: str = "global"
    repo_path: str | None = None


@router.post("/claude-settings/permissions/rule")
async def add_permission_rule(body: AddRuleRequest, request: Request):
    """Add a single permission rule to allow/deny/ask list."""
    if body.list_name not in ("allow", "deny", "ask"):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"error": {"message": "Invalid list_name"}},
        )
    pattern = body.pattern.strip()
    if not pattern:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"error": {"message": "Pattern required"}},
        )
    # Case-insensitive check: tool names are case-sensitive in Claude Code
    # (Read, Bash, etc.) but we normalize to catch bypass attempts like "bash(*:*)".
    if pattern.lower() in _DANGEROUS_PATTERNS_LOWER:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "error": {
                    "message": f"Pattern '{pattern}' is dangerously broad. It would auto-approve everything."
                }
            },
        )

    # Block overly-broad file-tool prefix patterns (< 3 directory segments)
    ft_match = _FILE_TOOL_PREFIX_RE.match(pattern)
    if ft_match and ft_match.group(1) in _FILE_TOOLS:
        path_prefix = ft_match.group(2)
        segments = [s for s in path_prefix.split("/") if s]
        if len(segments) < 3:
            return JSONResponse(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                content={
                    "error": {
                        "message": (
                            f"Pattern '{pattern}' is too broad. "
                            "The path must have at least 3 directory segments."
                        )
                    }
                },
            )

    if body.scope == "project":
        db = getattr(request.app.state, "db", None)
        try:
            resolved = await asyncio.to_thread(_validate_repo_path, body.repo_path, db)
        except ProjectRefused as refused:
            return refused.response()
        link_error = await asyncio.to_thread(_settings_link_error, resolved)
        if link_error:
            return link_error
        async with _project_settings_lock:
            settings = await asyncio.to_thread(_read_project_settings, str(resolved))
            if "permissions" not in settings:
                settings["permissions"] = {}
            rules = settings["permissions"].get(body.list_name, [])
            if pattern not in rules:
                rules.append(pattern)
                settings["permissions"][body.list_name] = rules
                try:
                    await asyncio.to_thread(
                        _write_project_settings, str(resolved), settings
                    )
                except LinkOutsideProject as escaped:
                    return outside_project_response(escaped.relative)
        return {"ok": True, "scope": "project"}
    else:
        async with _features_mod._settings_lock:
            try:
                settings = await asyncio.to_thread(_read_settings_json)
            except SettingsUnreadableError:
                # A corrupt global settings.json: refuse to add the rule rather
                # than clobber the user's real permissions with a fresh file.
                return _features_mod._settings_unreadable_response()
            if "permissions" not in settings:
                settings["permissions"] = {}
            rules = settings["permissions"].get(body.list_name, [])
            if pattern not in rules:
                rules.append(pattern)
                settings["permissions"][body.list_name] = rules
                await asyncio.to_thread(_write_settings_json, settings)
        return {"ok": True, "scope": "global"}
