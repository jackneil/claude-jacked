"""Unit tests for jacked.native_update.engine and app_launch."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import shutil
import sys
import tarfile
import threading
import zipfile
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest

from jacked.native_update.bundle import BundleInfo, read_current_version, set_current_version
from jacked.native_update.engine import apply_native_update
from jacked.service import update_status as us_mod


@pytest.fixture(autouse=True)
def _isolated_update_status(tmp_path_factory, monkeypatch):
    state = tmp_path_factory.mktemp("native-engine-state")
    monkeypatch.setattr(us_mod, "UPDATE_STATUS_FILE", state / "update-status.json")


def _make_fake_bundle_zip(dest: Path, version: str, platform_tag: str = "windows-x64") -> Path:
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr(
            "jacked-bundle.json",
            json.dumps({
                "schema": 1,
                "format": "native-bundle",
                "version": version,
                "platform": platform_tag,
                "install_root_rel": "../..",
                "require_signature": False,
            }),
        )
        zf.writestr("runtime/python.exe", b"fake-py")
        zf.writestr("runtime/pythonw.exe", b"fake-pyw")
        zf.writestr("bin/jacked.exe", b"new-cli-bytes")
        zf.writestr("bin/jackedw.exe", b"new-gui-bytes")
    return dest


def _make_fake_bundle_tar(dest: Path, version: str) -> Path:
    with tarfile.open(dest, "w:gz") as tf:
        files = {
            f"{version}/jacked-bundle.json": json.dumps({
                "schema": 1,
                "format": "native-bundle",
                "version": version,
                "platform": "linux-x64",
                "install_root_rel": "../..",
                "require_signature": False,
            }).encode(),
            f"{version}/runtime/bin/python3": b"#!/bin/sh\necho py\n",
            f"{version}/bin/jacked": b"#!/bin/sh\necho cli\n",
        }
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o755
            tf.addfile(ti, io.BytesIO(data))
    return dest


def _start_release_server(serve_dir: Path, version: str, asset_path: Path):
    digest = hashlib.sha256(asset_path.read_bytes()).hexdigest()
    (serve_dir / "SHA256SUMS.txt").write_text(
        f"{digest}  {asset_path.name}\n", encoding="utf-8"
    )

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(QuietHandler, directory=str(serve_dir))
    )
    base = f"http://127.0.0.1:{server.server_address[1]}"
    (serve_dir / "latest.json").write_text(
        json.dumps({
            "tag_name": f"v{version}",
            "assets": [
                {"name": "SHA256SUMS.txt", "browser_download_url": f"{base}/SHA256SUMS.txt", "size": 100},
                {"name": asset_path.name, "browser_download_url": f"{base}/{asset_path.name}", "size": asset_path.stat().st_size},
            ],
        }),
        encoding="utf-8",
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, base


def _current_win_bundle(install_root: Path, version: str = "0.117.0") -> BundleInfo:
    ver_dir = install_root / "versions" / version
    rt = ver_dir / "runtime"
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "python.exe").write_bytes(b"old-py")
    (rt / "pythonw.exe").write_bytes(b"old-pyw")
    (install_root / "bin").mkdir(exist_ok=True)
    (install_root / "bin" / "jacked.exe").write_bytes(b"old-cli")
    set_current_version(install_root, version, "windows-x64")
    return BundleInfo(
        version=version,
        platform="windows-x64",
        bundle_dir=ver_dir,
        install_root=install_root,
        runtime_dir=rt,
        python_exe=rt / "python.exe",
        pythonw_exe=rt / "pythonw.exe",
        cli_bin=install_root / "bin" / "jacked.exe",
        require_signature=False,
        repo="jackneil/claude-jacked",
        is_macos_app=False,
    )


def test_apply_native_update_windows_happy_path_and_prunes(tmp_path):
    install_root = tmp_path / "Jacked"
    (install_root / "versions" / "0.115.0").mkdir(parents=True)
    bundle = _current_win_bundle(install_root, "0.117.0")

    serve = tmp_path / "serve"
    serve.mkdir()
    archive = _make_fake_bundle_zip(serve / "Jacked-windows-x64.zip", "0.118.0")
    server, base = _start_release_server(serve, "0.118.0", archive)
    try:
        from jacked.native_update import releases as rel_mod

        with (
            patch(
                "jacked.native_update.engine.get_latest_github_release",
                side_effect=rel_mod._get_latest_github_release_impl,
            ),
            patch("jacked.native_update.engine._run_step") as mock_step,
        ):
            res = apply_native_update(
                bundle, skip_service=True, _base_url=base, _allow_loopback=True
            )
        assert res.ok and res.to_version == "0.118.0"
        assert read_current_version(install_root, "windows-x64") == "0.118.0"
        assert (install_root / "bin" / "jacked.exe").read_bytes() == b"new-cli-bytes"
        assert not (install_root / "versions" / "0.115.0").exists()
        assert (install_root / "versions" / "0.117.0").exists()
        assert (install_root / "versions" / "0.118.0").exists()
        steps = [c.args[1] for c in mock_step.call_args_list]
        assert steps == ["preflight", "install"]
        install_argv = mock_step.call_args_list[1].args[0]
        assert "--no-tray" in install_argv
    finally:
        server.shutdown()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink semantics")
def test_apply_native_update_linux_happy_path(tmp_path):
    install_root = tmp_path / "jacked"
    ver_dir = install_root / "versions" / "0.117.0"
    rt = ver_dir / "runtime"
    (rt / "bin").mkdir(parents=True)
    (rt / "bin" / "python3").write_bytes(b"old")
    (ver_dir / "bin").mkdir()
    (ver_dir / "bin" / "jacked").write_bytes(b"old")
    set_current_version(install_root, "0.117.0", "linux-x64")
    bundle = BundleInfo(
        version="0.117.0",
        platform="linux-x64",
        bundle_dir=ver_dir,
        install_root=install_root,
        runtime_dir=rt,
        python_exe=rt / "bin" / "python3",
        pythonw_exe=None,
        cli_bin=ver_dir / "bin" / "jacked",
        require_signature=False,
        repo="jackneil/claude-jacked",
        is_macos_app=False,
    )

    serve = tmp_path / "serve"
    serve.mkdir()
    archive = _make_fake_bundle_tar(serve / "jacked-linux-x64.tar.gz", "0.118.0")
    server, base = _start_release_server(serve, "0.118.0", archive)
    try:
        from jacked.native_update import releases as rel_mod

        with (
            patch(
                "jacked.native_update.engine.get_latest_github_release",
                side_effect=rel_mod._get_latest_github_release_impl,
            ),
            patch("jacked.native_update.engine._run_step"),
        ):
            res = apply_native_update(
                bundle, skip_service=True, _base_url=base, _allow_loopback=True
            )
        assert res.ok and res.to_version == "0.118.0"
        assert read_current_version(install_root, "linux-x64") == "0.118.0"
    finally:
        server.shutdown()


def test_preflight_failure_leaves_current_version_untouched(tmp_path):
    install_root = tmp_path / "Jacked"
    bundle = _current_win_bundle(install_root, "0.117.0")
    serve = tmp_path / "serve"
    serve.mkdir()
    archive = _make_fake_bundle_zip(serve / "Jacked-windows-x64.zip", "0.118.0")
    server, base = _start_release_server(serve, "0.118.0", archive)
    try:
        from jacked.native_update import releases as rel_mod

        with (
            patch(
                "jacked.native_update.engine.get_latest_github_release",
                side_effect=rel_mod._get_latest_github_release_impl,
            ),
            patch("jacked.native_update.engine._run_step", side_effect=RuntimeError("preflight failed")),
        ):
            res = apply_native_update(
                bundle, skip_service=True, _base_url=base, _allow_loopback=True
            )
        assert not res.ok
        assert read_current_version(install_root, "windows-x64") == "0.117.0"
        assert not (install_root / "versions" / "0.118.0").exists()
    finally:
        server.shutdown()


def test_install_failure_rolls_back_pointer_and_reruns_old_install(tmp_path):
    install_root = tmp_path / "Jacked"
    bundle = _current_win_bundle(install_root, "0.117.0")
    serve = tmp_path / "serve"
    serve.mkdir()
    archive = _make_fake_bundle_zip(serve / "Jacked-windows-x64.zip", "0.118.0")
    server, base = _start_release_server(serve, "0.118.0", archive)
    try:
        from jacked.native_update import releases as rel_mod

        def step_side_effect(argv, label, timeout=120):
            if label == "install":
                raise RuntimeError("install broke")

        with (
            patch(
                "jacked.native_update.engine.get_latest_github_release",
                side_effect=rel_mod._get_latest_github_release_impl,
            ),
            patch("jacked.native_update.engine._run_step", side_effect=step_side_effect),
            patch("jacked.native_update.engine.subprocess.run") as mock_rb_run,
        ):
            res = apply_native_update(
                bundle, skip_service=True, _base_url=base, _allow_loopback=True
            )
        assert not res.ok and res.rolled_back is True
        assert read_current_version(install_root, "windows-x64") == "0.117.0"
        assert mock_rb_run.called
        assert str(bundle.python_exe) in mock_rb_run.call_args.args[0][0]
    finally:
        server.shutdown()


def test_defer_handoff_spawns_native_finish_handoff(tmp_path):
    install_root = tmp_path / "Jacked"
    bundle = _current_win_bundle(install_root, "0.117.0")
    serve = tmp_path / "serve"
    serve.mkdir()
    archive = _make_fake_bundle_zip(serve / "Jacked-windows-x64.zip", "0.118.0")
    server, base = _start_release_server(serve, "0.118.0", archive)
    try:
        from jacked.native_update import releases as rel_mod

        with (
            patch(
                "jacked.native_update.engine.get_latest_github_release",
                side_effect=rel_mod._get_latest_github_release_impl,
            ),
            patch("jacked.native_update.engine._run_step") as mock_step,
            patch("jacked.native_update.engine._spawn_detached") as mock_spawn,
        ):
            res = apply_native_update(
                bundle, defer_handoff=True, port=8321, _base_url=base, _allow_loopback=True
            )
        assert res.ok and res.handoff_spawned is True
        install_argv = [c.args[0] for c in mock_step.call_args_list if c.args[1] == "install"][0]
        assert "--no-tray" in install_argv
        argv = mock_spawn.call_args.args[0]
        assert "_native_finish_handoff" in argv
        assert "--new-version" in argv and "0.118.0" in argv
    finally:
        server.shutdown()


def test_noop_when_already_current(tmp_path):
    install_root = tmp_path / "Jacked"
    bundle = _current_win_bundle(install_root, "0.118.0")
    serve = tmp_path / "serve"
    serve.mkdir()
    archive = _make_fake_bundle_zip(serve / "Jacked-windows-x64.zip", "0.118.0")
    server, base = _start_release_server(serve, "0.118.0", archive)
    try:
        from jacked.native_update import releases as rel_mod

        with patch(
            "jacked.native_update.engine.get_latest_github_release",
            side_effect=rel_mod._get_latest_github_release_impl,
        ):
            res = apply_native_update(
                bundle, skip_service=True, _base_url=base, _allow_loopback=True
            )
        assert res.ok and res.noop is True
    finally:
        server.shutdown()


def test_finish_handoff_failure_rolls_back_without_crashing(tmp_path, monkeypatch):
    from jacked.native_update import app_launch

    install_root = tmp_path / "Jacked"
    old_bundle = _current_win_bundle(install_root, "0.118.0")
    old_py = install_root / "versions" / "0.117.0" / "runtime" / "python.exe"
    old_py.parent.mkdir(parents=True)
    old_py.write_bytes(b"old-py")
    rec_file = tmp_path / "jacked-update-failed.txt"
    monkeypatch.setattr(app_launch, "RECOVERY_FILE", rec_file)
    us_mod.init_status(us_mod.UPDATE_STATUS_FILE, from_version="0.117.0", to_version="0.118.0", method="native")

    from types import SimpleNamespace

    with (
        patch("jacked.native_update.app_launch.detect_native_bundle", return_value=old_bundle),
        patch("jacked.native_update.app_launch.wait_for_exit", return_value=True),
        patch("jacked.native_update.app_launch.subprocess.run", side_effect=[
            SimpleNamespace(returncode=0),  # post-exit install
            SimpleNamespace(returncode=1),  # service restart fails
            SimpleNamespace(returncode=0),  # rollback install
            SimpleNamespace(returncode=0),  # rollback restart
        ]),
    ):
        rc = app_launch.run_finish_handoff(
            old_pid=999999,
            port=8321,
            old_version="0.117.0",
            new_version="0.118.0",
            install_root=install_root,
        )
    assert rc == 1
    assert read_current_version(install_root, "windows-x64") == "0.117.0"
    assert rec_file.is_file()


def test_app_launch_reads_to_version_key_without_reinstalling(tmp_path, monkeypatch):
    from jacked import __version__
    from jacked.native_update import app_launch

    summary = tmp_path / "jacked-last-install.json"
    summary.write_text(json.dumps({"to_version": __version__}), encoding="utf-8")
    monkeypatch.setattr(app_launch, "last_install_path", lambda: summary)
    with (
        patch("jacked.native_update.app_launch.detect_native_bundle", return_value=None),
        patch("jacked.native_update.app_launch._service_healthy", return_value=True),
        patch("jacked.native_update.app_launch.webbrowser.open") as mock_open,
        patch("jacked.native_update.app_launch.subprocess.run") as mock_sub,
    ):
        app_launch.run_app_launch(port=8321)
    mock_open.assert_called_once()
    mock_sub.assert_not_called()


def test_tray_update_noop_and_early_failure_restart_service_via_detached_restart(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from jacked.native_update import tray_ops
    from jacked.native_update.engine import UpdateResult

    bundle = _current_win_bundle(tmp_path / "Jacked", "0.118.0")
    monkeypatch.setattr(tray_ops, "RECOVERY_FILE", tmp_path / "failed.txt")
    with (
        patch("jacked.native_update.tray_ops.detect_native_bundle", return_value=bundle),
        patch("jacked.native_update.tray_ops.wait_for_exit", return_value=True),
        patch("jacked.native_update.tray_ops.apply_native_update", return_value=UpdateResult(ok=True, from_version="0.118.0", to_version="0.118.0", noop=True)),
        patch("jacked.native_update.tray_ops.subprocess.run", return_value=SimpleNamespace(returncode=0)) as mock_run,
    ):
        rc = tray_ops.run_native_tray_update(parent_pid=123, port=8321)
    assert rc == 0
    assert ["service", "restart"] == mock_run.call_args.args[0][-2:]

    with (
        patch("jacked.native_update.tray_ops.detect_native_bundle", return_value=bundle),
        patch("jacked.native_update.tray_ops.wait_for_exit", return_value=True),
        patch("jacked.native_update.tray_ops.apply_native_update", return_value=UpdateResult(ok=False, from_version="0.118.0", to_version="0.119.0", rolled_back=False, error="preflight failed")),
        patch("jacked.native_update.tray_ops.subprocess.run", return_value=SimpleNamespace(returncode=0)) as mock_fail_run,
    ):
        rc2 = tray_ops.run_native_tray_update(parent_pid=123, port=8321)
    assert rc2 == 1
    assert ["service", "restart"] == mock_fail_run.call_args.args[0][-2:]


def test_macos_app_swap_failure_restores_prev_app(tmp_path):
    apps_dir = tmp_path / "Applications"
    live_app = apps_dir / "Jacked.app"
    old_py = live_app / "Contents" / "Resources" / "runtime" / "bin" / "python3"
    old_py.parent.mkdir(parents=True)
    old_py.write_bytes(b"old-py")
    (live_app / "Contents" / "Resources" / "jacked-bundle.json").write_text(
        json.dumps({"version": "0.117.0", "platform": "macos-arm64"}), encoding="utf-8"
    )

    staged_app = apps_dir / ".Jacked.app.staging"
    new_py = staged_app / "Contents" / "Resources" / "runtime" / "bin" / "python3"
    new_py.parent.mkdir(parents=True)
    new_py.write_bytes(b"new-py")

    bundle = BundleInfo(
        version="0.117.0",
        platform="macos-arm64",
        bundle_dir=live_app / "Contents" / "Resources",
        install_root=apps_dir,
        runtime_dir=live_app / "Contents" / "Resources" / "runtime",
        python_exe=old_py,
        pythonw_exe=None,
        cli_bin=live_app / "Contents" / "MacOS" / "jacked",
        require_signature=False,
        repo="jackneil/claude-jacked",
        is_macos_app=True,
    )
    serve = tmp_path / "serve"
    serve.mkdir()
    archive = serve / "Jacked-macos-arm64.dmg"
    archive.write_bytes(b"fake-dmg")
    server, base = _start_release_server(serve, "0.118.0", archive)
    real_move = shutil.move
    move_calls = {"n": 0}

    def _flaky_move(src, dst):
        move_calls["n"] += 1
        if move_calls["n"] == 2:
            raise OSError("disk busy on swap")
        return real_move(src, dst)

    try:
        from jacked.native_update import releases as rel_mod

        with (
            patch("jacked.native_update.engine.get_latest_github_release", side_effect=rel_mod._get_latest_github_release_impl),
            patch("jacked.native_update.engine._stage_macos_app", return_value=(staged_app, new_py)),
            patch("jacked.native_update.engine._run_step"),
            patch("jacked.native_update.engine.shutil.move", side_effect=_flaky_move),
            patch("jacked.native_update.engine.subprocess.run"),
        ):
            res = apply_native_update(bundle, skip_service=True, _base_url=base, _allow_loopback=True)
        assert not res.ok and res.rolled_back is True
        assert live_app.is_dir() and old_py.is_file()
        assert not (apps_dir / ".Jacked.app.prev").exists()
    finally:
        server.shutdown()
