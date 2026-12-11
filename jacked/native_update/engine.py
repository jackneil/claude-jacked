"""Transactional native self-update engine with preflight gate and instant rollback."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from packaging.version import InvalidVersion, Version

from jacked.native_update.bundle import BundleInfo, prune_old_versions, set_current_version
from jacked.native_update.releases import download_verified_asset, get_latest_github_release
from jacked.native_update.staging import (
    refresh_windows_launchers as _refresh_windows_launchers,
    stage_archive_bundle as _stage_archive_bundle,
    stage_macos_app as _stage_macos_app,
)
from jacked.service import update_status as _us

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UpdateResult:
    """Result of one transactional native self-update run."""

    ok: bool
    from_version: str
    to_version: str
    rolled_back: bool = False
    noop: bool = False
    handoff_spawned: bool = False
    error: str = ""


def _version_is_newer(candidate: str, current: str) -> bool:
    try:
        return Version(candidate) > Version(current)
    except InvalidVersion:
        return False


def _ensure_writable(path: Path) -> None:
    target = path if path.exists() else path.parent
    probe = target / f".jacked-write-probe-{os.getpid()}"
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise PermissionError(
            f"Install directory {target} is not writable by current user. "
            "Move the app to a user-owned folder or run with appropriate permissions."
        ) from exc


def _win_creation_flags() -> int:
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    brk = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    return no_win | brk


def _spawn_detached(argv: list[str]) -> None:
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        try:
            subprocess.Popen(argv, creationflags=_win_creation_flags(), **kwargs)
        except OSError:
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.Popen(argv, creationflags=no_win, **kwargs)
    else:
        subprocess.Popen(argv, start_new_session=True, **kwargs)


def _run_step(argv: list[str], label: str, timeout: int = 120) -> None:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{label} failed (exit {proc.returncode})")


def _verify_service_up(port: int, expected_version: str, timeout: float = 25.0) -> bool:
    import urllib.request

    from jacked.service.updater import LISTENER_JACKED, VERSION_READ_TIMEOUT_SECONDS, classify_jacked_listener

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    known_mismatch: str | None = None
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        read_budget = min(VERSION_READ_TIMEOUT_SECONDS, max(1.0, remaining))
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/version", timeout=read_budget) as resp:
                data = json.loads(resp.read(4096))
                if isinstance(data, dict) and data.get("current"):
                    seen = str(data.get("current"))
                    if seen == expected_version:
                        return True
                    known_mismatch = seen
        except Exception:
            if known_mismatch is None:
                verdict, _ = classify_jacked_listener(port, min(2.0, max(0.2, deadline - time.monotonic())))
                if verdict == LISTENER_JACKED:
                    return True
        time.sleep(0.5)
    return False


def _write_recovery_note(text: str) -> None:
    try:
        from jacked.service.updater import RECOVERY_FILE

        RECOVERY_FILE.parent.mkdir(parents=True, exist_ok=True)
        RECOVERY_FILE.write_text(text, encoding="utf-8")
    except OSError:
        pass


def _rollback_pointer_and_settings(
    bundle: BundleInfo,
    old_py: Path,
    staged_app: Path | None = None,
    *,
    skip_service: bool = False,
) -> None:
    if bundle.is_macos_app:
        apps_dir = bundle.install_root
        live_app = apps_dir / "Jacked.app"
        prev_app = apps_dir / ".Jacked.app.prev"
        if prev_app.is_dir():
            if live_app.exists():
                shutil.rmtree(live_app, ignore_errors=True)
            shutil.move(str(prev_app), str(live_app))
        if staged_app and staged_app.exists():
            shutil.rmtree(staged_app, ignore_errors=True)
    else:
        set_current_version(bundle.install_root, bundle.version, bundle.platform)
    install_argv = [str(old_py), "-I", "-m", "jacked", "install", "--force", "--no-packs"]
    if skip_service:
        install_argv.append("--no-tray")
    try:
        subprocess.run(install_argv, capture_output=True, timeout=120)
    except Exception:
        logger.debug("Rollback install step raised", exc_info=True)


def apply_native_update(
    bundle: BundleInfo,
    *,
    target_version: str | None = None,
    skip_service: bool = False,
    port: int = 8321,
    defer_handoff: bool = False,
    no_rollback: bool = False,
    on_progress: Callable[[str, str], None] | None = None,
    _base_url: str | None = None,
    _allow_loopback: bool = False,
) -> UpdateResult:
    """Download, verify, stage, preflight, and atomically switch to the latest release."""
    del target_version  # Release query selects the latest verified GitHub release.
    emit = on_progress or (lambda _step, _msg: None)
    _ensure_writable(bundle.install_root)

    release = get_latest_github_release(
        repo=bundle.repo,
        platform_tag=bundle.platform,
        _base_url=_base_url,
        _allow_loopback=_allow_loopback,
    )
    if release is None:
        return UpdateResult(
            ok=False,
            from_version=bundle.version,
            to_version=bundle.version,
            error="Could not find a verified GitHub Release for this platform.",
        )
    if not _version_is_newer(release.version, bundle.version):
        return UpdateResult(ok=True, from_version=bundle.version, to_version=release.version, noop=True)

    try:
        lock_handle = _us.acquire_update_lock(_us.UPDATE_STATUS_FILE)
    except OSError as exc:
        return UpdateResult(
            ok=False,
            from_version=bundle.version,
            to_version=release.version,
            error=f"Could not acquire update lock ({type(exc).__name__}).",
        )
    if lock_handle is None:
        return UpdateResult(
            ok=False,
            from_version=bundle.version,
            to_version=release.version,
            error="Another jacked update is already running.",
        )

    staged_slot_or_app: Path | None = None
    switched = False
    try:
        try:
            _us.init_or_adopt_status(
                _us.UPDATE_STATUS_FILE,
                from_version=bundle.version,
                to_version=release.version,
                method="native",
            )
        except _us.LockBusy:
            return UpdateResult(
                ok=False,
                from_version=bundle.version,
                to_version=release.version,
                error="Another jacked update is already running.",
            )
        except Exception:
            pass

        emit("installing_package", f"Downloading and verifying v{release.version}...")
        _us.begin_phase(_us.UPDATE_STATUS_FILE, "installing_package")
        with tempfile.TemporaryDirectory(prefix="jacked-native-dl-") as dl_tmp:
            archive = download_verified_asset(
                release, Path(dl_tmp), _allow_loopback=_allow_loopback
            )
            if bundle.is_macos_app:
                staged_slot_or_app, new_py = _stage_macos_app(
                    archive, bundle.install_root, release.version, bundle.require_signature
                )
            else:
                staged_slot_or_app, new_py = _stage_archive_bundle(
                    archive,
                    bundle.install_root,
                    release.version,
                    bundle.platform,
                    bundle.require_signature,
                )
        _us.end_phase(_us.UPDATE_STATUS_FILE, "installing_package", status="ok")

        emit("preflight", "Running isolated preflight check on new version...")
        _us.begin_phase(_us.UPDATE_STATUS_FILE, "preflight")
        try:
            _run_step(
                [str(new_py), "-I", "-m", "jacked", "service", "preflight", "--timeout", "120"],
                "preflight",
                timeout=150,
            )
        except Exception as exc:
            _us.end_phase(_us.UPDATE_STATUS_FILE, "preflight", status="failed", error="preflight failed")
            if staged_slot_or_app is not None and staged_slot_or_app.exists():
                shutil.rmtree(staged_slot_or_app, ignore_errors=True)
            _us.mark_failed(_us.UPDATE_STATUS_FILE, error="preflight failed", recovery="jacked service preflight")
            return UpdateResult(
                ok=False,
                from_version=bundle.version,
                to_version=release.version,
                error=f"Preflight failed for v{release.version}: {type(exc).__name__}",
            )
        _us.end_phase(_us.UPDATE_STATUS_FILE, "preflight", status="ok")

        emit("migrating_settings", "Switching active version and migrating settings...")
        _us.begin_phase(_us.UPDATE_STATUS_FILE, "migrating_settings")
        if bundle.is_macos_app:
            live_app = bundle.install_root / "Jacked.app"
            prev_app = bundle.install_root / ".Jacked.app.prev"
            shutil.rmtree(prev_app, ignore_errors=True)
            switched = True
            if live_app.exists():
                shutil.move(str(live_app), str(prev_app))
            assert staged_slot_or_app is not None
            shutil.move(str(staged_slot_or_app), str(live_app))
            new_py = live_app / "Contents" / "Resources" / "runtime" / "bin" / "python3"
        else:
            if bundle.platform.startswith("windows") and staged_slot_or_app is not None:
                _refresh_windows_launchers(staged_slot_or_app / "bin", bundle.install_root / "bin")
            set_current_version(bundle.install_root, release.version, bundle.platform)
            switched = True

        no_tray_install = skip_service or defer_handoff
        install_argv = [str(new_py), "-I", "-m", "jacked", "install", "--force", "--no-packs"]
        if no_tray_install:
            install_argv.append("--no-tray")
        try:
            _run_step(
                install_argv,
                "install",
                timeout=120,
            )
        except Exception:
            _us.end_phase(_us.UPDATE_STATUS_FILE, "migrating_settings", status="failed", error="install failed")
            if not no_rollback:
                _rollback_pointer_and_settings(
                    bundle,
                    bundle.python_exe,
                    staged_slot_or_app if bundle.is_macos_app else None,
                    skip_service=no_tray_install,
                )
            _us.mark_failed(_us.UPDATE_STATUS_FILE, error="settings migration failed", recovery="jacked install --force")
            return UpdateResult(
                ok=False,
                from_version=bundle.version,
                to_version=release.version,
                rolled_back=not no_rollback,
                error=f"Settings migration failed for v{release.version}",
            )
        _us.end_phase(_us.UPDATE_STATUS_FILE, "migrating_settings", status="ok")

        if skip_service:
            if not bundle.is_macos_app:
                prune_old_versions(bundle.install_root, {release.version, bundle.version})
            _us.mark_succeeded(_us.UPDATE_STATUS_FILE)
            return UpdateResult(ok=True, from_version=bundle.version, to_version=release.version)

        if defer_handoff:
            emit("starting_service", "Spawning handoff worker to restart service...")
            _spawn_detached([
                str(new_py),
                "-I",
                "-m",
                "jacked",
                "_native_finish_handoff",
                "--old-pid",
                str(os.getpid()),
                "--port",
                str(port),
                "--old-version",
                bundle.version,
                "--new-version",
                release.version,
                "--install-root",
                str(bundle.install_root),
            ])
            return UpdateResult(
                ok=True,
                from_version=bundle.version,
                to_version=release.version,
                handoff_spawned=True,
            )

        emit("starting_service", "Restarting service on new version...")
        _us.begin_phase(_us.UPDATE_STATUS_FILE, "starting_service")
        try:
            _run_step([str(new_py), "-I", "-m", "jacked", "service", "restart"], "service restart", timeout=120)
            _us.end_phase(_us.UPDATE_STATUS_FILE, "starting_service", status="ok")
        except Exception:
            _us.end_phase(_us.UPDATE_STATUS_FILE, "starting_service", status="failed", error="restart failed")
            rolled = False
            if not no_rollback:
                _rollback_pointer_and_settings(bundle, bundle.python_exe, skip_service=skip_service)
                try:
                    _run_step([str(bundle.python_exe), "-I", "-m", "jacked", "service", "restart"], "rollback restart", timeout=120)
                    rolled = _verify_service_up(port, bundle.version, timeout=15.0)
                except Exception:
                    rolled = False
            _write_recovery_note(
                f"Jacked update to v{release.version} failed on service restart (rolled_back={rolled}).\n"
            )
            _us.mark_failed(_us.UPDATE_STATUS_FILE, error="service restart failed", recovery="jacked service restart")
            return UpdateResult(
                ok=False,
                from_version=bundle.version,
                to_version=release.version,
                rolled_back=rolled,
                error=f"Service restart failed on v{release.version}",
            )

        _us.begin_phase(_us.UPDATE_STATUS_FILE, "verifying_service")
        if not _verify_service_up(port, release.version, timeout=25.0):
            _us.end_phase(_us.UPDATE_STATUS_FILE, "verifying_service", status="failed", error="verify failed")
            rolled = False
            if not no_rollback:
                _rollback_pointer_and_settings(bundle, bundle.python_exe, skip_service=skip_service)
                try:
                    _run_step([str(bundle.python_exe), "-I", "-m", "jacked", "service", "restart"], "rollback restart", timeout=120)
                    rolled = _verify_service_up(port, bundle.version, timeout=15.0)
                except Exception:
                    rolled = False
            _write_recovery_note(
                f"Jacked update to v{release.version} failed health check (rolled_back={rolled}).\n"
            )
            _us.mark_failed(_us.UPDATE_STATUS_FILE, error="service did not verify", recovery="jacked service status")
            return UpdateResult(
                ok=False,
                from_version=bundle.version,
                to_version=release.version,
                rolled_back=rolled,
                error=f"v{release.version} did not answer /api/version cleanly",
            )
        _us.end_phase(_us.UPDATE_STATUS_FILE, "verifying_service", status="ok")

        _us.begin_phase(_us.UPDATE_STATUS_FILE, "refreshing_packs")
        pack_warn = False
        try:
            _run_step([str(new_py), "-I", "-m", "jacked", "packs", "update"], "packs update", timeout=120)
        except Exception:
            pack_warn = True
        _us.end_phase(
            _us.UPDATE_STATUS_FILE,
            "refreshing_packs",
            status="warning" if pack_warn else "ok",
        )
        _us.mark_succeeded(_us.UPDATE_STATUS_FILE)
        if not bundle.is_macos_app:
            prune_old_versions(bundle.install_root, {release.version, bundle.version})
        else:
            shutil.rmtree(bundle.install_root / ".Jacked.app.prev", ignore_errors=True)
        return UpdateResult(ok=True, from_version=bundle.version, to_version=release.version)
    except Exception as exc:
        logger.exception("Native self-update failed")
        if switched and not no_rollback:
            _rollback_pointer_and_settings(bundle, bundle.python_exe, skip_service=skip_service)
        _us.mark_failed(_us.UPDATE_STATUS_FILE, error=type(exc).__name__, recovery="jacked upgrade")
        return UpdateResult(
            ok=False,
            from_version=bundle.version,
            to_version=release.version,
            rolled_back=switched and not no_rollback,
            error=f"Update failed: {type(exc).__name__}",
        )
    finally:
        try:
            lock_handle.close()
        except Exception:
            pass
