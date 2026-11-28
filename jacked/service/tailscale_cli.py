"""Find and run the tailscale CLI.

Every jacked call to the tailscale CLI goes through :func:`run_tailscale`,
so each call finds the CLI the same way and has the same flags.
``jacked.service.bind`` re-exports these names.
"""

from __future__ import annotations

import errno
import ntpath
import os
import posixpath
import stat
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

# Signs that stay while tailscaled is stopped (F-1 and ruling R3-a of Task 7b
# fix round 3). A stopped tailscaled removes its socket, so with the socket
# alone "stopped" reads as "not installed". Each entry is (kind, path).
# Sources: tailscale release/dist/unixpkgs/pkgs.go (the deb and the rpm:
# /usr/sbin/tailscaled, /lib/systemd/system/tailscaled.service);
# cmd/tailscaled/install_darwin.go (/usr/local/bin/tailscaled and
# /Library/LaunchDaemons/com.tailscale.tailscaled.plist);
# cmd/tailscaled/tailscaled.openrc (/usr/sbin/tailscaled); paths/paths_unix.go,
# statePath (/var/lib/tailscale, /var/db/tailscale on FreeBSD and OpenBSD,
# /Library/Tailscale, /perm/tailscaled on gokrazy); cmd/tailscaled/tailscaled.go
# (/var/packages/Tailscale on Synology). Packages: FreeBSD ports
# security/tailscale (/usr/local/bin/tailscaled, /usr/local/etc/rc.d/tailscaled),
# OpenBSD ports net/tailscale (/etc/rc.d/tailscaled), the Arch file list
# (/usr/bin/tailscaled, /usr/lib/systemd/system/tailscaled.service), the Alpine
# tailscale-openrc file list (/etc/init.d/tailscale), nixpkgs
# nixos/modules/services/networking/tailscale.nix (environment.systemPackages
# and systemd.packages: /run/current-system/sw/bin, /etc/systemd/system), the
# Homebrew formula tailscale.rb (bin/tailscaled, also on Linux, so
# /home/linuxbrew/.linuxbrew/bin; `require_root`) and Homebrew service.rb (the
# label homebrew.mxcl.<formula>, in /Library/LaunchDaemons for a root service).
# By convention, not from a package file: /snap/tailscale (snapd mounts each
# snap at /snap/<name>), and /usr/local/sbin/tailscaled and
# /usr/local/bin/tailscaled on Linux (a manual install; from review finding
# F-1). A sign that an uninstall leaves keeps the lock: the card names it, so
# the owner can remove it.
_STAYING_SIGNS = {
    "darwin": (
        ("tailscaled binary", "/usr/local/bin/tailscaled"),
        ("tailscaled binary", "/opt/homebrew/bin/tailscaled"),
        ("state folder", "/Library/Tailscale"),
        ("service file", "/Library/LaunchDaemons/com.tailscale.tailscaled.plist"),
        ("service file", "/Library/LaunchDaemons/homebrew.mxcl.tailscale.plist"),
    ),
    "unix": (
        ("tailscaled binary", "/usr/sbin/tailscaled"),
        ("tailscaled binary", "/usr/bin/tailscaled"),
        ("tailscaled binary", "/usr/local/sbin/tailscaled"),
        ("tailscaled binary", "/usr/local/bin/tailscaled"),
        ("tailscaled binary", "/run/current-system/sw/bin/tailscaled"),
        ("tailscaled binary", "/home/linuxbrew/.linuxbrew/bin/tailscaled"),
        ("snap", "/snap/tailscale"),
        ("state folder", "/var/lib/tailscale"),
        ("state folder", "/var/db/tailscale"),
        ("state folder", "/var/packages/Tailscale"),
        ("state folder", "/perm/tailscaled"),
        ("service file", "/lib/systemd/system/tailscaled.service"),
        ("service file", "/usr/lib/systemd/system/tailscaled.service"),
        ("service file", "/etc/systemd/system/tailscaled.service"),
        ("service file", "/etc/init.d/tailscale"),
        ("service file", "/usr/local/etc/rc.d/tailscaled"),
        ("service file", "/etc/rc.d/tailscaled"),
    ),
}
_SERVICE_KEY = r"SYSTEM\CurrentControlSet\Services\Tailscale"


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


def cli_folders() -> list[str]:
    """The folders where the jacked service looks for the tailscale CLI, in order.

    These are the folders of the service PATH (``service.environment._SAFE_PATHS``)
    and the installer folders (:func:`_tailscale_install_paths`). The card and
    the log name them. The home folders of ``jacked.findbin.find_bin`` are
    not named, because they hold a home path.
    """
    from jacked.service.environment import _SAFE_PATHS

    windows = sys.platform == "win32"
    service_path = _SAFE_PATHS.get(sys.platform, _SAFE_PATHS["linux"])
    folders = service_path.split(";" if windows else ":")
    folders += [(ntpath if windows else posixpath).dirname(path) for path in _tailscale_install_paths()]
    return list(dict.fromkeys(folders))


def cli_fix() -> str:
    """How to make the tailscale CLI findable, in the words of the card and the log.

    >>> "tailscale CLI" in cli_fix()
    True
    """
    if sys.platform == "win32":
        return "reinstall Tailscale, so that its CLI is in Program Files"
    return "put the tailscale CLI, or a link to it, in /usr/local/bin"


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


def _exists(path: str, lstat: Callable = os.lstat) -> bool | str:
    """Whether ``path`` is there (a link counts). Only "not found" gives False.

    A check that fails with another error (for example ``PermissionError``)
    gives the error type name, and that counts as a sign (fail closed).

    >>> _exists("/")
    True
    """
    try:
        lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        return type(exc).__name__
    return True


def _is_folder(path: str, stat_path: Callable = os.stat) -> bool | str:
    """Whether ``path`` is a folder. Only "not found" or "not a folder" gives False.

    Another error gives its type name, and that counts as a sign (fail closed).
    """
    try:
        mode = stat_path(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        return type(exc).__name__
    return stat.S_ISDIR(mode)


def _windows_service_installed(registry=None) -> bool | str:
    """Whether the Tailscale service key is in the registry. Only "not found" gives False.

    Another error (for example ``PermissionError``) gives its type name, and
    that counts as a sign (fail closed). ``registry`` is for tests.
    """
    if registry is None:
        try:
            import winreg as registry
        except ImportError:
            return False
    try:
        registry.CloseKey(registry.OpenKey(registry.HKEY_LOCAL_MACHINE, _SERVICE_KEY))
    except FileNotFoundError:
        return False
    except OSError as exc:
        return type(exc).__name__
    return True


def _user_signs() -> list[tuple[str, str, str]]:
    """Signs in the home folder of this user: (kind, path, the path that the card shows).

    The shown path has no home path in it. A tailscaled that is not root
    keeps its state in $XDG_DATA_HOME/tailscale, else
    $HOME/.local/share/tailscale (tailscale paths/paths_unix.go, stateFileUnix).
    """
    signs = []
    home = os.environ.get("HOME") or ""
    # POSIX paths only: this never runs on Windows, and the tests run it for each platform.
    if sys.platform == "darwin" and posixpath.isabs(home):
        signs.append(("app bundle", posixpath.join(home, "Applications", "Tailscale.app"), "~/Applications/Tailscale.app"))
    data = os.environ.get("XDG_DATA_HOME") or ""
    if posixpath.isabs(data):
        signs.append(("state folder", posixpath.join(data, "tailscale"), "$XDG_DATA_HOME/tailscale"))
    elif posixpath.isabs(home):
        signs.append(("state folder", posixpath.join(home, ".local", "share", "tailscale"), "~/.local/share/tailscale"))
    return signs


def tailscaled_signs(
    *,
    exists: Callable[[str], bool | str] = _exists,
    isdir: Callable[[str], bool | str] = _is_folder,
    service: Callable[[], bool | str] = _windows_service_installed,
) -> tuple[str, ...]:
    """The signs that Tailscale is on this machine, each as "<kind> <path>".

    ``serve_config`` asks this when no CLI is found. A CLI that this process
    does not find is not evidence that nothing relays (ruling F3 of Task 7b
    fix round 2). The signs: an installer path of the CLI (also one that
    the trust check refuses), the macOS app bundle, the LocalAPI socket of
    tailscaled, the signs that stay while tailscaled is stopped (ruling R3-a),
    and on Windows the install folder and the service. A check that fails
    with an error other than "not found" is a sign, and the error type name
    follows its path. The paths are fixed, with no home path in them, so the
    card can show them. The keyword arguments are for tests.
    """
    signs = []

    def note(kind: str, path: str, shown: str | None = None, found: bool | str | None = None) -> None:
        found = exists(path) if found is None else found
        if found:
            reason = f" ({found})" if isinstance(found, str) else ""
            signs.append(f"{kind} {shown or path}{reason}")

    install_paths = _tailscale_install_paths()
    for path in install_paths:
        note("installer path", path)
    if sys.platform == "darwin":
        note("app bundle", "/Applications/Tailscale.app")
    if sys.platform == "win32":
        for folder in dict.fromkeys(ntpath.dirname(path) for path in install_paths):
            note("install folder", folder, found=isdir(folder))
        note("Windows service", "Tailscale", found=service())
        return tuple(signs)
    for path in _DAEMON_SOCKETS.get(sys.platform, _DAEMON_SOCKETS["unix"]):
        note("LocalAPI socket", path)
    for kind, path in _STAYING_SIGNS.get(sys.platform, _STAYING_SIGNS["unix"]):
        note(kind, path)
    for kind, path, shown in _user_signs():
        note(kind, path, shown)
    return tuple(signs)
