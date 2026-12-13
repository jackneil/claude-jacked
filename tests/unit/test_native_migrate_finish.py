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

import pytest

from jacked.native_update import cli_ops
from jacked.native_update import migrate_finish as mf
from jacked.service.autostart import AutostartInspection, AutostartState


@pytest.fixture
def native(tmp_path):
    exe = tmp_path / "Jacked" / "bin" / "jacked.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    return [str(exe)]


def _finish(capsys, native_cmd, *, run=None, removable=(True, ""), can_start=True):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if isinstance(run, BaseException):
            raise run
        return SimpleNamespace(returncode=run or 0)

    seen = {}

    def fake_removable(*, service_running):
        seen["service_running"] = service_running
        return removable

    gate = (
        patch.object(mf, "_service_can_start_here", return_value=can_start)
        if can_start is not None
        else patch("jacked.cli._is_headless", return_value=True)  # the real check, headless
    )
    with patch.object(mf.subprocess, "run", fake_run), patch.object(
        mf, "uv_copy_removable", fake_removable
    ), gate:
        code = mf.finish_migration(native_cmd)
    # Rich wraps at the console width; compare the words, not the line breaks.
    return code, " ".join(capsys.readouterr().out.split()), calls, seen


def test_restarts_through_the_native_jacked_and_then_offers_the_uninstall(capsys, native):
    code, out, calls, seen = _finish(capsys, native)

    assert code == 0
    assert calls[0][0] == [*native, "service", "restart"]
    assert seen == {"service_running": True}
    assert "You can remove the old uv copy" in out


@pytest.mark.parametrize("run", [1, subprocess.TimeoutExpired("x", 1), FileNotFoundError()])
def test_a_failed_restart_fails_the_migration_and_never_says_complete(capsys, native, run):
    code, out, _, seen = _finish(capsys, native, run=run)

    assert code == 1
    assert "complete" not in out.lower()
    assert "uv tool uninstall" not in out
    assert seen == {}


def test_a_missing_native_jacked_is_named_and_not_run(capsys, tmp_path):
    missing = str(tmp_path / "elsewhere" / "jacked.exe")
    code, out, calls, _ = _finish(capsys, [missing])

    assert code == 1
    assert calls == []
    assert missing in out.replace(" ", "")  # Rich can break a long path mid-word


def test_where_no_service_can_run_it_restarts_nothing_and_still_succeeds(capsys, native):
    """Headless Linux: install skips the tray on purpose, so a restart only times out.

    Driven through jacked.cli's own display check, not a mocked seam.
    """
    why = "no service runs here to compare autostart with"
    code, out, calls, seen = _finish(capsys, native, can_start=None, removable=(False, why))

    assert code == 0
    assert calls == []
    assert seen == {"service_running": False}
    assert "Keep the uv copy" in out
    # service install refuses where no service can run, so it is not offered here.
    assert "service install" not in out


def test_autostart_that_still_starts_the_old_install_keeps_the_uv_copy(capsys, native):
    why = "autostart does not start the native install yet (the running service is under a manual supervisor)"
    code, out, _, _ = _finish(capsys, native, removable=(False, why))

    assert code == 0
    assert "Keep the uv copy" in out
    assert "manual supervisor" in out
    assert "service install" in out and "stops the running service first" in out
    assert "if it is refused" in out and "service restart" in out
    assert "You can remove the old uv copy" not in out


def _removable(state, *, drift=None, running=True, generation=None):
    inspection = AutostartInspection(state=state, generation=generation)
    with patch("jacked.service.platform.inspect_autostart", return_value=inspection), patch(
        "jacked.service.supervision_drift.supervision_drift", return_value=drift
    ):
        return mf.uv_copy_removable(service_running=running)


def test_only_no_autostart_or_supervising_autostart_frees_the_uv_copy():
    assert _removable(AutostartState.ABSENT, running=False) == (True, "")
    assert _removable(AutostartState.OWNED_ENABLED) == (True, "")
    for state in (
        AutostartState.UNKNOWN, AutostartState.LEGACY, AutostartState.DUPLICATE,
        AutostartState.FOREIGN, AutostartState.OWNED_DISABLED,
    ):
        assert _removable(state)[0] is False, state
    assert _removable(AutostartState.OWNED_ENABLED, drift="manual supervisor")[0] is False
    # supervision_drift cannot compare without a live service; that is not proof.
    assert _removable(AutostartState.OWNED_ENABLED, running=False)[0] is False


def test_a_probe_that_fails_keeps_the_uv_copy():
    with patch("jacked.service.platform.inspect_autostart", side_effect=RuntimeError("boom")):
        assert mf.uv_copy_removable(service_running=True) == (
            False, "autostart could not be checked (RuntimeError)"
        )


def test_the_windows_setup_branch_hands_its_installed_jacked_to_the_finish(tmp_path):
    """The call that issue item 2 depends on: Setup, then finish with the installed launcher."""
    setup = tmp_path / "Jacked-Setup.exe"
    setup.write_bytes(b"")
    root = tmp_path / "Jacked"
    finished = []
    with patch.object(cli_ops, "current_platform_tag", return_value="windows-x64"), patch.object(
        cli_ops, "get_latest_github_release", return_value=SimpleNamespace(version="0.118.0")
    ), patch.object(cli_ops, "_resolve_installer_release", return_value=None), patch.object(
        cli_ops, "download_verified_asset", return_value=setup
    ), patch.object(
        cli_ops.subprocess, "run", return_value=SimpleNamespace(returncode=0)
    ), patch.object(cli_ops, "windows_install_root", return_value=root), patch.object(
        cli_ops, "finish_migration", side_effect=lambda cmd: finished.append(cmd) or 0
    ):
        assert cli_ops.run_cli_migrate_to_native() == 0

    assert finished == [[str(root / "bin" / "jacked.exe")]]


def test_the_install_folder_comes_from_the_installer_record(monkeypatch, tmp_path):
    """Inno reuses an earlier install folder, so the record beats the default."""
    import sys
    from contextlib import contextmanager

    record = {}

    @contextmanager
    def open_key(_hive, _key):
        if "location" not in record:
            raise FileNotFoundError
        yield None

    fake = SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        OpenKey=open_key,
        QueryValueEx=lambda _h, _name: (record["location"], 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))

    assert mf.windows_install_root() == tmp_path / "Local" / "Jacked"
    record["location"] = str(tmp_path / "Custom" / "Jacked") + "\\"
    assert mf.windows_install_root() == Path(record["location"])
