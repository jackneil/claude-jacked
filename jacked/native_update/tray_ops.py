"""Detached tray updater adapter for self-contained native bundles."""

from __future__ import annotations

import logging
import subprocess
import sys

from jacked.native_update.bundle import detect_native_bundle
from jacked.native_update.engine import _spawn_detached, apply_native_update
from jacked.service import update_status as _us
from jacked.service.updater import RECOVERY_FILE, wait_for_exit

logger = logging.getLogger(__name__)


def spawn_native_tray_updater(
    parent_pid: int,
    target_version: str | None = None,
    port: int = 8321,
) -> None:
    """Spawn a detached Python helper in the native runtime for tray-triggered updates."""
    argv = [
        sys.executable,
        "-I",
        "-m",
        "jacked",
        "_native_tray_update",
        "--parent-pid",
        str(parent_pid),
        "--port",
        str(port),
    ]
    if target_version:
        argv.extend(["--target-version", target_version])
    _spawn_detached(argv)


def run_native_tray_update(
    *,
    parent_pid: int,
    target_version: str | None = None,
    port: int = 8321,
) -> int:
    """Wait for the parent tray to stop, then apply the verified native update."""
    bundle = detect_native_bundle()
    if bundle is None:
        logger.error("Native tray update invoked outside a native bundle")
        return 2

    if not wait_for_exit(parent_pid, timeout=20.0):
        logger.warning("Parent tray PID %d did not exit within 20s; attempting update carefully", parent_pid)

    result = apply_native_update(
        bundle,
        target_version=target_version,
        skip_service=False,
        port=port,
        defer_handoff=False,
    )
    if result.ok:
        if result.noop:
            try:
                subprocess.run(
                    [sys.executable, "-I", "-m", "jacked", "service", "restart"],
                    capture_output=True,
                    timeout=120,
                )
            except Exception:
                logger.debug("Noop service restart failed", exc_info=True)
            try:
                _us.mark_succeeded(_us.UPDATE_STATUS_FILE)
            except Exception:
                pass
        return 0

    try:
        RECOVERY_FILE.parent.mkdir(parents=True, exist_ok=True)
        RECOVERY_FILE.write_text(
            f"Jacked native tray update failed: {result.error}\n\n"
            "Recovery:\n  jacked upgrade\n  jacked service start\n",
            encoding="utf-8",
        )
    except OSError:
        pass
    # Restart the previous slot in detached mode if apply aborted before restarting.
    if not result.rolled_back:
        try:
            subprocess.run(
                [sys.executable, "-I", "-m", "jacked", "service", "restart"],
                capture_output=True,
                timeout=120,
            )
        except Exception:
            pass
    try:
        _us.mark_failed(_us.UPDATE_STATUS_FILE, error=result.error, recovery="jacked upgrade")
    except Exception:
        pass
    return 1
