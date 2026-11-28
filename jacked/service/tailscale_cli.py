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
from typing import NamedTuple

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
# The app binary as the card names it (with no app folder).
_MAC_APP_BINARY = "Tailscale.app/Contents/MacOS/Tailscale"
_WINDOWS_CLI = r"C:\Program Files\Tailscale\tailscale.exe"


class Sign(NamedTuple):
    """A sign of Tailscale: its kind, its path as the log shows it, the error
    type name when jacked could not check the path (ruling R4-b), and whether
    that shown path is a constant of the code (round 4, addition 1)."""

    kind: str
    shown: str
    error: str | None = None
    fixed: bool = True

    def __str__(self) -> str:
        return f"{self.kind} {self.shown}" + (f" ({self.error})" if self.error else "")

    def card(self) -> str:
        """The sign as the card shows it: with its path only when the path is a constant.

        Under a raw TCP forward, the card can go to a tailnet device, so a path
        from the environment stays in the log (round 4, addition 1).
        """
        if self.fixed:
            return str(self)
        return f"{self.kind} (the jacked log shows its path)" + (f" ({self.error})" if self.error else "")


def _home() -> str:
    """The home folder of this user, or "" when it is not an absolute path."""
    windows = sys.platform == "win32"
    home = os.environ.get("USERPROFILE" if windows else "HOME") or ""
    return home.rstrip("\\/") if (ntpath if windows else posixpath).isabs(home) else ""


def _shown(path: str) -> str:
    """``path`` as the card and the log show it: a path in the home folder starts with "~".

    >>> _shown("/usr/bin")
    '/usr/bin'
    """
    home = _home()
    if not home:
        return path
    windows = sys.platform == "win32"
    left, right = (path.lower(), home.lower()) if windows else (path, home)
    if left == right or left.startswith(right + ("\\" if windows else "/")):
        return "~" + path[len(home):]
    return path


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
        # ~/Applications is a sign too (ruling R4-a), so it is a searched path.
        home = _home()
        return ["/Applications/" + _MAC_APP_BINARY] + ([posixpath.join(home, "Applications", _MAC_APP_BINARY)] if home else [])
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramFiles"), r"C:\Program Files"]
        return [ntpath.join(root, "Tailscale", "tailscale.exe") for root in roots if root]
    return list(_LINUX_CLI_PATHS)


def _card_install_paths() -> tuple[str, ...]:
    """The installer paths of :func:`_tailscale_install_paths` as constants of
    the code, as :func:`_shown` shows them. No value comes from the environment."""
    if sys.platform == "darwin":
        return ("/Applications/" + _MAC_APP_BINARY, "~/Applications/" + _MAC_APP_BINARY)
    if sys.platform == "win32":
        return (_WINDOWS_CLI,)
    return _LINUX_CLI_PATHS


def card_cli_folders() -> list[str]:
    """The folders that the card names: the PATH of the jacked service, then the installer folders.

    Each one is a constant of the code (``service.environment._SAFE_PATHS``
    and :func:`_card_install_paths`). Under a raw TCP forward, jacked cannot
    tell a local viewer from a relayed tailnet device, so the card never names
    the live PATH of this process or a value from the environment (round 4,
    addition 1). The log names the live folders (:func:`cli_folders`). Under
    the service PATH, the two lists are the same.

    >>> "/Applications/Tailscale.app/Contents/MacOS" in card_cli_folders() or sys.platform != "darwin"
    True
    """
    from jacked.service.environment import _SAFE_PATHS

    windows = sys.platform == "win32"
    folders = _SAFE_PATHS.get(sys.platform, _SAFE_PATHS["linux"]).split(";" if windows else ":")
    folders += [(ntpath if windows else posixpath).dirname(path) for path in _card_install_paths()]
    return list(dict.fromkeys(folders))


def cli_folders() -> list[str]:
    """The folders where THIS process looks for the tailscale CLI, in the order of :func:`tailscale_program`.

    These are the folders of the live PATH (the service PATH is
    ``service.environment._SAFE_PATHS``; ``jacked webux`` has the PATH of its
    shell), then the installer folders (:func:`_tailscale_install_paths`), as
    :func:`_shown` shows them (ruling R4-f). The card and the log name them.
    The home folders of ``jacked.findbin.find_bin`` come last and are not named.
    """
    windows = sys.platform == "win32"
    folders = [entry for entry in os.environ.get("PATH", os.defpath).split(os.pathsep) if entry]
    folders += [(ntpath if windows else posixpath).dirname(path) for path in _tailscale_install_paths()]
    return list(dict.fromkeys(_shown(folder) for folder in folders))


def _protected(folder: str) -> bool:
    """Whether macOS System Integrity Protection stops a new file in ``folder``.

    >>> _protected("/usr/bin"), _protected("/usr/local/bin")
    (True, False)
    """
    return folder in ("/bin", "/sbin", "/usr") or folder.startswith("/System/") or (
        folder.startswith("/usr/") and not folder.startswith("/usr/local")
    )


def _fix_folder(folders: list[str]) -> str | None:
    """The folder that the fix names: /usr/local/bin when it is searched, else the
    first searched PATH folder that can take a file. Never an installer folder."""
    windows = sys.platform == "win32"
    dirname = (ntpath if windows else posixpath).dirname
    installed = {_shown(dirname(path)) for path in _tailscale_install_paths()}
    installed |= {dirname(path) for path in _card_install_paths()}
    usable = [
        folder for folder in folders
        if folder not in installed and folder.startswith(("/", "~/"))
        and not (sys.platform == "darwin" and _protected(folder))
    ]
    return "/usr/local/bin" if "/usr/local/bin" in usable else next(iter(usable), None)


def cli_fix(folders: list[str] | None = None) -> str:
    """How to make the tailscale CLI findable, in the words of the card and the log.

    The text names only a PATH folder in ``folders`` (by default
    :func:`cli_folders`) that can take a file (:func:`_fix_folder`), so each
    folder that it names is one that this process searches (ruling R4-a). On
    macOS a link to the app binary does not work (tailscale/tailscale#11510),
    so the fix is the CLI integration of the app (Tailscale CLI docs, macOS
    tab: it puts a launcher in /usr/local/bin) or a shell script.

    >>> "tailscale" in cli_fix()
    True
    """
    if sys.platform == "win32":
        return "reinstall Tailscale, so that its CLI is in Program Files"
    target = _fix_folder(cli_folders() if folders is None else folders)
    where = f"in {target}" if target else "in it"
    prefix = "" if target else (
        "add a folder that you can write to the PATH of jacked, and "
        if sys.platform == "darwin" else "add a folder to the PATH of jacked, and "
    )
    if sys.platform != "darwin":
        return f"{prefix}put the tailscale CLI, or a link to it, {where}"
    script = (
        f"{prefix}put a shell script named tailscale {where} that runs the app binary {_MAC_APP_BINARY}. "
        "Do not use a link to the app binary, because it does not work"
    )
    if target != "/usr/local/bin":
        return script
    return (
        "install the CLI from the Tailscale app: open Settings, find CLI integration, select Show me how, "
        "then select Install Now. This puts a tailscale launcher in /usr/local/bin. If the app has no "
        f"Install Now button, {script}"
    )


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
        # The macOS app binary is also the CLI. With no terminal variables (a
        # service), it can start as the app; this makes it a CLI (Tailscale
        # CLI docs, macOS tab). Other tailscale CLIs ignore it.
        env={**os.environ, "TAILSCALE_BE_CLI": "1"},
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
) -> tuple[Sign, ...]:
    """The signs that Tailscale is on this machine (:class:`Sign`, shown as "<kind> <path>").

    ``serve_config`` asks this when no CLI is found. A CLI that this process
    does not find is not evidence that nothing relays (ruling F3 of Task 7b
    fix round 2). The signs: an installer path of the CLI (also one that
    the trust check refuses), the macOS app bundle, the LocalAPI socket of
    tailscaled, the signs that stay while tailscaled is stopped (ruling R3-a),
    and on Windows the install folder and the service. A check that fails
    with an error other than "not found" is a sign too, and its ``error``
    holds the error type name: jacked could not check that path (ruling
    R4-b). The shown paths have no home path in them, so the card can show
    them. The keyword arguments are for tests.
    """
    signs = []

    def note(kind: str, path: str, shown: str | None = None, found: bool | str | None = None, constants=None) -> None:
        found = exists(path) if found is None else found
        if found:
            shown = shown or _shown(path)
            fixed = constants is None or shown in constants
            signs.append(Sign(kind, shown, found if isinstance(found, str) else None, fixed))

    # An installer path can come from the environment (ProgramFiles on
    # Windows). Only one that is a constant of the code is "fixed".
    install_paths = _tailscale_install_paths()
    constant_paths = set(_card_install_paths())
    for path in install_paths:
        note("installer path", path, constants=constant_paths)
    if sys.platform == "darwin":
        note("app bundle", "/Applications/Tailscale.app")
    if sys.platform == "win32":
        constant_folders = {ntpath.dirname(path) for path in constant_paths}
        for folder in dict.fromkeys(ntpath.dirname(path) for path in install_paths):
            note("install folder", folder, found=isdir(folder), constants=constant_folders)
        note("Windows service", "Tailscale", found=service())
        return tuple(signs)
    for path in _DAEMON_SOCKETS.get(sys.platform, _DAEMON_SOCKETS["unix"]):
        note("LocalAPI socket", path)
    for kind, path in _STAYING_SIGNS.get(sys.platform, _STAYING_SIGNS["unix"]):
        note(kind, path)
    for kind, path, shown in _user_signs():
        note(kind, path, shown)
    return tuple(signs)
