"""Find and run the tailscale CLI.

Every jacked call to the tailscale CLI goes through :func:`run_tailscale`,
so each call finds the CLI the same way and has the same flags.
``jacked.service.bind`` re-exports these names.
"""

from __future__ import annotations

import errno
import logging
import ntpath
import os
import posixpath
import stat
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import NamedTuple

from jacked.service.tailscale_paths import (  # noqa: F401 - names that the tests and callers read here
    CHANGEABLE,
    IN_FIND_BIN_ENV,
    IN_HOME,
    IN_PATH,
    IN_PROGRAM_FILES,
    IN_XDG_DATA_HOME,
    MAC_CLI_LABELS,
    MISSING,
    REFUSED_KINDS,
    SCRIPT,
    TAILSCALE_CLI,
    _DAEMON_SOCKETS,
    _LINUX_CLI_PATHS,
    _MAC_APP_BINARY,
    _SERVICE_KEY,
    _STAYING_SIGNS,
    _WINDOWS_CLI,
)
from jacked.proctree import run_tree
from jacked.service.tailscale_locate import Located, first_trusted

logger = logging.getLogger(__name__)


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


def refused_categories(signs) -> list[str]:
    """The category of each CLI that the trust check refused, in a fixed order (rulings R5-b, PR2-A)."""
    kinds = {sign.kind for sign in signs}
    return [category for category, kind in REFUSED_KINDS.items() if kind in kinds]


def _mac_fix() -> str:
    """The macOS fix, one instruction for each sentence, in the labels of the app (R5-a).

    This fix shows only when no trusted app is in /Applications or
    ~/Applications: ``tailscale_program`` runs a trusted one directly, and a
    refused one gets a reinstall fix (R5-b). So its first step puts the app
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


def cli_fix(*, refused=()) -> str:
    """How to give jacked a tailscale CLI that it runs, in the words of the card and the log.

    The text names /usr/local/bin, which is in the service PATH of each POSIX
    OS (``service.environment._SAFE_PATHS``, ruling R5-i). On macOS a link to
    the app binary does not work (tailscale/tailscale#11510), so the fix is
    the CLI integration of the app (:data:`MAC_CLI_LABELS`) or a shell
    script. ``refused`` holds the category of each CLI that the trust check
    refused (:func:`refused_categories`). Then the fix is to reinstall
    Tailscale, and never a launcher, a script or a link (ruling R5-b). Each
    sentence names only a category that jacked read (PR2-A rule 6).

    >>> cli_fix(refused=[CHANGEABLE]).startswith("reinstall Tailscale from a trusted source")
    True
    >>> cli_fix(refused=[MISSING])
    'reinstall Tailscale: the file that the CLI runs is not there or cannot be read'
    """
    if sys.platform == "win32":
        return "reinstall Tailscale, so that its CLI is in Program Files"
    if not refused:
        return _mac_fix() if sys.platform == "darwin" else "put the tailscale CLI, or a link to it, in /usr/local/bin"
    gone = "the file that the CLI runs is not there or cannot be read"
    if CHANGEABLE not in refused and SCRIPT not in refused:
        return f"reinstall Tailscale: {gone}"
    how = (
        "with the Mac App Store or the Tailscale installer package, so that root owns the app"
        if sys.platform == "darwin"
        else "with the package manager of this system, so that root owns the tailscale CLI and each folder above it"
    )
    sentences = [f"reinstall Tailscale from a trusted source, {how}"]
    if CHANGEABLE in refused:
        sentences.append("jacked does not run a tailscale CLI that another user can change")
    if SCRIPT in refused:
        sentences.append("jacked does not run a launcher script that it cannot check")
    if MISSING in refused:
        sentences.append(f"Also, for one tailscale CLI, {gone}")
    return ". ".join(sentences)


def _cli_candidates() -> list[tuple[str, str]]:
    """Each tailscale CLI that jacked can run, as ``(where, path as found)``, in search order (PR2-A rule 4).

    Every hit on PATH, in PATH order (``findbin.path_hits``, which skips the
    current folder on Windows), then each installer path that is there (a
    link counts), then the home folders of ``findbin.find_bin``.
    """
    from jacked.findbin import fallback_candidates, path_hits

    found = [("path", hit) for hit in path_hits(TAILSCALE_CLI)]
    found += [("installer", path) for path in _tailscale_install_paths() if os.path.lexists(path)]
    found += [("home", path) for path in fallback_candidates(TAILSCALE_CLI)]
    first: dict[str, str] = {}
    for where, path in found:
        first.setdefault(path, where)  # a path on PATH and in the installer list is checked once
    return [(where, path) for path, where in first.items()]


# The (shown candidate, reason) pairs of the last search, so each refusal is
# logged once for each stretch of searches that refuse it (review V4).
_logged_refusals: frozenset[tuple[str, str]] = frozenset()
_refusals_lock = threading.Lock()


def locate_cli() -> Located:
    """The CLI that jacked runs and each candidate that it refused (``tailscale_locate.first_trusted``).

    Each refusal writes one values-free WARNING for each stretch of searches
    that refuse it: the shown form of the candidate (:func:`_refused_shown`,
    ruling R5-h) and the reason of the walk, which never holds a path. The
    card and the other lines name only the category (PR2-A rule 6), so this
    line is where an owner reads the reason, also when a later candidate runs.
    """
    global _logged_refusals
    found = first_trusted(_cli_candidates())
    pairs = [(_refused_shown(where, path), reason) for (where, path, _c), reason in zip(found.refused, found.reasons)]
    with _refusals_lock:
        new = [pair for pair in dict.fromkeys(pairs) if pair not in _logged_refusals]
        _logged_refusals = frozenset(pairs)
    for shown, reason in new:
        logger.warning("jacked does not run the tailscale CLI %s: %s.", shown, reason)
    return found


def tailscale_program() -> str | None:
    """The checked real path of the tailscale CLI to run, or None (:func:`locate_cli`).

    The search order (:func:`_cli_candidates`): every hit on PATH (the service
    PATH is the fixed ``_SAFE_PATHS``, with system folders only), then the
    installer paths (:func:`_tailscale_install_paths`), then the home folders
    of ``jacked.findbin.find_bin``. No Tailscale installer uses those, so they
    come last. The first candidate that the trust check accepts runs, and a
    refused one never ends the search. With none, :func:`run_tailscale`
    raises ``FileNotFoundError``. The trust claim differs by OS:

    - POSIX: ``tailscale_locate.check`` walks each candidate as found, and
      the app binary that a Standalone launcher runs. It refuses a path that
      another user can change, a file that is not there and any other
      script (ruling R5-b, PR2-A).
    - Windows: ``findbin.trusted_real_path`` checks nothing. The claim rests on
      the Program Files ACL (only an administrator can write there) and on
      the service launcher, which clears the environment
      (``service.environment``) and does not pass ``ProgramFiles``, so the
      service uses the literal ``C:\\Program Files``. ``jacked webux`` in a
      shell reads the user's own ``ProgramFiles``: the same user.
    """
    return locate_cli().program


def run_tailscale(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    """Run ``tailscale <args>`` with a time limit and no console window.

    It runs the checked real path (:class:`~jacked.service.tailscale_locate.Located`).
    Raises ``FileNotFoundError`` (no CLI found), another ``OSError``, or
    ``subprocess.SubprocessError`` (time-out). It never runs a bare name: on
    Windows, CreateProcess would then search the folder of the interpreter
    and the current folder, which ``find_on_path`` skips on purpose.

    The CLI runs in its own process group (``jacked.proctree.run_tree``), with
    no console window on Windows. A time-out stops the whole group. The
    Standalone launcher of the macOS app has no ``exec``, so ``/bin/sh``
    starts the app binary as a child, and a stop of only the direct child
    left that binary alive with parent 1 (review V10).
    """
    found = locate_cli()
    if found.program is None:
        # A refused CLI is not a missing one (review V4): the text counts them.
        text = f"jacked refused {len(found.refused)} tailscale CLI candidates" if found.refused else "no tailscale CLI found"
        raise FileNotFoundError(errno.ENOENT, text, TAILSCALE_CLI)
    return run_tree(
        # The checked real path runs (PR2-A rule 2). argv[0] stays the path as found.
        [found.name, *args],
        executable=found.program,
        capture=True,
        timeout=timeout,
        # The macOS app binary is also the CLI. With no terminal variables (a
        # service), it can start as the app; TAILSCALE_BE_CLI makes it a CLI
        # (Tailscale CLI docs, macOS tab). The multicall tailscaled of Nix
        # runs the CLI only when argv[0] is "tailscale" or TS_BE_CLI is set
        # (cmd/tailscaled/tailscaled.go, shouldRunCLI). Its wrapper passes the
        # checked real path (.../tailscaled) as argv[0], so TS_BE_CLI is set.
        # Other tailscale CLIs ignore both.
        env={**os.environ, "TAILSCALE_BE_CLI": "1", "TS_BE_CLI": "1"},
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


def _refused_shown(where: str, path: str) -> str:
    """How a sign shows a refused candidate: the path when it is a constant of the code, else a phrase (R5-h)."""
    if where == "installer":
        return _installer_shown(path)
    if where == "path":
        windows = sys.platform == "win32"
        return path if (ntpath if windows else posixpath).dirname(path) in cli_folders() else f"tailscale {IN_PATH}"
    home = _home()
    inside = home and path.startswith(home) and path[len(home):len(home) + 1] in ("/", "\\")
    return f"{path[len(home) + 1:]} {IN_HOME}" if inside else f"tailscale {IN_FIND_BIN_ENV}"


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
    locate: Callable[[], Located] = locate_cli,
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
    located = locate()
    refused = {path for _where, path, _category in located.refused}

    def note(kind: str, path: str, shown: str | None = None, found: bool | str | None = None) -> None:
        found = exists(path) if found is None else found
        if found:
            signs.append(Sign(kind, shown or path, found if isinstance(found, str) else None))

    windows = sys.platform == "win32"
    for where, path, category in located.refused:
        signs.append(Sign(REFUSED_KINDS[category], _refused_shown(where, path)))
    install_paths = _tailscale_install_paths()
    for path in install_paths:
        if path not in refused:
            note("installer path", path, _installer_shown(path))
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
