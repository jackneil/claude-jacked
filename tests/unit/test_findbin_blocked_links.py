"""find_bin reaches a CLI behind a folder link that Windows refuses to follow.

Codex installs itself behind two junctions. A process with Windows'
redirection guard (an installer's child) gets WinError 448 on both, so
find_bin called an installed Codex "not installed".

The guard cannot be turned off again and every child inherits it, so a test
turns it on only in a process of its own, never in the pytest worker.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from jacked import findbin, winlinks
from jacked.winlinks import follow_links

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows thing")

GUARDED_LOOKUP = """
import ctypes, json, os, sys
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.SetProcessMitigationPolicy.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
on = ctypes.c_uint32(1)
armed = bool(k.SetProcessMitigationPolicy(16, ctypes.byref(on), 4))
try:
    os.stat(sys.argv[1])
    blocked = False
except OSError as exc:
    blocked = exc.winerror == 448
from jacked.findbin import find_bin
print(json.dumps({"armed": armed, "blocked": blocked, "found": find_bin("codex"), "absent": find_bin("no-such-cli")}))
"""


def _codex_install(tmp_path: Path) -> tuple[Path, Path]:
    """Codex's own layout: ``bin`` -> ``current\\bin``, ``current`` -> the release."""
    import _winapi

    release = tmp_path / "standalone" / "releases" / "1.2.3"
    (release / "bin").mkdir(parents=True)
    exe = release / "bin" / "codex.exe"
    exe.write_text("fake")
    _winapi.CreateJunction(str(release), str(tmp_path / "standalone" / "current"))
    link = tmp_path / "Local" / "Programs" / "OpenAI" / "Codex" / "bin"
    link.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(tmp_path / "standalone" / "current" / "bin"), str(link))
    return link, exe


@windows_only
@pytest.mark.parametrize("on_path", [True, False], ids=["on-path", "vendor-folder"])
def test_a_guarded_process_finds_codex_behind_its_junctions(tmp_path, on_path):
    link, exe = _codex_install(tmp_path)
    env = {
        **os.environ,
        "PATH": os.pathsep.join([str(link)] if on_path else [r"C:\Windows\System32"]),
        "LOCALAPPDATA": str(tmp_path / ("elsewhere" if on_path else "Local")),
        "APPDATA": str(tmp_path / "Roaming"),
        "USERPROFILE": str(tmp_path / "home"),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }
    for name in ("UV_TOOL_BIN_DIR", "XDG_BIN_HOME"):
        env.pop(name, None)
    done = subprocess.run(
        [sys.executable, "-c", GUARDED_LOOKUP, str(link / "codex.exe")],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60, check=True,
    )
    got = json.loads(done.stdout.splitlines()[-1])
    if not got["blocked"]:
        pytest.skip("this account's junctions are trusted (an administrator made them)")
    assert os.path.samefile(got["found"], exe)
    assert got["absent"] is None


@windows_only
@pytest.mark.parametrize("elevated", [False, True])
def test_find_bin_follows_a_blocked_folder_only_without_elevation(tmp_path, monkeypatch, caplog, elevated):
    """Runs on a hosted runner too, where the guard trusts the runner's own junctions."""
    link, exe = _codex_install(tmp_path)
    monkeypatch.setenv("PATH", str(link))
    monkeypatch.setattr(findbin, "find_on_path", lambda name: None)
    monkeypatch.setattr(findbin, "fallback_candidates", lambda name, home=None: [])
    monkeypatch.setattr(winlinks, "is_blocked", lambda path: os.path.normcase(path) == os.path.normcase(link))
    monkeypatch.setattr(winlinks, "_is_elevated", lambda: elevated)
    monkeypatch.setattr(winlinks, "_logged", set())
    with caplog.at_level("INFO", logger="jacked.winlinks"):
        found = [findbin.find_bin("codex", home=str(tmp_path)) for _ in range(2)]
        if elevated:
            assert found == [None, None]
        else:
            assert os.path.samefile(found[0], exe) and found[0] == found[1]
    assert len(caplog.records) == 1  # each usage read looks Codex up
    assert str(tmp_path) not in caplog.text


@windows_only
def test_follow_links_reads_each_junction_and_stops_at_a_dead_one(tmp_path):
    link, exe = _codex_install(tmp_path)
    assert os.path.normcase(follow_links(str(link))) == os.path.normcase(str(exe.parent.resolve()))
    exe.unlink()
    exe.parent.rmdir()
    assert follow_links(str(link)) is None


@windows_only
def test_follow_links_gives_up_on_a_loop(tmp_path):
    import _winapi

    a, b = tmp_path / "a", tmp_path / "b"
    b.mkdir()
    _winapi.CreateJunction(str(b), str(a))
    b.rmdir()
    _winapi.CreateJunction(str(a), str(b))
    assert follow_links(str(a)) is None
