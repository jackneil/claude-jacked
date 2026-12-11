"""Platform-specific bundle staging helpers (archive/DMG extraction and verification)."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

from jacked.atomic_io import replace_with_retry
from jacked.native_update.bundle import validate_version_token
from jacked.native_update.verify import (
    safe_extract_tar_gz,
    safe_extract_zip,
    verify_macos_app,
    verify_windows_bundle_signatures,
)


def refresh_windows_launchers(staged_bin_dir: Path, root_bin_dir: Path) -> None:
    """Best-effort update of outer shim EXEs by renaming open ones aside."""
    if not staged_bin_dir.is_dir():
        return
    root_bin_dir.mkdir(parents=True, exist_ok=True)
    for exe_name in ("jacked.exe", "jackedw.exe"):
        src = staged_bin_dir / exe_name
        if not src.is_file():
            continue
        dst = root_bin_dir / exe_name
        if dst.exists():
            try:
                if src.read_bytes() == dst.read_bytes():
                    continue
            except OSError:
                pass
            old = root_bin_dir / f"{exe_name}.old"
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                replace_with_retry(dst, old)
            except OSError:
                # Shim still locked elsewhere and old launcher still dispatches current.txt.
                continue
        tmp = root_bin_dir / f".{exe_name}.{os.getpid()}.tmp"
        old = root_bin_dir / f"{exe_name}.old"
        try:
            shutil.copy2(src, tmp)
            replace_with_retry(tmp, dst)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            if old.exists() and not dst.exists():
                try:
                    replace_with_retry(old, dst)
                except OSError:
                    pass
            continue


def stage_archive_bundle(
    archive: Path,
    install_root: Path,
    expected_version: str,
    platform_tag: str,
    require_signature: bool,
) -> tuple[Path, Path]:
    """Extract and verify Windows/Linux version slot; return ``(slot_dir, python_exe)``."""
    clean_ver = validate_version_token(expected_version)
    versions_dir = install_root / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    staging = versions_dir / f"{clean_ver}.staging"
    slot = versions_dir / clean_ver
    shutil.rmtree(staging, ignore_errors=True)
    try:
        if platform_tag.startswith("windows"):
            safe_extract_zip(archive, staging)
        else:
            safe_extract_tar_gz(archive, staging)
        nested = staging / clean_ver
        content_dir = (
            nested
            if nested.is_dir() and (nested / "jacked-bundle.json").is_file()
            else staging
        )
        marker_path = content_dir / "jacked-bundle.json"
        if not marker_path.is_file():
            raise ValueError("staged bundle is missing jacked-bundle.json")
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        if marker.get("version") != clean_ver:
            raise ValueError(f"staged version mismatch: {marker.get('version')!r}")
        if content_dir is not staging:
            moved = versions_dir / f"{clean_ver}.flat"
            shutil.rmtree(moved, ignore_errors=True)
            shutil.move(str(content_dir), str(moved))
            shutil.rmtree(staging, ignore_errors=True)
            staging = moved
        py_exe = (
            staging / "runtime" / "python.exe"
            if platform_tag.startswith("windows")
            else staging / "runtime" / "bin" / "python3"
        )
        if not py_exe.is_file():
            raise ValueError("staged runtime python binary is missing")
        if platform_tag.startswith("windows"):
            sig = verify_windows_bundle_signatures(staging, require_signature=require_signature)
            if not sig.ok:
                raise ValueError(sig.reason)
        if slot.exists():
            shutil.rmtree(slot, ignore_errors=True)
        if slot.exists():
            raise PermissionError(f"target version slot {slot.name} is still locked")
        shutil.move(str(staging), str(slot))
        slot_py = (
            slot / "runtime" / "python.exe"
            if platform_tag.startswith("windows")
            else slot / "runtime" / "bin" / "python3"
        )
        return slot, slot_py
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def stage_macos_app(
    dmg_path: Path,
    apps_dir: Path,
    expected_version: str,
    require_signature: bool,
) -> tuple[Path, Path]:
    """Attach DMG, copy ``Jacked.app`` to staging, verify codesign and version."""
    staging_app = apps_dir / ".Jacked.app.staging"
    shutil.rmtree(staging_app, ignore_errors=True)
    mount_point: str | None = None
    try:
        attach = subprocess.run(
            ["/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-plist", str(dmg_path)],
            capture_output=True,
            timeout=60,
        )
        if attach.returncode != 0:
            raise ValueError("failed to mount macOS update DMG")
        plist = plistlib.loads(attach.stdout)
        for entity in plist.get("system-entities", []):
            mp = entity.get("mount-point")
            if isinstance(mp, str) and mp:
                mount_point = mp
                break
        if not mount_point:
            raise ValueError("mounted DMG has no mount point")
        src_app = Path(mount_point) / "Jacked.app"
        if not src_app.is_dir():
            raise ValueError("DMG does not contain Jacked.app")
        ditto = subprocess.run(
            ["/usr/bin/ditto", str(src_app), str(staging_app)],
            capture_output=True,
            timeout=120,
        )
        if ditto.returncode != 0:
            raise ValueError("failed to copy staged Jacked.app")
    finally:
        if mount_point:
            subprocess.run(
                ["/usr/bin/hdiutil", "detach", "-quiet", mount_point],
                capture_output=True,
                timeout=30,
            )

    marker_path = staging_app / "Contents" / "Resources" / "jacked-bundle.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    if marker.get("version") != expected_version:
        shutil.rmtree(staging_app, ignore_errors=True)
        raise ValueError(f"staged app version mismatch: {marker.get('version')!r}")
    sig = verify_macos_app(staging_app, require_signature=require_signature)
    if not sig.ok:
        shutil.rmtree(staging_app, ignore_errors=True)
        raise ValueError(sig.reason)
    return staging_app, staging_app / "Contents" / "Resources" / "runtime" / "bin" / "python3"
