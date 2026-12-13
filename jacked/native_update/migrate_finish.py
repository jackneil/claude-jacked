"""The end of ``jacked upgrade --to-native``: the native service, then the uv copy (#427).

Seen on a Windows box where Task Scheduler refuses: the native ``install
--force`` stopped the uv-run service and started nothing, the migration still
printed "complete", and it told the user to uninstall the uv copy that the
autostart task still launches. This module starts the native service where a
service can run, and suggests removing the uv copy only when autostart is
proven not to need it.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from rich.console import Console

console = Console()
logger = logging.getLogger(__name__)

# installer.iss AppId. Inno records the folder it installed to under this key,
# and reuses an earlier folder on the next install (UsePreviousAppDir), so the
# key beats the default when the two differ.
_WINDOWS_APP_ID = "{9B4C7D2E-5E31-4C9E-A8A4-3D891F2E6A10}"

# Longer than the worst case of `jacked service restart`: a handoff waits up to
# 30 s for the old service to exit and 105 s (REPLACEMENT_READY_TIMEOUT) for
# the new one, then a manual fallback can wait 105 s more.
SERVICE_RESTART_TIMEOUT_S = 420


def windows_install_root() -> Path:
    """The folder the Windows installer used: its registry record, else Setup's default."""
    try:
        import winreg

        key = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{_WINDOWS_APP_ID}_is1"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            location, _ = winreg.QueryValueEx(handle, "InstallLocation")
        if location:
            return Path(location)
    except (ImportError, OSError) as exc:  # no winreg off Windows; no key before a Setup install
        logger.debug("no Jacked install record in the registry (%s)", type(exc).__name__)
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "Jacked"


def shown(native_cmd: list[str], *, platform: str | None = None) -> str:
    """The native command as the user would type it in the shell they have.

    PowerShell, the default Windows 11 shell, reads a line that starts with a
    quoted string as an expression ("Unexpected token 'service'"). So on
    Windows a path without spaces stays bare (cmd.exe and PowerShell both run
    it), and one with spaces gets PowerShell's call operator.

    >>> shown(["C:/J/bin/jacked.exe", "service", "install"], platform="win32")
    'C:/J/bin/jacked.exe service install'
    >>> shown(["C:/Users/A B/J/bin/jacked.exe"], platform="win32")
    '& "C:/Users/A B/J/bin/jacked.exe"'
    >>> shown(["/rt/python3", "-I", "-m", "jacked"], platform="linux")
    '"/rt/python3" -I -m jacked'
    """
    program = native_cmd[0]
    if (sys.platform if platform is None else platform) == "win32":
        head = f'& "{program}"' if " " in program else program
    else:
        head = f'"{program}"'
    return " ".join([head, *native_cmd[1:]])


def finish_migration(native_cmd: list[str]) -> int:
    """Start the native service where one can run, then say whether the uv copy can go.

    ``native_cmd`` runs the native jacked (its launcher, or its interpreter
    with ``-I -m jacked``). Returns the exit code of the migration.
    """
    running = False
    if _service_can_start_here():
        failed = _restart_native_service(native_cmd)
        if failed is not None:
            return failed
        running = True
        console.print("[green]Native installation complete; the service runs from the native install.[/green]")
    else:
        console.print("[green]Native installation complete.[/green]")

    removable, why = uv_copy_removable(service_running=running)
    if removable:
        console.print(
            "[dim]You can remove the old uv copy after restarting your shell: "
            "uv tool uninstall claude-jacked[/dim]"
        )
        return 0
    console.print(
        f"[yellow]Keep the uv copy for now: {why}. Removing it can leave nothing "
        "to start jacked at login.[/yellow]"
    )
    if not running:
        # `service install` refuses where no service can run, so it is no fix here.
        console.print(
            "Remove the uv copy only after `jacked service status` shows autostart "
            "supervising the native install."
        )
        return 0
    rights = (
        " from an elevated prompt (it needs Task Scheduler rights)"
        if sys.platform == "win32" else ""
    )
    console.print(
        f"To move autostart to the native install, run {shown([*native_cmd, 'service', 'install'])}"
        f"{rights}. It stops the running service first; if it is refused, bring the "
        f"service back with {shown([*native_cmd, 'service', 'restart'])}. Remove the uv copy "
        "only after `jacked service status` shows autostart supervising the native install."
    )
    return 0


def _service_can_start_here() -> bool:
    """The check ``jacked install`` makes before it starts a service (it prints why not)."""
    try:
        from jacked.cli import _tray_service_can_start_here

        return _tray_service_can_start_here()
    except Exception:  # noqa: BLE001 - the restart then reports what is wrong
        logger.debug("service start check failed; trying the restart", exc_info=True)
        return True


def _restart_native_service(native_cmd: list[str]) -> int | None:
    """Restart the service through the native jacked. None on success, else the exit code.

    The native ``install --force`` stops the service the uv copy ran, and where
    it cannot register autostart nothing starts the native one.
    """
    program = Path(native_cmd[0])
    if not program.is_file():
        console.print(
            f"[red]Native install done, but the native jacked is not at {program}.[/red] "
            "Run `service restart` with the jacked.exe in the folder the installer used, "
            "by its full path: a bare `jacked` can still be the uv copy."
        )
        return 1
    console.print("[dim]Starting the native service...[/dim]")
    retry = shown([*native_cmd, "service", "restart"])
    try:
        # A neutral folder: a checkout's jacked/ in the cwd never shadows the install (#392).
        result = subprocess.run(
            [*native_cmd, "service", "restart"],
            cwd=str(Path.home()),
            check=False,
            timeout=SERVICE_RESTART_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        console.print(
            f"[yellow]The native service is still starting after {SERVICE_RESTART_TIMEOUT_S} s.[/yellow] "
            f"Check it with {shown([*native_cmd, 'service', 'status'])} before you run {retry}."
        )
        return 1
    except OSError as exc:
        console.print(f"[red]Native install done, but {retry} could not run ({type(exc).__name__}).[/red]")
        return 1
    if result.returncode != 0:
        console.print(
            f"[red]Native install done, but the native service did not start "
            f"(exit {result.returncode}; its output is above).[/red] Run: {retry}"
        )
        return 1
    return None


def uv_copy_removable(*, service_running: bool) -> tuple[bool, str]:
    """Whether removing the uv copy keeps autostart working, and why not.

    Removable only when there is no autostart definition, or when an owned,
    enabled one supervises the native service that runs now. Every other
    state (unknown, legacy, duplicate, foreign, disabled, or a service that is
    not running to compare with) keeps the uv copy: keeping it one more time
    is cheap, and losing autostart is not.
    """
    try:
        from jacked.service.autostart import AutostartState
        from jacked.service.platform import inspect_autostart
        from jacked.service.supervision_drift import supervision_drift

        inspection = inspect_autostart()
        if inspection.state is AutostartState.ABSENT:
            return True, ""
        if inspection.state is not AutostartState.OWNED_ENABLED:
            reason = f": {inspection.reason}" if inspection.reason else ""
            return False, f"autostart is {inspection.state.value}{reason}"
        if not service_running:
            return False, "no service runs here to compare autostart with"
        drift = supervision_drift(inspection=inspection)
        if drift:
            return False, f"autostart does not start the native install yet ({drift})"
        return True, ""
    except Exception as exc:  # noqa: BLE001 - any probe failure is "not proven"
        logger.debug("autostart check failed", exc_info=True)
        return False, f"autostart could not be checked ({type(exc).__name__})"
