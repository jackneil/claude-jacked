"""Find and run the tailscale CLI.

Every jacked call to the tailscale CLI goes through :func:`run_tailscale`,
so each call finds the CLI the same way and has the same flags.
``jacked.service.bind`` re-exports these names.
"""

from __future__ import annotations

import errno
import ntpath
import os
import subprocess
import sys
from collections.abc import Callable

from jacked.winproc import NO_WINDOW

TAILSCALE_CLI = "tailscale"

# Linux packages that put the CLI outside the service PATH: snap, NixOS, a
# multi-user Nix profile and Linuxbrew.
_LINUX_CLI_PATHS = (
    "/snap/bin/tailscale",
    "/run/current-system/sw/bin/tailscale",
    "/nix/var/nix/profiles/default/bin/tailscale",
    "/home/linuxbrew/.linuxbrew/bin/tailscale",
)

# Where tailscaled puts its LocalAPI socket: tailscale's paths/paths.go,
# function DefaultTailscaledSocket.
# Trade-off of the QNAP path: it is in /tmp, so another local user can make a
# fake socket there. That fake can only keep the lock on (fail closed): remote
# access through this machine stays blocked, and the card shows the recovery.
# Without the path, a QNAP host where tailscaled runs and jacked finds no CLI
# would clear the lock while the forward is there (fail open).
_DAEMON_SOCKETS = {
    "darwin": ("/var/run/tailscaled.socket",),
    "unix": (
        "/var/run/tailscale/tailscaled.sock",
        "/run/tailscale/tailscaled.sock",
        "/var/packages/Tailscale/var/tailscaled.sock",
        "/var/packages/Tailscale/etc/tailscaled.sock",
        "/tmp/tailscale/tailscaled.sock",
        "/perm/tailscaled/tailscaled.sock",
    ),
}


def _tailscale_install_paths() -> list[str]:
    """Where the Tailscale installers put the CLI, for a PATH that does not have it.

    The service PATH has system folders only
    (``jacked.service.environment._SAFE_PATHS``). On Windows the installer
    puts the CLI in Program Files, which is not on that PATH. On macOS the
    app binary is also the CLI (Tailscale's macOS CLI docs tell users to
    alias it), and an app with no CLI link is not on any PATH. On Linux,
    snap, NixOS, Nix and Linuxbrew put the CLI outside that PATH.
    """
    if sys.platform == "darwin":
        return ["/Applications/Tailscale.app/Contents/MacOS/Tailscale"]
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramFiles"), r"C:\Program Files"]
        return [ntpath.join(root, "Tailscale", "tailscale.exe") for root in roots if root]
    return list(_LINUX_CLI_PATHS)


def tailscale_program() -> str | None:
    """The tailscale CLI to run, in this order:

    1. PATH (``jacked.findbin.find_on_path``). The service PATH is the fixed
       ``_SAFE_PATHS``, with system folders only.
    2. The installer folder (:func:`_tailscale_install_paths`).
    3. The home folders of ``jacked.findbin.find_bin``. No Tailscale
       installer uses them, so they come last.

    With no CLI found, this gives None, and :func:`run_tailscale` raises
    ``FileNotFoundError``. The trust claim for step 2 differs by OS:

    - POSIX: ``jacked.findbin.trusted_path_refusal`` checks every folder of
      the path, and refuses a path that another user can change.
    - Windows: ``trusted_path_refusal`` checks nothing. The claim rests on
      the Program Files ACL (only an administrator can write there) and on
      the service launcher, which clears the environment
      (``service.environment``) and does not pass ``ProgramFiles``, so the
      service uses the literal ``C:\\Program Files``. ``jacked webux`` in a
      shell reads the user's own ``ProgramFiles``: the same user.
    """
    from jacked.findbin import find_bin, find_on_path, trusted_path_refusal

    found = find_on_path(TAILSCALE_CLI)
    if found:
        return found
    for path in _tailscale_install_paths():
        if os.path.isfile(path) and trusted_path_refusal(path) is None:
            return path
    return find_bin(TAILSCALE_CLI)


def run_tailscale(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    """Run ``tailscale <args>`` with a time limit and no console window.

    Raises ``FileNotFoundError`` (no CLI found), another ``OSError``, or
    ``subprocess.SubprocessError`` (time-out). It never runs a bare name: on
    Windows, CreateProcess would then search the folder of the interpreter
    and the current folder, which ``find_on_path`` skips on purpose.
    """
    program = tailscale_program()
    if program is None:
        raise FileNotFoundError(errno.ENOENT, "no tailscale CLI found", TAILSCALE_CLI)
    return subprocess.run(
        [program, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=NO_WINDOW,  # hidden console on Windows, no-op on POSIX
    )


def _windows_service_installed() -> bool:
    try:
        import winreg
    except ImportError:
        return False
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\Tailscale"))
    except OSError:
        return False
    return True


def tailscaled_signs(
    *,
    exists: Callable[[str], bool] = os.path.lexists,
    isdir: Callable[[str], bool] = os.path.isdir,
    service: Callable[[], bool] = _windows_service_installed,
) -> tuple[str, ...]:
    """The values-free names of the signs that Tailscale is on this machine.

    ``serve_config`` asks this when no CLI is found. A CLI that this process
    does not find is not evidence that nothing relays (ruling F3 of Task 7b
    fix round 2). The signs: an installer path of the CLI (also one that
    the trust check refuses), the macOS app bundle, the LocalAPI socket of
    tailscaled, and on Windows the install folder and the service. The
    keyword arguments are for tests.
    """
    signs = []
    install_paths = _tailscale_install_paths()
    if any(exists(path) for path in install_paths):
        signs.append("installer path")
    if sys.platform == "darwin" and exists("/Applications/Tailscale.app"):
        signs.append("app bundle")
    if sys.platform == "win32":
        if any(isdir(ntpath.dirname(path)) for path in install_paths):
            signs.append("install folder")
        if service():
            signs.append("Windows service")
    elif any(exists(path) for path in _DAEMON_SOCKETS.get(sys.platform, _DAEMON_SOCKETS["unix"])):
        signs.append("LocalAPI socket")
    return tuple(signs)
