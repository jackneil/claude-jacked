"""The signs that Tailscale is on this machine (``tailscale_cli.tailscaled_signs``).

``serve_config`` asks for them when no tailscale CLI is found (ruling F3 of
Task 7b fix round 2). A sign must stay while tailscaled is stopped, and a
check that fails with an error other than "not found" counts as a sign
(ruling R3-a of fix round 3). Each test gives the sign check a fake file
system, so no test reads the real paths.
"""

from __future__ import annotations

import errno
import inspect
import re
from types import SimpleNamespace

import pytest

from jacked.service import tailscale_cli
from jacked.service.serve_forward import FORWARDED, NOT_FORWARDED, SeenStore
from jacked.service.tailscale_locate import Located
from jacked.service.tailscale_paths import CHANGEABLE, MISSING, REFUSED_KINDS, SCRIPT

from tests.unit.service.serve_fakes import PORT, TOP_LEVEL_TCP, _answer, _Clock, _no_cli, _probe, _reads, _stored
from tests._tailscale_fixtures import with_status

_REAL_SIGNS = tailscale_cli.tailscaled_signs  # conftest fakes it for every other test


def _on(monkeypatch, platform, home="/home/owner"):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("HOME", home)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)


def _signs_with(present: set, *, folders: frozenset = frozenset(), service=False):
    """The real sign check, where only the paths in ``present`` exist, as the card text of each sign."""
    return tuple(map(str, _raw_signs_with(present, folders=folders, service=service)))


def _raw_signs_with(present: set, *, folders: frozenset = frozenset(), service=False, refused=()):
    """``refused``: the ``(where, path as found, category)`` of each CLI that the trust check refused."""
    return _REAL_SIGNS(
        exists=present.__contains__,
        isdir=folders.__contains__,
        service=lambda: service,
        locate=lambda: Located(refused=tuple(refused)),
    )


@pytest.fixture
def store(tmp_path):
    return SeenStore(lambda: tmp_path / ".claude" / "jacked-serve-forward.json")


# --- The signs of each platform -------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "present", "expected"),
    [
        ("darwin", {"/var/run/tailscaled.socket"}, ("LocalAPI socket /var/run/tailscaled.socket",)),
        ("darwin", {"/Applications/Tailscale.app"}, ("app bundle /Applications/Tailscale.app",)),
        (
            "darwin",
            {"/Applications/Tailscale.app", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"},
            (
                "installer path /Applications/Tailscale.app/Contents/MacOS/Tailscale",
                "app bundle /Applications/Tailscale.app",
            ),
        ),
        # Round 4, addition 1: a path in the home folder shows a constant phrase, no path.
        ("darwin", {"/home/owner/Applications/Tailscale.app"}, ("app bundle Applications/Tailscale.app in your home folder",)),
        # R4-a: the app binary in ~/Applications is an installer path too, shown without the home path.
        (
            "darwin",
            {"/home/owner/Applications/Tailscale.app/Contents/MacOS/Tailscale"},
            ("installer path Applications/Tailscale.app/Contents/MacOS/Tailscale in your home folder",),
        ),
        ("linux", {"/var/run/tailscale/tailscaled.sock"}, ("LocalAPI socket /var/run/tailscale/tailscaled.sock",)),
        (
            "linux",
            {"/var/packages/Tailscale/var/tailscaled.sock"},
            ("LocalAPI socket /var/packages/Tailscale/var/tailscaled.sock",),
        ),
        ("linux", {"/snap/bin/tailscale"}, ("installer path /snap/bin/tailscale",)),
        # QNAP, in /tmp: a planted fake can only keep the lock on (fail closed).
        ("linux", {"/tmp/tailscale/tailscaled.sock"}, ("LocalAPI socket /tmp/tailscale/tailscaled.sock",)),
        ("linux", set(), ()),
        (
            "freebsd14",
            {"/var/run/tailscale/tailscaled.sock"},
            ("LocalAPI socket /var/run/tailscale/tailscaled.sock",),
        ),
        ("darwin", set(), ()),
    ],
)
def test_the_signs_of_tailscaled_on_each_platform(monkeypatch, platform, present, expected):
    _on(monkeypatch, platform)

    assert _signs_with(present) == expected


# R3-a: signs that stay while tailscaled is stopped. A stopped tailscaled
# removes its socket, so a socket alone reads a stopped daemon as "not installed".
STOPPED_DAEMON_SIGNS = [
    ("linux", "/usr/sbin/tailscaled", "tailscaled binary"),  # deb, rpm, Alpine
    ("linux", "/usr/bin/tailscaled", "tailscaled binary"),  # Arch
    ("linux", "/usr/local/sbin/tailscaled", "tailscaled binary"),
    ("linux", "/usr/local/bin/tailscaled", "tailscaled binary"),
    ("linux", "/run/current-system/sw/bin/tailscaled", "tailscaled binary"),  # NixOS
    ("linux", "/home/linuxbrew/.linuxbrew/bin/tailscaled", "tailscaled binary"),
    ("linux", "/snap/tailscale", "snap"),
    ("linux", "/var/lib/tailscale", "state folder"),
    ("linux", "/var/packages/Tailscale", "state folder"),  # Synology
    ("linux", "/perm/tailscaled", "state folder"),  # gokrazy
    ("linux", "/lib/systemd/system/tailscaled.service", "service file"),
    ("linux", "/usr/lib/systemd/system/tailscaled.service", "service file"),
    ("linux", "/etc/systemd/system/tailscaled.service", "service file"),
    ("linux", "/etc/init.d/tailscale", "service file"),  # Alpine OpenRC
    ("freebsd14", "/usr/local/bin/tailscaled", "tailscaled binary"),
    ("freebsd14", "/var/db/tailscale", "state folder"),
    ("freebsd14", "/usr/local/etc/rc.d/tailscaled", "service file"),
    ("openbsd7", "/etc/rc.d/tailscaled", "service file"),
    ("darwin", "/usr/local/bin/tailscaled", "tailscaled binary"),
    ("darwin", "/opt/homebrew/bin/tailscaled", "tailscaled binary"),
    ("darwin", "/Library/Tailscale", "state folder"),
    ("darwin", "/Library/LaunchDaemons/com.tailscale.tailscaled.plist", "service file"),
    ("darwin", "/Library/LaunchDaemons/homebrew.mxcl.tailscale.plist", "service file"),
]


@pytest.mark.parametrize(("platform", "path", "kind"), STOPPED_DAEMON_SIGNS)
def test_a_sign_that_stays_while_tailscaled_is_stopped(monkeypatch, platform, path, kind):
    _on(monkeypatch, platform)

    assert _signs_with({path}) == (f"{kind} {path}",)


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
def test_the_state_folder_of_a_tailscaled_that_is_not_root(monkeypatch, platform):
    """tailscale paths_unix.go, stateFileUnix: $XDG_DATA_HOME/tailscale, else
    $HOME/.local/share/tailscale. The sign shows a constant phrase, no path
    (round 4, addition 1). POSIX literals: the check uses POSIX paths on every
    host, also on Windows CI."""
    _on(monkeypatch, platform, home="/home/owner")

    assert _signs_with({"/home/owner/.local/share/tailscale"}) == ("state folder .local/share/tailscale in your home folder",)
    monkeypatch.setenv("XDG_DATA_HOME", "/home/owner/data")
    assert _signs_with({"/home/owner/data/tailscale"}) == ("state folder tailscale in the folder that XDG_DATA_HOME names",)
    # A relative value names no fixed folder, so the HOME form still counts (fail closed).
    monkeypatch.setenv("XDG_DATA_HOME", "relative/data")
    assert _signs_with({"/home/owner/.local/share/tailscale"}) == ("state folder .local/share/tailscale in your home folder",)


@pytest.mark.parametrize(
    ("folders", "service", "expected"),
    [
        (
            frozenset({r"C:\Program Files\Tailscale"}),
            True,
            (r"install folder C:\Program Files\Tailscale", r"Windows service registry key HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\Tailscale"),
        ),
        (frozenset(), True, (r"Windows service registry key HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\Tailscale",)),
        (frozenset(), "PermissionError", (r"Windows service registry key HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\Tailscale (PermissionError)",)),
        (frozenset(), False, ()),
    ],
)
def test_the_signs_of_tailscaled_on_windows(monkeypatch, folders, service, expected):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.delenv("ProgramFiles", raising=False)

    assert _signs_with(set(), folders=folders, service=service) == expected


# --- R3-a: only "not found" proves that a sign is absent -------------------------


def _lstat_that_fails(error_path, error):
    def lstat(path):
        if path == error_path:
            raise error
        raise FileNotFoundError(errno.ENOENT, "No such file", path)

    return lstat


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (FileNotFoundError(errno.ENOENT, "No such file"), False),
        (NotADirectoryError(errno.ENOTDIR, "Not a directory"), False),
        (PermissionError(errno.EACCES, "Permission denied"), "PermissionError"),
        (OSError(errno.EIO, "I/O error"), "OSError"),
    ],
)
def test_a_sign_check_that_fails_is_a_sign_unless_the_path_is_not_found(error, expected):
    lstat = _lstat_that_fails("/var/lib/tailscale", error)

    assert tailscale_cli._exists("/var/lib/tailscale", lstat=lstat) == expected


def test_a_folder_check_that_fails_is_a_sign_unless_the_path_is_not_found(tmp_path):
    def stat_path(path):
        raise PermissionError(errno.EACCES, "Permission denied", path)

    a_file = tmp_path / "a-file"
    a_file.write_text("")

    assert tailscale_cli._is_folder(r"C:\Program Files\Tailscale", stat_path=stat_path) == "PermissionError"
    assert tailscale_cli._is_folder(str(a_file)) is False
    assert tailscale_cli._is_folder(str(tmp_path)) is True
    assert tailscale_cli._is_folder(str(tmp_path / "no-such-folder")) is False


def test_a_socket_that_this_user_cannot_check_is_a_sign(monkeypatch):
    _on(monkeypatch, "linux")
    lstat = _lstat_that_fails("/run/tailscale/tailscaled.sock", PermissionError(errno.EACCES, "Permission denied"))

    signs = _REAL_SIGNS(
        exists=lambda path: tailscale_cli._exists(path, lstat=lstat), isdir=lambda path: False, service=lambda: False
    )

    assert tuple(map(str, signs)) == ("LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)",)
    # R4-b: a path that jacked could not check is not a sign that it found.
    assert [(sign.kind, sign.shown, sign.error) for sign in signs] == [
        ("LocalAPI socket", "/run/tailscale/tailscaled.sock", "PermissionError")
    ]


def test_a_found_sign_has_no_error():
    import types

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tailscale_cli, "sys", types.SimpleNamespace(platform="linux"))
        patch.setenv("HOME", "/home/owner")
        (sign,) = _raw_signs_with({"/var/lib/tailscale"})

    assert (sign.kind, sign.shown, sign.error) == ("state folder", "/var/lib/tailscale", None)


def test_the_default_checks_are_the_fail_closed_ones():
    defaults = {name: p.default for name, p in inspect.signature(_REAL_SIGNS).parameters.items()}

    assert defaults == {
        "exists": tailscale_cli._exists,
        "isdir": tailscale_cli._is_folder,
        "service": tailscale_cli._windows_service_installed,
        "locate": tailscale_cli.locate_cli,
    }


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (None, True),
        (FileNotFoundError(2, "The system cannot find the file specified"), False),
        (PermissionError(13, "Access is denied"), "PermissionError"),
        (OSError(5, "Access is denied"), "OSError"),
    ],
)
def test_the_windows_service_check_is_false_only_when_the_key_is_not_found(error, expected):
    def open_key(root, name):
        if error is not None:
            raise error
        return "key"

    registry = SimpleNamespace(HKEY_LOCAL_MACHINE="HKLM", OpenKey=open_key, CloseKey=lambda key: None)

    assert tailscale_cli._windows_service_installed(registry) == expected


def test_the_windows_service_test_is_false_where_there_is_no_registry():
    if tailscale_cli.sys.platform == "win32":
        pytest.skip("the real registry decides on Windows")
    assert tailscale_cli._windows_service_installed() is False


# --- The probe with the real sign check -----------------------------------------


def _real_signs_on_linux(monkeypatch, present: set):
    """The real sign check on linux, with only the paths in ``present`` (read at each check)."""
    _on(monkeypatch, "linux")
    # Sign tuples, as the real check gives them (R5-k: str signs made the check raise).
    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", lambda: _raw_signs_with(present))


def _seen_then_no_cli():
    calls = []

    @with_status
    def run(args, timeout):
        calls.append(1)
        return (_answer(TOP_LEVEL_TCP) if len(calls) == 1 else _no_cli)(args, timeout)

    return run, calls


def test_a_qnap_socket_keeps_a_seen_forward_through_both_cli_misses(monkeypatch):
    """The lead's ruling on reading 6: the QNAP path (/tmp) is a sign. If it
    were not, a QNAP host where tailscaled runs and the CLI is not found
    would clear the lock while the forward is there (fail open)."""
    _real_signs_on_linux(monkeypatch, {"/tmp/tailscale/tailscaled.sock"})
    run, calls = _seen_then_no_cli()
    clock = _Clock()

    assert _reads(_probe(run, clock), clock, 4) == [FORWARDED] * 4
    assert len(calls) == 4


@pytest.mark.parametrize("sign", ["/usr/sbin/tailscaled", "/var/lib/tailscale", "/lib/systemd/system/tailscaled.service"])
def test_a_stopped_tailscaled_keeps_a_seen_forward_and_the_store(monkeypatch, store, tmp_path, sign):
    """F-1: `systemctl stop tailscaled` removes the socket. The binary, the
    state folder or the unit file still says that Tailscale is installed."""
    _real_signs_on_linux(monkeypatch, {sign})
    run, _ = _seen_then_no_cli()
    clock = _Clock()

    assert _reads(_probe(run, clock, store), clock, 4) == [FORWARDED] * 4
    assert _stored(tmp_path).exists()


def test_with_no_sign_the_second_miss_still_clears(monkeypatch, store, tmp_path):
    _real_signs_on_linux(monkeypatch, set())
    run, _ = _seen_then_no_cli()
    clock = _Clock()

    assert _reads(_probe(run, clock, store), clock, 3) == [FORWARDED, FORWARDED, NOT_FORWARDED]
    assert not _stored(tmp_path).exists()


def test_a_sign_that_the_owner_removes_lets_the_lock_clear(monkeypatch, store, tmp_path):
    """A sign that an uninstall left behind keeps the lock. When the owner
    removes it, the second miss after that clears the lock."""
    present = {"/var/lib/tailscale"}
    _real_signs_on_linux(monkeypatch, present)
    run, _ = _seen_then_no_cli()
    clock = _Clock()
    probe = _probe(run, clock, store)

    assert _reads(probe, clock, 4) == [FORWARDED] * 4
    present.clear()
    assert _reads(probe, clock, 2) == [FORWARDED, NOT_FORWARDED]
    assert not _stored(tmp_path).exists()
    assert probe.state(PORT) == NOT_FORWARDED


# --- Round 4, addition 1: which sign paths are constants of the code ------------


def test_on_windows_an_installer_path_from_program_files_is_not_a_constant(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("ProgramFiles", r"D:\Apps")
    present = {r"D:\Apps\Tailscale\tailscale.exe", r"C:\Program Files\Tailscale\tailscale.exe"}

    signs = _raw_signs_with(present, folders=frozenset({r"D:\Apps\Tailscale"}))

    assert [str(sign) for sign in signs] == [
        r"installer path Tailscale\tailscale.exe in the folder that ProgramFiles names",
        r"installer path C:\Program Files\Tailscale\tailscale.exe",
        "install folder Tailscale in the folder that ProgramFiles names",
    ]


_PHRASES = {
    tailscale_cli.IN_HOME, tailscale_cli.IN_PROGRAM_FILES, tailscale_cli.IN_XDG_DATA_HOME,
    tailscale_cli.IN_PATH, tailscale_cli.IN_FIND_BIN_ENV,
}


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize(
    ("home", "xdg"),
    [("/home/owner", None), ("/home/owner", "/home/owner/data"), ("/home/linuxbrew", None)],
)
def test_no_sign_shows_a_path_built_from_the_home_folder_or_the_environment(monkeypatch, platform, home, xdg):
    """Every sign present: each one shows a constant path or a constant phrase.
    A constant path is shown as it is: /home/linuxbrew/... never becomes "~/...",
    also when HOME is /home/linuxbrew."""
    from types import SimpleNamespace

    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("HOME", home)
    if xdg:
        monkeypatch.setenv("XDG_DATA_HOME", xdg)
    else:
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    # PR2-A rule 5: a refused CLI in the home folder, in an environment folder or on the live PATH is a sign too.
    refused = (
        ("home", f"{home}/.local/bin/tailscale", CHANGEABLE),
        ("home", "/opt/uv-tools/tailscale", SCRIPT),
        ("path", "/opt/private/bin/tailscale", MISSING),
    )
    signs = _REAL_SIGNS(
        exists=lambda path: True, isdir=lambda path: True, service=lambda: True,
        locate=lambda: Located(refused=refused),
    )
    shown = [str(sign) for sign in signs] + tailscale_cli.cli_folders() + [tailscale_cli.cli_fix()]

    assert signs
    # "$@" is the argument list of the macOS script line, not a variable of this machine.
    assert not [text for text in shown if "~" in text or re.search(r"\$(?!@)", text)], shown
    if home == "/home/owner":
        assert not [text for text in shown if "/home/owner" in text], shown
    # R5-h: a constant path, or a constant suffix with a phrase. No home value.
    assert all(sign.shown.startswith("/") or sign.shown.endswith(tuple(_PHRASES)) for sign in signs)


# --- R5-b and PR2-A: a CLI that the trust check refuses is a sign of its category ---


@pytest.mark.parametrize("category", [CHANGEABLE, MISSING, SCRIPT])
def test_an_installer_path_that_the_trust_check_refuses_is_a_sign_of_its_category(monkeypatch, category):
    _on(monkeypatch, "darwin")
    app = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"

    signs = _raw_signs_with({app}, refused=[("installer", app, category)])

    assert [str(sign) for sign in signs] == [f"{REFUSED_KINDS[category]} {app}"]
    assert tailscale_cli.refused_categories(signs) == [category]


@pytest.mark.parametrize(
    ("where", "path", "shown"),
    [
        ("path", "/usr/local/bin/tailscale", "/usr/local/bin/tailscale"),
        ("path", "/opt/x/bin/tailscale", "tailscale in a folder of the PATH of jacked"),
        ("home", "/home/owner/.local/bin/tailscale", ".local/bin/tailscale in your home folder"),
        ("home", "/opt/uv-tools/tailscale", "tailscale in the folder that UV_TOOL_BIN_DIR, XDG_BIN_HOME or LOCALAPPDATA names"),
    ],
)
def test_a_refused_cli_on_the_path_or_in_a_home_folder_is_a_sign(monkeypatch, where, path, shown):
    """A path outside the service folders comes from the environment, so it shows as a phrase (R5-h)."""
    _on(monkeypatch, "darwin")

    signs = _raw_signs_with(set(), refused=[(where, path, CHANGEABLE)])

    assert [str(sign) for sign in signs] == [f"tailscale CLI that another user can change {shown}"]


def test_each_category_that_jacked_read_is_named_once_in_a_fixed_order(monkeypatch):
    _on(monkeypatch, "linux")
    refused = [("path", "/opt/a/tailscale", SCRIPT), ("path", "/opt/b/tailscale", CHANGEABLE), ("home", "/x/tailscale", SCRIPT)]

    assert tailscale_cli.refused_categories(_raw_signs_with(set(), refused=refused)) == [CHANGEABLE, SCRIPT]


def test_with_no_refused_cli_no_category_is_named(monkeypatch):
    _on(monkeypatch, "linux")

    assert _raw_signs_with(set()) == ()
    assert tailscale_cli.refused_categories(_raw_signs_with({"/usr/sbin/tailscaled"})) == []
