"""Cross-OS loopback E2E verification of native self-update and zero-network rollback."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import http.server
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from functools import partial
from pathlib import Path


@contextmanager
def _isolated_home(fake_home: Path):
    """Set isolated home environment variables BEFORE importing any jacked modules."""
    old_env = os.environ.copy()
    os.environ["HOME"] = str(fake_home)
    os.environ["USERPROFILE"] = str(fake_home)
    os.environ["JACKED_HOME"] = str(fake_home)
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "GROK_HOME"):
        os.environ.pop(var, None)
    try:
        from jacked.service import update_status as us_mod

        prev_status_file = us_mod.UPDATE_STATUS_FILE
        us_mod.UPDATE_STATUS_FILE = fake_home / ".claude" / "jacked-update-status.json"
        try:
            yield
        finally:
            us_mod.UPDATE_STATUS_FILE = prev_status_file
    finally:
        os.environ.clear()
        os.environ.update(old_env)


def _stamp_old_slot(
    install_root: Path,
    platform_tag: str,
    old_version: str,
    new_version: str,
) -> tuple[Path, Path]:
    """Create a working old version slot (``0.0.1``) copied from the built bundle."""
    from jacked.native_update.bundle import set_current_version

    versions_dir = install_root / "versions"
    src_slot = versions_dir / new_version
    old_slot = versions_dir / old_version
    shutil.copytree(src_slot, old_slot, symlinks=True)
    marker_path = old_slot / "jacked-bundle.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    marker["version"] = old_version
    marker["require_signature"] = False
    marker_path.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
    set_current_version(install_root, old_version, platform_tag)
    py_exe = (
        old_slot / "runtime" / "python.exe"
        if platform_tag.startswith("windows")
        else old_slot / "runtime" / "bin" / "python3"
    )
    return old_slot, py_exe


def _start_loopback_server(serve_dir: Path, version: str, asset_path: Path):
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


def _run_preflight_failure_rollback_check(
    bundle, install_root: Path, platform_tag: str
) -> None:
    """Prove bad staged build fails preflight and leaves active pointer untouched."""
    from jacked.native_update.bundle import native_asset_name, read_current_version
    from jacked.native_update.engine import apply_native_update

    bad_ver = "99.0.0"
    serve_bad = Path(install_root).parent / "serve-bad"
    serve_bad.mkdir(parents=True, exist_ok=True)
    asset_name = native_asset_name(platform_tag)
    bad_archive = serve_bad / asset_name
    if platform_tag.startswith("windows"):
        with zipfile.ZipFile(bad_archive, "w") as zf:
            zf.writestr(
                "jacked-bundle.json",
                json.dumps({"schema": 1, "format": "native-bundle", "version": bad_ver, "platform": platform_tag}),
            )
            zf.writestr("runtime/python.exe", b"not-a-valid-pe-executable")
    else:
        with tarfile.open(bad_archive, "w:gz") as tf:
            for rel, data in (
                (f"{bad_ver}/jacked-bundle.json", json.dumps({"schema": 1, "format": "native-bundle", "version": bad_ver, "platform": platform_tag}).encode()),
                (f"{bad_ver}/runtime/bin/python3", b"#!/bin/sh\nexit 42\n"),
            ):
                ti = tarfile.TarInfo(rel)
                ti.size = len(data)
                ti.mode = 0o755
                tf.addfile(ti, io.BytesIO(data))

    srv, bad_base = _start_loopback_server(serve_bad, bad_ver, bad_archive)
    try:
        before = read_current_version(install_root, platform_tag)
        res = apply_native_update(bundle, skip_service=True, _base_url=bad_base, _allow_loopback=True)
        assert not res.ok, "expected corrupt preflight bundle to be refused"
        assert read_current_version(install_root, platform_tag) == before
    finally:
        srv.shutdown()


def _run_macos_preflight_failure_check(
    bundle, app_path: Path, expected_version: str
) -> None:
    """Prove a corrupt macOS DMG fails preflight and leaves Jacked.app untouched."""
    from jacked.native_update.engine import apply_native_update

    bad_ver = "99.0.0"
    serve_bad = app_path.parent.parent / "serve-bad-mac"
    src_dir = serve_bad / "src"
    bad_app = src_dir / "Jacked.app"
    (bad_app / "Contents" / "Resources" / "runtime" / "bin").mkdir(parents=True, exist_ok=True)
    (bad_app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "ai.hank.jacked"}))
    (bad_app / "Contents" / "Resources" / "jacked-bundle.json").write_text(
        json.dumps({"schema": 1, "format": "native-bundle", "version": bad_ver, "platform": "macos-arm64"}),
        encoding="utf-8",
    )
    bad_py = bad_app / "Contents" / "Resources" / "runtime" / "bin" / "python3"
    bad_py.write_text("#!/bin/sh\nexit 42\n", encoding="utf-8")
    bad_py.chmod(0o755)
    bad_dmg = serve_bad / "Jacked-macos-arm64.dmg"
    subprocess.run(
        ["/usr/bin/hdiutil", "create", "-volname", f"Jacked {bad_ver}", "-srcfolder", str(src_dir), "-ov", "-format", "UDZO", str(bad_dmg)],
        check=True,
        capture_output=True,
    )
    srv, bad_base = _start_loopback_server(serve_bad, bad_ver, bad_dmg)
    try:
        res = apply_native_update(bundle, skip_service=True, _base_url=bad_base, _allow_loopback=True)
        assert not res.ok, "expected corrupt macOS bundle preflight to fail"
        marker = json.loads((app_path / "Contents" / "Resources" / "jacked-bundle.json").read_text(encoding="utf-8"))
        assert marker["version"] == expected_version
    finally:
        srv.shutdown()


def run_e2e(*, platform_tag: str, archive_path: Path, expected_version: str, launcher_bin: Path | None = None) -> int:
    with tempfile.TemporaryDirectory(prefix="jacked-e2e-") as work:
        root = Path(work)
        fake_home = root / "home"
        (fake_home / ".claude").mkdir(parents=True)
        marker = fake_home / ".claude" / "e2e-user-data.txt"
        marker.write_text("preserve-me\n", encoding="utf-8")

        with _isolated_home(fake_home):
            from jacked.native_update.bundle import detect_native_bundle, read_current_version
            from jacked.native_update.engine import apply_native_update
            from jacked.native_update.verify import safe_extract_tar_gz, safe_extract_zip

            install_root = root / "install"
            ver_dir = install_root / "versions" / expected_version
            if platform_tag.startswith("windows"):
                safe_extract_zip(archive_path, ver_dir)
                bin_dir = install_root / "bin"
                bin_dir.mkdir(parents=True)
                for exe_name in ("jacked.exe", "jackedw.exe"):
                    candidate = ver_dir / "bin" / exe_name
                    if candidate.is_file():
                        shutil.copy2(candidate, bin_dir / exe_name)
                    elif launcher_bin and launcher_bin.name == exe_name:
                        shutil.copy2(launcher_bin, bin_dir / exe_name)
            else:
                safe_extract_tar_gz(archive_path, ver_dir)
                nested = ver_dir / expected_version
                if nested.is_dir():
                    for child in nested.iterdir():
                        shutil.move(str(child), str(ver_dir / child.name))
                    nested.rmdir()

            old_ver = "0.0.1"
            old_slot, old_py = _stamp_old_slot(install_root, platform_tag, old_ver, expected_version)
            shutil.rmtree(install_root / "versions" / expected_version)

            serve_dir = root / "serve"
            serve_dir.mkdir()
            served_asset = serve_dir / archive_path.name
            shutil.copy2(archive_path, served_asset)
            server, base = _start_loopback_server(serve_dir, expected_version, served_asset)
            try:
                bundle = detect_native_bundle(prefix=old_slot / "runtime", executable=old_py)
                assert bundle is not None and bundle.version == old_ver
                res = apply_native_update(
                    bundle,
                    skip_service=True,
                    _base_url=base,
                    _allow_loopback=True,
                )
                assert res.ok and res.to_version == expected_version, f"update failed: {res}"
                assert read_current_version(install_root, platform_tag) == expected_version
                assert marker.read_text(encoding="utf-8") == "preserve-me\n"

                new_bundle = detect_native_bundle(
                    prefix=install_root / "versions" / expected_version / "runtime",
                    executable=(
                        install_root / "versions" / expected_version / "runtime" / "python.exe"
                        if platform_tag.startswith("windows")
                        else install_root / "versions" / expected_version / "runtime" / "bin" / "python3"
                    ),
                )
                assert new_bundle is not None and new_bundle.version == expected_version

                cli = (
                    install_root / "bin" / "jacked.exe"
                    if platform_tag.startswith("windows")
                    else install_root / "current" / "bin" / "jacked"
                )
                if cli.exists():
                    out = subprocess.run([str(cli), "--version"], capture_output=True, text=True, check=True)
                    assert expected_version in out.stdout, out.stdout

                _run_preflight_failure_rollback_check(new_bundle, install_root, platform_tag)
            finally:
                server.shutdown()
    print(f"E2E_PASS ({platform_tag} 0.0.1 -> {expected_version})")
    return 0


def run_macos_e2e(*, dmg_path: Path, expected_version: str) -> int:
    with tempfile.TemporaryDirectory(prefix="jacked-mac-e2e-") as work:
        root = Path(work)
        fake_home = root / "home"
        (fake_home / ".claude").mkdir(parents=True)
        marker = fake_home / ".claude" / "e2e-user-data.txt"
        marker.write_text("preserve-me\n", encoding="utf-8")

        with _isolated_home(fake_home):
            from jacked.native_update.bundle import detect_native_bundle
            from jacked.native_update.engine import apply_native_update
            from jacked.native_update.staging import stage_macos_app

            apps_dir = root / "Applications"
            apps_dir.mkdir()
            staged, _ = stage_macos_app(dmg_path, apps_dir, expected_version, False)
            app_path = apps_dir / "Jacked.app"
            shutil.move(str(staged), str(app_path))
            marker_file = app_path / "Contents" / "Resources" / "jacked-bundle.json"
            m = json.loads(marker_file.read_text(encoding="utf-8"))
            m["version"] = "0.0.1"
            m["require_signature"] = False
            marker_file.write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")

            serve_dir = root / "serve"
            serve_dir.mkdir()
            served = serve_dir / dmg_path.name
            shutil.copy2(dmg_path, served)
            server, base = _start_loopback_server(serve_dir, expected_version, served)
            try:
                rt = app_path / "Contents" / "Resources" / "runtime"
                bundle = detect_native_bundle(prefix=rt, executable=rt / "bin" / "python3")
                assert bundle is not None and bundle.version == "0.0.1"
                res = apply_native_update(bundle, skip_service=True, _base_url=base, _allow_loopback=True)
                assert res.ok and res.to_version == expected_version, f"macOS E2E update failed: {res}"
                new_m = json.loads(marker_file.read_text(encoding="utf-8"))
                assert new_m["version"] == expected_version
                assert marker.read_text(encoding="utf-8") == "preserve-me\n"
                cli = app_path / "Contents" / "MacOS" / "jacked"
                out = subprocess.run([str(cli), "--version"], capture_output=True, text=True, check=True)
                assert expected_version in out.stdout, out.stdout

                new_bundle = detect_native_bundle(prefix=rt, executable=rt / "bin" / "python3")
                assert new_bundle is not None
                if sys.platform == "darwin":
                    _run_macos_preflight_failure_check(new_bundle, app_path, expected_version)
            finally:
                server.shutdown()
    print(f"E2E_PASS (macos-arm64 0.0.1 -> {expected_version})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Loopback E2E update verification")
    ap.add_argument("--platform", required=True, choices=["windows-x64", "macos-arm64", "linux-x64", "linux-arm64"])
    ap.add_argument("--archive", required=True, type=Path)
    ap.add_argument("--version", required=True)
    ap.add_argument("--launcher", type=Path, default=None)
    args = ap.parse_args()
    if args.platform == "macos-arm64":
        return run_macos_e2e(dmg_path=args.archive, expected_version=args.version)
    return run_e2e(
        platform_tag=args.platform,
        archive_path=args.archive,
        expected_version=args.version,
        launcher_bin=args.launcher,
    )


if __name__ == "__main__":
    raise SystemExit(main())
