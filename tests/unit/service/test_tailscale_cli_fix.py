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
  launcher, a script or a link. Each sentence names only the category of
  the refusal that jacked read (PR2-A rule 6). Truth table T-A
  (``test_tailscale_cli_trust.py``) proves the trust check itself.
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
from jacked.service import tailscale_cli, tailscale_locate
from jacked.service.environment import _SAFE_PATHS
from jacked.service.tailscale_locate import Located
from jacked.service.tailscale_paths import CHANGEABLE, MISSING, SCRIPT

# Each set of refusal categories that the card and the log can name (PR2-A rule 6).
_REFUSALS = [(), (CHANGEABLE,), (MISSING,), (SCRIPT,), (CHANGEABLE, MISSING), (CHANGEABLE, MISSING, SCRIPT)]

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

    for refused in _REFUSALS:
        fix = tailscale_cli.cli_fix(refused=refused)
        # The folders that the fix names: a folder, or the folder of the file
        # /usr/local/bin/tailscale. The app binary and /bin/sh of the script are no folder for the CLI.
        paths = [path.rstrip(".") for path in _FOLDER.findall(fix) if ".app/" not in path and path != "/bin/sh"]
        named = [posixpath.dirname(path) if path.endswith("/tailscale") else path for path in paths]
        # "Put the Tailscale app in /Applications": the folder of the app binary, which jacked searches.
        named = [posixpath.dirname("/Applications/" + tailscale_cli._MAC_APP_BINARY) if path == "/Applications" else path
                 for path in named]

        if not refused:
            assert named, fix  # R6-7: the fix that is not a reinstall names a folder that jacked searches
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


@pytest.mark.parametrize("refused", _REFUSALS[1:])
@pytest.mark.parametrize("platform", ["darwin", "linux", "freebsd14"])
def test_a_refused_cli_gets_a_reinstall_fix_and_never_a_launcher(monkeypatch, platform, refused):
    """R5-b (F2, DARWIN-FIX-TRUST): a launcher, a script or a link would run
    the file that the trust check refused. PR2-A rule 6: each sentence names
    a category that jacked read, and never another one."""
    _on(monkeypatch, platform, _service_path(platform))

    fix = tailscale_cli.cli_fix(refused=refused)

    assert fix.startswith("reinstall Tailscale"), fix
    for word in ("link", "shell script", "Add Now", "Install", "chmod"):
        assert word not in fix, word
    assert ("another user can change" in fix) == (CHANGEABLE in refused), fix
    assert ("not there or cannot be read" in fix) == (MISSING in refused), fix
    assert ("launcher script" in fix) == (SCRIPT in refused), fix
    assert ("from a trusted source" in fix) == (CHANGEABLE in refused or SCRIPT in refused), fix
    if CHANGEABLE in refused or SCRIPT in refused:
        assert "root" in fix


def test_a_cli_file_that_jacked_cannot_read_is_refused_and_named_as_not_read(monkeypatch, tmp_path):
    """The real trust check passes, then the open fails: refused (fail closed), and the category says so."""
    folder = tmp_path.resolve() / "bin"
    folder.mkdir()
    hit = folder / "tailscale"
    hit.write_text('#!/bin/sh\nexec "/Applications/Tailscale.app/Contents/MacOS/Tailscale" "$@"\n', encoding="utf-8")
    hit.chmod(0o755)
    real_open = open

    def no_read(path, *args, **kwargs):
        if str(path) == str(hit):
            raise PermissionError(13, "Permission denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", no_read)

    real, reason = tailscale_locate.check(str(hit))

    assert real is None
    assert reason == "jacked could not read the CLI file (PermissionError)"
    assert tailscale_locate.category(reason) == MISSING


# --- The locator searches each folder of _searched_folders ------------------------


def _walk(monkeypatch):
    name = "tailscale.exe" if sys.platform == "win32" else "tailscale"
    installed = {os.path.dirname(path): path for path in tailscale_cli._tailscale_install_paths()}
    for folder in _searched_folders():
        shown = folder
        target = installed.get(folder) or os.path.join(folder, name)

        def which(command, path=None, target=target):
            entries = (path or os.environ["PATH"]).split(os.pathsep)
            return target if target in [os.path.join(entry, name) for entry in entries if entry] else None

        with monkeypatch.context() as patch:
            patch.setattr(findbin.shutil, "which", which)
            patch.setattr(tailscale_locate, "check", lambda path: (path, None))
            patch.setattr(os.path, "isfile", lambda path, target=target: path == target)
            patch.setattr(os.path, "lexists", lambda path, target=target: path == target)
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
    monkeypatch.setattr(findbin, "path_hits", lambda command: [])
    monkeypatch.setattr(tailscale_locate, "check", lambda path: (path, None))
    monkeypatch.setattr(findbin, "fallback_candidates", lambda command: [])
    monkeypatch.setattr(os.path, "lexists", lambda path: path == target)

    assert tailscale_cli.tailscale_program() == target


def test_a_refused_app_in_the_home_folder_is_not_used(monkeypatch):
    _on(monkeypatch, "darwin", ["/usr/bin"])
    target = "/home/owner/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    monkeypatch.setattr(findbin, "path_hits", lambda command: [])
    monkeypatch.setattr(tailscale_locate, "check", lambda path: (None, "a directory is world-writable"))
    monkeypatch.setattr(findbin, "fallback_candidates", lambda command: [])
    monkeypatch.setattr(os.path, "lexists", lambda path: path == target)

    assert tailscale_cli.tailscale_program() is None
    assert tailscale_cli.locate_cli().refused == (("installer", target, CHANGEABLE),)


def test_the_cli_runs_as_a_cli_with_no_terminal(monkeypatch):
    """The macOS app binary is also the CLI. With no terminal variables (a
    service), it can start as the app: TAILSCALE_BE_CLI=1 makes it a CLI
    (Tailscale CLI docs, macOS tab). Other CLIs ignore the variable."""
    monkeypatch.setattr(tailscale_cli, "locate_cli", lambda: Located("/usr/local/bin/tailscale", "/usr/local/bin/tailscale"))
    monkeypatch.setenv("PATH", "/usr/bin")
    with mock.patch("jacked.service.tailscale_cli.run_tree") as run:
        tailscale_cli.run_tailscale(["serve", "status", "--json"], 3)

    assert run.call_count == 1
    env = run.call_args.kwargs["env"]
    # Compare single keys only, each bound to a name first: an assert of
    # env.get(...) prints the whole env when it fails (L11).
    be_cli, ts_be_cli, path = env.get("TAILSCALE_BE_CLI"), env.get("TS_BE_CLI"), env.get("PATH")
    assert be_cli == "1"
    # The multicall tailscaled of Nix runs the CLI only for argv[0] "tailscale" or TS_BE_CLI.
    # Its wrapper passes "$0", which is the checked real path (.../tailscaled), so jacked sets TS_BE_CLI.
    assert ts_be_cli == "1"
    assert path == "/usr/bin"


# --- PR2-F (R6-8): the README paragraph of the lock --------------------------------

_INSTRUCTION_CHAIN = re.compile(r"(,|\band|\bthen)\s+(select|find|open|type|put|write|make|use)\b", re.I)


def _readme_lock_paragraph() -> str:
    readme = Path(__file__).resolve().parents[3] / "README.md"
    (paragraph,) = [line for line in readme.read_text(encoding="utf-8").splitlines()
                    if line.startswith("**The raw TCP forward lock.**")]
    return paragraph


def test_the_readme_lock_paragraph_has_one_instruction_per_sentence():
    """ASD-STE100, as the darwin fix test: no sentence chains a second instruction.
    A sentence may start with "Then": only a chain after the first word counts."""
    sentences = [s for s in re.split(r"(?<=[.:])\s+", _readme_lock_paragraph()) if s]

    assert len(sentences) >= 20
    for sentence in sentences:
        assert not _INSTRUCTION_CHAIN.search(sentence.split(" ", 1)[-1]), sentence


def test_the_readme_names_each_label_of_the_app_as_the_card_does():
    paragraph = _readme_lock_paragraph()

    for label in tailscale_cli.MAC_CLI_LABELS.values():
        assert f'"{label}"' in paragraph, label
    assert '"Settings…" in the Tailscale menu' in paragraph


def test_the_darwin_fix_steps_hold_the_exact_lines_apart_from_the_text(monkeypatch):
    """Review V8: the card shows each exact line of the script and chmod
    apart from the text, so a copied line has no sentence period. The log
    text puts each line in backticks."""
    from jacked.service import tailscale_mac_fix

    _on(monkeypatch, "darwin", _service_path("darwin"))
    steps = tailscale_cli.cli_fix_steps()

    lines = [line for step in steps for line in step.get("lines", [])]
    assert lines == ["#!/bin/sh", 'exec "/Applications/Tailscale.app/Contents/MacOS/Tailscale" "$@"',
                     "chmod +x /usr/local/bin/tailscale"]
    for step in steps:
        assert len(re.findall(r"[.?!:](?=\s|$)", step["text"])) <= 6, step
        assert not any(line in step["text"] for line in lines), step
    assert "`#!/bin/sh` and `exec \"/Applications/Tailscale.app/Contents/MacOS/Tailscale\" \"$@\"`." in tailscale_cli.cli_fix()
    assert tailscale_cli.cli_fix() == tailscale_mac_fix.mac_fix_text()


@pytest.mark.parametrize(("platform", "refused"), [("linux", ()), ("win32", ()), ("darwin", ("changeable",))])
def test_only_the_darwin_fix_with_no_refusal_has_steps(monkeypatch, platform, refused):
    _on(monkeypatch, platform, _service_path(platform))
    assert tailscale_cli.cli_fix_steps(refused=refused) is None
