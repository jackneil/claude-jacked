"""CLI self-update and uv-to-native migration operations."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from rich.console import Console

from jacked.native_update import GITHUB_REPO
from jacked.native_update.app_launch import ensure_macos_cli_symlink
from jacked.native_update.bundle import (
    BundleInfo,
    current_platform_tag,
    installer_asset_name,
    native_asset_name,
)
from jacked.native_update.engine import apply_native_update
from jacked.native_update.migrate import detect_shadowed_legacy_install
from jacked.native_update.releases import download_verified_asset, get_latest_github_release, validate_download_url
from jacked.native_update.verify import safe_extract_tar_gz, safe_extract_zip
from jacked.service import CLAUDE_DIR

console = Console()


def maybe_handle_native_upgrade(
    *, skip_service: bool = False, no_rollback: bool = False, to_native: bool = False
) -> int | None:
    """Return exit code when ``jacked upgrade`` should run in native mode, else None."""
    from jacked.install_method import detect_install_method
    from jacked.native_update.bundle import detect_native_bundle

    if to_native:
        bundle = detect_native_bundle()
        if bundle is not None:
            console.print("[dim]Already running from a native bundle; running native upgrade.[/dim]")
            return run_cli_native_upgrade(bundle, skip_service=skip_service, no_rollback=no_rollback)
        return run_cli_migrate_to_native()

    if detect_install_method() == "native":
        bundle = detect_native_bundle()
        if bundle is None:
            console.print("[red]Native bundle marker not found.[/red]")
            return 1
        return run_cli_native_upgrade(bundle, skip_service=skip_service, no_rollback=no_rollback)
    return None


def run_cli_native_upgrade(
    bundle: BundleInfo,
    *,
    skip_service: bool = False,
    no_rollback: bool = False,
) -> int:
    """Execute ``jacked upgrade`` when running from a native bundle."""
    console.print(
        f"[bold]Upgrading native jacked from v{bundle.version}...[/bold]  "
        f"[dim](platform: {bundle.platform})[/dim]"
    )

    def _on_progress(_step: str, msg: str) -> None:
        console.print(f"[dim]{msg}[/dim]")

    try:
        result = apply_native_update(
            bundle,
            skip_service=skip_service,
            no_rollback=no_rollback,
            on_progress=_on_progress,
        )
    except PermissionError as exc:
        console.print(f"[red]Cannot upgrade:[/red] {exc}")
        return 2

    if result.noop:
        console.print(f"[green]Already up to date at v{result.from_version}.[/green]")
        return 0
    if not result.ok:
        console.print(f"[red]Upgrade failed:[/red] {result.error}")
        if result.rolled_back:
            console.print(f"[yellow]Rolled back cleanly to v{result.from_version}.[/yellow]")
        return 1

    if bundle.cli_bin:
        shadow = detect_shadowed_legacy_install(bundle.cli_bin)
        if shadow:
            console.print(f"[yellow]{shadow}[/yellow]")
    console.print(f"[green]Upgrade complete: v{result.from_version} -> v{result.to_version}[/green]")
    return 0


def run_cli_migrate_to_native() -> int:
    """Download and install the official native bundle for the current platform."""
    plat = current_platform_tag()
    if not plat:
        console.print("[red]Native installables are not available for this OS/architecture.[/red]")
        return 2

    archive_asset = native_asset_name(plat)
    installer_asset = installer_asset_name(plat)
    wanted = installer_asset if plat == "windows-x64" else archive_asset
    release = get_latest_github_release(repo=GITHUB_REPO, platform_tag=plat)
    if release is None:
        console.print("[red]Could not find a verified GitHub Release for this platform.[/red]")
        return 1

    console.print(f"[bold]Migrating to native claude-jacked v{release.version} ({plat})...[/bold]")
    if plat == "windows-x64":
        # Fetch Jacked-Setup.exe specifically using its exact asset entry if published,
        # falling back to extracting Jacked-windows-x64.zip directly.
        setup_rel = _resolve_installer_release(plat, wanted) or release
    else:
        setup_rel = release

    db_path = CLAUDE_DIR / "jacked.db"
    console.print(f"[dim]Preserving existing state and accounts at {db_path}[/dim]")

    native_cli: Path | None = None
    with tempfile.TemporaryDirectory(prefix="jacked-migrate-") as tmp:
        downloaded = download_verified_asset(setup_rel, Path(tmp))
        if downloaded.name.endswith(".exe"):
            proc = subprocess.run([str(downloaded), "/VERYSILENT", "/NORESTART"], check=False)
            if proc.returncode != 0:
                console.print(f"[red]Installer failed with exit {proc.returncode}[/red]")
                return 1
            native_cli = _windows_install_root() / "bin" / "jacked.exe"
        elif downloaded.name.endswith(".zip"):
            install_root = _windows_install_root()
            ver_dir = install_root / "versions" / release.version
            shutil.rmtree(ver_dir, ignore_errors=True)
            safe_extract_zip(downloaded, ver_dir)
            py_exe = ver_dir / "runtime" / "python.exe"
            pre = subprocess.run(
                [str(py_exe), "-I", "-m", "jacked", "service", "preflight", "--timeout", "120"],
                capture_output=True,
                check=False,
            )
            if pre.returncode != 0:
                shutil.rmtree(ver_dir, ignore_errors=True)
                console.print("[red]Downloaded native bundle failed service preflight.[/red]")
                return 1
            bin_dst = install_root / "bin"
            bin_dst.mkdir(parents=True, exist_ok=True)
            for exe_name in ("jacked.exe", "jackedw.exe"):
                src_exe = ver_dir / "bin" / exe_name
                if src_exe.is_file():
                    shutil.copy2(src_exe, bin_dst / exe_name)
            from jacked.native_update.bundle import set_current_version

            set_current_version(install_root, release.version, "windows-x64")
            cli_exe = bin_dst / "jacked.exe"
            cmd = (
                [str(cli_exe), "install", "--force"]
                if cli_exe.is_file()
                else [str(py_exe), "-I", "-m", "jacked", "install", "--force"]
            )
            inst_proc = subprocess.run(cmd, check=False)
            if inst_proc.returncode != 0:
                console.print(f"[red]Native install step failed with exit {inst_proc.returncode}[/red]")
                return 1
            native_cli = cli_exe
        elif downloaded.name.endswith(".tar.gz"):
            install_root = Path.home() / ".local" / "share" / "jacked"
            ver_dir = install_root / "versions" / release.version
            shutil.rmtree(ver_dir, ignore_errors=True)
            safe_extract_tar_gz(downloaded, ver_dir)
            nested = ver_dir / release.version
            if nested.is_dir():
                for child in nested.iterdir():
                    shutil.move(str(child), str(ver_dir / child.name))
                nested.rmdir()
            py_exe = ver_dir / "runtime" / "bin" / "python3"
            pre = subprocess.run(
                [str(py_exe), "-I", "-m", "jacked", "service", "preflight", "--timeout", "120"],
                capture_output=True,
                check=False,
            )
            if pre.returncode != 0:
                shutil.rmtree(ver_dir, ignore_errors=True)
                console.print("[red]Downloaded native bundle failed service preflight.[/red]")
                return 1
            cur = install_root / "current"
            if cur.is_symlink() or cur.exists():
                cur.unlink()
            os.symlink(os.path.join("versions", release.version), cur)
            bin_dir = Path.home() / ".local" / "bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            dst_cli = bin_dir / "jacked"
            if dst_cli.is_symlink() or dst_cli.exists():
                dst_cli.unlink()
            os.symlink(cur / "bin" / "jacked", dst_cli)
            inst_proc = subprocess.run([str(dst_cli), "install", "--force"], check=False)
            if inst_proc.returncode != 0:
                console.print(f"[red]Native install step failed with exit {inst_proc.returncode}[/red]")
                return 1
            native_cli = dst_cli
        elif downloaded.name.endswith(".dmg"):
            apps = Path("/Applications")
            target_apps = apps if os.access(apps, os.W_OK) else (Path.home() / "Applications")
            target_apps.mkdir(parents=True, exist_ok=True)
            from jacked.native_update.staging import stage_macos_app

            staged, py_exe = stage_macos_app(downloaded, target_apps, release.version, False)
            pre = subprocess.run(
                [str(py_exe), "-I", "-m", "jacked", "service", "preflight", "--timeout", "120"],
                capture_output=True,
                check=False,
            )
            if pre.returncode != 0:
                shutil.rmtree(staged, ignore_errors=True)
                console.print("[red]Downloaded native bundle failed service preflight.[/red]")
                return 1
            live = target_apps / "Jacked.app"
            shutil.rmtree(live, ignore_errors=True)
            shutil.move(str(staged), str(live))
            ok_link, link_msg = ensure_macos_cli_symlink(live, replace_existing=True)
            if not ok_link:
                console.print(f"[yellow]CLI symlink warning: {link_msg}[/yellow]")
            native_cli = live / "Contents" / "MacOS" / "jacked"
            inst_proc = subprocess.run([str(native_cli), "install", "--force"], check=False)
            if inst_proc.returncode != 0:
                console.print(f"[red]Native install step failed with exit {inst_proc.returncode}[/red]")
                return 1

    if native_cli is None:
        console.print(f"[red]The release asset {downloaded.name} is not an installer this OS can run.[/red]")
        return 1
    return finish_migration(native_cli)


def _windows_install_root() -> Path:
    """The per-user install folder of the Windows bundle (Setup's ``DefaultDirName``)."""
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "Jacked"


def finish_migration(native_cli: Path) -> int:
    """Bring the native service up, then say whether the uv copy can go (#427).

    The native ``install --force`` stops the service the uv copy ran. Where it
    cannot register autostart (Task Scheduler refuses on a locked-down
    Windows box) nothing starts the native one, so restart it here and fail
    loudly when that does not work. Autostart that still starts the old
    install means the uv copy must stay: removing it would leave nothing to
    start at the next login.
    """
    console.print("[dim]Starting the native service...[/dim]")
    try:
        restart = subprocess.run(
            [str(native_cli), "service", "restart"],
            cwd=str(Path.home()),
            check=False,
            timeout=_SERVICE_RESTART_TIMEOUT_S,
        )
        restarted = restart.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        restarted = False
    if not restarted:
        console.print("[red]Native install done, but the native service did not start.[/red]")
        console.print(f'Run: "{native_cli}" service restart')
        return 1

    drift = _autostart_drift()
    console.print("[green]Native installation complete; the service runs from the native install.[/green]")
    if drift:
        console.print(
            f"[yellow]Autostart does not start the native install yet ({drift}). "
            "Keep the uv copy for now: removing it leaves nothing to start jacked at login.[/yellow]"
        )
        console.print(
            f'Repair autostart with: "{native_cli}" service install   '
            "then: uv tool uninstall claude-jacked"
        )
        return 0
    console.print(
        "[dim]You can remove the old uv copy after restarting your shell: "
        "uv tool uninstall claude-jacked[/dim]"
    )
    return 0


_SERVICE_RESTART_TIMEOUT_S = 180


def _autostart_drift() -> str | None:
    """Why autostart does not supervise the running service, or None.

    A probe that fails reads as drift: keeping the uv copy one more time is
    cheap, and losing autostart is not.
    """
    try:
        from jacked.service.supervision_drift import supervision_drift

        return supervision_drift()
    except Exception:  # noqa: BLE001 - any probe failure is "not proven"
        return "autostart could not be checked"


def _resolve_installer_release(plat: str, installer_name: str):
    """Fetch Setup.exe asset descriptor from GitHub Releases when present."""
    from jacked.native_update import GITHUB_API_LATEST_URL, SUMS_ASSET_NAME
    from jacked.native_update.releases import JSON_MAX_BYTES, ReleaseInfo, _read_bounded
    import json

    try:
        raw = _read_bounded(GITHUB_API_LATEST_URL, limit=JSON_MAX_BYTES, timeout=8.0, allow_loopback=False)
        data = json.loads(raw.decode("utf-8"))
        assets = {a["name"]: a for a in data.get("assets", []) if isinstance(a, dict) and "name" in a}
        sums = assets.get(SUMS_ASSET_NAME)
        inst = assets.get(installer_name)
        if not sums or not inst:
            return None
        tag = str(data.get("tag_name") or "")
        ver = tag[1:] if tag.startswith("v") else tag
        sums_url = validate_download_url(str(sums.get("browser_download_url") or ""))
        inst_url = validate_download_url(str(inst.get("browser_download_url") or ""))
        return ReleaseInfo(
            version=ver,
            tag=tag,
            sums_url=sums_url,
            asset_name=installer_name,
            asset_url=inst_url,
        )
    except Exception:
        return None
