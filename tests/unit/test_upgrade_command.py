"""Tests for `jacked upgrade` one-shot upgrade command."""

import contextlib
import sys
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from jacked import upgrade_guard
from jacked.upgrade_guard import IndexVersions

# The platform of the machine that runs the tests, read before any test
# patches sys.platform.
_REAL_PLATFORM = sys.platform


@pytest.fixture(autouse=True)
def _no_native_darwin_reads_off_macos(monkeypatch):
    """Many tests here patch sys.platform to "darwin" on every runner.

    The status file then reads the process start through libproc
    (``process_identity._darwin_start_marker``). On Linux, when another test
    has loaded ``ctypes.util`` first, that read runs ``ldconfig -p`` through
    the ``subprocess.Popen`` that the test mocks, and the test fails. Off
    macOS the read finds no libproc and gives None, so the stub gives None
    with no native call. On macOS the real read runs.
    """
    if _REAL_PLATFORM != "darwin":
        from jacked import process_identity

        monkeypatch.setattr(process_identity, "_darwin_start_marker", lambda pid: None)


@pytest.fixture(autouse=True)
def _isolated_update_state(tmp_path_factory, monkeypatch):
    """Keep every upgrade test off the developer's real ~/.claude.

    `jacked upgrade` now claims the shared update-status file as its lock and
    writes phases into it, so without this a test run would clobber the real
    status file and could even refuse on a real in-flight update.
    """
    from jacked.service import update_status as us_mod
    from jacked.service import updater as up_mod

    state = tmp_path_factory.mktemp("update-state")
    monkeypatch.setattr(us_mod, "UPDATE_STATUS_FILE", state / "status.json")
    monkeypatch.setattr(up_mod, "RECOVERY_FILE", state / "jacked-update-failed.txt")
    monkeypatch.setattr(up_mod, "UPDATE_LOG", state / "jacked-update.log")



def _ok(stdout: str = "") -> MagicMock:
    """A successful subprocess result with real (not MagicMock) text streams.

    The preflight step reads `.stdout`/`.stderr` and concatenates them, so a
    bare MagicMock leaks a repr into the console output.
    """
    return MagicMock(returncode=0, stdout=stdout, stderr="")


def _fail(returncode: int = 1, stdout: str = "", stderr: str = "") -> MagicMock:
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


class TestUpgradeRefusal:
    @patch(
        "jacked.install_method.can_auto_upgrade",
        return_value=(False, "This is an editable (dev-clone) install. Auto-update is disabled. Upgrade manually from the repo: `cd <repo> && git pull && uv sync`."),
    )
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_upgrade_refuses_editable(self, mock_run, mock_popen, mock_gate):
        from jacked.cli import main
        result = CliRunner().invoke(main, ["upgrade"])
        assert result.exit_code == 2
        assert "editable" in result.output.lower()
        assert "git pull" in result.output
        mock_run.assert_not_called()
        mock_popen.assert_not_called()

    @patch(
        "jacked.install_method.can_auto_upgrade",
        return_value=(False, "pip install detected. Auto-update is disabled. Migrate with: `uv tool install \"claude-jacked[tray]\"`."),
    )
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_upgrade_refuses_pip(self, mock_run, mock_popen, mock_gate):
        from jacked.cli import main
        result = CliRunner().invoke(main, ["upgrade"])
        assert result.exit_code == 2
        assert "pip" in result.output.lower()
        # The reason is printed as it is: Rich must not drop "[tray]".
        assert 'uv tool install "claude-jacked[tray]"' in " ".join(result.output.split())
        mock_run.assert_not_called()
        mock_popen.assert_not_called()


class TestUpgradeCommand:
    @patch("sys.platform", "darwin")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("jacked.service.process.read_pid", return_value=None)
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_upgrade_delegates_restart_to_new_cli_when_not_running(
        self, mock_run, mock_popen, mock_read_pid, mock_find, mock_method,
    ):
        """The newly installed CLI owns all service restart decisions."""
        from jacked.cli import main

        mock_find.side_effect = lambda name: {
            "uv": "/fake/uv",
            "jacked": "/fake/jacked",
        }.get(name)
        mock_run.return_value = _ok()

        runner = CliRunner()
        result = runner.invoke(main, ["upgrade"])

        assert result.exit_code == 0
        # Five blocking calls: package install, preflight (the transaction
        # gate), settings migration, v2 restart, then the skill-pack refresh.
        assert mock_run.call_count == 5
        assert mock_run.call_args_list[4][0][0] == ["/fake/jacked", "packs", "update"]
        uv_args = mock_run.call_args_list[0][0][0]
        assert "/fake/uv" in uv_args
        # #295i: the requirement carries the installed version as a floor.
        assert any(arg.startswith("claude-jacked[tray]>=") for arg in uv_args)
        preflight_args = mock_run.call_args_list[1][0][0]
        assert preflight_args == ["/fake/jacked", "service", "preflight", "--timeout", "120"]
        install_args = mock_run.call_args_list[2][0][0]
        assert "/fake/jacked" in install_args
        assert "install" in install_args

        restart_args = mock_run.call_args_list[3][0][0]
        assert restart_args == ["/fake/jacked", "service", "restart"]
        mock_popen.assert_not_called()

    @patch("sys.platform", "darwin")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("jacked.service.process.read_pid", return_value=None)
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_preflight_runs_before_the_settings_migration(
        self, mock_run, mock_popen, mock_read_pid, mock_find, mock_method,
    ):
        """The gate must close before anything replaces the old install.

        `jacked install --force` rewrites settings.json and the native service
        definition. If preflight ran after it, a refused build would already
        have taken the old service down.
        """
        from jacked.cli import main

        mock_find.side_effect = lambda name: {
            "uv": "/fake/uv",
            "jacked": "/fake/jacked",
        }.get(name)
        mock_run.return_value = _ok()

        CliRunner().invoke(main, ["upgrade"])

        verbs = [call[0][0][1:3] for call in mock_run.call_args_list[1:]]
        assert verbs.index(["service", "preflight"]) < verbs.index(
            ["install", "--force"]
        )

    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.run")
    def test_upgrade_aborts_if_uv_not_found_when_method_is_uv(
        self, mock_run, mock_find, mock_method,
    ):
        """uv-install → we must fail fast if uv itself is missing."""
        from jacked.cli import main
        mock_find.return_value = None

        runner = CliRunner()
        result = runner.invoke(main, ["upgrade"])

        assert result.exit_code != 0
        assert "uv" in result.output.lower()
        mock_run.assert_not_called()

    # NOTE: pre-0.41.19 had a test that `jacked upgrade` used pip when
    # detect_install_method returned 'pip'. That behavior is gone — the
    # gate now refuses pip and editable installs. See TestUpgradeRefusal
    # below for the current pip-path contract.

    @patch("sys.platform", "darwin")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.run")
    def test_upgrade_aborts_if_uv_install_fails(self, mock_run, mock_find, mock_method):
        """Inline (POSIX) path: a failed `uv install` aborts with exit 1.

        Pinned to darwin because on Windows `jacked upgrade` delegates to a
        detached cmd.exe helper and returns 0 — the returncode-1 abort lives
        only in the inline path.
        """
        from jacked.cli import main
        mock_find.side_effect = lambda name: {"uv": "/fake/uv"}.get(name)
        mock_run.return_value = MagicMock(returncode=1)

        runner = CliRunner()
        result = runner.invoke(main, ["upgrade"])

        assert result.exit_code == 1
        # Only one subprocess call — aborts after package upgrade fails
        assert mock_run.call_count == 1

    @patch("sys.platform", "darwin")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("jacked.service.process.read_pid", return_value={"pid": 99999, "port": 8321})
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_upgrade_v2_service_uses_new_cli_restart(
        self, mock_run, mock_popen, mock_read_pid, mock_find, mock_method, tmp_path,
    ):
        """A v2 manifest delegates the authenticated handoff to the new CLI."""
        from jacked.cli import main

        manifest = tmp_path / "instance.json"
        manifest.write_text("{}", encoding="utf-8")
        paths = MagicMock(manifest=manifest)
        mock_find.side_effect = lambda name: {
            "uv": "/fake/uv",
            "jacked": "/fake/jacked",
        }.get(name)
        mock_run.return_value = _ok()

        with (
            patch(
                "jacked.service.lifecycle.default_service_paths",
                return_value=paths,
            ),
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
        ):
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 0, result.output
        assert mock_run.call_args_list[3][0][0] == [
            "/fake/jacked", "service", "restart"
        ]
        stop.assert_not_called()
        remove.assert_not_called()
        mock_popen.assert_not_called()

    @patch("sys.platform", "darwin")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_upgrade_live_legacy_pid_reports_manual_handoff_without_signal(
        self, mock_run, mock_popen, mock_find, mock_method, tmp_path,
    ):
        """Legacy evidence never authorizes a signal or a competing tray."""
        from jacked.cli import main

        paths = MagicMock(manifest=tmp_path / "missing-instance.json")
        mock_find.side_effect = lambda name: {
            "uv": "/fake/uv",
            "jacked": "/fake/jacked",
        }.get(name)
        mock_run.return_value = _ok()

        with (
            patch(
                "jacked.service.lifecycle.default_service_paths",
                return_value=paths,
            ),
            patch(
                "jacked.service.legacy.resolve_active_legacy_service",
                return_value=MagicMock(pid=99999, port=8321),
            ) as resolve_legacy,
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
        ):
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 0, result.output
        assert "upgrade complete" in result.output.lower()
        assert "quit the old tray" in result.output.lower()
        assert "service start" in result.output.lower()
        # Package install, preflight, settings migration, skill-pack refresh.
        # No restart: the legacy tray cannot be authenticated, so nothing is
        # signalled.
        assert mock_run.call_count == 4
        assert mock_run.call_args_list[1][0][0] == [
            "/fake/jacked", "service", "preflight", "--timeout", "120"
        ]
        resolve_legacy.assert_called_once()
        stop.assert_not_called()
        remove.assert_not_called()
        mock_popen.assert_not_called()

    @patch("sys.platform", "darwin")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("jacked.service.process.is_process_alive", return_value=True)
    @patch("jacked.service.process.read_pid", return_value={"pid": 99999, "port": 8321})
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_upgrade_skip_service_flag_honored(
        self, mock_run, mock_popen, mock_read_pid, mock_alive, mock_find, mock_method,
    ):
        from jacked.cli import main
        mock_find.side_effect = lambda name: {
            "uv": "/fake/uv",
            "jacked": "/fake/jacked",
        }.get(name)
        mock_run.return_value = _ok()

        runner = CliRunner()
        result = runner.invoke(main, ["upgrade", "--skip-service"])

        assert result.exit_code == 0
        # Package install, preflight, settings migration, skill-pack refresh.
        # The service is untouched, and no detached Popen is spawned either.
        # Preflight still runs: it changes no process, and it is the whole
        # point of the gate.
        assert mock_run.call_count == 4
        assert mock_run.call_args_list[1][0][0] == [
            "/fake/jacked", "service", "preflight", "--timeout", "120"
        ]
        mock_popen.assert_not_called()

    @patch("sys.platform", "darwin")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("jacked.service.process.is_process_alive", return_value=False)
    @patch("jacked.service.process.read_pid", return_value=None)
    @patch("subprocess.Popen")
    @patch("subprocess.run")
    def test_a_failed_settings_migration_rolls_the_upgrade_back(
        self, mock_run, mock_popen, mock_read_pid, mock_alive, mock_find, mock_method,
    ):
        """A migration failure is a transaction failure, not a warning.

        It used to print a warning, restart the NEW service and report
        "Upgrade complete" while settings.json sat half-migrated.
        """
        from jacked.cli import main
        mock_find.side_effect = lambda name: {
            "uv": "/fake/uv",
            "jacked": "/fake/jacked",
        }.get(name)
        # uv install, preflight ok, jacked install fails, then the rollback.
        mock_run.side_effect = [
            _ok(),
            _ok("[OK] Service contract OK"),
            _fail(1),
            _ok(),   # rollback: uv install ==<previous>
            _ok(),   # jacked install --force
            _ok(),   # jacked service restart
        ]

        runner = CliRunner()
        result = runner.invoke(main, ["upgrade"])

        assert result.exit_code == 1, result.output
        argvs = [call[0][0] for call in mock_run.call_args_list]
        # The NEW service is never restarted: the transaction failed first.
        assert argvs[3][0] == "/fake/uv"
        assert argvs[3][3].startswith("claude-jacked[tray]==")
        assert argvs[4] == ["/fake/jacked", "install", "--force"]
        assert argvs[5] == ["/fake/jacked", "service", "restart"]
        assert "settings migration failed" in result.output.lower()
        assert "settings.json.bak-" in result.output
        assert "upgrade complete" not in result.output.lower()
        mock_popen.assert_not_called()


class TestUpgradeIsATransaction:
    """`jacked upgrade` must never leave the machine without a service.

    Every test here patches subprocess.run and subprocess.Popen, so no real
    package install, preflight or service restart can escape the test process.
    """

    RB_ARGV = [
        "/fake/uv", "tool", "install",
        "claude-jacked[tray]==0.95.0", "--force", "--refresh",
    ]

    @staticmethod
    def _patches():
        """Common patch stack: uv install method, resolvable binaries."""
        return (
            patch("sys.platform", "darwin"),
            patch(
                "jacked.install_method.detect_install_method", return_value="uv"
            ),
            patch(
                "jacked.findbin.find_bin",
                side_effect=lambda name: {
                    "uv": "/fake/uv",
                    "jacked": "/fake/jacked",
                }.get(name),
            ),
            patch("jacked.service.process.read_pid", return_value=None),
        )

    def _invoke(self, run_results, args=(), version="0.95.0", tmp_path=None):
        """Run `jacked upgrade` with a scripted subprocess.run sequence."""
        from jacked.cli import main

        recovery = (tmp_path / "jacked-update-failed.txt") if tmp_path else None
        stack = self._patches()
        with (
            stack[0], stack[1], stack[2], stack[3],
            patch("subprocess.Popen") as popen,
            patch("subprocess.run") as run,
            patch("jacked.__version__", version),
            patch("jacked.cli._installed_package_version", return_value="0.100.0"),
        ):
            run.side_effect = list(run_results)
            if recovery is not None:
                with patch("jacked.service.updater.RECOVERY_FILE", recovery):
                    result = CliRunner().invoke(main, ["upgrade", *args])
            else:
                result = CliRunner().invoke(main, ["upgrade", *args])
        return result, run, popen

    def test_refused_preflight_rolls_back_to_the_previous_version(self, tmp_path):
        """The whole point: a build that cannot boot never keeps the machine."""
        result, run, popen = self._invoke(
            [
                _ok(),                                   # uv install
                _fail(1, stderr="[FAIL] ValueError: runtime_path untrusted"),
                _ok(),                                   # rollback: uv install ==0.95.0
                _ok(),                                   # jacked install --force
                _ok(),                                   # jacked service restart
            ],
            tmp_path=tmp_path,
        )

        assert result.exit_code == 1, result.output
        argvs = [call[0][0] for call in run.call_args_list]
        assert argvs[1] == ["/fake/jacked", "service", "preflight", "--timeout", "120"]
        assert argvs[2] == self.RB_ARGV
        assert argvs[3] == ["/fake/jacked", "install", "--force"]
        assert argvs[4] == ["/fake/jacked", "service", "restart"]
        # The migration for the NEW build never ran: the gate closed first.
        assert argvs.count(["/fake/jacked", "install", "--force"]) == 1
        assert "rolling back" in result.output.lower()
        assert "0.95.0" in result.output
        popen.assert_not_called()

    def test_the_printed_commands_keep_the_tray_extra(self, tmp_path):
        """Rich reads "[tray]" as a style tag. Unescaped, the echoed install
        and rollback commands lost it, and the printed command was not the
        command that ran."""
        result, _run, _popen = self._invoke(
            [_ok(), _fail(1, stderr="[FAIL] ValueError: nope"), _ok(), _ok(), _ok()],
            tmp_path=tmp_path,
        )

        output = " ".join(result.output.split())
        assert '$ uv tool install "claude-jacked[tray]>=0.100.0" --force --refresh' in output
        assert (
            '$ uv tool install "claude-jacked[tray]==0.95.0" --force --refresh'
            in output
        )

    def test_refused_preflight_writes_the_recovery_file(self, tmp_path):
        recovery = tmp_path / "jacked-update-failed.txt"
        result, _run, _popen = self._invoke(
            [_ok(), _fail(1, stderr="[FAIL] ValueError: nope"), _ok(), _ok(), _ok()],
            tmp_path=tmp_path,
        )
        assert result.exit_code == 1
        body = recovery.read_text(encoding="utf-8")
        assert "0.100.0" in body       # the build that refused
        assert "0.95.0" in body        # the build that was restored
        assert "jacked install --force" in body

    def test_failed_restart_also_rolls_back(self, tmp_path):
        """A build can provision its contract and still fail to come up."""
        result, run, _popen = self._invoke(
            [
                _ok(),          # uv install
                _ok("[OK] Service contract OK"),
                _ok(),          # jacked install --force
                _fail(3),       # jacked service restart
                _ok(),          # rollback: uv install ==0.95.0
                _ok(),          # jacked install --force
                _ok(),          # jacked service restart
            ],
            tmp_path=tmp_path,
        )

        assert result.exit_code == 1, result.output
        argvs = [call[0][0] for call in run.call_args_list]
        assert argvs[4] == self.RB_ARGV
        assert argvs[6] == ["/fake/jacked", "service", "restart"]
        assert "did not restart" in result.output.lower()

    def test_no_rollback_flag_keeps_the_new_version(self, tmp_path):
        recovery = tmp_path / "jacked-update-failed.txt"
        result, run, _popen = self._invoke(
            [_ok(), _fail(1, stderr="[FAIL] ValueError: nope")],
            args=("--no-rollback",),
            tmp_path=tmp_path,
        )

        assert result.exit_code == 1, result.output
        argvs = [call[0][0] for call in run.call_args_list]
        assert self.RB_ARGV not in argvs
        assert len(argvs) == 2  # install + preflight, then it stops
        assert "--no-rollback" in result.output
        assert "no-rollback" in recovery.read_text(encoding="utf-8")

    def test_skip_service_still_rolls_back_but_never_restarts(self, tmp_path):
        """--skip-service suppresses the restart, not the transaction."""
        result, run, _popen = self._invoke(
            [
                _ok(),                                   # uv install
                _fail(1, stderr="[FAIL] ValueError: nope"),
                _ok(),                                   # rollback install
                _ok(),                                   # jacked install --force
            ],
            args=("--skip-service",),
            tmp_path=tmp_path,
        )

        assert result.exit_code == 1, result.output
        argvs = [call[0][0] for call in run.call_args_list]
        assert argvs[2] == self.RB_ARGV
        assert ["/fake/jacked", "service", "restart"] not in argvs

    def test_a_failed_rollback_command_still_reports_and_exits_nonzero(
        self, tmp_path
    ):
        recovery = tmp_path / "jacked-update-failed.txt"
        result, run, _popen = self._invoke(
            [
                _ok(),
                _fail(1, stderr="[FAIL] ValueError: nope"),
                _fail(2),   # the rollback install itself fails
            ],
            tmp_path=tmp_path,
        )

        assert result.exit_code == 1, result.output
        argvs = [call[0][0] for call in run.call_args_list]
        # It stops after the failed rollback rather than reinstalling blindly.
        assert argvs[-1] == self.RB_ARGV
        body = recovery.read_text(encoding="utf-8")
        assert "rollback" in body.lower()
        assert "claude-jacked[tray]==0.95.0" in body


class TestPartialRollback:
    """A rollback that did not finish is never reported as a restoration."""

    RB_ARGV = [
        "/fake/uv", "tool", "install", "claude-jacked[tray]==0.95.0",
        "--force", "--refresh",
    ]

    def _invoke(self, run_results, tmp_path, args=()):
        return TestUpgradeIsATransaction._invoke(
            TestUpgradeIsATransaction(), run_results, args=args, tmp_path=tmp_path
        )

    def test_a_failed_install_step_is_not_called_a_rollback(self, tmp_path):
        recovery = tmp_path / "jacked-update-failed.txt"
        result, run, _popen = self._invoke(
            [
                _ok(),                                   # uv install
                _fail(1, stderr="[FAIL] ValueError: nope"),
                _ok(),                                   # rollback package: ok
                _fail(4),                                # jacked install --force
            ],
            tmp_path,
        )

        assert result.exit_code == 1, result.output
        argvs = [call[0][0] for call in run.call_args_list]
        # It stops at the failed step - it never restarts a half-restored build.
        assert ["/fake/jacked", "service", "restart"] not in argvs
        body = recovery.read_text(encoding="utf-8")
        assert "settings migration" in body
        assert "jacked install --force" in body
        assert "rolled back to v0.95.0" not in body
        assert "restored v0.95.0" not in result.output.lower()

    def test_a_failed_restart_step_is_not_called_a_rollback(self, tmp_path):
        recovery = tmp_path / "jacked-update-failed.txt"
        result, _run, _popen = self._invoke(
            [
                _ok(),                                   # uv install
                _fail(1, stderr="[FAIL] ValueError: nope"),
                _ok(),                                   # rollback package
                _ok(),                                   # jacked install --force
                _fail(7),                                # jacked service restart
            ],
            tmp_path,
        )

        assert result.exit_code == 1, result.output
        body = recovery.read_text(encoding="utf-8")
        assert "service restart" in body
        assert "rolled back to v0.95.0" not in body
        assert "rollback incomplete" in result.output.lower()

    def test_a_complete_rollback_is_still_reported_as_restored(self, tmp_path):
        recovery = tmp_path / "jacked-update-failed.txt"
        result, _run, _popen = self._invoke(
            [
                _ok(),
                _fail(1, stderr="[FAIL] ValueError: nope"),
                _ok(), _ok(), _ok(),
            ],
            tmp_path,
        )

        assert result.exit_code == 1
        assert "rolled back to v0.95.0" in recovery.read_text(encoding="utf-8")
        assert "restored v0.95.0" in result.output.lower()


class TestUpgradeLockAndRecoveryFile:
    def test_a_second_upgrade_refuses_while_one_is_in_flight(self, tmp_path):
        """The update-status file is the lock the tray updater already uses."""
        from jacked.cli import main
        from jacked.service import update_status as us_mod

        status = tmp_path / "status.json"
        us_mod.init_status(status, "0.95.0", "0.100.0", "uv")
        us_mod.begin_phase(status, "installing_package")

        with (
            patch("sys.platform", "darwin"),
            patch("jacked.install_method.detect_install_method", return_value="uv"),
            patch("jacked.findbin.find_bin", side_effect=lambda n: {
                "uv": "/fake/uv", "jacked": "/fake/jacked"}.get(n)),
            patch("jacked.service.update_status.UPDATE_STATUS_FILE", status),
            patch("subprocess.run") as run,
            patch("subprocess.Popen") as popen,
        ):
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 1, result.output
        assert "already running" in result.output.lower()
        run.assert_not_called()
        popen.assert_not_called()

    def test_a_successful_upgrade_clears_a_stale_recovery_file(self, tmp_path):
        from jacked.cli import main

        recovery = tmp_path / "jacked-update-failed.txt"
        recovery.write_text("an older upgrade failed\n", encoding="utf-8")

        with (
            patch("sys.platform", "darwin"),
            patch("jacked.install_method.detect_install_method", return_value="uv"),
            patch("jacked.findbin.find_bin", side_effect=lambda n: {
                "uv": "/fake/uv", "jacked": "/fake/jacked"}.get(n)),
            patch("jacked.service.updater.RECOVERY_FILE", recovery),
            patch("jacked.service.process.read_pid", return_value=None),
            patch("subprocess.run", return_value=_ok("[OK] Service contract OK")),
            patch("subprocess.Popen"),
        ):
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 0, result.output
        assert "upgrade complete" in result.output.lower()
        assert not recovery.exists()


class TestUpgradeWindows:
    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_spawns_detached_helper_and_exits(
        self, mock_popen, mock_find, mock_method,
    ):
        """Windows must spawn a detached cmd.exe helper, never try inline."""
        from jacked.cli import main
        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)

        runner = CliRunner()
        result = runner.invoke(main, ["upgrade"])

        assert result.exit_code == 0
        mock_popen.assert_called_once()
        args = mock_popen.call_args[0][0]
        assert "cmd.exe" in args[0]
        assert args[1] == "/c"
        assert args[2].endswith(".bat")
        kwargs = mock_popen.call_args[1]
        flags = kwargs.get("creationflags", 0)
        assert flags & 0x08000000  # CREATE_NO_WINDOW (hidden console, no flashing windows)
        assert not (flags & 0x00000008)  # never DETACHED_PROCESS — that's what popped the windows

    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_batch_contains_uv_and_jacked_commands(
        self, mock_popen, mock_find, mock_method, tmp_path, monkeypatch,
    ):
        """Batch file must embed the full upgrade sequence."""
        from jacked.cli import main
        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)

        import tempfile as _tempfile
        real_mkstemp = _tempfile.mkstemp
        created = []
        def fake_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, dir=str(tmp_path), **{k: v for k, v in kwargs.items() if k != "dir"})
            created.append(path)
            return fd, path
        monkeypatch.setattr(_tempfile, "mkstemp", fake_mkstemp)

        runner = CliRunner()
        runner.invoke(main, ["upgrade", "--extras", "all"])

        assert len(created) == 1
        batch = open(created[0]).read()
        assert "tasklist" in batch  # waits for parent exit
        assert "uv.exe" in batch
        assert "claude-jacked[all]" in batch
        assert "--force" in batch
        assert "jacked install --force" in batch
        assert "service restart" in batch

    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_batch_records_and_checks_the_real_target(
        self, mock_popen, mock_find, mock_method, tmp_path, monkeypatch,
    ):
        """#166i: the status record names the PyPI target, not "next", and the
        batch's last step checks the installed build against it."""
        import tempfile as _tempfile

        from jacked.cli import main
        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)
        real_mkstemp = _tempfile.mkstemp
        created = []

        def fake_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, dir=str(tmp_path), **{k: v for k, v in kwargs.items() if k != "dir"})
            created.append(path)
            return fd, path

        monkeypatch.setattr(_tempfile, "mkstemp", fake_mkstemp)
        # Pin the running version below the target, as the other target
        # tests do: on the release that ships 0.109.0 the real __version__
        # equals the target and upgrade takes the "already current" path.
        with (
            patch("jacked.__version__", "0.108.0"),
            patch("jacked.upgrade_guard.probe_index_versions",
                  return_value=IndexVersions(target="0.109.0")),
        ):
            CliRunner().invoke(main, ["upgrade"])
        batch = open(created[0]).read()
        assert '_update_status_init "' in batch and '" "0.109.0" ' in batch
        assert '%JACKED% _update_status_succeed --target "0.109.0" --previous "' in batch
        assert '"next"' not in batch

    # test_windows_batch_uses_pip_user_when_method_is_pip: removed in 0.41.19
    # — pip installs are refused by the pre-flight gate, not auto-upgraded.

    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_skip_service_flag(
        self, mock_popen, mock_find, mock_method, tmp_path, monkeypatch,
    ):
        """--skip-service should result in SKIP_SERVICE=1 in the batch."""
        from jacked.cli import main
        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)

        import tempfile as _tempfile
        real_mkstemp = _tempfile.mkstemp
        created = []
        def fake_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, dir=str(tmp_path), **{k: v for k, v in kwargs.items() if k != "dir"})
            created.append(path)
            return fd, path
        monkeypatch.setattr(_tempfile, "mkstemp", fake_mkstemp)
        from jacked.service import install_release as _ir

        # The in-process --skip-service check finds the install free.
        monkeypatch.setattr(
            _ir,
            "release_install",
            lambda **_kw: _ir.ReleaseResult(_ir.EXIT_RELEASED, "free"),
        )

        runner = CliRunner()
        runner.invoke(main, ["upgrade", "--skip-service"])

        batch = open(created[0]).read()
        assert "set SKIP_SERVICE=1" in batch

    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_skip_service_refuses_at_once_when_a_service_runs(
        self, mock_popen, mock_find, mock_method, monkeypatch,
    ):
        """With --skip-service, a live service is refused in THIS process.

        The detached helper also refuses, but only its log shows that. The
        user must see the refusal in the terminal, and no helper may start.
        """
        from jacked.cli import main
        from jacked.service import install_release as _ir

        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)
        calls = []

        def held(**kwargs):
            calls.append(kwargs)
            return _ir.ReleaseResult(
                _ir.EXIT_NOT_STOPPED,
                "The jacked service is running from this install. No process "
                "was signalled. Stop the service first.",
            )

        monkeypatch.setattr(_ir, "release_install", held)
        result = CliRunner().invoke(main, ["upgrade", "--skip-service"])

        assert result.exit_code == _ir.EXIT_NOT_STOPPED, result.output
        assert calls == [{"stop": False, "timeout": 0}]
        assert "Upgrade refused" in result.output
        assert "running from this install" in result.output
        assert "--skip-service" in result.output
        mock_popen.assert_not_called()

    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_skip_service_refuses_when_the_owner_is_unknown(
        self, mock_popen, mock_find, mock_method, monkeypatch,
    ):
        from jacked.cli import main
        from jacked.service import install_release as _ir

        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)

        def broken(**_kwargs):
            raise RuntimeError("secret detail")

        monkeypatch.setattr(_ir, "release_install", broken)
        result = CliRunner().invoke(main, ["upgrade", "--skip-service"])

        assert result.exit_code == _ir.EXIT_NOT_STOPPED
        assert "RuntimeError" in result.output
        assert "secret detail" not in result.output
        mock_popen.assert_not_called()

    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_without_skip_service_does_not_precheck(
        self, mock_popen, mock_find, mock_method, monkeypatch,
    ):
        """Without --skip-service the helper stops the service itself."""
        from jacked.cli import main
        from jacked.service import install_release as _ir

        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)

        def must_not_run(**_kwargs):
            raise AssertionError("the precheck ran without --skip-service")

        monkeypatch.setattr(_ir, "release_install", must_not_run)
        result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 0, result.output
        mock_popen.assert_called_once()

    @patch("sys.platform", "win32")
    @patch("jacked.install_method.detect_install_method", return_value="uv")
    @patch("jacked.findbin.find_bin")
    @patch("subprocess.Popen")
    def test_windows_batch_wait_loop_is_bounded(
        self, mock_popen, mock_find, mock_method, tmp_path, monkeypatch,
    ):
        """Parent-wait loop must be bounded — an unbounded `find <pid>` poll
        spins forever once the dead PID is reused (the original bug)."""
        from jacked.cli import main
        mock_find.side_effect = lambda name: {"uv": r"C:\uv\uv.exe"}.get(name)

        import tempfile as _tempfile
        real_mkstemp = _tempfile.mkstemp
        created = []
        def fake_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, dir=str(tmp_path), **{k: v for k, v in kwargs.items() if k != "dir"})
            created.append(path)
            return fd, path
        monkeypatch.setattr(_tempfile, "mkstemp", fake_mkstemp)

        CliRunner().invoke(main, ["upgrade"])

        batch = open(created[0]).read()
        # bounded loop markers present
        assert "JACKED_WAITED" in batch
        assert ":waitdone" in batch
        assert "GEQ 120" in batch
        assert "goto wait" in batch  # the loop itself still exists
        # The old unbounded form is gone. Match the exact jump the spin loop
        # used: the package retry loop has its own, bounded
        # `if not errorlevel 1 goto package_done`.
        assert "if not errorlevel 1 goto wait" not in batch


class TestUpgradePreflightSubprocessGuards:
    """The CLI preflight gate is bounded and never crashes the upgrade.

    The updater's preflight already had these guards; the CLI's did not, so a
    hung or unlaunchable preflight either waited forever with the transaction
    half-applied or raised straight past the rollback path.
    """

    @staticmethod
    def _invoke_with_preflight_raising(exc, tmp_path):
        from jacked.cli import main

        calls = []

        def fake_run(args, *a, **kw):
            calls.append((list(args), kw))
            if list(args)[1:] == ["service", "preflight", "--timeout", "120"]:
                raise exc
            return _ok()

        with (
            patch("sys.platform", "darwin"),
            patch("jacked.install_method.detect_install_method", return_value="uv"),
            patch("jacked.findbin.find_bin", side_effect=lambda n: {
                "uv": "/fake/uv", "jacked": "/fake/jacked"}.get(n)),
            patch("jacked.service.process.read_pid", return_value=None),
            patch("jacked.service.updater.RECOVERY_FILE",
                  tmp_path / "jacked-update-failed.txt"),
            patch("jacked.__version__", "0.95.0"),
            patch("jacked.cli._installed_package_version", return_value="0.100.0"),
            patch("subprocess.run", side_effect=fake_run),
            patch("subprocess.Popen"),
        ):
            result = CliRunner().invoke(main, ["upgrade"])
        return result, calls

    def test_the_preflight_carries_a_timeout(self, tmp_path):
        from jacked.service.updater import (
            PREFLIGHT_EXIT_GRACE_SECONDS,
            PREFLIGHT_TIMEOUT_SECONDS,
        )

        _result, calls = self._invoke_with_preflight_raising(
            OSError("boom"), tmp_path
        )
        preflight = [
            kw for argv, kw in calls if argv[1:] == ["service", "preflight", "--timeout", "120"]
        ]
        assert preflight, "the preflight step never ran"
        assert preflight[0].get("timeout") == (
            PREFLIGHT_TIMEOUT_SECONDS + PREFLIGHT_EXIT_GRACE_SECONDS
        ), (
            "an unbounded preflight can hang the upgrade forever with the "
            "package already replaced"
        )

    def test_a_preflight_that_cannot_run_is_a_refusal(self, tmp_path):
        recovery = tmp_path / "jacked-update-failed.txt"
        result, calls = self._invoke_with_preflight_raising(
            OSError("no such binary"), tmp_path
        )
        assert result.exit_code == 1, result.output
        assert "no such binary" in result.output
        # It rolled the package back rather than raising out of the command.
        assert any(
            argv[1:4] == ["tool", "install", "claude-jacked[tray]==0.95.0"]
            for argv, _kw in calls
        ), calls
        assert recovery.exists()

    def test_a_preflight_that_hangs_is_a_refusal(self, tmp_path):
        import subprocess as _sp

        result, calls = self._invoke_with_preflight_raising(
            _sp.TimeoutExpired(cmd="preflight", timeout=120), tmp_path
        )
        assert result.exit_code == 1, result.output
        assert "did not answer within" in result.output
        assert any(
            argv[1:4] == ["tool", "install", "claude-jacked[tray]==0.95.0"]
            for argv, _kw in calls
        ), calls


class TestRollbackStepsThatCannotSpawn:
    """A rollback step whose binary is gone must be RECORDED, not raised.

    `uv` or `jacked` missing (or not executable) made subprocess.run raise
    OSError out of the rollback, so the command died before the failed step
    reached the recovery file and the user was told nothing at all.
    """

    @staticmethod
    def _invoke(run_results, tmp_path):
        from jacked.cli import main

        recovery = tmp_path / "jacked-update-failed.txt"
        with (
            patch("sys.platform", "darwin"),
            patch("jacked.install_method.detect_install_method", return_value="uv"),
            patch("jacked.findbin.find_bin", side_effect=lambda n: {
                "uv": "/fake/uv", "jacked": "/fake/jacked"}.get(n)),
            patch("jacked.service.process.read_pid", return_value=None),
            patch("jacked.service.updater.RECOVERY_FILE", recovery),
            patch("jacked.__version__", "0.95.0"),
            patch("jacked.cli._installed_package_version", return_value="0.100.0"),
            patch("subprocess.run") as run,
            patch("subprocess.Popen"),
        ):
            run.side_effect = list(run_results)
            result = CliRunner().invoke(main, ["upgrade"])
        return result, recovery

    def test_a_rollback_package_step_that_cannot_spawn_is_reported(self, tmp_path):
        result, recovery = self._invoke(
            [
                _ok(),                                   # uv install
                _fail(1, stderr="[FAIL] refused"),       # preflight
                OSError("No such file or directory: '/fake/uv'"),
            ],
            tmp_path,
        )
        assert result.exit_code == 1, result.output
        body = recovery.read_text(encoding="utf-8")
        assert "package rollback" in body
        assert "rolled back to v0.95.0" not in body

    def test_a_rollback_install_step_that_cannot_spawn_is_reported(self, tmp_path):
        result, recovery = self._invoke(
            [
                _ok(),                                   # uv install
                _fail(1, stderr="[FAIL] refused"),       # preflight
                _ok(),                                   # rollback package
                PermissionError("jacked is not executable"),
            ],
            tmp_path,
        )
        assert result.exit_code == 1, result.output
        body = recovery.read_text(encoding="utf-8")
        assert "settings migration" in body
        assert "rolled back to v0.95.0" not in body

    def test_a_rollback_restart_step_that_cannot_spawn_is_reported(self, tmp_path):
        result, recovery = self._invoke(
            [
                _ok(),                                   # uv install
                _fail(1, stderr="[FAIL] refused"),       # preflight
                _ok(),                                   # rollback package
                _ok(),                                   # jacked install --force
                OSError("exec format error"),
            ],
            tmp_path,
        )
        assert result.exit_code == 1, result.output
        body = recovery.read_text(encoding="utf-8")
        assert "service restart" in body
        assert "rolled back to v0.95.0" not in body


class TestUpgradeTakesAnExclusiveLock:
    """Two upgrades starting in the same second must not both proceed.

    The status file alone is a read-check-write on mtime, so both read "no
    updater in flight". `jacked upgrade` now holds a real OS lock.
    """

    @staticmethod
    def _patched(status, recovery):
        return (
            patch("sys.platform", "darwin"),
            patch("jacked.install_method.detect_install_method", return_value="uv"),
            patch("jacked.findbin.find_bin", side_effect=lambda n: {
                "uv": "/fake/uv", "jacked": "/fake/jacked"}.get(n)),
            patch("jacked.service.update_status.UPDATE_STATUS_FILE", status),
            patch("jacked.service.updater.RECOVERY_FILE", recovery),
            patch("jacked.service.process.read_pid", return_value=None),
        )

    def test_an_upgrade_refuses_while_another_process_holds_the_lock(
        self, tmp_path
    ):
        import subprocess
        import sys
        from pathlib import Path

        from jacked.cli import main

        status = tmp_path / "status.json"
        recovery = tmp_path / "jacked-update-failed.txt"
        holder_script = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "from pathlib import Path\n"
            "from jacked.service.update_status import acquire_update_lock\n"
            "handle = acquire_update_lock(Path(%r))\n"
            "print('HELD' if handle is not None else 'REFUSED', flush=True)\n"
            "sys.stdin.readline()\n"
        ) % (str(Path(__file__).resolve().parents[2]), str(status))

        holder = subprocess.Popen(
            [sys.executable, "-c", holder_script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert holder.stdout.readline().strip() == "HELD"
            stack = self._patched(status, recovery)
            with (
                stack[0], stack[1], stack[2], stack[3], stack[4], stack[5],
                patch("subprocess.run") as run,
                patch("subprocess.Popen") as popen,
            ):
                result = CliRunner().invoke(main, ["upgrade"])
        finally:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.wait(timeout=10)

        assert result.exit_code == 1, result.output
        assert "already running" in result.output.lower()
        # No package install may start while another updater holds the lock.
        run.assert_not_called()
        popen.assert_not_called()

    def test_the_lock_is_released_when_the_upgrade_finishes(self, tmp_path):
        from jacked.cli import main
        from jacked.service.update_status import acquire_update_lock

        status = tmp_path / "status.json"
        recovery = tmp_path / "jacked-update-failed.txt"
        stack = self._patched(status, recovery)
        with (
            stack[0], stack[1], stack[2], stack[3], stack[4], stack[5],
            patch("subprocess.run", return_value=_ok("[OK] Service contract OK")),
            patch("subprocess.Popen"),
        ):
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 0, result.output
        handle = acquire_update_lock(status)
        assert handle is not None, "the upgrade never released the update lock"
        handle.close()

    def test_the_lock_is_released_when_the_upgrade_rolls_back(self, tmp_path):
        from jacked.cli import main
        from jacked.service.update_status import acquire_update_lock

        status = tmp_path / "status.json"
        recovery = tmp_path / "jacked-update-failed.txt"
        stack = self._patched(status, recovery)
        with (
            stack[0], stack[1], stack[2], stack[3], stack[4], stack[5],
            patch("jacked.__version__", "0.95.0"),
            patch("jacked.cli._installed_package_version", return_value="0.100.0"),
            patch("subprocess.run") as run,
            patch("subprocess.Popen"),
        ):
            run.side_effect = [
                _ok(),                              # uv install
                _fail(1, stderr="[FAIL] refused"),  # preflight
                _ok(), _ok(), _ok(),                # rollback
            ]
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 1, result.output
        handle = acquire_update_lock(status)
        assert handle is not None, "a rolled-back upgrade never released the lock"
        handle.close()


class TestUpgradeStatusInitFailsClosed:
    """An unwritable status file must stop the upgrade, not be swallowed.

    Every later phase, the failure reason and the recovery text live in that
    file. An upgrade that cannot write it would install a new package with no
    way to report what it broke, so it refuses instead.
    """

    def test_a_status_write_failure_refuses_the_upgrade(self, tmp_path):
        from jacked.cli import main

        with (
            patch("sys.platform", "darwin"),
            patch("jacked.install_method.detect_install_method", return_value="uv"),
            patch("jacked.findbin.find_bin", side_effect=lambda n: {
                "uv": "/fake/uv", "jacked": "/fake/jacked"}.get(n)),
            patch("jacked.service.update_status.UPDATE_STATUS_FILE",
                  tmp_path / "status.json"),
            patch("jacked.service.update_status.init_or_adopt_status",
                  side_effect=PermissionError("read-only file system")),
            patch("subprocess.run") as run,
            patch("subprocess.Popen") as popen,
        ):
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 1, result.output
        assert "read-only file system" in result.output
        run.assert_not_called()
        popen.assert_not_called()

    def test_a_lock_that_cannot_be_taken_refuses_the_upgrade(self, tmp_path):
        from jacked.cli import main

        with (
            patch("sys.platform", "darwin"),
            patch("jacked.install_method.detect_install_method", return_value="uv"),
            patch("jacked.findbin.find_bin", side_effect=lambda n: {
                "uv": "/fake/uv", "jacked": "/fake/jacked"}.get(n)),
            patch("jacked.service.update_status.acquire_update_lock",
                  side_effect=OSError("no space left on device")),
            patch("subprocess.run") as run,
            patch("subprocess.Popen") as popen,
        ):
            result = CliRunner().invoke(main, ["upgrade"])

        assert result.exit_code == 1, result.output
        assert "no space left on device" in result.output
        run.assert_not_called()
        popen.assert_not_called()


# ---------------------------------------------------------------------------
# #166i: the package index serving an older build is reported, not "complete"
# ---------------------------------------------------------------------------


class TestIndexLag:
    """The PyPI JSON API names the target; the simple index the installer
    reads can lag it for minutes after a release."""

    def _invoke(self, run_results, installed, target, version="0.107.0", tmp_path=None):
        from jacked.cli import main

        stack = TestUpgradeIsATransaction._patches()
        with (
            stack[0], stack[1], stack[2], stack[3],
            patch("subprocess.Popen"),
            patch("subprocess.run") as run,
            patch("jacked.__version__", version),
            patch("jacked.cli._installed_package_version", return_value=installed),
            patch("jacked.upgrade_guard.probe_index_versions",
                  return_value=IndexVersions(target=target)),
        ):
            run.side_effect = list(run_results)
            result = CliRunner().invoke(main, ["upgrade"])
        return result, run

    def test_a_reinstall_of_the_same_build_says_so_and_exits_nonzero(self, tmp_path):
        result, run = self._invoke([_ok()], installed="0.107.0", target="0.107.1")
        assert result.exit_code == 4, result.output
        assert "Already on v0.107.0. The package index does not serve v0.107.1 yet." in result.output
        assert "Upgrade complete" not in result.output
        # Nothing changed, so the service was not touched: only the install ran.
        assert run.call_count == 1

    def test_a_partial_upgrade_finishes_the_transaction_then_reports(self, tmp_path):
        result, run = self._invoke(
            [_ok(), _ok(), _ok(), _ok(), _ok()], installed="0.107.1", target="0.107.2",
            version="0.107.0",
        )
        assert result.exit_code == 4, result.output
        assert "Upgraded to v0.107.1. The package index does not serve v0.107.2 yet." in result.output
        assert "Upgrade complete" not in result.output

    def test_reaching_the_target_is_complete(self, tmp_path):
        result, _run = self._invoke(
            [_ok(), _ok(), _ok(), _ok(), _ok()], installed="0.107.1", target="0.107.1",
        )
        assert result.exit_code == 0, result.output
        assert "Upgrade complete." in result.output

    def test_an_unknown_target_keeps_the_old_behavior(self, tmp_path):
        result, _run = self._invoke(
            [_ok(), _ok(), _ok(), _ok(), _ok()], installed="0.107.0", target=None,
        )
        assert result.exit_code == 0, result.output
        assert "Upgrade complete." in result.output

    def test_the_status_record_names_the_real_target(self, tmp_path):
        import json

        from jacked.service import update_status as us

        self._invoke([_ok()], installed="0.107.0", target="0.107.1")
        data = json.loads(us.UPDATE_STATUS_FILE.read_text())
        assert data["to_version"] == "0.107.1"
        assert data["overall"] == "failed"
        assert "does not serve v0.107.1" in data["error"]

    @staticmethod
    def _real_target(json_api, simple_index):
        """The REAL target lookup, with only the two index probes replaced."""
        with patch("jacked.version_check.get_latest_pypi_version", return_value=json_api), \
                patch("jacked.version_check.get_latest_from_simple_index",
                      return_value=simple_index):
            return upgrade_guard._probe_index_versions_impl().target

    def test_pin_166i_a_lagging_simple_index_stays_detectable(self):
        """#166i (commit 26227f8) must not come back: with the JSON API ahead
        of the simple index, the target is the newer release, so the install
        of the older build reads as index lag, not as "Upgrade complete"."""
        from jacked import cli

        target = self._real_target("0.111.0", "0.110.2")
        assert target == "0.111.0"
        assert cli._index_lag(installed="0.110.2", target=target) is True

    def test_pin_g3_a_lagging_json_api_is_not_index_lag(self):
        """G3 (2026-11-02): the JSON API still said 0.110.1 and uv installed
        0.110.2 from the simple index. The target names 0.110.2, and the
        install is complete, not lagging."""
        from jacked import cli

        target = self._real_target("0.110.1", "0.110.2")
        assert target == "0.110.2"
        assert cli._index_lag(installed="0.110.2", target=target) is False


def test_status_succeed_shim_reports_index_lag(tmp_path):
    import json

    from jacked.cli import main
    from jacked.service import update_status as us

    us.init_or_adopt_status(us.UPDATE_STATUS_FILE, from_version="0.107.0",
                            to_version="0.107.1", method="uv")
    with patch("jacked.cli._installed_package_version", return_value="0.107.0"):
        result = CliRunner().invoke(main, ["_update_status_succeed", "--target", "0.107.1",
                                           "--previous", "0.107.0"])
    assert result.exit_code == 4
    assert "Already on v0.107.0. The package index does not serve v0.107.1 yet" in result.output
    assert json.loads(us.UPDATE_STATUS_FILE.read_text())["overall"] == "failed"
    with patch("jacked.cli._installed_package_version", return_value="0.107.1"):
        result = CliRunner().invoke(main, ["_update_status_succeed", "--target", "0.107.1"])
    assert result.exit_code == 0
    assert json.loads(us.UPDATE_STATUS_FILE.read_text())["overall"] == "succeeded"



def test_status_succeed_shim_never_calls_an_older_build_an_upgrade(tmp_path):
    """#295i, Windows: the batch's last step closes the record. An install
    that is older than the build it replaced is a failure, never
    "Upgraded to" and never "succeeded"."""
    import json

    from jacked.cli import main
    from jacked.service import update_status as us

    us.init_or_adopt_status(us.UPDATE_STATUS_FILE, from_version="0.111.2",
                            to_version="next", method="uv")
    with patch("jacked.cli._installed_package_version", return_value="0.111.1"):
        result = CliRunner().invoke(main, ["_update_status_succeed", "--target", "0.111.2",
                                           "--previous", "0.111.2"])
    assert result.exit_code == 1, result.output
    assert "Upgraded to" not in result.output
    assert "The install is v0.111.1, which is older than v0.111.2." in result.output
    data = json.loads(us.UPDATE_STATUS_FILE.read_text())
    assert data["overall"] == "failed"
    assert "older than v0.111.2" in data["error"]


def test_a_reinstall_of_the_running_version_keeps_next_as_the_status_target(tmp_path):
    """The update page treats a running build equal to to_version as done, so
    a target that is not newer than the running build is not recorded."""
    import json

    from jacked.service import update_status as us

    TestIndexLag()._invoke([_ok(), _ok(), _ok(), _ok(), _ok()], installed="0.107.1",
                           target="0.107.1", version="0.107.1")
    assert json.loads(us.UPDATE_STATUS_FILE.read_text())["to_version"] == "next"


class TestTargetLookup:
    """The real index probe (the autouse stub is bypassed here).

    The target is the newest release that the JSON API or the simple index
    names. Every test replaces BOTH probes: no test reaches PyPI.
    """

    @staticmethod
    def _probe(name, answer):
        """Replace one index probe."""
        return patch(f"jacked.version_check.{name}", return_value=answer)

    def _lookup(self, json_api, simple_index):
        """The real lookup with the JSON API and simple index answers given."""
        with self._probe("get_latest_pypi_version", json_api), \
                self._probe("get_latest_from_simple_index", simple_index):
            return upgrade_guard._probe_index_versions_impl().target

    def test_a_lagging_json_api_does_not_hide_the_version_uv_installs(self):
        """2026-11-02: the JSON API still said 0.110.1, the simple index
        served 0.110.2, and uv installed 0.110.2."""
        assert self._lookup("0.110.1", "0.110.2") == "0.110.2"

    def test_a_lagging_simple_index_keeps_the_newer_json_api_target(self):
        """#166i: the simple index can lag a release. The target stays the
        JSON API's newer answer, so the upgrade can report that the index
        does not serve it yet instead of "Upgrade complete"."""
        assert self._lookup("0.111.0", "0.110.2") == "0.111.0"

    def _lookup_over_network(self, json_api, simple_index):
        """The real lookup with the real probes: only the network is replaced.

        An ``OSError`` answer fails that index's request. The probes guard
        themselves, so this reaches the failure path that production reaches.
        """
        import json
        from unittest.mock import MagicMock

        def urlopen(request, timeout=None):
            is_json_api = request.full_url.endswith("/json")
            answer = json_api if is_json_api else simple_index
            if isinstance(answer, BaseException):
                raise answer
            body = {"info": {"version": answer}} if is_json_api else {
                "files": [{"filename": f"claude_jacked-{answer}.tar.gz"}]
            }
            response = MagicMock()
            response.read.return_value = json.dumps(body).encode()
            response.__enter__.return_value = response
            return response

        with patch("urllib.request.urlopen", side_effect=urlopen):
            return upgrade_guard._probe_index_versions_impl().target

    @staticmethod
    def _probe_failures(caplog):
        """The DEBUG lines that the probes wrote, then clear the capture.

        A line names the probe and the error class only. The message of an
        error can hold the index URL, so the line and the record carry no
        message and no traceback.
        """
        import logging

        lines = []
        for record in caplog.records:
            if record.name == "jacked.version_check" and record.levelno == logging.DEBUG:
                assert record.exc_info is None, record.getMessage()
                lines.append(record.getMessage())
        caplog.clear()
        return sorted(lines)

    def test_a_failed_simple_index_does_not_hide_the_json_api_answer(self, caplog):
        caplog.set_level("DEBUG", logger="jacked.version_check")
        assert self._lookup("0.110.2", None) == "0.110.2"
        assert self._probe_failures(caplog) == []  # no answer is not a failure
        assert self._lookup_over_network("0.110.2", OSError("offline")) == "0.110.2"
        assert self._probe_failures(caplog) == [
            "PyPI probe of the simple index failed: OSError"
        ]

    def test_a_failed_json_api_does_not_hide_the_simple_index_answer(self, caplog):
        caplog.set_level("DEBUG", logger="jacked.version_check")
        assert self._lookup_over_network(OSError("offline"), "0.110.2") == "0.110.2"
        assert self._probe_failures(caplog) == [
            "PyPI probe of the JSON API failed: OSError"
        ]
        assert self._lookup(None, "0.110.2") == "0.110.2"
        assert self._probe_failures(caplog) == []

    def test_both_probes_failing_is_none(self, caplog):
        caplog.set_level("DEBUG", logger="jacked.version_check")
        assert self._lookup(None, None) is None
        assert self._probe_failures(caplog) == []
        assert self._lookup_over_network(OSError("offline"), OSError("offline")) is None
        assert self._probe_failures(caplog) == [
            "PyPI probe of the JSON API failed: OSError",
            "PyPI probe of the simple index failed: OSError",
        ]

    def test_an_answer_that_is_not_a_version_counts_as_no_answer(self):
        assert self._lookup("0.110.2", "garbage-version-string") == "0.110.2"
        assert self._lookup("garbage-version-string", "0.110.2") == "0.110.2"
        assert self._lookup("garbage-version-string", "garbage") is None
        # The JSON API answer is whatever the response holds.
        assert self._lookup(0.2, "0.110.2") == "0.110.2"
        assert self._lookup({"v": 1}, None) is None

    def test_both_probes_use_the_upgrade_timeout(self):
        with self._probe("get_latest_pypi_version", "0.110.2") as json_api, \
                self._probe("get_latest_from_simple_index", "0.110.2") as simple:
            assert upgrade_guard._probe_index_versions_impl().target == "0.110.2"
        json_api.assert_called_once_with(timeout=5.0)
        simple.assert_called_once_with(timeout=5.0)

    def test_an_unsafe_version_string_never_reaches_a_batch(self):
        unsafe = '1.0" & del C:\\x & "'
        assert self._lookup(unsafe, unsafe) is None
        assert self._lookup("0.110.2", unsafe) == "0.110.2"
        assert self._lookup(unsafe, "0.110.2") == "0.110.2"
        # A valid PEP 440 spelling can still hold a character that the batch
        # guard refuses: the result is the normalized version, never the raw
        # answer.
        assert self._lookup(" 0.110.3 ", None) == "0.110.3"
        # A valid version that is longer than the batch guard allows (64
        # characters) is refused by the guard itself.
        too_long = "1." + ".".join(["0"] * 40)
        assert self._lookup(too_long, None) is None

    def test_the_probes_run_at_the_same_time(self):
        """An unreachable index costs one timeout, not two: each probe waits
        for the other at a barrier, which only opens when both run at once."""
        import threading

        barrier = threading.Barrier(2, timeout=5)

        def meets_the_other_probe(answer):
            def probe(timeout):
                barrier.wait()
                return answer
            return probe

        with patch("jacked.version_check.get_latest_pypi_version",
                   side_effect=meets_the_other_probe("0.110.1")), \
                patch("jacked.version_check.get_latest_from_simple_index",
                      side_effect=meets_the_other_probe("0.110.2")):
            assert upgrade_guard._probe_index_versions_impl().target == "0.110.2"


class TestTargetLookupDrivesTheLagReport:
    """`jacked upgrade` end to end with the REAL target lookup: only the two
    index probes and the subprocess calls are replaced."""

    def _invoke(self, json_api, simple_index, installed, version, run_results):
        from jacked.cli import main

        stack = TestUpgradeIsATransaction._patches()
        with (
            stack[0], stack[1], stack[2], stack[3],
            patch("subprocess.Popen"),
            patch("subprocess.run") as run,
            patch("jacked.__version__", version),
            patch("jacked.cli._installed_package_version", return_value=installed),
            patch("jacked.upgrade_guard.probe_index_versions",
                  upgrade_guard._probe_index_versions_impl),
            patch("jacked.version_check.get_latest_pypi_version", return_value=json_api),
            patch("jacked.version_check.get_latest_from_simple_index",
                  return_value=simple_index),
        ):
            run.side_effect = list(run_results)
            result = CliRunner().invoke(main, ["upgrade"])
        return result, run

    def test_a_lagging_simple_index_is_reported_not_called_complete(self):
        """#166i (0.107.0 -> 0.107.1): the simple index still served 0.107.0,
        so uv reinstalled it. The service is not touched."""
        result, run = self._invoke("0.107.1", "0.107.0", installed="0.107.0",
                                   version="0.107.0", run_results=[_ok()])
        assert result.exit_code == 4, result.output
        assert "Target version: v0.107.1 (PyPI)" in result.output
        assert ("Already on v0.107.0. The package index does not serve v0.107.1 yet."
                in result.output)
        assert "Upgrade complete" not in result.output
        assert run.call_count == 1

    def test_a_lagging_json_api_names_the_build_uv_installs(self):
        """G3 (2026-11-02): the JSON API still said 0.110.1, the simple index
        served 0.110.2, and uv installed 0.110.2."""
        result, _run = self._invoke("0.110.1", "0.110.2", installed="0.110.2",
                                    version="0.110.1", run_results=[_ok()] * 5)
        assert result.exit_code == 0, result.output
        assert "Target version: v0.110.2 (PyPI)" in result.output
        assert "Target version: v0.110.1" not in result.output
        assert "Upgrade complete." in result.output


class TestNoDowngrade:
    """#295i: `jacked upgrade` never moves to an older version.

    On 2026-11-04 the JSON API named 0.111.2 while the simple index (the one
    uv reads) still served 0.111.1, and the upgrade replaced 0.111.2 with
    0.111.1 and called it "upgraded".
    """

    REFUSAL = (
        "Nothing to upgrade. The package index serves v0.111.1. "
        "The installed version is v0.111.2."
    )

    def _invoke(self, versions, installed="0.111.2", run_results=(), platform="darwin",
                post_install=None):
        """Run `jacked upgrade` with the index answers given as IndexVersions.

        ``installed`` is the version on disk before the install. ``post_install``
        is the version on disk after it (default: unchanged).
        """
        from jacked.cli import main

        stack = TestUpgradeIsATransaction._patches()
        disk = [installed]

        def run(cmd, *args, **kwargs):
            if post_install is not None and "install" in cmd and cmd[0] == "/fake/uv":
                disk[0] = post_install
            return outcomes.pop(0)

        outcomes = list(run_results)
        with (
            patch("sys.platform", platform),
            stack[1], stack[2], stack[3],
            patch("subprocess.Popen") as popen,
            patch("subprocess.run", side_effect=run) as run_mock,
            patch("jacked.__version__", installed),
            patch("jacked.cli._installed_package_version", side_effect=lambda: disk[0]),
            patch("jacked.upgrade_guard.probe_index_versions", return_value=versions),
            patch("jacked.cli._spawn_windows_upgrade_helper") as helper,
        ):
            result = CliRunner().invoke(main, ["upgrade"])
        return result, run_mock, popen, helper

    def test_pin_295i_an_older_index_runs_no_install_and_says_so(self):
        from jacked.service import update_status as us

        result, run, popen, _helper = self._invoke(
            IndexVersions(target="0.111.2", installable="0.111.1")
        )
        assert result.exit_code == 0, result.output
        assert self.REFUSAL in " ".join(result.output.split())
        assert "upgraded" not in result.output.lower()
        run.assert_not_called()
        popen.assert_not_called()
        # Nothing started, so no update is recorded and no lock was claimed.
        assert not us.UPDATE_STATUS_FILE.exists()

    def test_an_older_index_and_a_newer_unserved_target_is_index_lag(self):
        """The JSON API names a release the simple index does not serve yet,
        and the simple index serves an older build than the installed one."""
        from jacked.cli import EXIT_INDEX_LAG

        result, run, _popen, _helper = self._invoke(
            IndexVersions(target="0.112.0", installable="0.111.1")
        )
        assert result.exit_code == EXIT_INDEX_LAG, result.output
        output = " ".join(result.output.split())
        assert self.REFUSAL in output
        assert "The package index does not serve v0.112.0 yet. Try again in a few minutes." in output
        run.assert_not_called()

    def test_the_windows_helper_is_never_spawned_for_a_downgrade(self):
        result, run, popen, helper = self._invoke(
            IndexVersions(target="0.111.2", installable="0.111.1"), platform="win32"
        )
        assert result.exit_code == 0, result.output
        assert self.REFUSAL in " ".join(result.output.split())
        helper.assert_not_called()
        run.assert_not_called()
        popen.assert_not_called()

    def test_same_version_reinstalls_with_the_installed_version_as_a_floor(self):
        result, run, _popen, _helper = self._invoke(
            IndexVersions(target="0.111.2", installable="0.111.2"), run_results=[_ok()] * 5,
        )
        assert result.exit_code == 0, result.output
        assert "Upgrade complete." in result.output
        assert run.call_args_list[0][0][0] == [
            "/fake/uv", "tool", "install", "claude-jacked[tray]>=0.111.2", "--force", "--refresh",
        ]
        assert '$ uv tool install "claude-jacked[tray]>=0.111.2" --force --refresh' in " ".join(
            result.output.split()
        )

    def test_the_windows_helper_gets_the_floored_command(self):
        result, _run, _popen, helper = self._invoke(
            IndexVersions(target="0.111.2", installable="0.111.2"), platform="win32"
        )
        assert result.exit_code == 0, result.output
        cmd, label = helper.call_args[0][0], helper.call_args[0][1]
        assert "claude-jacked[tray]>=0.111.2" in cmd
        assert '"claude-jacked[tray]>=0.111.2"' in label

    def test_an_offline_index_still_installs_with_the_floor(self):
        result, run, _popen, _helper = self._invoke(IndexVersions(), run_results=[_ok()] * 5)
        assert result.exit_code == 0, result.output
        assert "claude-jacked[tray]>=0.111.2" in run.call_args_list[0][0][0]

    def test_a_downgrade_that_slips_past_the_floor_is_rolled_back_not_reported_upgraded(self, tmp_path):
        """Defense in depth: if an installer ever ignores the floor, the
        post-install check must not print "Upgraded to" an older build."""
        with patch("jacked.service.updater.RECOVERY_FILE", tmp_path / "failed.txt"):
            result, run, _popen, _helper = self._invoke(
                IndexVersions(target="0.111.2", installable="0.111.2"),
                post_install="0.111.1",
                run_results=[_ok()] * 4,  # install, rollback install, migrate, restart
            )
        assert result.exit_code == 1, result.output
        output = " ".join(result.output.split())
        assert "Upgraded to" not in output
        assert "Upgrade complete" not in output
        assert "older than v0.111.2" in output
        argvs = [call[0][0] for call in run.call_args_list]
        assert ["/fake/jacked", "service", "preflight", "--timeout", "120"] not in argvs
        assert argvs[1] == [
            "/fake/uv", "tool", "install", "claude-jacked[tray]==0.111.2", "--force", "--refresh",
        ]
        import json

        from jacked.service import update_status as us

        data = json.loads(us.UPDATE_STATUS_FILE.read_text())
        assert data["overall"] == "failed"
        assert "older than v0.111.2" in data["error"]

    def test_the_real_probe_end_to_end(self):
        """Only the two index probes are replaced: the 2026-11-04 answers."""
        from jacked.cli import main

        stack = TestUpgradeIsATransaction._patches()
        with (
            stack[0], stack[1], stack[2], stack[3],
            patch("subprocess.Popen") as popen,
            patch("subprocess.run") as run,
            patch("jacked.__version__", "0.111.2"),
            patch("jacked.cli._installed_package_version", return_value="0.111.2"),
            patch("jacked.upgrade_guard.probe_index_versions",
                  upgrade_guard._probe_index_versions_impl),
            patch("jacked.version_check.get_latest_pypi_version", return_value="0.111.2"),
            patch("jacked.version_check.get_latest_from_simple_index", return_value="0.111.1"),
        ):
            result = CliRunner().invoke(main, ["upgrade"])
        assert result.exit_code == 0, result.output
        assert self.REFUSAL in " ".join(result.output.split())
        run.assert_not_called()
        popen.assert_not_called()


# ---------------------------------------------------------------------------
# #178i: an interrupted upgrade never leaves the status stuck or the service down
# ---------------------------------------------------------------------------


def _UpgradeInterruptedFactory(name):
    from jacked.cli import _UpgradeInterrupted

    return _UpgradeInterrupted(name)


class TestInterruptedUpgrade:
    def _invoke(self, interrupt, port_free=True, restart_ok=True, args=(),
                restart_effect=None, extra=()):
        """Run `jacked upgrade` where the settings migration step raises
        ``interrupt`` (a Ctrl-C, a signal, a crash)."""
        from jacked.cli import main

        stack = TestUpgradeIsATransaction._patches()
        restart = MagicMock(side_effect=restart_effect or (lambda argv, timeout: 0 if restart_ok else 1))

        def tree(argv, *, timeout, log_fh=None, relay=False):
            # The restart after an interrupt is the call under test; every
            # other child (the package install) runs through subprocess.run.
            if argv[1:] == ["service", "restart"]:
                return restart(argv, timeout)
            import subprocess as _subprocess

            return _subprocess.run(argv, check=False).returncode
        with (
            stack[0], stack[1], stack[2], stack[3],
            patch("subprocess.Popen"),
            patch("subprocess.run") as run,
            patch("jacked.__version__", "0.107.0"),
            patch("jacked.cli._installed_package_version", return_value="0.107.1"),
            patch("jacked.service.updater.run_migrate_settings", side_effect=interrupt),
            patch("jacked.service.process.is_port_available", return_value=port_free),
            patch("jacked.service.updater.run_process_tree", side_effect=tree),
            contextlib.ExitStack() as extras,
        ):
            for cm in extra:
                extras.enter_context(cm)
            run.side_effect = [_ok(), _ok("[OK] Service contract OK")]
            result = CliRunner().invoke(main, ["upgrade", *args])
        return result, restart

    @pytest.mark.parametrize("interrupt, code, kind", [
        (KeyboardInterrupt(), 130, "Ctrl-C"),
        (None, 143, "SIGTERM"),
        (RuntimeError("boom"), 1, "RuntimeError"),
    ])
    def test_the_status_closes_and_the_recovery_is_written(self, tmp_path, interrupt, code, kind):
        import json

        from jacked.cli import _UpgradeInterrupted
        from jacked.service import update_status as us
        from jacked.service.updater import RECOVERY_FILE

        result, _restart = self._invoke(interrupt or _UpgradeInterrupted("SIGTERM"))
        assert result.exit_code == code, result.output
        data = json.loads(us.UPDATE_STATUS_FILE.read_text())
        assert data["overall"] == "failed"
        assert f"interrupted ({kind}) during migrating_settings" in data["error"]
        assert data["recovery"] == "jacked install --force && jacked service restart"
        assert "jacked install --force" in RECOVERY_FILE.read_text()

    def test_a_service_that_is_down_is_started_again(self):
        """Through the CLI installed now, in a fresh interpreter: this process
        may hold the old build, whose contract refuses the new artifact."""
        result, restart = self._invoke(KeyboardInterrupt(), port_free=True)
        restart.assert_called_once()
        argv = restart.call_args.args[0]
        assert argv[1:] == ["service", "restart"]
        assert "started again" in result.output

    def test_a_failed_restart_is_reported(self):
        result, _restart = self._invoke(KeyboardInterrupt(), port_free=True, restart_ok=False)
        assert "did not start (jacked service restart exit 1)" in result.output

    def test_without_an_installed_cli_the_in_process_restart_runs(self):
        from jacked.cli import _restart_after_interrupt

        native = MagicMock(return_value=(True, "kickstarted"))
        tree = MagicMock()
        with (
            patch("jacked.service.process.is_port_available", return_value=True),
            patch("jacked.findbin.find_bin", return_value=None),
            patch("jacked.service.platform.native_restart", native),
            patch("jacked.service.updater.run_process_tree", tree),
        ):
            assert _restart_after_interrupt() == (True, "kickstarted")
        tree.assert_not_called()

    def test_a_closed_terminal_never_stops_the_restart(self):
        """SIGHUP after the terminal closed: console output raises OSError.
        The restart runs first, and output errors never escape the guard."""
        import jacked.cli as cli_mod
        from jacked.cli import (
            _upgrade_interrupted,
            _UpgradeInterrupted,
            _UpgradeRequest,
        )

        request = _UpgradeRequest(cmd=["uv"], label="uv", extras="", skip_service=False,
                                  pid_file=None)
        broken = MagicMock(side_effect=OSError(5, "Input/output error"))
        restart = MagicMock(return_value=(True, "ok"))
        with (
            patch.object(cli_mod.console, "print", broken),
            patch("jacked.cli._restart_after_interrupt", restart),
        ):
            code = _upgrade_interrupted(_UpgradeInterrupted("SIGHUP"), request)
        assert code == 143
        restart.assert_called_once()
        assert broken.called  # output was attempted and its error swallowed

    def test_a_second_signal_during_the_repair_is_ignored(self):
        import json
        import os
        import signal

        from jacked.service import update_status as us

        if os.name != "posix":
            pytest.skip("POSIX signals")

        def restart_with_a_second_signal(argv, timeout):
            os.kill(os.getpid(), signal.SIGTERM)
            os.kill(os.getpid(), signal.SIGINT)
            return 0

        before = signal.getsignal(signal.SIGINT)
        result, _restart = self._invoke(
            KeyboardInterrupt(), port_free=True, restart_effect=restart_with_a_second_signal,
        )
        assert result.exit_code == 130, result.output
        assert "started again" in result.output
        assert json.loads(us.UPDATE_STATUS_FILE.read_text())["overall"] == "failed"
        assert signal.getsignal(signal.SIGINT) == before

    def test_a_running_service_is_left_alone(self):
        _result, restart = self._invoke(KeyboardInterrupt(), port_free=False)
        restart.assert_not_called()

    def test_skip_service_never_starts_the_service(self):
        _result, restart = self._invoke(KeyboardInterrupt(), port_free=True, args=("--skip-service",))
        restart.assert_not_called()

    def test_a_real_sigterm_reaches_the_guard(self, tmp_path):
        """The handler is installed for the transaction: an actual SIGTERM to
        this process during the migration becomes the guarded interrupt."""
        import os
        import signal

        finished = []

        def send_sigterm(*args, **kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
            finished.append(True)  # the migration ran to its end
            return (0, None)

        if not hasattr(signal, "SIGTERM") or os.name != "posix":
            pytest.skip("POSIX signals")
        before = signal.getsignal(signal.SIGTERM)
        result, _native = self._invoke(send_sigterm)
        assert result.exit_code == 143, result.output
        assert finished == [True]  # held until the child step returned
        assert signal.getsignal(signal.SIGTERM) == before  # restored afterwards

    def test_a_sigterm_during_the_package_install_waits_for_it(self, tmp_path):
        """subprocess.run kills its child when an exception interrupts it, so a
        signal during `uv tool install` is held until the install exits. The
        guard then closes the status in the install phase."""
        import json
        import os
        import signal

        from jacked.cli import main
        from jacked.service import update_status as us

        if not hasattr(signal, "SIGTERM") or os.name != "posix":
            pytest.skip("POSIX signals")
        finished = []

        def install(*args, **kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
            finished.append(True)
            return _ok()

        stack = TestUpgradeIsATransaction._patches()
        with (
            stack[0], stack[1], stack[2], stack[3],
            patch("subprocess.Popen"),
            patch("subprocess.run", side_effect=install) as run,
            patch("jacked.__version__", "0.107.0"),
            patch("jacked.service.process.is_port_available", return_value=False),
        ):
            result = CliRunner().invoke(main, ["upgrade"])
        assert result.exit_code == 143, result.output
        assert finished == [True]
        assert run.call_count == 1  # no step ran after the held signal
        data = json.loads(us.UPDATE_STATUS_FILE.read_text())
        assert "interrupted (SIGTERM) during installing_package" in data["error"]


class TestDeferUpgradeSignals:
    def test_a_held_signal_raises_when_the_outer_block_ends(self):
        from jacked.cli import (
            _UPGRADE_SIGNALS,
            _defer_upgrade_signals,
            _UpgradeInterrupted,
        )

        with pytest.raises(_UpgradeInterrupted, match="SIGHUP"), _defer_upgrade_signals():
            with _defer_upgrade_signals():
                _UPGRADE_SIGNALS["pending"] = "SIGHUP"
            assert _UPGRADE_SIGNALS["pending"] == "SIGHUP"  # still held
        assert _UPGRADE_SIGNALS == {"defer": 0, "pending": None}

    def test_no_signal_means_no_raise(self):
        from jacked.cli import _UPGRADE_SIGNALS, _defer_upgrade_signals

        with _defer_upgrade_signals():
            pass
        assert _UPGRADE_SIGNALS == {"defer": 0, "pending": None}
