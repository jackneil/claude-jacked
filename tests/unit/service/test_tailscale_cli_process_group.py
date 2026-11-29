"""A time-out of a tailscale CLI call stops every process that the call started (V10).

The Standalone launcher of the macOS app (``/usr/local/bin/tailscale``) is
``#!/bin/sh`` and one command line with no ``exec``, and the trust check
accepts that shape (``tailscale_locate.standalone_app``). ``/bin/sh`` then
starts the app binary as a child. ``subprocess.run`` stops only its own
child on a time-out, so the app binary lived on with parent 1, one process
for each check while the CLI hung. These tests run a real launcher of that
shape whose child sleeps, and look for that child after the time-out.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from jacked.service import tailscale_cli
from jacked.service.tailscale_locate import Located

posix = pytest.mark.skipif(sys.platform == "win32", reason="a #!/bin/sh launcher and POSIX process groups")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _launcher(tmp_path, child: str):
    """A launcher of the Standalone shape (no exec) whose child runs ``child`` (Python code)."""
    pid_file = tmp_path / "child.pid"
    script = tmp_path / "tailscale"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); {child}"
    script.write_text(f"#!/bin/sh\n{sys.executable!s} -c \"{code}\" \"$@\"\n")
    script.chmod(0o755)
    return script, pid_file


def _child_pid(pid_file, deadline: float = 5.0) -> int:
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        text = pid_file.read_text() if pid_file.exists() else ""
        if text:
            return int(text)
        time.sleep(0.02)
    raise AssertionError("the launcher child never started")


@posix
def test_a_time_out_stops_the_child_that_a_launcher_without_exec_started(tmp_path, monkeypatch):
    script, pid_file = _launcher(tmp_path, "time.sleep(60)")
    monkeypatch.setattr(tailscale_cli, "locate_cli", lambda: Located(str(script), str(script)))
    child = None
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            tailscale_cli.run_tailscale(["serve", "status", "--json"], 1.0)
        child = _child_pid(pid_file)
        end = time.monotonic() + 3.0
        while _alive(child) and time.monotonic() < end:
            time.sleep(0.05)
        assert not _alive(child), "the child of the launcher lived on after the time-out"
    finally:
        if child is not None and _alive(child):
            os.kill(child, 9)  # only the process that this test started


@posix
def test_a_call_that_ends_in_time_gives_the_output_and_the_exit_code(tmp_path, monkeypatch):
    script, _pid_file = _launcher(tmp_path, "import sys; print('{}'); sys.exit(3)")
    monkeypatch.setattr(tailscale_cli, "locate_cli", lambda: Located(str(script), str(script)))
    result = tailscale_cli.run_tailscale(["serve", "status", "--json"], 10.0)
    assert result.returncode == 3
    assert result.stdout.strip() == "{}"
