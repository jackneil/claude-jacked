"""Integration tests wiring native install method through CLI, tray, API, and findbin."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

from click.testing import CliRunner

from jacked import upgrade_guard, version_check
from jacked._findbin_paths import candidate_paths
from jacked.install_method import can_auto_upgrade, detect_install_method, upgrade_command_label
from jacked.native_update.bundle import BundleInfo
from jacked.native_update.releases import ReleaseInfo


def _sample_bundle(tmp_path: Path, version: str = "0.117.0") -> BundleInfo:
    rt = tmp_path / "versions" / version / "runtime"
    rt.mkdir(parents=True, exist_ok=True)
    return BundleInfo(
        version=version,
        platform="windows-x64",
        bundle_dir=rt.parent,
        install_root=tmp_path,
        runtime_dir=rt,
        python_exe=rt / "python.exe",
        pythonw_exe=rt / "pythonw.exe",
        cli_bin=tmp_path / "bin" / "jacked.exe",
        require_signature=False,
        repo="jackneil/claude-jacked",
        is_macos_app=False,
    )


def test_detect_install_method_recognizes_native(tmp_path):
    ver_dir = tmp_path / "versions" / "0.117.1"
    rt = ver_dir / "runtime"
    rt.mkdir(parents=True)
    (rt / "python.exe").write_bytes(b"py")
    (ver_dir / "jacked-bundle.json").write_text(
        json.dumps({
            "schema": 1,
            "format": "native-bundle",
            "version": "0.117.1",
            "platform": "windows-x64",
            "install_root_rel": "../..",
        }),
        encoding="utf-8",
    )
    with patch.object(sys, "prefix", str(rt)), patch.object(sys, "executable", str(rt / "python.exe")):
        assert detect_install_method() == "native"
        assert can_auto_upgrade() == (True, "")
        assert upgrade_command_label() == "jacked upgrade"


def test_version_check_uses_github_release_for_native_and_ignores_pypi_cache(tmp_path, monkeypatch):
    cache = tmp_path / "version-cache.json"
    cache.write_text(
        json.dumps({
            "checked_at": 1e18,
            "current": "0.117.0",
            "installable_latest": "0.117.0",
            "source": "pypi",
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(version_check, "VERSION_CACHE", cache)
    bundle = _sample_bundle(tmp_path, "0.117.0")
    rel = ReleaseInfo(
        version="0.119.0",
        tag="v0.119.0",
        sums_url="https://github.com/s",
        asset_name="Jacked-windows-x64.zip",
        asset_url="https://github.com/a",
    )
    with (
        patch("jacked.install_method.detect_install_method", return_value="native"),
        patch("jacked.native_update.bundle.detect_native_bundle", return_value=bundle),
        patch("jacked.native_update.releases.get_latest_github_release", return_value=rel),
    ):
        res = version_check.check_version_cached("0.117.0", force=False)
    assert res is not None
    assert res["latest"] == "0.119.0"
    assert res["outdated"] is True
    assert res["install_method"] == "native"


def test_upgrade_guard_uses_github_for_native(tmp_path):
    bundle = _sample_bundle(tmp_path, "0.117.0")
    rel = ReleaseInfo(
        version="0.118.0",
        tag="v0.118.0",
        sums_url="https://github.com/s",
        asset_name="Jacked-windows-x64.zip",
        asset_url="https://github.com/a",
    )
    with (
        patch("jacked.install_method.detect_install_method", return_value="native"),
        patch("jacked.native_update.bundle.detect_native_bundle", return_value=bundle),
        patch("jacked.native_update.releases.get_latest_github_release", return_value=rel),
    ):
        versions = upgrade_guard._probe_index_versions_impl()
    assert versions.target == "0.118.0"
    assert versions.installable == "0.118.0"


def test_tray_updater_dispatches_to_native(tmp_path):
    from jacked.service import updater

    bundle = _sample_bundle(tmp_path, "0.117.0")
    with (
        patch("jacked.native_update.bundle.detect_native_bundle", return_value=bundle),
        patch("jacked.native_update.tray_ops.spawn_native_tray_updater") as mock_spawn,
    ):
        updater.spawn_updater_from_tray(1234, target_version="0.118.0", port=8321)
    mock_spawn.assert_called_once_with(1234, target_version="0.118.0", port=8321)


def test_api_run_upgrade_steps_dispatches_to_native():
    from jacked.api.routes import system

    async def _run():
        with (
            patch("jacked.install_method.detect_install_method", return_value="native"),
            patch.object(system, "_upgrade_broadcast", new_callable=AsyncMock),
            patch("jacked.native_update.api_ops.run_dashboard_native_upgrade", new_callable=AsyncMock) as mock_run,
        ):
            await system._run_upgrade_steps(ws_registry=None)
        mock_run.assert_awaited_once()

    asyncio.run(_run())


def test_cli_upgrade_dispatches_to_native_and_to_native_flag(tmp_path):
    from jacked.cli import main

    bundle = _sample_bundle(tmp_path, "0.117.0")
    with (
        patch("jacked.install_method.detect_install_method", return_value="native"),
        patch("jacked.native_update.bundle.detect_native_bundle", return_value=bundle),
        patch("jacked.native_update.cli_ops.run_cli_native_upgrade", return_value=0) as mock_up,
    ):
        res = CliRunner().invoke(main, ["upgrade", "--skip-service"])
    assert res.exit_code == 0
    mock_up.assert_called_once()

    with (
        patch("jacked.install_method.detect_install_method", return_value="uv"),
        patch("jacked.native_update.bundle.detect_native_bundle", return_value=None),
        patch("jacked.native_update.cli_ops.run_cli_migrate_to_native", return_value=0) as mock_mig,
    ):
        res2 = CliRunner().invoke(main, ["upgrade", "--to-native"])
    assert res2.exit_code == 0
    mock_mig.assert_called_once()


def test_findbin_paths_include_native_install_locations(tmp_path):
    win_bin = tmp_path / "AppData" / "Local" / "Jacked" / "bin"
    win_bin.mkdir(parents=True)
    (win_bin / "jacked.exe").write_bytes(b"mz")
    hits_win = candidate_paths("jacked", home=str(tmp_path), home_explicit=True, platform="win32")
    assert any(Path(p) == win_bin / "jacked.exe" for p in hits_win)

    mac_bin = tmp_path / "Applications" / "Jacked.app" / "Contents" / "MacOS"
    mac_bin.mkdir(parents=True)
    cli = mac_bin / "jacked"
    cli.write_bytes(b"#!/bin/sh\n")
    cli.chmod(0o755)
    hits_mac = candidate_paths("jacked", home=str(tmp_path), home_explicit=True, platform="darwin")
    assert any(Path(p) == cli for p in hits_mac)
