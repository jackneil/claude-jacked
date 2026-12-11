"""GUI app entrypoint, macOS CLI symlink management, and deferred service handoff."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from jacked import __version__
from jacked.install_summary import last_install_path
from jacked.native_update.bundle import detect_native_bundle, prune_old_versions, set_current_version
from jacked.native_update.engine import _verify_service_up
from jacked.service import update_status as _us
from jacked.service.updater import RECOVERY_FILE, wait_for_exit

logger = logging.getLogger(__name__)


def ensure_macos_cli_symlink(
    app_path: Path,
    home: Path | None = None,
    *,
    replace_existing: bool = False,
) -> tuple[bool, str]:
    """Point ``~/.local/bin/jacked`` at ``Jacked.app/Contents/MacOS/jacked`` if safe."""
    target = app_path / "Contents" / "MacOS" / "jacked"
    if not target.exists():
        return False, "macOS app binary missing"
    bin_dir = (home or Path.home()) / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    link_path = bin_dir / "jacked"
    try:
        if link_path.is_symlink():
            if os.path.realpath(link_path) == os.path.realpath(target):
                return True, "already linked"
            link_path.unlink()
        elif link_path.exists():
            if replace_existing:
                link_path.unlink()
            else:
                return False, f"{link_path} already exists (remove or adjust PATH to use the app CLI)"
        os.symlink(target, link_path)
        return True, f"linked {link_path}"
    except OSError as exc:
        return False, f"could not create CLI symlink ({type(exc).__name__})"


def _service_healthy(port: int) -> bool:
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as resp:
            data = json.loads(resp.read(2048))
            return isinstance(data, dict) and data.get("status") == "ok"
    except Exception:
        return False


def run_app_launch(port: int = 8321) -> None:
    """GUI double-click entrypoint: ensure install + service running + open dashboard."""
    bundle = detect_native_bundle()
    if sys.platform == "darwin" and bundle and bundle.is_macos_app:
        ensure_macos_cli_symlink(bundle.bundle_dir.parent.parent)

    summary_file = last_install_path()
    needs_install = not summary_file.is_file()
    if not needs_install:
        try:
            data = json.loads(summary_file.read_text(encoding="utf-8"))
            needs_install = (data.get("to_version") or data.get("version")) != __version__
        except (OSError, ValueError):
            needs_install = True
    if needs_install:
        subprocess.run(
            [sys.executable, "-I", "-m", "jacked", "install", "--force", "--no-packs"],
            timeout=120,
        )

    if _service_healthy(port):
        webbrowser.open(f"http://127.0.0.1:{port}")
        return

    subprocess.run([sys.executable, "-I", "-m", "jacked", "start", "--port", str(port)], timeout=60)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if _service_healthy(port):
            break
        time.sleep(0.3)
    webbrowser.open(f"http://127.0.0.1:{port}")


def _restore_old_slot(install_root: Path, old_version: str, platform_tag: str) -> Path:
    if platform_tag == "macos-arm64":
        live_app = install_root / "Jacked.app"
        prev_app = install_root / ".Jacked.app.prev"
        if prev_app.is_dir():
            if live_app.exists():
                shutil.rmtree(live_app, ignore_errors=True)
            shutil.move(str(prev_app), str(live_app))
        return live_app / "Contents" / "Resources" / "runtime" / "bin" / "python3"
    set_current_version(install_root, old_version, platform_tag)
    if platform_tag.startswith("windows"):
        return install_root / "versions" / old_version / "runtime" / "python.exe"
    return install_root / "versions" / old_version / "runtime" / "bin" / "python3"


def _safe_end_phase(phase: str, status: str, error: str | None = None) -> None:
    try:
        _us.end_phase(_us.UPDATE_STATUS_FILE, phase, status=status, error=error)
    except Exception:
        logger.debug("end_phase(%s) raised", phase, exc_info=True)


def run_finish_handoff(
    *,
    old_pid: int,
    port: int,
    old_version: str,
    new_version: str,
    install_root: Path,
    no_rollback: bool = False,
) -> int:
    """Wait for the dying service PID, start new service, verify, or roll back."""
    bundle = detect_native_bundle()
    default_plat = "windows-x64" if os.name == "nt" else ("macos-arm64" if sys.platform == "darwin" else "linux-x64")
    platform_tag = bundle.platform if bundle else default_plat

    wait_for_exit(old_pid, timeout=20.0)
    time.sleep(0.5)

    lock_handle = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            lock_handle = _us.acquire_update_lock(_us.UPDATE_STATUS_FILE)
        except OSError:
            lock_handle = None
        if lock_handle is not None:
            break
        time.sleep(0.2)

    try:
        try:
            subprocess.run(
                [sys.executable, "-I", "-m", "jacked", "install", "--force", "--no-packs"],
                capture_output=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError):
            logger.debug("Post-exit service registration failed", exc_info=True)

        _us.begin_phase(_us.UPDATE_STATUS_FILE, "starting_service")
        try:
            start_proc = subprocess.run(
                [sys.executable, "-I", "-m", "jacked", "service", "restart"],
                capture_output=True,
                timeout=120,
            )
            start_ok = start_proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            start_ok = False

        if not start_ok:
            _safe_end_phase("starting_service", "failed", error="service restart failed")
        else:
            _safe_end_phase("starting_service", "ok")
            _us.begin_phase(_us.UPDATE_STATUS_FILE, "verifying_service")
            if _verify_service_up(port, new_version, timeout=25.0):
                _safe_end_phase("verifying_service", "ok")
                _us.begin_phase(_us.UPDATE_STATUS_FILE, "refreshing_packs")
                try:
                    pack_proc = subprocess.run(
                        [sys.executable, "-I", "-m", "jacked", "packs", "update"],
                        capture_output=True,
                        timeout=120,
                    )
                    pack_status = "warning" if pack_proc.returncode != 0 else "ok"
                except (OSError, subprocess.SubprocessError):
                    pack_status = "warning"
                _safe_end_phase("refreshing_packs", pack_status)
                _us.mark_succeeded(_us.UPDATE_STATUS_FILE)
                if bundle and not bundle.is_macos_app:
                    prune_old_versions(install_root, {new_version, old_version})
                elif platform_tag == "macos-arm64":
                    shutil.rmtree(install_root / ".Jacked.app.prev", ignore_errors=True)
                return 0
            _safe_end_phase("verifying_service", "failed", error="new service failed")

        if not no_rollback:
            old_py = _restore_old_slot(install_root, old_version, platform_tag)
            if old_py.is_file():
                try:
                    subprocess.run([str(old_py), "-I", "-m", "jacked", "install", "--force", "--no-packs"], timeout=120)
                    subprocess.run([str(old_py), "-I", "-m", "jacked", "service", "restart"], timeout=120)
                except (OSError, subprocess.SubprocessError):
                    logger.debug("Rollback commands raised", exc_info=True)
        try:
            RECOVERY_FILE.parent.mkdir(parents=True, exist_ok=True)
            RECOVERY_FILE.write_text(
                f"Jacked update to v{new_version} failed during service restart; rolled back to v{old_version}.\n",
                encoding="utf-8",
            )
        except OSError:
            pass
        try:
            _us.mark_failed(_us.UPDATE_STATUS_FILE, error=f"service failed on v{new_version}", recovery="jacked service status")
        except Exception:
            pass
        return 1
    finally:
        if lock_handle is not None:
            try:
                lock_handle.close()
            except Exception:
                pass
