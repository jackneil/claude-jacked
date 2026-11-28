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
import re
import stat
import subprocess
import sys
from collections.abc import Callable
from typing import NamedTuple

from jacked.service.tailscale_paths import (  # noqa: F401 - names that the tests and callers read here
    IN_HOME,
    IN_PATH,
    IN_PROGRAM_FILES,
    IN_XDG_DATA_HOME,
    MAC_CLI_LABELS,
    REFUSED_INSTALLER,
    REFUSED_PATH_HIT,
    TAILSCALE_CLI,
    _DAEMON_SOCKETS,
    _LINUX_CLI_PATHS,
    _MAC_APP_BINARY,
    _SERVICE_KEY,
    _STAYING_SIGNS,
    _WINDOWS_CLI,
)
from jacked.winproc import NO_WINDOW


class Sign(NamedTuple):
    """A sign of Tailscale, as the card and the log show it (``str``).

    ``shown`` is the path when the path is a constant of the code. For a path
    from the home folder or the environment, ``shown`` is the constant end of
    the path and a phrase, for example ".local/share/tailscale in your home
    folder" (ruling R5-h): no home value. Under a raw TCP forward jacked cannot
    tell a local viewer from a relayed tailnet device, and both the card and
    the server log reach that device (round 4, addition 1). ``error`` is the
    error type name when jacked could not check the path (ruling R4-b).
    """

    kind: str
    shown: str
    error: str | None = None

    def __str__(self) -> str:
        return f"{self.kind} {self.shown}" + (f" ({self.error})" if self.error else "")


def _home() -> str:
    """The home folder of this user, or "" when it is not an absolute path."""
    windows = sys.platform == "win32"
    home = os.environ.get("USERPROFILE" if windows else "HOME") or ""
    return home.rstrip("\\/") if (ntpath if windows else posixpath).isabs(home) else ""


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


def _constant_install_paths() -> tuple[str, ...]:
    """The installer paths of :func:`_tailscale_install_paths` that are constants of the code.

    The app in the Applications folder of the home folder (macOS) and the
    CLI in the ProgramFiles folder (Windows) come from the environment, so
    they are not here.
    """
    if sys.platform == "darwin":
        return ("/Applications/" + _MAC_APP_BINARY,)
    if sys.platform == "win32":
        return (_WINDOWS_CLI,)
    return _LINUX_CLI_PATHS


def cli_folders() -> list[str]:
    """The folders that the card and the log name: the service PATH, then the installer folders.

    Each one is a constant of the code (``service.environment._SAFE_PATHS``
    and :func:`_constant_install_paths`), and the jacked service searches
    each one (:func:`tailscale_program`). Under a raw TCP forward, jacked
    cannot tell a local viewer from a relayed tailnet device, and the card
    and the server log both reach that device. So no text names the live PATH
    of this process or a folder from the environment (round 4, addition 1).

    >>> "/usr/local/bin" in cli_folders() or sys.platform == "win32"
    True
    """
    from jacked.service.environment import _SAFE_PATHS

    windows = sys.platform == "win32"
    folders = _SAFE_PATHS.get(sys.platform, _SAFE_PATHS["linux"]).split(";" if windows else ":")
    folders += [(ntpath if windows else posixpath).dirname(path) for path in _constant_install_paths()]
    return list(dict.fromkeys(folders))


def any_refused(signs) -> bool:
    """Whether a sign is a CLI that the trust check refuses (ruling R5-b)."""
    return any(sign.kind in (REFUSED_INSTALLER, REFUSED_PATH_HIT) for sign in signs)


def _mac_fix() -> str:
    """The macOS fix, one instruction for each sentence, in the labels of the app (R5-a).

    This fix shows only when no trusted app is in /Applications or
    ~/Applications: ``tailscale_program`` runs a trusted one directly, and a
    refused one gets the reinstall fix (R5-b). So its first step puts the app
    in /Applications, and the CLI integration and the script (whose exec line
    names /Applications) come after that step (reading 6 of round 5).
    """
    labels = MAC_CLI_LABELS
    return (
        "put the Tailscale app in /Applications. "
        "Install it again if it is there already. "
        "jacked then runs the app binary at the next check. "
        "Use the CLI integration of the Standalone variant of the Tailscale app if jacked still finds no tailscale CLI. "
        f'Select "{labels["macMenuSettingsWindowedTitle"]}" in the Tailscale menu. '
        f'Find the row "{labels["mac_tailscaleCLITitle"]}". '
        f'Use the control in that row to open the sheet "{labels["addToPathHeader"]}". '
        f'Select "{labels["cliAddNow"]}". '
        "Type an administrator password if macOS asks for one. "
        "The app then adds /usr/local/bin/tailscale. "
        f'Put a shell script named tailscale in /usr/local/bin if Settings has no "{labels["mac_tailscaleCLITitle"]}" row. '
        "Write these two lines in the script: #!/bin/sh and "
        'exec "/Applications/Tailscale.app/Contents/MacOS/Tailscale" "$@". '
        "Make the file executable with chmod +x /usr/local/bin/tailscale. "
        "Do not use a link to the app binary, because it does not work"
    )


def cli_fix(*, refused: bool = False) -> str:
    """How to give jacked a tailscale CLI that it runs, in the words of the card and the log.

    The text names /usr/local/bin, which is in the service PATH of each POSIX
    OS (``service.environment._SAFE_PATHS``, ruling R5-i). On macOS a link to
    the app binary does not work (tailscale/tailscale#11510), so the fix is
    the CLI integration of the app (:data:`MAC_CLI_LABELS`) or a shell
    script. When the trust check refused a CLI (``refused``), the fix is to
    reinstall Tailscale, and never a launcher, a script or a link: each one
    would run the file that another user can change (ruling R5-b).

    >>> cli_fix(refused=True).startswith("reinstall Tailscale from a trusted source")
    True
    """
    if sys.platform == "win32":
        return "reinstall Tailscale, so that its CLI is in Program Files"
    if refused:
        how = (
            "with the Mac App Store or the Tailscale installer package, so that root owns the app"
            if sys.platform == "darwin"
            else "with the package manager of this system, so that root owns the tailscale CLI and each folder above it"
        )
        return f"reinstall Tailscale from a trusted source, {how}. jacked does not run a tailscale CLI that another user can change"
    if sys.platform == "darwin":
        return _mac_fix()
    return "put the tailscale CLI, or a link to it, in /usr/local/bin"


# The app binary that a launcher script runs (the Standalone launcher in
# /usr/local/bin runs "/Applications/Tailscale.app/Contents/MacOS/tailscale").
_APP_BINARY_IN_SCRIPT = re.compile(r"(/[^\s\"'$]*?\.app/Contents/MacOS/[^\s\"'$]+)")


def _cli_refusal(path: str) -> str | None:
    """Why jacked must not run the CLI at ``path``, or None (ruling R5-b). Fail closed.

    The trust check (``jacked.findbin.trusted_path_refusal``) covers the real
    path of ``path``. When that file is a script, it also covers each app
    binary that the script runs. A script that jacked cannot read is refused.
    The reason never holds a path.
    """
    from jacked.findbin import trusted_path_refusal

    real = os.path.realpath(path)
    refusal = trusted_path_refusal(real)
    if refusal is not None:
        return refusal
    try:
        with open(real, "rb") as file:
            head = file.read(2)
            script = file.read().decode("utf-8", "replace") if head == b"#!" else ""
    except FileNotFoundError:
        return None  # nothing to run
    except OSError as exc:
        return f"jacked could not read the launcher script ({type(exc).__name__})"
    for target in _APP_BINARY_IN_SCRIPT.findall(script):
        refusal = trusted_path_refusal(os.path.realpath(target))
        if refusal is not None:
            return refusal
    return None


def tailscale_program() -> str | None:
    """The tailscale CLI to run, in this order:

    1. PATH (``jacked.findbin.find_on_path``). The service PATH is the fixed
       ``_SAFE_PATHS``, with system folders only.
    2. The installer folder (:func:`_tailscale_install_paths`).
    3. The home folders of ``jacked.findbin.find_bin``. No Tailscale
       installer uses them, so they come last.

    With no CLI found, this gives None, and :func:`run_tailscale` raises
    ``FileNotFoundError``. The trust claim for step 2 differs by OS:

    - POSIX: :func:`_cli_refusal` checks the real path of each hit, also a
      PATH hit, and the app binary that a launcher script runs. It refuses a
      path that another user can change (ruling R5-b).
    - Windows: ``trusted_path_refusal`` checks nothing. The claim rests on
      the Program Files ACL (only an administrator can write there) and on
      the service launcher, which clears the environment
      (``service.environment``) and does not pass ``ProgramFiles``, so the
      service uses the literal ``C:\\Program Files``. ``jacked webux`` in a
      shell reads the user's own ``ProgramFiles``: the same user.
    """
    from jacked.findbin import find_bin, find_on_path

    found = find_on_path(TAILSCALE_CLI)
    if found and _cli_refusal(found) is None:
        return found
    for path in _tailscale_install_paths():
        if os.path.isfile(path) and _cli_refusal(path) is None:
            return path
    found = find_bin(TAILSCALE_CLI)  # PATH first: a refused PATH hit stays refused
    return found if found and _cli_refusal(found) is None else None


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
    """Signs in the home folder of this user: (kind, path, the phrase that the card and the log show).

    No text shows these paths, because they come from the home folder or the
    environment (round 4, addition 1). A tailscaled that is not root keeps its
    state in $XDG_DATA_HOME/tailscale, else $HOME/.local/share/tailscale
    (tailscale paths/paths_unix.go, stateFileUnix).
    """
    signs = []
    home = os.environ.get("HOME") or ""
    # POSIX paths only: this never runs on Windows, and the tests run it for each platform.
    if sys.platform == "darwin" and posixpath.isabs(home):
        signs.append(("app bundle", posixpath.join(home, "Applications", "Tailscale.app"), "Applications/Tailscale.app " + IN_HOME))
    data = os.environ.get("XDG_DATA_HOME") or ""
    if posixpath.isabs(data):
        signs.append(("state folder", posixpath.join(data, "tailscale"), "tailscale " + IN_XDG_DATA_HOME))
    elif posixpath.isabs(home):
        signs.append(("state folder", posixpath.join(home, ".local", "share", "tailscale"), ".local/share/tailscale " + IN_HOME))
    return signs


def _refused(path: str) -> bool:
    return _cli_refusal(path) is not None


def _path_hit() -> str | None:
    from jacked.findbin import find_on_path

    return find_on_path(TAILSCALE_CLI)


def _installer_shown(path: str) -> str:
    """How a sign shows an installer path: the path when it is a constant, else its constant end and a phrase."""
    if path in _constant_install_paths():
        return path
    if sys.platform == "win32":
        return "Tailscale\\tailscale.exe " + IN_PROGRAM_FILES
    return f"Applications/{_MAC_APP_BINARY} {IN_HOME}"


def tailscaled_signs(
    *,
    exists: Callable[[str], bool | str] = _exists,
    isdir: Callable[[str], bool | str] = _is_folder,
    service: Callable[[], bool | str] = _windows_service_installed,
    refused: Callable[[str], bool] = _refused,
    which: Callable[[], str | None] = _path_hit,
) -> tuple[Sign, ...]:
    """The signs that Tailscale is on this machine (:class:`Sign`, shown as "<kind> <path>").

    ``serve_config`` asks this when no CLI is found. A CLI that this process
    does not find is not evidence that nothing relays (ruling F3 of Task 7b
    fix round 2). The signs: a CLI that the trust check refuses, on the PATH
    or at an installer path (its own kind, ruling R5-b), an installer path of
    the CLI, the macOS app bundle, the LocalAPI socket of tailscaled, the
    signs that stay while tailscaled is stopped (ruling R3-a), and on Windows
    the install folder and the registry key of the service. A check that
    fails with an error other than "not found" is a sign too, and its
    ``error`` holds the error type name: jacked could not check that path
    (ruling R4-b). A sign shows its path only when the path is a constant of
    the code; else it shows the constant end of the path and a phrase
    (:class:`Sign`, ruling R5-h). The keyword arguments are for tests.
    """
    signs = []

    def note(kind: str, path: str, shown: str | None = None, found: bool | str | None = None) -> None:
        found = exists(path) if found is None else found
        if found:
            signs.append(Sign(kind, shown or path, found if isinstance(found, str) else None))

    windows = sys.platform == "win32"
    hit = which()
    if hit and refused(hit):
        in_service_path = (ntpath if windows else posixpath).dirname(hit) in cli_folders()
        signs.append(Sign(REFUSED_PATH_HIT, hit if in_service_path else f"tailscale {IN_PATH}"))
    install_paths = _tailscale_install_paths()
    for path in install_paths:
        found = exists(path)
        note(REFUSED_INSTALLER if found is True and refused(path) else "installer path", path, _installer_shown(path), found)
    if sys.platform == "darwin":
        note("app bundle", "/Applications/Tailscale.app")
    if windows:
        constant_folders = {ntpath.dirname(path) for path in _constant_install_paths()}
        for folder in dict.fromkeys(ntpath.dirname(path) for path in install_paths):
            shown = folder if folder in constant_folders else "Tailscale " + IN_PROGRAM_FILES
            note("install folder", folder, shown, isdir(folder))
        note("Windows service registry key", "Tailscale", "HKEY_LOCAL_MACHINE\\" + _SERVICE_KEY, service())
        return tuple(signs)
    for path in _DAEMON_SOCKETS.get(sys.platform, _DAEMON_SOCKETS["unix"]):
        note("LocalAPI socket", path)
    for kind, path in _STAYING_SIGNS.get(sys.platform, _STAYING_SIGNS["unix"]):
        note(kind, path)
    for kind, path, shown in _user_signs():
        note(kind, path, shown)
    return tuple(signs)
