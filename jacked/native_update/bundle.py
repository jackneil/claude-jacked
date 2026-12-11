"""Native bundle layout detection and atomic side-by-side version slot management."""

from __future__ import annotations

import json
import logging
import os
import platform as _platform
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from jacked.atomic_io import atomic_write_text, replace_with_retry
from jacked.native_update import BUNDLE_MARKER_NAME, GITHUB_REPO
from jacked.regular_file import is_reparse_point

logger = logging.getLogger(__name__)

_VERSION_TOKEN_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$")

_ASSET_NAMES: dict[str, str] = {
    "windows-x64": "Jacked-windows-x64.zip",
    "macos-arm64": "Jacked-macos-arm64.dmg",
    "linux-x64": "jacked-linux-x64.tar.gz",
    "linux-arm64": "jacked-linux-arm64.tar.gz",
}

_INSTALLER_NAMES: dict[str, str] = {
    "windows-x64": "Jacked-Setup.exe",
    "macos-arm64": "Jacked-macos-arm64.dmg",
    "linux-x64": "install.sh",
    "linux-arm64": "install.sh",
}


@dataclass(frozen=True)
class BundleInfo:
    """Metadata describing the currently running self-contained native bundle."""

    version: str
    platform: str
    bundle_dir: Path
    install_root: Path
    runtime_dir: Path
    python_exe: Path
    pythonw_exe: Path | None
    cli_bin: Path | None
    require_signature: bool
    repo: str
    is_macos_app: bool


def validate_version_token(version: str) -> str:
    """Validate that a version token is safe for filesystem paths.

    >>> validate_version_token("0.117.1")
    '0.117.1'
    >>> validate_version_token("../evil")
    Traceback (most recent call last):
    ...
    ValueError: invalid version token
    """
    if not isinstance(version, str) or not _VERSION_TOKEN_RE.fullmatch(version):
        raise ValueError("invalid version token")
    if ".." in version or "/" in version or "\\" in version:
        raise ValueError("invalid version token")
    return version


def current_platform_tag(
    sys_platform: str | None = None,
    machine: str | None = None,
) -> str | None:
    """Return the normalized native-release platform tag, or None if unsupported.

    >>> current_platform_tag("win32", "AMD64")
    'windows-x64'
    >>> current_platform_tag("darwin", "arm64")
    'macos-arm64'
    >>> current_platform_tag("linux", "x86_64")
    'linux-x64'
    >>> current_platform_tag("linux", "aarch64")
    'linux-arm64'
    """
    plat = sys.platform if sys_platform is None else sys_platform
    arch = (_platform.machine() if machine is None else machine).lower()
    if plat == "win32":
        if arch in ("amd64", "x86_64", "x64"):
            return "windows-x64"
        return None
    if plat == "darwin":
        if arch in ("arm64", "aarch64"):
            return "macos-arm64"
        return None
    if plat.startswith("linux"):
        if arch in ("x86_64", "amd64", "x64"):
            return "linux-x64"
        if arch in ("aarch64", "arm64"):
            return "linux-arm64"
        return None
    return None


def native_asset_name(platform_tag: str) -> str:
    """Return the self-update archive/DMG filename for *platform_tag*."""
    if platform_tag not in _ASSET_NAMES:
        raise ValueError(f"unsupported native platform: {platform_tag}")
    return _ASSET_NAMES[platform_tag]


def installer_asset_name(platform_tag: str) -> str:
    """Return the primary end-user installer filename for *platform_tag*."""
    if platform_tag not in _INSTALLER_NAMES:
        raise ValueError(f"unsupported native platform: {platform_tag}")
    return _INSTALLER_NAMES[platform_tag]


def _resolve_marker_and_bundle(
    prefix: str | Path | None,
    executable: str | Path | None,
) -> tuple[Path, dict] | None:
    """Find and parse ``jacked-bundle.json`` adjacent to runtime root."""
    candidates: list[Path] = []
    if prefix is not None:
        p = Path(prefix)
        candidates.append(p.parent / BUNDLE_MARKER_NAME)
        candidates.append(p / BUNDLE_MARKER_NAME)
    if executable is not None:
        exe = Path(executable)
        for parent in (exe.parent, exe.parent.parent, exe.parent.parent.parent):
            candidates.append(parent / BUNDLE_MARKER_NAME)

    seen: set[Path] = set()
    for marker in candidates:
        if marker in seen:
            continue
        seen.add(marker)
        try:
            st = marker.lstat()
            if st.st_size > 65_536:
                continue
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(data, dict)
            and data.get("schema") == 1
            and data.get("format") == "native-bundle"
        ):
            return marker.parent, data
    return None


def _resolve_install_root(bundle_dir: Path, raw_rel: object) -> Path:
    """Resolve install root safely relative to *bundle_dir* without escaping."""
    if not isinstance(raw_rel, str) or not raw_rel:
        return bundle_dir.parent
    rel = Path(raw_rel)
    if rel.is_absolute():
        return bundle_dir.parent
    resolved = Path(os.path.normpath(bundle_dir / rel))
    # Limit upward traversal to avoid leaving the install envelope.
    if len(rel.parts) > 4:
        return bundle_dir.parent
    return resolved


def detect_native_bundle(
    prefix: str | Path | None = None,
    executable: str | Path | None = None,
) -> BundleInfo | None:
    """Return BundleInfo if executing inside a valid native bundle, else None.

    Never raises: malformed or absent markers return None so normal Python/uv
    environments fall through unchanged.
    """
    eff_prefix = sys.prefix if prefix is None else prefix
    eff_exe = sys.executable if executable is None else executable
    found = _resolve_marker_and_bundle(eff_prefix, eff_exe)
    if found is None:
        return None
    bundle_dir, data = found
    try:
        version = validate_version_token(str(data.get("version", "")))
        platform_tag = str(data.get("platform", ""))
        if platform_tag not in _ASSET_NAMES:
            return None
    except ValueError:
        return None

    runtime_dir = Path(eff_prefix)
    if not (runtime_dir / "python.exe").exists() and not (runtime_dir / "bin" / "python3").exists():
        candidate_rt = bundle_dir / "runtime"
        if candidate_rt.is_dir():
            runtime_dir = candidate_rt

    is_mac = platform_tag == "macos-arm64" and bundle_dir.name == "Resources" and bundle_dir.parent.name == "Contents"
    install_root = _resolve_install_root(bundle_dir, data.get("install_root_rel"))
    if platform_tag == "windows-x64":
        py_exe = runtime_dir / "python.exe"
        pyw_candidate = runtime_dir / "pythonw.exe"
        pyw_exe = pyw_candidate if pyw_candidate.exists() else None
        cli_candidate = install_root / "bin" / "jacked.exe"
    elif is_mac:
        py_exe = runtime_dir / "bin" / "python3"
        pyw_exe = None
        cli_candidate = bundle_dir.parent / "MacOS" / "jacked"
    else:
        py_exe = runtime_dir / "bin" / "python3"
        pyw_exe = None
        cli_candidate = bundle_dir / "bin" / "jacked"

    cli_bin = cli_candidate if cli_candidate.exists() else None
    repo = str(data.get("repo") or GITHUB_REPO)
    require_sig = bool(data.get("require_signature", False))
    return BundleInfo(
        version=version,
        platform=platform_tag,
        bundle_dir=bundle_dir,
        install_root=install_root,
        runtime_dir=runtime_dir,
        python_exe=py_exe,
        pythonw_exe=pyw_exe,
        cli_bin=cli_bin,
        require_signature=require_sig,
        repo=repo,
        is_macos_app=is_mac,
    )


def read_current_version(install_root: Path, platform_tag: str) -> str | None:
    """Read active version slot from ``current.txt`` (Windows) or ``current`` symlink."""
    try:
        if platform_tag.startswith("windows"):
            pointer = install_root / "current.txt"
            raw = pointer.read_text(encoding="utf-8").strip()
            return validate_version_token(raw)
        if platform_tag.startswith("linux"):
            link = install_root / "current"
            if link.is_symlink():
                target = Path(os.readlink(link))
                return validate_version_token(target.name)
    except (OSError, ValueError):
        return None
    return None


def set_current_version(install_root: Path, version: str, platform_tag: str) -> None:
    """Atomically update the active version pointer on disk."""
    clean = validate_version_token(version)
    if platform_tag.startswith("windows"):
        atomic_write_text(install_root / "current.txt", clean + "\n")
        return
    if platform_tag.startswith("linux"):
        install_root.mkdir(parents=True, exist_ok=True)
        link = install_root / "current"
        fd, tmp_name = tempfile.mkstemp(prefix=".current.", dir=install_root)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            tmp_path.unlink()
            os.symlink(os.path.join("versions", clean), tmp_path)
            replace_with_retry(tmp_path, link)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return
    raise ValueError(f"version pointer not used for platform: {platform_tag}")


def prune_old_versions(install_root: Path, keep: set[str]) -> list[str]:
    """Remove unreferenced ``versions/<ver>`` slots best-effort; skip locked dirs."""
    versions_dir = install_root / "versions"
    if not versions_dir.is_dir():
        return []
    keep_clean = {v for v in keep if v}
    removed: list[str] = []
    try:
        entries = list(versions_dir.iterdir())
    except OSError:
        return []
    for entry in entries:
        if entry.name in keep_clean:
            continue
        if entry.name.endswith(".staging"):
            continue
        try:
            info = entry.lstat()
            if entry.is_symlink() or is_reparse_point(info):
                continue
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=False)
                removed.append(entry.name)
        except OSError:
            # Windows holds open DLL/EXE handles in another process; skip safely.
            continue
    return sorted(removed)
