"""Unit tests for jacked.native_update.bundle."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from jacked.native_update.bundle import (
    current_platform_tag,
    detect_native_bundle,
    installer_asset_name,
    native_asset_name,
    prune_old_versions,
    read_current_version,
    set_current_version,
    validate_version_token,
)


def _write_win_bundle(root: Path, version: str = "0.118.0", require_signature: bool = False) -> Path:
    ver_dir = root / "versions" / version
    rt = ver_dir / "runtime"
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "python.exe").write_bytes(b"py")
    (rt / "pythonw.exe").write_bytes(b"pyw")
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin" / "jacked.exe").write_bytes(b"cli")
    (ver_dir / "jacked-bundle.json").write_text(
        json.dumps({
            "schema": 1,
            "format": "native-bundle",
            "version": version,
            "platform": "windows-x64",
            "install_root_rel": "../..",
            "repo": "jackneil/claude-jacked",
            "require_signature": require_signature,
        }),
        encoding="utf-8",
    )
    return rt


def test_platform_and_asset_mapping():
    assert current_platform_tag("win32", "AMD64") == "windows-x64"
    assert current_platform_tag("darwin", "arm64") == "macos-arm64"
    assert current_platform_tag("linux", "x86_64") == "linux-x64"
    assert current_platform_tag("linux", "aarch64") == "linux-arm64"
    assert current_platform_tag("freebsd14", "amd64") is None

    assert native_asset_name("windows-x64") == "Jacked-windows-x64.zip"
    assert native_asset_name("macos-arm64") == "Jacked-macos-arm64.dmg"
    assert native_asset_name("linux-x64") == "jacked-linux-x64.tar.gz"
    assert native_asset_name("linux-arm64") == "jacked-linux-arm64.tar.gz"

    assert installer_asset_name("windows-x64") == "Jacked-Setup.exe"
    assert installer_asset_name("macos-arm64") == "Jacked-macos-arm64.dmg"
    assert installer_asset_name("linux-x64") == "install.sh"


def test_detect_native_bundle_windows(tmp_path):
    rt = _write_win_bundle(tmp_path, version="0.118.0", require_signature=True)
    info = detect_native_bundle(prefix=rt, executable=rt / "python.exe")
    assert info is not None
    assert info.version == "0.118.0"
    assert info.platform == "windows-x64"
    assert info.install_root == tmp_path
    assert info.python_exe == rt / "python.exe"
    assert info.pythonw_exe == rt / "pythonw.exe"
    assert info.cli_bin == tmp_path / "bin" / "jacked.exe"
    assert info.require_signature is True
    assert info.is_macos_app is False


def test_detect_native_bundle_macos_app(tmp_path):
    app = tmp_path / "Jacked.app"
    resources = app / "Contents" / "Resources"
    rt = resources / "runtime"
    (rt / "bin").mkdir(parents=True)
    (rt / "bin" / "python3").write_bytes(b"py")
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "MacOS" / "jacked").write_bytes(b"cli")
    (resources / "jacked-bundle.json").write_text(
        json.dumps({
            "schema": 1,
            "format": "native-bundle",
            "version": "0.118.0",
            "platform": "macos-arm64",
            "install_root_rel": "../../..",
            "require_signature": True,
        }),
        encoding="utf-8",
    )
    info = detect_native_bundle(prefix=rt, executable=rt / "bin" / "python3")
    assert info is not None
    assert info.is_macos_app is True
    assert info.cli_bin == app / "Contents" / "MacOS" / "jacked"
    assert info.install_root == tmp_path


def test_detect_native_bundle_returns_none_for_missing_or_corrupt(tmp_path):
    assert detect_native_bundle(prefix=tmp_path / "venv", executable=tmp_path / "venv" / "python") is None
    (tmp_path / "jacked-bundle.json").write_text("{bad json", encoding="utf-8")
    assert detect_native_bundle(prefix=tmp_path / "runtime", executable=tmp_path / "runtime" / "python") is None


def test_validate_version_token_rejects_traversal():
    assert validate_version_token("0.118.0") == "0.118.0"
    for bad in ("", "..", "../0.1", "0.1/foo", "0.1\\foo", "0.1;rm"):
        with pytest.raises(ValueError):
            validate_version_token(bad)


def test_windows_current_pointer_roundtrip(tmp_path):
    set_current_version(tmp_path, "0.118.0", "windows-x64")
    assert read_current_version(tmp_path, "windows-x64") == "0.118.0"
    set_current_version(tmp_path, "0.119.0", "windows-x64")
    assert read_current_version(tmp_path, "windows-x64") == "0.119.0"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink semantics")
def test_linux_current_symlink_roundtrip(tmp_path):
    (tmp_path / "versions" / "0.118.0").mkdir(parents=True)
    (tmp_path / "versions" / "0.119.0").mkdir(parents=True)
    set_current_version(tmp_path, "0.118.0", "linux-x64")
    assert read_current_version(tmp_path, "linux-x64") == "0.118.0"
    set_current_version(tmp_path, "0.119.0", "linux-x64")
    assert read_current_version(tmp_path, "linux-x64") == "0.119.0"
    assert os.readlink(tmp_path / "current") == "versions/0.119.0"


def test_prune_old_versions_keeps_specified_and_skips_staging(tmp_path):
    for name in ("0.115.0", "0.116.0", "0.117.0", "0.118.0", "0.119.0.staging"):
        (tmp_path / "versions" / name).mkdir(parents=True)
    removed = prune_old_versions(tmp_path, keep={"0.117.0", "0.118.0"})
    assert removed == ["0.115.0", "0.116.0"]
    assert (tmp_path / "versions" / "0.117.0").exists()
    assert (tmp_path / "versions" / "0.118.0").exists()
    assert (tmp_path / "versions" / "0.119.0.staging").exists()


def test_only_the_macos_app_stops_writing_bytecode(tmp_path, monkeypatch):
    """`python -I` ignores PYTHONDONTWRITEBYTECODE, and one cache file written
    into the signed macOS app breaks the seal of its signature. The Windows
    and Linux bundles must keep writing: their updaters do not keep file
    times, so without a fresh cache every start compiles the package again."""
    import jacked

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    assert jacked._keep_bundle_sealed(str(runtime), "darwin") is False

    (tmp_path / "jacked-bundle.json").write_text("{}", encoding="utf-8")
    for unsealed in ("win32", "linux"):
        assert jacked._keep_bundle_sealed(str(runtime), unsealed) is False
        assert sys.dont_write_bytecode is False
    assert jacked._keep_bundle_sealed(str(runtime), "darwin") is True
    assert sys.dont_write_bytecode is True
