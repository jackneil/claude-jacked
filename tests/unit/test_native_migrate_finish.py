"""The end of ``jacked upgrade --to-native``: the service and the uv-copy hint (#427).

Seen on a Windows box where Task Scheduler refuses: the native install stopped
the uv-run service and started nothing, the migration still printed "Native
installation complete.", and it told the user to uninstall the uv copy that
the autostart task still launches.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jacked.native_update import cli_ops

CLI = Path("C:/Users/u/AppData/Local/Jacked/bin/jacked.exe")


def _run_with(returncode=0, raises=None):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if raises is not None:
            raise raises
        return SimpleNamespace(returncode=returncode)

    return fake_run, calls


def _finish(capsys, *, run, drift=None):
    with patch.object(cli_ops.subprocess, "run", run), patch.object(
        cli_ops, "_autostart_drift", return_value=drift
    ):
        code = cli_ops.finish_migration(CLI)
    # Rich wraps at the console width; compare the words, not the line breaks.
    return code, " ".join(capsys.readouterr().out.split())


def test_restarts_the_service_through_the_native_cli_from_home(capsys):
    run, calls = _run_with(0)

    code, out = _finish(capsys, run=run)

    assert code == 0
    argv, kwargs = calls[0]
    assert argv == [str(CLI), "service", "restart"]
    assert kwargs["cwd"] == str(Path.home())
    assert "uv tool uninstall claude-jacked" in out


def test_a_failed_restart_fails_the_migration_and_never_says_complete(capsys):
    for run in (_run_with(1)[0], _run_with(raises=subprocess.TimeoutExpired("x", 1))[0]):
        code, out = _finish(capsys, run=run)

        assert code == 1
        assert "complete" not in out.lower()
        assert "service restart" in out
        assert "uv tool uninstall" not in out


def test_autostart_that_still_starts_the_old_install_keeps_the_uv_copy(capsys):
    code, out = _finish(
        capsys, run=_run_with(0)[0], drift="the running service is under a manual supervisor"
    )

    assert code == 0
    assert "Keep the uv copy" in out
    assert "manual supervisor" in out
    assert "service install" in out
    assert "You can remove the old uv copy" not in out


def test_a_probe_that_fails_reads_as_drift():
    with patch(
        "jacked.service.supervision_drift.supervision_drift", side_effect=RuntimeError("boom")
    ):
        assert cli_ops._autostart_drift() == "autostart could not be checked"
