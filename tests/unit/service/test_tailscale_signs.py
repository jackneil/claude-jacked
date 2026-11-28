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
import os
import sys
from types import SimpleNamespace

import pytest

from jacked.service import tailscale_cli
from jacked.service.serve_forward import FORWARDED, NOT_FORWARDED, SeenStore

from tests.unit.service.serve_fakes import PORT, TOP_LEVEL_TCP, _answer, _Clock, _no_cli, _probe, _reads, _stored

_REAL_SIGNS = tailscale_cli.tailscaled_signs  # conftest fakes it for every other test


def _on(monkeypatch, platform, home="/home/owner"):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("HOME", home)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)


def _signs_with(present: set, *, folders: frozenset = frozenset(), service=False):
    """The real sign check, where only the paths in ``present`` exist."""
    return _REAL_SIGNS(exists=present.__contains__, isdir=folders.__contains__, service=lambda: service)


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
        ("darwin", {"/home/owner/Applications/Tailscale.app"}, ("app bundle ~/Applications/Tailscale.app",)),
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
    $HOME/.local/share/tailscale. The sign shows the folder without the home path.
    POSIX literals: the check uses POSIX paths on every host, also on Windows CI."""
    _on(monkeypatch, platform, home="/home/owner")

    assert _signs_with({"/home/owner/.local/share/tailscale"}) == ("state folder ~/.local/share/tailscale",)
    monkeypatch.setenv("XDG_DATA_HOME", "/home/owner/data")
    assert _signs_with({"/home/owner/data/tailscale"}) == ("state folder $XDG_DATA_HOME/tailscale",)
    # A relative value names no fixed folder, so the HOME form still counts (fail closed).
    monkeypatch.setenv("XDG_DATA_HOME", "relative/data")
    assert _signs_with({"/home/owner/.local/share/tailscale"}) == ("state folder ~/.local/share/tailscale",)


@pytest.mark.parametrize(
    ("folders", "service", "expected"),
    [
        (
            frozenset({r"C:\Program Files\Tailscale"}),
            True,
            (r"install folder C:\Program Files\Tailscale", "Windows service Tailscale"),
        ),
        (frozenset(), True, ("Windows service Tailscale",)),
        (frozenset(), "PermissionError", ("Windows service Tailscale (PermissionError)",)),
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

    assert signs == ("LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)",)


def test_the_default_checks_are_the_fail_closed_ones():
    defaults = {name: p.default for name, p in inspect.signature(_REAL_SIGNS).parameters.items()}

    assert defaults == {
        "exists": tailscale_cli._exists,
        "isdir": tailscale_cli._is_folder,
        "service": tailscale_cli._windows_service_installed,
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


# --- R3-b: the folders that the card names are the folders of the locator --------


def test_the_folders_on_linux():
    """The service PATH (service.environment._SAFE_PATHS), then the installer folders."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="linux"))
        folders = tailscale_cli.cli_folders()

    assert folders == [
        "/usr/local/bin", "/usr/bin", "/bin", "/snap/bin", "/run/current-system/sw/bin",
        "/nix/var/nix/profiles/default/bin", "/home/linuxbrew/.linuxbrew/bin",
    ]


def test_the_fix_text_of_each_platform(monkeypatch):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="win32"))
    assert tailscale_cli.cli_fix() == "reinstall Tailscale, so that its CLI is in Program Files"
    for platform in ("linux", "darwin", "freebsd14"):
        monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))
        assert tailscale_cli.cli_fix() == "put the tailscale CLI, or a link to it, in /usr/local/bin"
    assert "/usr/local/bin" in tailscale_cli.cli_folders()


def test_a_cli_in_each_named_folder_is_found_by_the_locator(monkeypatch):
    """Walk the card: a CLI in each folder that the card names is found, with
    the PATH that the service launcher sets."""
    from jacked import findbin
    from jacked.service.environment import _SAFE_PATHS

    monkeypatch.setenv("PATH", _SAFE_PATHS.get(sys.platform, _SAFE_PATHS["linux"]))
    name = "tailscale.exe" if sys.platform == "win32" else "tailscale"
    installed = {os.path.dirname(path): path for path in tailscale_cli._tailscale_install_paths()}
    for folder in tailscale_cli.cli_folders():
        target = installed.get(folder) or os.path.join(folder, name)

        def which(command, target=target):
            hits = [os.path.join(entry, name) for entry in os.environ["PATH"].split(os.pathsep)]
            return target if target in hits else None

        with monkeypatch.context() as patch:
            patch.setattr(findbin.shutil, "which", which)
            patch.setattr(findbin, "trusted_path_refusal", lambda path: None)
            patch.setattr(os.path, "isfile", lambda path, target=target: path == target)
            found = tailscale_cli.tailscale_program()
        assert found == target, folder


# --- The probe with the real sign check -----------------------------------------


def _real_signs_on_linux(monkeypatch, present: set):
    """The real sign check on linux, with only the paths in ``present`` (read at each check)."""
    _on(monkeypatch, "linux")
    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", lambda: _signs_with(present))


def _seen_then_no_cli():
    calls = []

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
