"""API routes for Antigravity plugin management and PasserJack status."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from jacked.antigravity.plugins import (
    import_claude_plugins,
    list_antigravity_plugins,
    set_antigravity_plugin_enabled,
)

router = APIRouter()


class TogglePluginBody(BaseModel):
    enabled: bool


@router.get("/antigravity/plugins")
async def get_antigravity_plugins():
    """List installed Antigravity plugins and PasserJack hook status."""
    return await asyncio.to_thread(list_antigravity_plugins)


@router.post("/antigravity/plugins/{name}/toggle")
async def toggle_antigravity_plugin(name: str, body: TogglePluginBody):
    """Enable or disable an Antigravity plugin."""
    try:
        return await asyncio.to_thread(set_antigravity_plugin_enabled, name, body.enabled)
    except ValueError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": {"message": str(exc), "code": "INVALID_PLUGIN_NAME"}},
        )
    except KeyError as exc:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": {"message": str(exc), "code": "PLUGIN_NOT_FOUND"}},
        )


@router.post("/antigravity/plugins/import-claude")
async def import_claude_plugins_route():
    """Explicitly import compatible Claude Code plugins via ``agy plugin import claude``."""
    result = await asyncio.to_thread(import_claude_plugins)
    if not result.get("ok"):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": {"message": result.get("error") or "Import failed", "code": "IMPORT_FAILED"}},
        )
    return result
