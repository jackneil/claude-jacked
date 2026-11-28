"""What the card and the log tell the owner when jacked runs no tailscale CLI.

Rulings R4-a and R4-f of Task 7b fix round 4 and its addition 1, and rulings
R5-a, R5-b and R5-i of round 5:

- ``cli_folders`` names constants of the code only: the service PATH, then
  the installer folders. The jacked service searches each one.
- ``cli_fix`` names /usr/local/bin, which is in the service PATH of each
  POSIX key. On macOS a link to the app binary does not work
  (tailscale/tailscale#11510), so the fix is the CLI integration of the
  app, in the words of the strings of the installed app, or a shell script.
- A CLI that the trust check refuses gets a reinstall fix, never a
  launcher, a script or a link. ``tailscale_program`` checks the real path
  of a PATH hit, and the app binary that a launcher script runs.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
from pathlib import Path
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


def test_the_service_path_of_each_posix_key_has_usr_local_bin():
    """R5-i: the fix names /usr/local/bin, so the jacked service searches it on each POSIX OS."""
    for key in ("darwin", "linux"):
        assert "/usr/local/bin" in _SAFE_PATHS[key].split(":"), key


@pytest.mark.parametrize("platform", ["linux", "darwin", "freebsd14"])
@pytest.mark.parametrize("path_kind", ["service PATH", "a shell PATH with no /usr/local/bin"])
def test_each_folder_that_the_fix_names_is_a_named_folder_that_the_service_searches(monkeypatch, platform, path_kind):
    """L-7: on each OS. The fix is the same for each PATH: it names no folder of the live PATH."""
    _on(monkeypatch, platform, _service_path(platform))
    service_searched = _searched_folders()
    if path_kind != "service PATH":
        _on(monkeypatch, platform, ["/opt/x/bin", "/usr/bin"])

    for refused in (False, True):
        fix = tailscale_cli.cli_fix(refused=refused)
        # The folders that the fix names: a folder, or the folder of the file
        # /usr/local/bin/tailscale. The app binary and /bin/sh of the script are no folder for the CLI.
        paths = [path.rstrip(".") for path in _FOLDER.findall(fix) if ".app/" not in path and path != "/bin/sh"]
        named = [posixpath.dirname(path) if path.endswith("/tailscale") else path for path in paths]
        # "Put the Tailscale app in /Applications": the folder of the app binary, which jacked searches.
        named = [posixpath.dirname("/Applications/" + tailscale_cli._MAC_APP_BINARY) if path == "/Applications" else path
                 for path in named]

        assert set(named) <= set(tailscale_cli.cli_folders()) & set(service_searched), (named, fix)
        assert "/opt/x/bin" not in fix and "/home/owner" not in fix and "~/" not in fix


# The labels of the CLI integration, as the strings of the installed app give
# them (R5-a). The host test below proves them against the app on this Mac.
_MAC_LABELS = {
    "macMenuSettingsWindowedTitle": "Settings…",
    "mac_tailscaleCLITitle": "CLI integration:",
    "addToPathHeader": "Add “tailscale” Command to PATH",
    "cliAddNow": "Add Now",
}


def test_the_darwin_fix_uses_the_labels_of_the_app(monkeypatch):
    """R5-a (F1, DARWIN-FIX-COPY): the app has no "Install Now" string."""
    _on(monkeypatch, "darwin", _service_path("darwin"))

    fix = tailscale_cli.cli_fix()

    assert tailscale_cli.MAC_CLI_LABELS == _MAC_LABELS
    for label in _MAC_LABELS.values():
        assert f'"{label}"' in fix, label
    assert "Install Now" not in fix and "Show me how" not in fix
    assert "Standalone" in fix and "administrator password" in fix
    # The script: the two exact lines, and an executable file.
    assert '#!/bin/sh' in fix and 'exec "/Applications/Tailscale.app/Contents/MacOS/Tailscale" "$@"' in fix
    assert "chmod +x /usr/local/bin/tailscale" in fix and "executable" in fix
    assert "Do not use a link to the app binary" in fix
    assert "a link to it" not in fix


def test_the_darwin_fix_first_puts_the_app_in_applications(monkeypatch):
    """Reading 6 of round 5, accepted by the lead. This fix shows only when no
    trusted app is in /Applications or ~/Applications: jacked runs a trusted
    one directly, and a refused one gets the reinstall fix. So the first step
    puts the app there, and the "Add Now" steps and the exec line come after it."""
    _on(monkeypatch, "darwin", _service_path("darwin"))

    fix = tailscale_cli.cli_fix()

    assert fix.startswith("put the Tailscale app in /Applications. ")
    assert fix.index("in /Applications. ") < fix.index('"Add Now"') < fix.index('exec "/Applications/Tailscale.app')
    assert "Install it again if it is there already." in fix


def test_the_darwin_fix_has_one_instruction_per_sentence(monkeypatch):
    """ASD-STE100: an instruction starts its sentence, and no sentence chains a second one."""
    _on(monkeypatch, "darwin", _service_path("darwin"))

    sentences = [s for s in re.split(r"(?<=[.:])\s+(?=[A-Z])", tailscale_cli.cli_fix()) if s]

    assert len(sentences) >= 8
    for sentence in sentences:
        assert not re.search(r"(,|\band|\bthen)\s+(select|find|open|type|put|write|make|use)\b", sentence, re.I), sentence


@pytest.mark.skipif(
    not Path("/Applications/Tailscale.app/Contents/Resources/Base.lproj/Localizable.strings").is_file(),
    reason="the Tailscale app is not on this host",
)
def test_the_darwin_labels_are_the_strings_of_the_installed_app():
    """R5-a: decode the string table of the installed app, and find each label under its key."""
    raw = Path("/Applications/Tailscale.app/Contents/Resources/Base.lproj/Localizable.strings").read_bytes()
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8")
    table = {
        key: value.replace('\\"', '"')
        for key, value in re.findall(r'"((?:[^"\\]|\\.)*)"\s*=\s*"((?:[^"\\]|\\.)*)";', text)
    }

    for key, label in tailscale_cli.MAC_CLI_LABELS.items():
        assert table.get(key) == label, key
    assert not [value for value in table.values() if "Install Now" in value]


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


@pytest.mark.parametrize("platform", ["darwin", "linux", "freebsd14"])
def test_a_refused_cli_gets_a_reinstall_fix_and_never_a_launcher(monkeypatch, platform):
    """R5-b (F2, DARWIN-FIX-TRUST): a launcher, a script or a link would run
    the file that the trust check refused."""
    _on(monkeypatch, platform, _service_path(platform))

    fix = tailscale_cli.cli_fix(refused=True)

    assert fix.startswith("reinstall Tailscale from a trusted source"), fix
    assert "root" in fix
    for word in ("link", "shell script", "Add Now", "Install", "launcher", "chmod"):
        assert word not in fix, word


# --- R5-b: the trust check covers a PATH hit and the app that a launcher runs ----


def _locate(monkeypatch, hit, refuse):
    """``tailscale_program`` with ``hit`` on the PATH, no installer path, and a
    trust check that refuses each path for which ``refuse`` is true."""
    _on(monkeypatch, "darwin", ["/usr/local/bin"])
    monkeypatch.setattr(findbin, "find_on_path", lambda command: hit)
    monkeypatch.setattr(findbin, "find_bin", lambda command: hit)
    monkeypatch.setattr(findbin, "trusted_path_refusal", lambda path: "another user can change it" if refuse(path) else None)
    monkeypatch.setattr(tailscale_cli, "_tailscale_install_paths", lambda: [])
    return tailscale_cli.tailscale_program()


def _launcher(tmp_path, body='#!/bin/sh\nexec "/Applications/Tailscale.app/Contents/MacOS/Tailscale" "$@"\n'):
    script = tmp_path / "tailscale"
    script.write_text(body, encoding="utf-8")
    return str(script)


def test_a_path_hit_that_another_user_can_change_is_not_run(monkeypatch, tmp_path):
    hit = str(tmp_path / "tailscale")
    Path(hit).write_bytes(b"\xcf\xfa\xed\xfe")  # a binary, not a script

    assert _locate(monkeypatch, hit, lambda path: path == os.path.realpath(hit)) is None


@pytest.mark.skipif(sys.platform == "win32", reason="a symlink needs a privilege on Windows")
def test_the_real_path_of_a_linked_path_hit_is_checked(monkeypatch, tmp_path):
    target = tmp_path / "real-tailscale"
    target.write_bytes(b"\xcf\xfa\xed\xfe")
    link = tmp_path / "tailscale"
    link.symlink_to(target)

    assert _locate(monkeypatch, str(link), lambda path: path == os.path.realpath(target)) is None


def test_a_launcher_whose_app_another_user_can_change_is_not_run(monkeypatch, tmp_path):
    hit = _launcher(tmp_path)

    assert _locate(monkeypatch, hit, lambda path: path.endswith("MacOS/Tailscale")) is None


def test_a_trusted_launcher_of_a_trusted_app_runs(monkeypatch, tmp_path):
    hit = _launcher(tmp_path)

    assert _locate(monkeypatch, hit, lambda path: False) == hit


def test_a_launcher_that_jacked_cannot_read_is_not_run(monkeypatch, tmp_path):
    hit = _launcher(tmp_path)
    real_open = open

    def no_read(path, *args, **kwargs):
        if str(path) == os.path.realpath(hit):
            raise PermissionError(13, "Permission denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", no_read)

    assert _locate(monkeypatch, hit, lambda path: False) is None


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
