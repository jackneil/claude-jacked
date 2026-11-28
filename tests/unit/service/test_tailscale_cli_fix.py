"""What the card and the log tell the owner when jacked finds no tailscale CLI.

Rulings R4-a and R4-f of Task 7b fix round 4, and its addition 1: under a raw
TCP forward, jacked cannot tell a local viewer from a relayed tailnet device,
and the card and the server log (``GET /api/logs/server``) both reach that
device. So ``cli_folders`` names constants of the code only: the service PATH,
then the installer folders. It never names the live PATH of this process or a
folder from the home folder or the environment. The jacked service searches
each folder that it names, and each folder that ``cli_fix`` names is one of
them, on each OS. On macOS a link to the app binary does not work
(tailscale/tailscale#11510), so the fix there is the app's CLI integration or
a shell script.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

from jacked import findbin
from jacked.service import tailscale_cli
from jacked.service.environment import _SAFE_PATHS

# An absolute POSIX folder in the fix text, for example /usr/local/bin.
_FOLDER = re.compile(r"(?<![\w.~])/[\w.-]+(?:/[\w.-]+)*")


def _on(monkeypatch, platform, path_entries, home="/home/owner"):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("PATH", os.pathsep.join(path_entries))


def _service_path(platform):
    return _SAFE_PATHS.get(platform, _SAFE_PATHS["linux"]).split(";" if platform == "win32" else ":")


def _searched_folders():
    """The folders of ``tailscale_program``, in its order: the live PATH, then the
    installer folders. ``_walk`` below proves this list against the locator."""
    dirname = ntpath.dirname if tailscale_cli.sys.platform == "win32" else posixpath.dirname
    folders = [entry for entry in os.environ.get("PATH", os.defpath).split(os.pathsep) if entry]
    folders += [dirname(path) for path in tailscale_cli._tailscale_install_paths()]
    return list(dict.fromkeys(folders))


@pytest.mark.parametrize(
    ("platform", "installer_folders"),
    [
        ("darwin", ["/Applications/Tailscale.app/Contents/MacOS"]),
        ("linux", ["/snap/bin", "/run/current-system/sw/bin", "/nix/var/nix/profiles/default/bin", "/home/linuxbrew/.linuxbrew/bin"]),
        ("freebsd14", ["/snap/bin", "/run/current-system/sw/bin", "/nix/var/nix/profiles/default/bin", "/home/linuxbrew/.linuxbrew/bin"]),
        ("win32", [r"C:\Program Files\Tailscale"]),
    ],
)
def test_the_named_folders_are_the_service_path_then_the_installer_folders(monkeypatch, platform, installer_folders):
    """Constants only, whatever PATH, HOME, USERPROFILE and ProgramFiles hold."""
    _on(monkeypatch, platform, ["/opt/private/bin", "/home/owner/.grok/bin"])
    monkeypatch.setenv("ProgramFiles", r"D:\Apps")
    monkeypatch.setenv("USERPROFILE", r"C:\Users\owner")

    assert tailscale_cli.cli_folders() == _service_path(platform) + installer_folders


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
def test_under_the_service_path_each_named_folder_is_searched(monkeypatch, platform):
    """The jacked service searches each named folder, in the same order. The
    one searched folder that no text names is the app folder in the home folder."""
    _on(monkeypatch, platform, _service_path(platform))

    searched = _searched_folders()

    assert [folder for folder in searched if not folder.startswith("/home/owner/")] == tailscale_cli.cli_folders()
    assert [folder for folder in searched if folder.startswith("/home/owner/")] == (
        ["/home/owner/Applications/Tailscale.app/Contents/MacOS"] if platform == "darwin" else []
    )


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
@pytest.mark.parametrize("path_kind", ["service PATH", "a shell PATH with no /usr/local/bin"])
def test_each_folder_that_the_fix_names_is_a_named_folder_that_the_service_searches(monkeypatch, platform, path_kind):
    """L-7: on each OS. The fix is the same for each PATH: it names no folder of the live PATH."""
    _on(monkeypatch, platform, _service_path(platform))
    service_searched = _searched_folders()
    if path_kind != "service PATH":
        _on(monkeypatch, platform, ["/opt/x/bin", "/usr/bin"])

    fix = tailscale_cli.cli_fix()
    named = [folder.rstrip(".") for folder in _FOLDER.findall(fix)]  # a sentence can end on a folder

    assert named, fix
    assert set(named) <= set(tailscale_cli.cli_folders()) & set(service_searched), (named, fix)
    assert "/opt/x/bin" not in fix


def test_the_darwin_fix_works_for_the_app(monkeypatch):
    """M-1: a link to the app binary aborts (tailscale/tailscale#11510)."""
    _on(monkeypatch, "darwin", _service_path("darwin"))

    fix = tailscale_cli.cli_fix()

    assert "a link to it" not in fix
    assert "Settings" in fix and "CLI integration" in fix and "Install Now" in fix
    assert "shell script" in fix
    assert "Do not use a link to the app binary" in fix


def test_with_no_usr_local_bin_the_darwin_fix_names_another_given_folder(monkeypatch):
    _on(monkeypatch, "darwin", ["/usr/bin"])

    fix = tailscale_cli.cli_fix(["/opt/x/bin", "/usr/bin"])

    assert "Install Now" not in fix  # the app puts its launcher in /usr/local/bin only
    assert "shell script named tailscale in /opt/x/bin" in fix


def test_the_darwin_fix_never_names_a_protected_folder_or_the_app(monkeypatch):
    """System Integrity Protection: no script can go in /usr/bin or /bin. The
    app folder is no place for a script either."""
    _on(monkeypatch, "darwin", ["/usr/bin"])

    fix = tailscale_cli.cli_fix(["/usr/bin", "/bin", "/Applications/Tailscale.app/Contents/MacOS"])

    assert not _FOLDER.findall(fix), fix
    assert "add a folder that you can write to the PATH of jacked" in fix


def test_the_fix_never_names_the_live_path(monkeypatch):
    """Round 4, addition 1: not a home folder, not another folder of this process."""
    _on(monkeypatch, "darwin", ["/home/owner/bin", "/opt/private/bin"])

    fix = tailscale_cli.cli_fix()

    assert "/home/owner" not in fix and "~/" not in fix and "/opt/private/bin" not in fix


def test_with_no_usable_folder_the_linux_fix_names_none(monkeypatch):
    _on(monkeypatch, "linux", ["/usr/bin"])

    fix = tailscale_cli.cli_fix(["relative/bin", "/snap/bin"])

    assert not _FOLDER.findall(fix), fix  # never an installer folder such as /snap/bin
    assert "add a folder to the PATH of jacked" in fix


@pytest.mark.parametrize("platform", ["linux", "freebsd14"])
def test_a_link_works_on_linux_and_bsd(monkeypatch, platform):
    _on(monkeypatch, platform, ["/opt/x/bin"])

    assert tailscale_cli.cli_fix() == "put the tailscale CLI, or a link to it, in /usr/local/bin"


def test_the_windows_fix_names_the_install_folder_that_jacked_searches(monkeypatch):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("ProgramFiles", r"D:\Apps")

    assert tailscale_cli.cli_fix() == "reinstall Tailscale, so that its CLI is in Program Files"
    assert tailscale_cli.cli_folders()[-1] == r"C:\Program Files\Tailscale"
    assert r"D:\Apps" not in " ".join(tailscale_cli.cli_folders())


def test_the_fix_reads_the_folders_it_is_given(monkeypatch):
    _on(monkeypatch, "linux", ["/usr/bin"])

    assert tailscale_cli.cli_fix(["/opt/y/bin"]) == "put the tailscale CLI, or a link to it, in /opt/y/bin"


# --- The locator searches each folder of _searched_folders ------------------------


def _walk(monkeypatch):
    name = "tailscale.exe" if sys.platform == "win32" else "tailscale"
    installed = {os.path.dirname(path): path for path in tailscale_cli._tailscale_install_paths()}
    for folder in _searched_folders():
        shown = folder
        target = installed.get(folder) or os.path.join(folder, name)

        def which(command, target=target):
            hits = [os.path.join(entry, name) for entry in os.environ["PATH"].split(os.pathsep) if entry]
            return target if target in hits else None

        with monkeypatch.context() as patch:
            patch.setattr(findbin.shutil, "which", which)
            patch.setattr(findbin, "trusted_path_refusal", lambda path: None)
            patch.setattr(os.path, "isfile", lambda path, target=target: path == target)
            found = tailscale_cli.tailscale_program()
        assert found == target, shown


@pytest.mark.parametrize("path_kind", ["service PATH", "another PATH"])
def test_a_cli_in_each_named_folder_is_found_by_the_locator(monkeypatch, tmp_path, path_kind):
    """On this host: a CLI in each folder of _searched_folders is found, so that list is the search order."""
    monkeypatch.setenv("HOME", str(tmp_path))
    if path_kind == "service PATH":
        entries = _service_path(sys.platform)
    else:
        entries = [str(tmp_path / "bin"), os.path.join(os.sep, "opt", "x", "bin")]
    monkeypatch.setenv("PATH", os.pathsep.join(entries))

    _walk(monkeypatch)


def test_the_app_in_the_home_folder_is_found_on_darwin(monkeypatch):
    """R4-a: ~/Applications/Tailscale.app is a sign, so it is a searched path too."""
    _on(monkeypatch, "darwin", ["/usr/bin"])
    target = "/home/owner/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    monkeypatch.setattr(findbin.shutil, "which", lambda command: None)
    monkeypatch.setattr(findbin, "trusted_path_refusal", lambda path: None)
    monkeypatch.setattr(findbin, "find_bin", lambda command: None)
    monkeypatch.setattr(os.path, "isfile", lambda path: path == target)

    assert tailscale_cli.tailscale_program() == target


def test_a_refused_app_in_the_home_folder_is_not_used(monkeypatch):
    _on(monkeypatch, "darwin", ["/usr/bin"])
    target = "/home/owner/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    monkeypatch.setattr(findbin.shutil, "which", lambda command: None)
    monkeypatch.setattr(findbin, "trusted_path_refusal", lambda path: "another user can write the folder")
    monkeypatch.setattr(findbin, "find_bin", lambda command: None)
    monkeypatch.setattr(os.path, "isfile", lambda path: path == target)

    assert tailscale_cli.tailscale_program() is None


def test_the_cli_runs_as_a_cli_with_no_terminal(monkeypatch):
    """The macOS app binary is also the CLI. With no terminal variables (a
    service), it can start as the app: TAILSCALE_BE_CLI=1 makes it a CLI
    (Tailscale CLI docs, macOS tab). Other CLIs ignore the variable."""
    monkeypatch.setattr(tailscale_cli, "tailscale_program", lambda: "/usr/local/bin/tailscale")
    monkeypatch.setenv("PATH", "/usr/bin")
    with mock.patch("jacked.service.tailscale_cli.subprocess.run") as run:
        tailscale_cli.run_tailscale(["serve", "status", "--json"], 3)

    assert run.call_count == 1
    env = run.call_args.kwargs["env"]  # compare single keys only: never print the whole env
    assert env.get("TAILSCALE_BE_CLI") == "1"
    assert env.get("PATH") == "/usr/bin"
