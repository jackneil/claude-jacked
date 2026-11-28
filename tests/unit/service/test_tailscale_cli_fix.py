"""What the card and the log tell the owner when jacked finds no tailscale CLI.

Rulings R4-a and R4-f of Task 7b fix round 4: ``cli_folders`` names the
folders that THIS process searches (its live PATH, then the installer
folders), in the order of ``tailscale_program``. Each folder that ``cli_fix``
names is one of them, on each OS. On macOS a link to the app binary does
not work (tailscale/tailscale#11510), so the fix there is the app's CLI
integration or a shell script.
"""

from __future__ import annotations

import os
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


def test_the_folders_are_the_live_path_then_the_installer_folders(monkeypatch):
    _on(monkeypatch, "linux", ["/opt/x/bin", "", "/usr/bin", "/home/owner/.local/bin"])

    assert tailscale_cli.cli_folders() == [
        "/opt/x/bin", "/usr/bin", "~/.local/bin", "/snap/bin", "/run/current-system/sw/bin",
        "/nix/var/nix/profiles/default/bin", "/home/linuxbrew/.linuxbrew/bin",
    ]


def test_the_darwin_folders_name_the_app_in_applications_and_in_the_home_folder(monkeypatch):
    _on(monkeypatch, "darwin", _service_path("darwin"))

    folders = tailscale_cli.cli_folders()

    assert folders[-2:] == ["/Applications/Tailscale.app/Contents/MacOS", "~/Applications/Tailscale.app/Contents/MacOS"]
    assert not [folder for folder in folders if "/home/owner" in folder]


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
@pytest.mark.parametrize("path_kind", ["service PATH", "a shell PATH with no /usr/local/bin"])
def test_each_folder_that_the_fix_names_is_a_folder_that_jacked_searches(monkeypatch, platform, path_kind):
    """L-7: on each OS, with the service PATH and with another PATH."""
    entries = _service_path(platform) if path_kind == "service PATH" else ["/opt/x/bin", "/usr/bin"]
    _on(monkeypatch, platform, entries)

    fix = tailscale_cli.cli_fix()
    named = [folder.rstrip(".") for folder in _FOLDER.findall(fix)]  # a sentence can end on a folder

    assert named, fix
    assert set(named) <= set(tailscale_cli.cli_folders()), (named, fix)


def test_the_darwin_fix_works_for_the_app(monkeypatch):
    """M-1: a link to the app binary aborts (tailscale/tailscale#11510)."""
    _on(monkeypatch, "darwin", _service_path("darwin"))

    fix = tailscale_cli.cli_fix()

    assert "a link to it" not in fix
    assert "Settings" in fix and "CLI integration" in fix and "Install Now" in fix
    assert "shell script" in fix
    assert "Do not use a link to the app binary" in fix


def test_with_no_usr_local_bin_the_darwin_fix_names_a_searched_folder(monkeypatch):
    _on(monkeypatch, "darwin", ["/opt/x/bin", "/usr/bin"])

    fix = tailscale_cli.cli_fix()

    assert "Install Now" not in fix  # the app puts its launcher in /usr/local/bin only
    assert "shell script named tailscale in /opt/x/bin" in fix


def test_the_darwin_fix_never_names_a_protected_folder_or_the_app(monkeypatch):
    """System Integrity Protection: no script can go in /usr/bin or /bin. The
    app folder is no place for a script either."""
    _on(monkeypatch, "darwin", ["/usr/bin", "/bin"])

    fix = tailscale_cli.cli_fix()

    assert not _FOLDER.findall(fix), fix
    assert "add a folder that you can write to the PATH of jacked" in fix


def test_a_home_folder_on_the_path_is_named_in_its_short_form(monkeypatch):
    _on(monkeypatch, "darwin", ["/home/owner/bin", "/usr/bin"])

    fix = tailscale_cli.cli_fix()

    assert "shell script named tailscale in ~/bin" in fix
    assert "/home/owner" not in fix


def test_with_no_usable_folder_the_linux_fix_names_none(monkeypatch):
    _on(monkeypatch, "linux", ["relative/bin"])

    fix = tailscale_cli.cli_fix()

    assert not _FOLDER.findall(fix), fix  # never an installer folder such as /snap/bin
    assert "add a folder to the PATH of jacked" in fix


@pytest.mark.parametrize("platform", ["linux", "freebsd14"])
def test_a_link_works_on_linux_and_bsd(monkeypatch, platform):
    _on(monkeypatch, platform, _service_path(platform))

    assert tailscale_cli.cli_fix() == "put the tailscale CLI, or a link to it, in /usr/local/bin"


def test_the_windows_fix_names_the_install_folder_that_jacked_searches(monkeypatch):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.delenv("ProgramFiles", raising=False)

    assert tailscale_cli.cli_fix() == "reinstall Tailscale, so that its CLI is in Program Files"
    assert r"C:\Program Files\Tailscale" in tailscale_cli.cli_folders()


def test_the_fix_reads_the_folders_it_is_given(monkeypatch):
    """The card takes the fix from the folders of the check (R4-h), with no new lookup."""
    _on(monkeypatch, "linux", ["/usr/bin"])

    assert tailscale_cli.cli_fix(["/opt/y/bin"]) == "put the tailscale CLI, or a link to it, in /opt/y/bin"


# --- The locator searches each folder that the card names ---------------------------


# --- The card names constants of the code only (round 4, addition 1) ------------
#
# Under a raw TCP forward jacked cannot tell a local viewer from a relayed
# tailnet device, so the card never gets the live PATH of this process or a
# value from the environment: only the service PATH, the installer folders and
# sign paths that are constants of the code. The log keeps the live folders.


@pytest.mark.parametrize(
    ("platform", "installer_folders"),
    [
        ("darwin", ["/Applications/Tailscale.app/Contents/MacOS", "~/Applications/Tailscale.app/Contents/MacOS"]),
        ("linux", ["/snap/bin", "/run/current-system/sw/bin", "/nix/var/nix/profiles/default/bin", "/home/linuxbrew/.linuxbrew/bin"]),
        ("freebsd14", ["/snap/bin", "/run/current-system/sw/bin", "/nix/var/nix/profiles/default/bin", "/home/linuxbrew/.linuxbrew/bin"]),
        ("win32", [r"C:\Program Files\Tailscale"]),
    ],
)
def test_the_card_folders_are_the_service_path_then_the_installer_folders(monkeypatch, platform, installer_folders):
    _on(monkeypatch, platform, ["/opt/private/bin", "/home/owner/.grok/bin"])
    monkeypatch.setenv("ProgramFiles", r"D:\Apps")
    monkeypatch.setenv("USERPROFILE", r"C:\Users\owner")

    assert tailscale_cli.card_cli_folders() == _service_path(platform) + installer_folders


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
def test_under_the_service_path_the_card_folders_are_the_searched_folders(monkeypatch, platform):
    """The card names the folders of the jacked service: with the service PATH,
    they are the folders that the locator searches."""
    _on(monkeypatch, platform, _service_path(platform))

    assert tailscale_cli.card_cli_folders() == tailscale_cli.cli_folders()


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
def test_each_folder_that_the_card_fix_names_is_a_card_folder(monkeypatch, platform):
    _on(monkeypatch, platform, ["/opt/private/bin", "/home/owner/bin"])

    folders = tailscale_cli.card_cli_folders()
    named = [folder.rstrip(".") for folder in _FOLDER.findall(tailscale_cli.cli_fix(folders))]

    assert named and set(named) <= set(folders), (named, folders)
    assert "/opt/private/bin" not in tailscale_cli.cli_fix(folders)


def test_a_sign_path_from_the_environment_shows_its_kind_only():
    found = tailscale_cli.Sign("installer path", r"D:\Apps\Tailscale\tailscale.exe", fixed=False)
    unchecked = tailscale_cli.Sign("install folder", r"D:\Apps\Tailscale", "PermissionError", fixed=False)
    constant = tailscale_cli.Sign("LocalAPI socket", "/run/tailscale/tailscaled.sock")

    assert found.card() == "installer path (the jacked log shows its path)"
    assert unchecked.card() == "install folder (the jacked log shows its path) (PermissionError)"
    assert constant.card() == str(constant) == "LocalAPI socket /run/tailscale/tailscaled.sock"


def _walk(monkeypatch):
    name = "tailscale.exe" if sys.platform == "win32" else "tailscale"
    home = os.environ.get("HOME", "")
    installed = {os.path.dirname(path): path for path in tailscale_cli._tailscale_install_paths()}
    for shown in tailscale_cli.cli_folders():
        folder = home + shown[1:] if shown.startswith("~") else shown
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
    """Walk the card on this host: a CLI in each folder that the card names is found."""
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
