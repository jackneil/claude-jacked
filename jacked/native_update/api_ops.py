"""Dashboard POST /api/upgrade flow for self-contained native bundles."""

from __future__ import annotations

import asyncio
import logging
import os

from jacked.api.upgrade_steps import UpgradeStepError, _upgrade_broadcast
from jacked.native_update.bundle import detect_native_bundle
from jacked.native_update.engine import apply_native_update

logger = logging.getLogger(__name__)


async def run_dashboard_native_upgrade(ws_registry, *, port: int = 8321) -> None:
    """Download, preflight, migrate, spawn handoff, and cleanly exit the server."""
    bundle = await asyncio.to_thread(detect_native_bundle)
    if bundle is None:
        raise UpgradeStepError("Native bundle marker missing for native upgrade.")

    loop = asyncio.get_running_loop()

    def _on_progress(step: str, message: str) -> None:
        asyncio.run_coroutine_threadsafe(
            _upgrade_broadcast(ws_registry, "upgrade_progress", {"step": step, "message": message}),
            loop,
        )

    await _upgrade_broadcast(
        ws_registry,
        "upgrade_progress",
        {"step": "upgrade", "message": "Downloading verified native update..."},
    )
    result = await asyncio.to_thread(
        apply_native_update,
        bundle,
        port=port,
        defer_handoff=True,
        on_progress=_on_progress,
    )
    if result.noop:
        await _upgrade_broadcast(
            ws_registry,
            "upgrade_noop",
            {"message": f"Already running v{result.from_version}."},
        )
        return
    if not result.ok:
        raise UpgradeStepError(result.error or "Native update failed.")

    await _upgrade_broadcast(
        ws_registry,
        "upgrade_complete",
        {"message": f"Restarting jacked v{result.to_version}..."},
    )
    await asyncio.sleep(1.5)
    try:
        # os._exit runs no exit handler, so the lid setting of Keep Awake is put back here.
        from jacked.service import keep_awake

        keep_awake.KEEPER.shutdown()
    finally:
        # _native_finish_handoff is waiting on our PID; clean immediate exit hands off.
        os._exit(0)
