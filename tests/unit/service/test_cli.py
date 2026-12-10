"""Tests for jacked service CLI commands."""

import sys
from unittest.mock import MagicMock, patch
from click.testing import CliRunner
import pytest


def _ready_status(*_args, **_kwargs):
    return {"state": "running", "port": 8321}


def _legacy_plist(host: str, port: int = 8321) -> str:
    """A pre-M5 launchd plist with a baked --host, as installs used to write."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "    <key>Label</key>\n"
        "    <string>ai.hank.jacked</string>\n"
        "    <key>ProgramArguments</key>\n"
        "    <array>\n"
        "        <string>/usr/local/bin/jacked</string>\n"
        "        <string>service</string>\n"
        "        <string>start</string>\n"
        f"        <string>--host</string>\n"
        f"        <string>{host}</string>\n"
        "        <string>--port</string>\n"
        f"        <string>{port}</string>\n"
        "    </array>\n"
        "</dict>\n"
        "</plist>\n"
    )


def _mem_db(monkeypatch):
    """One shared in-memory settings DB behind every Database() construction."""
    from jacked.web.database import Database

    db = Database(":memory:")
    monkeypatch.setattr("jacked.web.database.Database", lambda *a, **k: db)
    return db


class TestSpawnServiceDetachedArgv:
    """argv honesty: `--host` appears ONLY when the caller passed an explicit
    host. Omitting it lets the detached child re-resolve its bind from the DB,
    which is what makes upgrade/autostart restarts honor the GUI toggle."""

    @patch("jacked.findbin.find_bin", return_value="/fake/jacked")
    @patch("subprocess.Popen")
    def test_no_host_omits_host_flag(self, mock_popen, _mock_find):
        from jacked.cli import _spawn_service_detached

        _spawn_service_detached(None, 8321)
        args = mock_popen.call_args[0][0]
        assert "--host" not in args
        assert "service" in args and "start" in args
        assert "--port" in args
        assert "8321" in args

    @patch("jacked.findbin.find_bin", return_value="/fake/jacked")
    @patch("subprocess.Popen")
    def test_explicit_host_includes_host_flag(self, mock_popen, _mock_find):
        from jacked.cli import _spawn_service_detached

        _spawn_service_detached("0.0.0.0", 8321)
        args = mock_popen.call_args[0][0]
        assert "--host" in args
        assert args[args.index("--host") + 1] == "0.0.0.0"
        assert "--port" in args
        assert "8321" in args

    def test_windows_pythonw_spawn_is_isolated(self, tmp_path, monkeypatch):
        """The Windows service runs `pythonw -I -m jacked`. Without -I, `-m`
        imports a jacked/ folder in the launch directory: on the v0.115.0
        upgrade that was a repo checkout at 0.114.0, the restart never saw
        0.115.0, and the rollback broke the install (#392)."""
        from jacked.cli import _spawn_service_detached

        (tmp_path / "pythonw.exe").write_text("")
        monkeypatch.setattr("sys.platform", "win32")
        monkeypatch.setattr("sys.executable", str(tmp_path / "python.exe"))
        monkeypatch.setattr("jacked.service.CLAUDE_DIR", tmp_path)
        with (
            patch("jacked.findbin.find_bin", return_value="/fake/jacked"),
            patch("subprocess.Popen") as mock_popen,
        ):
            _spawn_service_detached(None, 8321)
        args = mock_popen.call_args[0][0]
        assert args[:4] == [str(tmp_path / "pythonw.exe"), "-I", "-m", "jacked"]


class TestWebuxHostResolution:
    """webux resolves its bind via resolve_bind and feeds JACKED_HOST from the
    plan's primary_host; --reload stays single-host and ignores the DB."""

    def test_webux_sets_jacked_host_from_plan_and_passes_sockets(self, monkeypatch):
        import os
        import uvicorn
        from jacked.cli import main
        from jacked.service.bind import BindPlan

        plan = BindPlan(
            mode="tailscale",
            addresses=("127.0.0.1", "100.64.1.2"),
            port=8321,
            primary_host="100.64.1.2",
            tailscale_ip="100.64.1.2",
        )
        captured = {}

        class _FakeServer:
            def __init__(self, config):
                captured["config"] = config

            def run(self, sockets=None):
                captured["sockets"] = sockets

        monkeypatch.setattr("jacked.service.bind.resolve_bind", lambda h, p: plan)
        monkeypatch.setattr(
            "jacked.service.bind.create_sockets", lambda _plan: ["S1", "S2"]
        )
        monkeypatch.setattr(uvicorn, "Config", lambda *a, **k: {"a": a, "k": k})
        monkeypatch.setattr(uvicorn, "Server", _FakeServer)
        # setenv so monkeypatch restores JACKED_HOST at teardown (webux mutates
        # os.environ directly, which would otherwise leak into other tests).
        monkeypatch.setenv("JACKED_HOST", "sentinel")

        result = CliRunner().invoke(main, ["webux", "--no-browser"])
        assert result.exit_code == 0, result.output
        assert os.environ["JACKED_HOST"] == "100.64.1.2"
        assert captured["sockets"] == ["S1", "S2"]
        # The Tailscale URL is surfaced to the user.
        assert "100.64.1.2" in result.output

    def test_webux_reload_is_single_host_and_skips_resolve_bind(self, monkeypatch):
        import os
        import uvicorn
        from jacked.cli import main

        captured = {}
        monkeypatch.setattr(
            uvicorn, "run", lambda *a, **k: captured.update(args=a, kwargs=k)
        )

        def _boom(*a, **k):
            raise AssertionError("resolve_bind must not run on the --reload path")

        monkeypatch.setattr("jacked.service.bind.resolve_bind", _boom)
        monkeypatch.setenv("JACKED_HOST", "sentinel")

        result = CliRunner().invoke(main, ["webux", "--no-browser", "--reload"])
        assert result.exit_code == 0, result.output
        assert os.environ["JACKED_HOST"] == "127.0.0.1"
        assert captured["kwargs"]["reload"] is True


class TestServiceStatus:
    def test_status_when_not_running(self, tmp_path, absent_autostart):
        from jacked.cli import main

        runner = CliRunner()
        pid_file = tmp_path / "nope.pid"
        with patch("jacked.service.PID_FILE", pid_file):
            result = runner.invoke(main, ["service", "status"])
        assert result.exit_code == 0
        assert "stopped" in result.output.lower()
        # ABSENT autostart renders as "disabled" (jacked/cli.py service_status).
        assert "Autostart: disabled" in result.output

    def test_status_when_running(self, tmp_path, absent_autostart):
        from types import SimpleNamespace
        from jacked.cli import main

        runner = CliRunner()
        with (
            patch(
                "jacked.service.lifecycle.discover_service",
                return_value=SimpleNamespace(source="manifest", reason=""),
            ),
            patch(
                "jacked.service.ipc.send_native_control",
                return_value={
                    "ok": True,
                    "result": {
                        "state": "running",
                        "quarantine": False,
                        "build_version": "test",
                        "protocol_version": 2,
                        "generation": "abc",
                        "port": 8321,
                    },
                },
            ),
        ):
            result = runner.invoke(main, ["service", "status"])
        assert result.exit_code == 0
        assert "running" in result.output.lower()
        assert "8321" in result.output

    def test_status_reports_starting_without_dashboard_claim(self, absent_autostart):
        from types import SimpleNamespace

        from jacked.cli import main

        with (
            patch(
                "jacked.service.lifecycle.discover_service",
                return_value=SimpleNamespace(source="manifest", reason=""),
            ),
            patch(
                "jacked.service.ipc.send_native_control",
                return_value={
                    "ok": True,
                    "result": {
                        "state": "starting",
                        "build_version": "test",
                        "protocol_version": 2,
                        "generation": "abc",
                        "port": 8321,
                    },
                },
            ),
        ):
            result = CliRunner().invoke(main, ["service", "status"])

        assert result.exit_code == 0
        assert "starting" in result.output.lower()
        assert "Dashboard:" not in result.output

    @pytest.mark.parametrize(
        "extra, shown",
        [
            ({"tray_menu_available": False}, True),
            ({"tray_menu_available": True}, False),
            ({"tray_menu_available": None}, False),
            ({}, False),  # a service from before the field existed
        ],
        ids=["no-menu", "menu", "unknown", "older-service"],
    )
    def test_status_names_a_tray_without_a_menu(self, absent_autostart, extra, shown):
        """#232i: on the pystray Xorg backend the tray has no menu. Status
        says so and names the left click. Only an explicit False prints it."""
        from types import SimpleNamespace

        from jacked.cli import main

        state = {
            "state": "running",
            "quarantine": False,
            "build_version": "test",
            "protocol_version": 2,
            "generation": "abc",
            "port": 8321,
            **extra,
        }
        with (
            patch(
                "jacked.service.lifecycle.discover_service",
                return_value=SimpleNamespace(source="manifest", reason=""),
            ),
            patch(
                "jacked.service.ipc.send_native_control",
                return_value={"ok": True, "result": state},
            ),
        ):
            result = CliRunner().invoke(main, ["service", "status"])

        assert result.exit_code == 0, result.output
        line = (
            "Tray menu: unavailable (pystray Xorg backend); left-click the "
            "icon opens the dashboard"
        )
        assert (line in _flat(result.output)) is shown
        assert ("Tray menu" in result.output) is shown

    def test_status_preserves_unknown_autostart_truth(self):
        from types import SimpleNamespace

        from jacked.cli import main
        from jacked.service.autostart import AutostartInspection, AutostartState

        with (
            patch(
                "jacked.service.lifecycle.discover_service",
                return_value=SimpleNamespace(source="default", reason="", port=None),
            ),
            patch(
                "jacked.service.platform.inspect_autostart",
                return_value=AutostartInspection(
                    AutostartState.UNKNOWN, "launchd unavailable"
                ),
            ),
        ):
            result = CliRunner().invoke(main, ["service", "status"])

        assert "Autostart: unknown" in result.output
        assert "Autostart: disabled" not in result.output

    def test_status_reports_healthy_legacy_without_claiming_control(
        self, absent_autostart
    ):
        from types import SimpleNamespace

        from jacked.cli import main

        with patch(
            "jacked.service.lifecycle.discover_service",
            return_value=SimpleNamespace(
                source="legacy", reason="", host="127.0.0.1", port=8321
            ),
        ):
            result = CliRunner().invoke(main, ["service", "status"])

        assert result.exit_code == 0, result.output
        assert "legacy service running" in result.output.lower()
        assert "control unavailable" in result.output.lower()


class TestServiceStop:
    def test_stop_when_not_running(self, tmp_path):
        from jacked.cli import main

        runner = CliRunner()
        pid_file = tmp_path / "nope.pid"
        with patch("jacked.service.PID_FILE", pid_file):
            result = runner.invoke(main, ["service", "stop"])
        assert result.exit_code == 0
        assert "not running" in result.output.lower()

    @patch(
        "jacked.service.ipc.send_native_control",
        return_value={"ok": True, "result": {"accepted": True}},
    )
    def test_stop_reports_ok_on_clean_stop(self, mock_control):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.manifest.write_text("{}")
        runner = CliRunner()
        result = runner.invoke(main, ["service", "stop"])
        assert result.exit_code == 0
        assert "ok" in result.output.lower()
        mock_control.assert_called_once()

    def test_stop_refuses_legacy_pid_only_evidence(self):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.legacy_pid.write_text("123\n8321")
        runner = CliRunner()
        with patch(
            "jacked.service.legacy.resolve_active_legacy_service",
            return_value=MagicMock(pid=123, port=8321),
        ):
            result = runner.invoke(main, ["service", "stop"])
        assert result.exit_code != 0
        assert "refusing pid-only" in result.output.lower()

    def test_stop_ignores_stale_v2_compatibility_pid(self):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.legacy_pid.write_text("123\n8321\njacked-v2\n")

        result = CliRunner().invoke(main, ["service", "stop"])

        assert result.exit_code == 0, result.output
        assert "not running" in result.output.lower()

    def test_stop_ignores_reused_unhealthy_legacy_pid_without_signal(self):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.legacy_pid.write_text("4242\n8321\n")
        with (
            patch("jacked.service.process.is_process_alive", return_value=True),
            patch("jacked.service.legacy.probe_legacy_health", return_value=False),
            patch("jacked.service.ipc.send_native_control") as control,
        ):
            result = CliRunner().invoke(main, ["service", "stop"])

        assert result.exit_code == 0, result.output
        assert "not running" in result.output.lower()
        control.assert_not_called()

    @patch(
        "jacked.service.ipc.send_native_control",
        side_effect=OSError("unavailable"),
    )
    def test_stop_exits_nonzero_when_control_fails(self, mock_control):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.manifest.write_text("{}")
        runner = CliRunner()
        result = runner.invoke(main, ["service", "stop"])
        assert result.exit_code != 0
        assert "no process was" in result.output.lower()
        assert "signalled" in result.output.lower()


@pytest.fixture
def tray_service_can_start(monkeypatch):
    """Pin the check of `jacked service install` to "the tray service can start".

    tests/unit/service/test_tray_install.py tests the check itself. These tests
    are about what the install does after it. Without the pin they fail where
    the check refuses: a runner with no display (the Linux CI leg) or no
    pystray.
    """
    monkeypatch.setattr("jacked.cli._tray_service_can_start_here", lambda: True)


@pytest.mark.usefixtures("tray_service_can_start")
class TestServiceInstall:
    @pytest.fixture(autouse=True)
    def _service_becomes_ready(self, monkeypatch):
        monkeypatch.setattr("jacked.cli._wait_owned_service_ready", _ready_status)

    @patch("jacked.service.lifecycle.provision_service_contract")
    @patch("jacked.service.lifecycle.install_native_owned")
    def test_install_calls_platform(self, mock_install, mock_provision):
        from jacked.cli import main
        from jacked.service.spec import SupervisorKind

        spec = MagicMock(supervisor=SupervisorKind.LAUNCHD)
        mock_provision.return_value = (spec, {})
        mock_install.return_value = MagicMock(ok=True, reason="installed")
        runner = CliRunner()
        result = runner.invoke(main, ["service", "install"])
        assert result.exit_code == 0
        mock_install.assert_called_once()
        assert "Autostart registered" in result.output


class TestServiceUninstall:
    @patch("jacked.service.lifecycle.provision_service_contract")
    @patch("jacked.service.lifecycle.uninstall_native_owned")
    def test_uninstall_calls_owned_lifecycle(self, mock_uninstall, mock_provision):
        from jacked.cli import main

        mock_provision.return_value = (MagicMock(), {})
        mock_uninstall.return_value = MagicMock(ok=True, reason="removed exact task")
        runner = CliRunner()
        result = runner.invoke(main, ["service", "uninstall"])
        assert result.exit_code == 0
        mock_uninstall.assert_called_once()
        assert "removed exact task" in result.output

    @patch("jacked.service.lifecycle.provision_service_contract")
    @patch("jacked.service.lifecycle.uninstall_native_owned")
    def test_uninstall_refuses_foreign_artifact(self, mock_uninstall, mock_provision):
        from jacked.cli import main

        mock_provision.return_value = (MagicMock(), {})
        mock_uninstall.return_value = MagicMock(
            ok=False,
            reason=(
                "foreign artifact at /test/jacked.service; run `jacked service recover`"
            ),
        )
        runner = CliRunner()
        result = runner.invoke(main, ["service", "uninstall"])

        assert result.exit_code != 0
        assert "/test/jacked.service" in result.output
        assert "recover" in result.output
        assert "pid or port" in result.output.lower()


@pytest.mark.usefixtures("tray_service_can_start")
class TestServiceInstallError:
    @pytest.fixture(autouse=True)
    def _service_becomes_ready(self, monkeypatch):
        monkeypatch.setattr("jacked.cli._wait_owned_service_ready", _ready_status)

    @patch(
        "jacked.service.lifecycle.provision_service_contract",
        side_effect=ValueError("bad"),
    )
    def test_install_shows_error_when_binary_not_found(self, mock_install):
        """The service is the only job of `service install`: a failed install
        prints its error and exits 1, never 0."""
        from jacked.cli import main

        runner = CliRunner()
        result = runner.invoke(main, ["service", "install"])
        assert result.exit_code == 1, result.output
        assert "Error" in result.output
        assert "safe service install failed" in result.output

    @patch("jacked.service.lifecycle.provision_service_contract")
    @patch("jacked.service.lifecycle.install_native_owned")
    def test_install_shows_ok_on_success(self, mock_install, mock_provision):
        from jacked.cli import main
        from jacked.service.spec import SupervisorKind

        mock_provision.return_value = (MagicMock(supervisor=SupervisorKind.LAUNCHD), {})
        mock_install.return_value = MagicMock(ok=True, reason="installed")
        runner = CliRunner()
        result = runner.invoke(main, ["service", "install"])
        assert result.exit_code == 0, result.output
        assert "OK" in result.output


class TestServiceRecover:
    def test_private_invalid_manifest_is_quarantined_then_recovered(self):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.manifest.write_text("not-json", encoding="utf-8")
        paths.manifest.chmod(0o600)
        from tests.unit.service.supervisor_test_support import _secure_test_path

        _secure_test_path(paths.manifest)
        spec = MagicMock(generation="a" * 64)
        with (
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, {}),
            ),
            patch(
                "jacked.service.lifecycle.native_artifact_path",
                return_value=paths.root / "supervisor",
            ),
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ),
            patch("jacked.cli._wait_owned_service_ready", return_value={"state": "running"}),
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code == 0, result.output
        assert "Quarantined invalid ownership evidence" in result.output
        assert not paths.manifest.exists()
        assert list(paths.root.glob("api-v2.instance.json.invalid-*"))

    def test_active_v2_lease_is_reported_as_recovery_refusal(self):
        from jacked.cli import main
        from jacked.service.instance import ServiceLeaseBusy

        with patch(
            "jacked.service.lifecycle.quarantine_invalid_ownership",
            side_effect=ServiceLeaseBusy("already owned"),
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code != 0
        # The message names what holds the lease and the next command, never a
        # bare exception class name.
        lowered = result.output.lower()
        assert "holds the service" in lowered
        assert "jacked service stop" in lowered
        assert "servicelease" not in lowered
    def test_foreign_artifact_is_left_untouched_with_actionable_guidance(self):
        from jacked.cli import main
        with (
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(MagicMock(), {}),
            ),
            patch(
                "jacked.service.lifecycle.native_artifact_path",
                return_value="/owned/path/jacked.plist",
            ),
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(
                    ok=False,
                    reason="foreign artifact. Inspect and back up the path.",
                ),
            ) as install,
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code != 0
        assert "foreign artifact" in result.output
        assert "/owned/path/jacked.plist" in result.output
        install.assert_called_once()


class TestServiceRestart:
    """All tests mock ensure_native_lifecycle to avoid hitting real launchd.

    Unavailable-native path → exercises the manual stop+start fallback
    (used on Windows, bare POSIX, and --foreground)."""

    @pytest.fixture(autouse=True)
    def _service_becomes_ready(self, monkeypatch):
        monkeypatch.setattr("jacked.cli._wait_owned_service_ready", _ready_status)

    @patch(
        "jacked.service.platform.ensure_native_lifecycle",
        return_value=(False, "unavailable", "no native lifecycle manager"),
    )
    @patch("jacked.findbin.find_bin", return_value="/fake/jacked")
    @patch("subprocess.Popen")
    @patch(
        "jacked.service.process.stop_process_graceful",
        return_value={"was_running": False, "died": False, "killed": False},
    )
    def test_restart_when_not_running_starts_fresh_detached(
        self,
        mock_stop,
        mock_popen,
        mock_find,
        mock_ensure,
    ):
        """Unavailable-native path: spawns a detached child and returns quickly."""
        from jacked.cli import main

        runner = CliRunner()
        result = runner.invoke(main, ["service", "restart"])
        assert result.exit_code == 0
        mock_stop.assert_not_called()
        assert mock_popen.call_count == 1
        args = mock_popen.call_args[0][0]
        assert "service" in args and "start" in args
        kwargs = mock_popen.call_args[1]
        import sys as _sys

        if _sys.platform == "win32":
            # Windows launches `pythonw.exe -m jacked` to dodge the uv
            # console-trampoline window; jacked.exe is only the fallback.
            assert str(args[0]).lower().endswith("pythonw.exe")
            assert "-m" in args and "jacked" in args
        else:
            assert "/fake/jacked" in args
            assert kwargs.get("start_new_session") is True

    @patch(
        "jacked.service.platform.ensure_native_lifecycle",
        return_value=(False, "unavailable", "test"),
    )
    @patch("jacked.findbin.find_bin", return_value="/fake/jacked")
    @patch("subprocess.Popen")
    @patch("jacked.service.process.wait_for_port_free", return_value=True)
    @patch(
        "jacked.service.process.stop_process_graceful",
        return_value={"was_running": True, "died": True, "killed": False},
    )
    def test_restart_waits_for_pid_and_port(
        self,
        mock_stop,
        mock_wait_port,
        mock_popen,
        mock_find,
        mock_ensure,
    ):
        """After stop, must wait for port release before start."""
        from jacked.cli import main

        runner = CliRunner()
        result = runner.invoke(main, ["service", "restart"])
        assert result.exit_code == 0
        mock_stop.assert_not_called()
        mock_wait_port.assert_not_called()
        mock_popen.assert_called_once()

    @patch(
        "jacked.service.platform.ensure_native_lifecycle",
        return_value=(False, "unavailable", "test"),
    )
    @patch("subprocess.Popen")
    @patch("jacked.service.process.wait_for_port_free", return_value=False)
    @patch(
        "jacked.service.process.stop_process_graceful",
        return_value={"was_running": True, "died": True, "killed": False},
    )
    def test_restart_aborts_when_port_stays_bound(
        self,
        mock_stop,
        mock_wait_port,
        mock_popen,
        mock_ensure,
    ):
        """Port ambiguity is handled by the child service's quarantine bind."""
        from jacked.cli import main

        runner = CliRunner()
        result = runner.invoke(main, ["service", "restart"])
        assert result.exit_code == 0
        mock_stop.assert_not_called()
        mock_wait_port.assert_not_called()
        mock_popen.assert_called_once()

    @patch("jacked.service.tray.ServiceRunner")
    @patch(
        "jacked.service.process.stop_process_graceful",
        return_value={"was_running": False, "died": False, "killed": False},
    )
    def test_restart_foreground_blocks_on_ServiceRunner(
        self,
        mock_stop,
        mock_runner_cls,
    ):
        """--foreground runs the tray in-process (skips native handoff)."""
        from jacked.cli import main

        runner_instance = mock_runner_cls.return_value
        runner_instance.run.return_value = None

        runner = CliRunner()
        result = runner.invoke(main, ["service", "restart", "--foreground"])
        assert result.exit_code == 0
        runner_instance.run.assert_called_once()


class TestServiceRestartAutoInstall:
    """Restart no longer trusts legacy native artifacts without ServiceSpec."""

    @pytest.fixture(autouse=True)
    def _service_becomes_ready(self, monkeypatch):
        monkeypatch.setattr("jacked.cli._wait_owned_service_ready", _ready_status)

    @patch("jacked.findbin.find_bin", return_value="/fake/jacked")
    @patch("subprocess.Popen")
    @patch(
        "jacked.service.platform.ensure_native_lifecycle",
        return_value=(True, "already_installed", "plist at ~/Library/..."),
    )
    @patch(
        "jacked.service.platform.native_restart",
        return_value=(True, "launchctl kickstart succeeded"),
    )
    def test_legacy_artifact_does_not_authorize_kickstart(
        self, mock_native, mock_ensure, mock_popen, mock_find
    ):
        from jacked.cli import main

        result = CliRunner().invoke(main, ["service", "restart"])
        assert result.exit_code == 0
        mock_ensure.assert_not_called()
        mock_native.assert_not_called()
        mock_popen.assert_called_once()

    @patch("jacked.findbin.find_bin", return_value="/fake/jacked")
    @patch("subprocess.Popen")
    @patch(
        "jacked.service.platform.ensure_native_lifecycle",
        return_value=(True, "just_installed", "launchd agent installed and loaded"),
    )
    @patch("jacked.service.platform.native_restart")
    def test_unverified_just_installed_artifact_is_not_used(
        self, mock_native, mock_ensure, mock_popen, mock_find
    ):
        from jacked.cli import main

        result = CliRunner().invoke(main, ["service", "restart"])
        assert result.exit_code == 0
        mock_ensure.assert_not_called()
        mock_native.assert_not_called()
        mock_popen.assert_called_once()

    @patch(
        "jacked.service.platform.ensure_native_lifecycle",
        return_value=(False, "unavailable", "no native lifecycle manager"),
    )
    @patch(
        "jacked.service.process.stop_process_graceful",
        return_value={"was_running": False, "died": False, "killed": False},
    )
    @patch("subprocess.Popen")
    def test_unavailable_falls_back_to_manual(self, mock_popen, mock_stop, mock_ensure):
        from jacked.cli import main

        result = CliRunner().invoke(main, ["service", "restart"])
        assert result.exit_code == 0
        mock_popen.assert_called_once()


class TestStartCommand:
    """`jacked start` uses authenticated v2 control and refusal-only legacy evidence."""

    def test_noop_when_authenticated_v2_service_is_running(self):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.manifest.write_text("{}", encoding="utf-8")
        with (
            patch(
                "jacked.service.ipc.send_native_control",
                return_value={
                    "ok": True,
                    "result": {"state": "running", "port": 8421},
                },
            ) as control,
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
            patch("jacked.cli._spawn_service_detached") as spawn,
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code == 0, result.output
        assert "authenticated v2 service" in result.output.lower()
        assert "8421" in result.output
        control.assert_called_once()
        stop.assert_not_called()
        remove.assert_not_called()
        spawn.assert_not_called()

    def test_restart_uses_authenticated_owned_handoff(self):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.manifest.write_text("{}", encoding="utf-8")
        spec = MagicMock()
        environment = {"PATH": "/safe"}
        with (
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, environment),
            ),
            patch(
                "jacked.service.lifecycle.handoff_owned_service",
                return_value=MagicMock(ok=True, reason="new build started"),
            ) as handoff,
            patch("jacked.cli._manifest_is_proven_stale", return_value=False),
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
            patch("jacked.cli._spawn_service_detached") as spawn,
        ):
            result = CliRunner().invoke(main, ["start", "--restart"])
        assert result.exit_code == 0, result.output
        handoff.assert_called_once_with(spec, environment=environment, paths=paths)
        stop.assert_not_called()
        remove.assert_not_called()
        spawn.assert_not_called()

    def test_degraded_v2_control_refuses_without_legacy_signal(self):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.manifest.write_text("{}", encoding="utf-8")
        with (
            patch(
                "jacked.service.ipc.send_native_control",
                side_effect=OSError("unreachable"),
            ),
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
            patch("jacked.cli._spawn_service_detached") as spawn,
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code != 0
        assert "service manifest is invalid" in result.output.lower()
        assert "jacked service" in result.output.lower()
        assert "recover" in result.output.lower()
        assert "no process was signalled" in result.output.lower()
        stop.assert_not_called()
        remove.assert_not_called()
        spawn.assert_not_called()

    def test_proven_stale_v2_manifest_self_heals_without_signalling(self, tmp_path):
        from jacked.cli import main
        from jacked.service.lifecycle import default_service_paths

        paths = default_service_paths()
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.manifest.write_text("{}", encoding="utf-8")
        with (
            patch(
                "jacked.service.ipc.send_native_control",
                side_effect=OSError("stale endpoint"),
            ),
            patch("jacked.cli._manifest_is_proven_stale", return_value=True),
            patch("jacked.service.process.read_pid", return_value=None),
            patch("jacked.service.process.is_port_available", return_value=True),
            patch(
                "jacked.cli._spawn_service_detached", return_value=tmp_path / "svc.log"
            ) as spawn,
            patch(
                "jacked.cli._wait_owned_service_ready",
                return_value={"state": "running", "port": 8432},
            ),
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code == 0, result.output
        assert "stale" in result.output.lower()
        assert "8432" in result.output
        spawn.assert_called_once()

    def test_cold_start_when_down(self, tmp_path):
        from jacked.cli import main

        with (
            patch("jacked.service.process.read_pid", return_value=None),
            patch("jacked.service.process.is_process_alive", return_value=False),
            patch("jacked.service.process.is_port_available", return_value=True),
            patch("jacked.service.legacy.probe_legacy_health", return_value=False),
            patch(
                "jacked.cli._spawn_service_detached", return_value=tmp_path / "svc.log"
            ) as spawn,
            patch(
                "jacked.cli._wait_owned_service_ready",
                return_value={"state": "running", "port": 8321},
            ),
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code == 0
        assert "running" in result.output.lower()
        spawn.assert_called_once()

    def test_ignores_stale_pid_without_unlinking_then_starts(self, tmp_path):
        """A dead PID is non-authoritative and remains untouched."""
        from jacked.cli import main

        with (
            patch(
                "jacked.service.process.read_pid",
                return_value={"pid": 99, "port": 8321},
            ),
            patch("jacked.service.process.is_process_alive", return_value=False),
            patch("jacked.service.process.is_port_available", return_value=True),
            patch("jacked.service.process.remove_pid") as remove,
            patch("jacked.service.legacy.probe_legacy_health", return_value=False),
            patch(
                "jacked.cli._spawn_service_detached", return_value=tmp_path / "svc.log"
            ) as spawn,
            patch(
                "jacked.cli._wait_owned_service_ready",
                return_value={"state": "running", "port": 8321},
            ),
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code == 0
        remove.assert_not_called()
        spawn.assert_called_once()

    def test_reused_live_pid_without_jacked_health_does_not_block_start(
        self, tmp_path
    ):
        """An unrelated process that reused a stale legacy PID is ignored."""
        from jacked.cli import main

        with (
            patch(
                "jacked.service.process.read_pid",
                return_value={"pid": 77, "port": 8321},
            ),
            patch("jacked.service.process.is_process_alive", return_value=True),
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
            patch("jacked.service.legacy.probe_legacy_health", return_value=False),
            patch("jacked.service.process.is_port_available", return_value=True),
            patch(
                "jacked.cli._spawn_service_detached", return_value=tmp_path / "svc.log"
            ) as spawn,
            patch(
                "jacked.cli._wait_owned_service_ready",
                return_value={"state": "running", "port": 8321},
            ),
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code == 0, result.output
        stop.assert_not_called()
        remove.assert_not_called()
        spawn.assert_called_once()

    def test_restart_refuses_healthy_legacy_pid_without_signal(self):
        """Even a healthy legacy PID cannot authorize --restart."""
        from jacked.cli import main

        with (
            patch(
                "jacked.service.process.read_pid",
                return_value={"pid": 77, "port": 8321},
            ),
            patch("jacked.service.process.is_process_alive", return_value=True),
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
            patch("jacked.service.legacy.probe_legacy_health", return_value=True),
            patch("jacked.cli._spawn_service_detached") as spawn,
        ):
            result = CliRunner().invoke(main, ["start", "--restart"])
        assert result.exit_code != 0
        assert "quit the old tray" in result.output.lower()
        stop.assert_not_called()
        remove.assert_not_called()
        spawn.assert_not_called()

    def test_healthy_legacy_service_is_reported_without_control(self):
        from jacked.cli import main

        with (
            patch(
                "jacked.service.process.read_pid",
                return_value={"pid": 77, "port": 8321},
            ),
            patch("jacked.service.process.is_process_alive", return_value=True),
            patch("jacked.service.legacy.probe_legacy_health", return_value=True),
            patch("jacked.service.process.stop_process_graceful") as stop,
            patch("jacked.service.process.remove_pid") as remove,
            patch("jacked.cli._spawn_service_detached") as spawn,
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code == 0, result.output
        assert "legacy jacked service" in result.output.lower()
        stop.assert_not_called()
        remove.assert_not_called()
        spawn.assert_not_called()

    def test_aborts_when_port_held_by_other(self):
        """Cold start but the port is squatted by a non-jacked process → abort."""
        from jacked.cli import main

        with (
            patch("jacked.service.process.read_pid", return_value=None),
            patch("jacked.service.process.is_process_alive", return_value=False),
            patch("jacked.service.process.is_port_available", return_value=False),
            patch("jacked.cli._spawn_service_detached") as spawn,
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code != 0
        spawn.assert_not_called()

    def test_exits_nonzero_when_never_ready(self, tmp_path):
        """Spawned, but the dashboard never answers → non-zero exit + hint."""
        from jacked.cli import main

        with (
            patch("jacked.service.process.read_pid", return_value=None),
            patch("jacked.service.process.is_process_alive", return_value=False),
            patch("jacked.service.process.is_port_available", return_value=True),
            patch("jacked.service.legacy.probe_legacy_health", return_value=False),
            patch(
                "jacked.cli._spawn_service_detached", return_value=tmp_path / "svc.log"
            ),
            patch("jacked.cli._wait_owned_service_ready", return_value=None),
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code != 0
        assert "didn't answer" in result.output.lower()

    def test_foreign_http_listener_never_satisfies_owned_readiness(self, tmp_path):
        from jacked.cli import main

        with (
            patch("jacked.service.process.read_pid", return_value=None),
            patch("jacked.service.process.is_port_available", return_value=True),
            patch(
                "jacked.cli._spawn_service_detached", return_value=tmp_path / "svc.log"
            ) as spawn,
            patch("jacked.cli._wait_owned_service_ready", return_value=None),
        ):
            result = CliRunner().invoke(main, ["start"])
        assert result.exit_code != 0
        spawn.assert_called_once()


class TestServiceStartBootMigration:
    """`service start` boot-time migration + argv neutralization: a pre-M5
    artifact's baked --host is captured into the DB, the artifact is rewritten
    host-free FILE-ONLY (we may BE the launchd job it describes — no bootout),
    and a typed --host that exactly equals the baked host is recognized as the
    artifact's own respawn and neutralized so the DB decides the bind."""

    def _invoke(self, monkeypatch, tmp_path, *, baked, argv_host):
        import jacked.cli as cli

        monkeypatch.setattr(cli.sys, "platform", "darwin")
        plist = tmp_path / "ai.hank.jacked.plist"
        if baked is not None:
            plist.write_text(_legacy_plist(baked), encoding="utf-8")
        db = _mem_db(monkeypatch)

        args = ["service", "start"]
        if argv_host is not None:
            args += ["--host", argv_host]
        with (
            patch(
                "jacked.service.platform._get_launchd_plist_path", return_value=plist
            ),
            patch("jacked.service.tray.ServiceRunner") as mock_runner_cls,
        ):
            mock_runner_cls.return_value.run.return_value = None
            result = CliRunner().invoke(cli.main, args)
        return result, mock_runner_cls, db, plist

    def test_respawn_argv_is_neutralized_and_db_migrated(
        self,
        monkeypatch,
        tmp_path,
    ):
        """Baked 0.0.0.0 + `--host 0.0.0.0` argv: this IS the artifact's own
        respawn — runner gets host None AND the DB captured enabled+all."""
        result, runner_cls, db, plist = self._invoke(
            monkeypatch,
            tmp_path,
            baked="0.0.0.0",
            argv_host="0.0.0.0",
        )
        assert result.exit_code == 0, result.output
        assert runner_cls.call_args.kwargs["host"] is None
        assert db.get_setting("remote_access_enabled") == "true"
        assert db.get_setting("remote_access_scope") == "all"
        # Artifact rewritten host-free, file only.
        assert "--host" not in plist.read_text()

    def test_different_typed_host_is_honored_as_one_shot(
        self,
        monkeypatch,
        tmp_path,
    ):
        """Baked 0.0.0.0 + `--host 192.168.1.5` argv: the typed host differs,
        so it is a deliberate one-shot and passes through untouched."""
        result, runner_cls, db, plist = self._invoke(
            monkeypatch,
            tmp_path,
            baked="0.0.0.0",
            argv_host="192.168.1.5",
        )
        assert result.exit_code == 0, result.output
        assert runner_cls.call_args.kwargs["host"] == "192.168.1.5"
        # The baked host still got migrated + the artifact still rewritten.
        assert db.get_setting("remote_access_enabled") == "true"
        assert "--host" not in plist.read_text()

    def test_no_artifact_honors_typed_host(self, monkeypatch, tmp_path):
        result, runner_cls, db, _plist = self._invoke(
            monkeypatch,
            tmp_path,
            baked=None,
            argv_host="192.168.1.5",
        )
        assert result.exit_code == 0, result.output
        assert runner_cls.call_args.kwargs["host"] == "192.168.1.5"
        assert db.get_setting("remote_access_enabled") is None

    def test_hostfree_artifact_leaves_argv_alone(self, monkeypatch, tmp_path):
        """An already-migrated (host-free) artifact: nothing to do."""
        import jacked.cli as cli

        monkeypatch.setattr(cli.sys, "platform", "darwin")
        plist = tmp_path / "ai.hank.jacked.plist"
        hostfree = _legacy_plist("PLACEHOLDER").replace(
            "        <string>--host</string>\n        <string>PLACEHOLDER</string>\n",
            "",
        )
        plist.write_text(hostfree, encoding="utf-8")
        before = plist.read_text()
        db = _mem_db(monkeypatch)
        with (
            patch(
                "jacked.service.platform._get_launchd_plist_path", return_value=plist
            ),
            patch("jacked.service.tray.ServiceRunner") as mock_runner_cls,
        ):
            mock_runner_cls.return_value.run.return_value = None
            result = CliRunner().invoke(cli.main, ["service", "start"])
        assert result.exit_code == 0, result.output
        assert mock_runner_cls.call_args.kwargs["host"] is None
        assert plist.read_text() == before  # untouched
        assert db.get_setting("remote_access_enabled") is None

    def test_migration_guard_never_clobbers_gui_choice(
        self,
        monkeypatch,
        tmp_path,
    ):
        """Stale baked 0.0.0.0 vs a GUI that already turned remote access OFF:
        the boot migration must leave the GUI's choice alone (argv is still
        neutralized — the DB decides, and the DB says off)."""
        import jacked.cli as cli

        monkeypatch.setattr(cli.sys, "platform", "darwin")
        plist = tmp_path / "ai.hank.jacked.plist"
        plist.write_text(_legacy_plist("0.0.0.0"), encoding="utf-8")
        db = _mem_db(monkeypatch)
        db.set_setting("remote_access_enabled", "false")
        with (
            patch(
                "jacked.service.platform._get_launchd_plist_path", return_value=plist
            ),
            patch("jacked.service.tray.ServiceRunner") as mock_runner_cls,
        ):
            mock_runner_cls.return_value.run.return_value = None
            result = CliRunner().invoke(
                cli.main, ["service", "start", "--host", "0.0.0.0"]
            )
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "false"
        assert mock_runner_cls.call_args.kwargs["host"] is None
        assert "--host" not in plist.read_text()

    def test_stale_launchd_replay_is_ignored_when_db_configured(
        self,
        monkeypatch,
        tmp_path,
    ):
        """CRITICAL regression: the disk artifact is already host-free (this
        version stripped it), but launchd replays a STALE in-memory `--host
        0.0.0.0` on a crash-respawn/kickstart. With remote access configured in
        the DB as OFF, the stale host must be IGNORED so the dashboard is not
        silently re-exposed on 0.0.0.0 against the user's saved choice."""
        import jacked.cli as cli

        monkeypatch.setattr(cli.sys, "platform", "darwin")
        plist = tmp_path / "ai.hank.jacked.plist"
        # Host-free artifact (already migrated) — the stale --host is NOT here.
        hostfree = _legacy_plist("PLACEHOLDER").replace(
            "        <string>--host</string>\n        <string>PLACEHOLDER</string>\n",
            "",
        )
        plist.write_text(hostfree, encoding="utf-8")
        db = _mem_db(monkeypatch)
        db.set_setting("remote_access_enabled", "false")  # user turned it OFF
        with (
            patch(
                "jacked.service.platform._get_launchd_plist_path", return_value=plist
            ),
            patch("jacked.service.tray.ServiceRunner") as mock_runner_cls,
        ):
            mock_runner_cls.return_value.run.return_value = None
            result = CliRunner().invoke(
                cli.main, ["service", "start", "--host", "0.0.0.0"]
            )
        assert result.exit_code == 0, result.output
        # Stale --host ignored -> runner gets None -> resolve_bind reads the DB.
        assert mock_runner_cls.call_args.kwargs["host"] is None
        assert db.get_setting("remote_access_enabled") == "false"

    def test_hostfree_artifact_honors_typed_host_when_db_unconfigured(
        self,
        monkeypatch,
        tmp_path,
    ):
        """Backward compat: host-free artifact, a typed --host, and NO DB
        remote-access setting (legacy pure-CLI user who never used the GUI) ->
        the typed host is honored as a one-shot override."""
        import jacked.cli as cli

        monkeypatch.setattr(cli.sys, "platform", "darwin")
        plist = tmp_path / "ai.hank.jacked.plist"
        hostfree = _legacy_plist("PLACEHOLDER").replace(
            "        <string>--host</string>\n        <string>PLACEHOLDER</string>\n",
            "",
        )
        plist.write_text(hostfree, encoding="utf-8")
        db = _mem_db(monkeypatch)
        assert db.get_setting("remote_access_enabled") is None  # precondition
        with (
            patch(
                "jacked.service.platform._get_launchd_plist_path", return_value=plist
            ),
            patch("jacked.service.tray.ServiceRunner") as mock_runner_cls,
        ):
            mock_runner_cls.return_value.run.return_value = None
            result = CliRunner().invoke(
                cli.main, ["service", "start", "--host", "192.168.1.5"]
            )
        assert result.exit_code == 0, result.output
        assert mock_runner_cls.call_args.kwargs["host"] == "192.168.1.5"


@pytest.mark.usefixtures("tray_service_can_start")
class TestServiceInstallRemoteAccessParity:
    """`service install --host X` maps X onto the dashboard Remote access
    setting (OVERWRITING existing keys — the command expresses intent), then
    installs host-free. Unmapped IPs stay a one-shot for the immediate spawn."""

    @pytest.fixture(autouse=True)
    def _service_becomes_ready(self, monkeypatch):
        monkeypatch.setattr("jacked.cli._wait_owned_service_ready", _ready_status)

    def _invoke(self, monkeypatch, host, platform="win32"):
        import jacked.cli as cli

        db = _mem_db(monkeypatch)
        monkeypatch.setattr(cli.sys, "platform", platform)
        with (
            patch("jacked.service.lifecycle.provision_service_contract") as provision,
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ),
            patch("jacked.cli._spawn_service_detached") as spawn,
        ):
            from jacked.service.spec import SupervisorKind

            provision.return_value = (
                MagicMock(supervisor=SupervisorKind.TASK_SCHEDULER),
                {},
            )
            result = CliRunner().invoke(
                cli.main, ["service", "install", "--host", host]
            )
        return result, db, spawn

    def test_all_interfaces_writes_enabled_all(self, monkeypatch):
        result, db, spawn = self._invoke(monkeypatch, "0.0.0.0")
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "true"
        assert db.get_setting("remote_access_scope") == "all"
        assert "Remote access setting updated" in result.output
        # Host consumed -> the immediate spawn is host-free (DB decides).
        spawn.assert_not_called()

    def test_tailscale_ip_writes_enabled_tailscale(self, monkeypatch):
        result, db, _spawn = self._invoke(monkeypatch, "100.77.1.2")
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "true"
        assert db.get_setting("remote_access_scope") == "tailscale"
        assert "Remote access setting updated" in result.output

    def test_loopback_writes_disabled(self, monkeypatch):
        result, db, _spawn = self._invoke(monkeypatch, "127.0.0.1")
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "false"
        assert "Remote access setting updated" in result.output

    def test_overwrites_existing_setting(self, monkeypatch):
        """Unlike the artifact migration, an explicit --host OVERWRITES: the
        command is the user expressing intent right now."""
        import jacked.cli as cli

        db = _mem_db(monkeypatch)
        db.set_setting("remote_access_enabled", "false")
        db.set_setting("remote_access_scope", "tailscale")
        monkeypatch.setattr(cli.sys, "platform", "win32")
        with (
            patch("jacked.service.lifecycle.provision_service_contract") as provision,
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ),
            patch("jacked.cli._spawn_service_detached"),
        ):
            from jacked.service.spec import SupervisorKind

            provision.return_value = (
                MagicMock(supervisor=SupervisorKind.TASK_SCHEDULER),
                {},
            )
            result = CliRunner().invoke(
                cli.main, ["service", "install", "--host", "0.0.0.0"]
            )
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "true"
        assert db.get_setting("remote_access_scope") == "all"

    def test_unmapped_ip_is_one_shot_pass_through(self, monkeypatch):
        result, db, spawn = self._invoke(monkeypatch, "192.168.1.5")
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") is None
        assert db.get_setting("remote_access_scope") is None
        assert "not applied" in result.output
        assert "host-free" in result.output
        spawn.assert_not_called()


class TestServiceRestartRemoteAccessParity:
    """`service restart --host X` maps X onto the Remote access setting before
    restarting, so the restarted service (native kickstart or detached spawn)
    resolves the new mode from the DB — this is what makes the command finally
    work reliably on macOS, where kickstart reuses launchd's in-memory argv."""

    @pytest.fixture(autouse=True)
    def _service_becomes_ready(self, monkeypatch):
        monkeypatch.setattr("jacked.cli._wait_owned_service_ready", _ready_status)

    def test_all_interfaces_writes_db_then_safe_detached_start(self, monkeypatch):
        import jacked.cli as cli

        db = _mem_db(monkeypatch)
        with patch("jacked.cli._spawn_service_detached") as mock_spawn:
            result = CliRunner().invoke(
                cli.main, ["service", "restart", "--host", "0.0.0.0"]
            )
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "true"
        assert db.get_setting("remote_access_scope") == "all"
        assert "Remote access setting updated" in result.output
        mock_spawn.assert_called_once_with(None, 8321)

    def test_loopback_disables_then_restarts(self, monkeypatch):
        import jacked.cli as cli

        db = _mem_db(monkeypatch)
        db.set_setting("remote_access_enabled", "true")
        db.set_setting("remote_access_scope", "all")
        with (
            patch(
                "jacked.service.platform.ensure_native_lifecycle",
                return_value=(True, "already_installed", "plist installed"),
            ),
            patch(
                "jacked.service.platform.native_restart",
                return_value=(True, "launchctl kickstart"),
            ),
            patch("jacked.cli._spawn_service_detached") as mock_spawn,
        ):
            result = CliRunner().invoke(
                cli.main, ["service", "restart", "--host", "127.0.0.1"]
            )
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "false"
        assert "Remote access setting updated" in result.output
        # No manifest exists, so the restart falls through to the detached
        # spawn; it must be the patched one, never a real process.
        mock_spawn.assert_called_once_with(None, 8321)

    def test_mapped_host_spawn_argv_is_hostfree(self, monkeypatch):
        """On the manual fallback path a MAPPED host must not leak into the
        detached child's argv — the DB carries the intent now."""
        import jacked.cli as cli

        db = _mem_db(monkeypatch)
        with (
            patch(
                "jacked.service.platform.ensure_native_lifecycle",
                return_value=(False, "unavailable", "no native manager"),
            ),
            patch("jacked.findbin.find_bin", return_value="/fake/jacked"),
            patch("subprocess.Popen") as mock_popen,
            patch(
                "jacked.service.process.stop_process_graceful",
                return_value={"was_running": False, "died": False, "killed": False},
            ),
        ):
            result = CliRunner().invoke(
                cli.main, ["service", "restart", "--host", "0.0.0.0"]
            )
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") == "true"
        args = mock_popen.call_args[0][0]
        assert "--host" not in args

    def test_unmapped_ip_one_shot_passes_through_spawn(self, monkeypatch):
        import jacked.cli as cli

        db = _mem_db(monkeypatch)
        with (
            patch(
                "jacked.service.platform.ensure_native_lifecycle",
                return_value=(False, "unavailable", "no native manager"),
            ),
            patch("jacked.findbin.find_bin", return_value="/fake/jacked"),
            patch("subprocess.Popen") as mock_popen,
            patch(
                "jacked.service.process.stop_process_graceful",
                return_value={"was_running": False, "died": False, "killed": False},
            ),
        ):
            result = CliRunner().invoke(
                cli.main, ["service", "restart", "--host", "192.168.1.5"]
            )
        assert result.exit_code == 0, result.output
        assert db.get_setting("remote_access_enabled") is None
        assert "one-shot" in result.output
        args = mock_popen.call_args[0][0]
        assert "--host" in args
        assert args[args.index("--host") + 1] == "192.168.1.5"


def test_cli_ready_waits_share_the_replacement_budget():
    import inspect

    from jacked import cli
    from jacked.service import REPLACEMENT_READY_TIMEOUT

    assert inspect.signature(cli._wait_owned_service_ready).parameters["timeout"].default == REPLACEMENT_READY_TIMEOUT
    assert "timeout=15.0" not in inspect.getsource(cli)
    assert "within 15s" not in inspect.getsource(cli)


def test_service_restart_clears_the_start_failure_breaker():
    from jacked.cli import main
    from jacked.service.lifecycle import default_service_paths

    paths = default_service_paths()
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.manifest.write_text("{}", encoding="utf-8")
    breaker = paths.root / "start-failures.json"
    breaker.write_text("[1.0, 2.0]", encoding="utf-8")
    with (
        patch(
            "jacked.service.lifecycle.provision_service_contract",
            return_value=(MagicMock(), {"PATH": "/safe"}),
        ),
        patch(
            "jacked.service.lifecycle.handoff_owned_service",
            return_value=MagicMock(ok=True, reason="new build started"),
        ),
        patch("jacked.cli._manifest_is_proven_stale", return_value=False),
    ):
        result = CliRunner().invoke(main, ["service", "restart"])

    assert result.exit_code == 0, result.output
    assert not breaker.exists()


def test_service_start_never_clears_the_start_failure_breaker():
    """`jacked service start` is what supervisors relaunch on every retry.

    Clearing the give-up breaker there would let a supervised relaunch reset
    its own counter, so a permanently broken environment would loop forever
    instead of exiting cleanly after START_FAILURE_LIMIT. Only an operator
    gesture (`jacked start` / `jacked service restart`) may re-arm it.
    """
    import inspect

    from jacked import cli

    # `service_start` is a click Command; its .callback is the function.
    source = inspect.getsource(cli.service_start.callback)
    assert "_clear_start_failure_breaker" not in source
    assert "clear_start_failures" not in source


def _write_breaker(count: int, age_seconds: float = 1.0):
    """Seed the give-up breaker with `count` stamps `age_seconds` old."""
    import json
    import time

    from jacked.service import START_FAILURE_FILENAME
    from jacked.service.lifecycle import default_service_paths

    paths = default_service_paths()
    paths.root.mkdir(parents=True, exist_ok=True)
    breaker = paths.root / START_FAILURE_FILENAME
    now = time.time()
    breaker.write_text(
        json.dumps([now - age_seconds] * count), encoding="utf-8"
    )
    return breaker


def test_service_status_reports_the_start_failure_give_up(absent_autostart):
    from jacked.cli import main
    from jacked.service import START_FAILURE_LIMIT

    _write_breaker(START_FAILURE_LIMIT)

    result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert str(START_FAILURE_LIMIT) in result.output
    assert "failed start" in result.output
    assert "jacked service restart" in result.output


def test_service_status_points_a_stopped_legacy_autostart_at_recovery():
    """A legacy autostart entry cannot start the owned service on its own."""
    from jacked.cli import main
    from jacked.service.autostart import AutostartInspection, AutostartState
    from jacked.service.instance_models import Discovery

    with (
        patch(
            "jacked.service.lifecycle.discover_service",
            return_value=Discovery("127.0.0.1", 8321, "default"),
        ),
        patch(
            "jacked.service.platform.inspect_autostart",
            return_value=AutostartInspection(AutostartState.LEGACY, "legacy plist"),
        ),
    ):
        result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert "stopped" in result.output
    assert "jacked service recover" in result.output


def test_service_status_names_the_last_start_failure_reason(absent_autostart):
    """A boot refusal must be readable without opening the tray log."""
    import time

    from jacked.cli import main
    from jacked.service import START_FAILURE_FILENAME
    from jacked.service.lifecycle import default_service_paths
    from jacked.service.start_failures import record_start_failure

    paths = default_service_paths()
    paths.root.mkdir(parents=True, exist_ok=True)
    breaker = paths.root / START_FAILURE_FILENAME
    breaker.unlink(missing_ok=True)
    record_start_failure(
        breaker,
        time.time(),
        reason="ValueError: runtime_path has an untrusted writable directory",
    )

    result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    # Rich soft-wraps the line, so compare on collapsed whitespace.
    flat = " ".join(result.output.split())
    assert "Last start failure" in flat
    assert "untrusted writable directory" in flat
    # One failure is below the limit, so the give-up line stays silent.
    assert "will not retry" not in result.output


def test_service_status_falls_back_when_a_failure_has_no_reason(absent_autostart):
    """Legacy float entries carry no reason and must still read plainly."""
    from jacked.cli import main

    _write_breaker(1)

    result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert "Last start failure: did not become ready" in result.output


def test_service_status_is_silent_when_the_breaker_has_not_tripped(absent_autostart):
    from jacked.cli import main
    from jacked.service import START_FAILURE_LIMIT, START_FAILURE_WINDOW_SECONDS

    # Enough failures, but all of them older than the window.
    _write_breaker(
        START_FAILURE_LIMIT, age_seconds=START_FAILURE_WINDOW_SECONDS + 60
    )

    result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert "failed start" not in result.output


def test_start_clears_the_start_failure_breaker_before_spawning(tmp_path):
    from jacked.cli import main
    from jacked.service.lifecycle import default_service_paths

    paths = default_service_paths()
    paths.root.mkdir(parents=True, exist_ok=True)
    breaker = paths.root / "start-failures.json"
    breaker.write_text("[1.0, 2.0]", encoding="utf-8")
    with (
        patch("jacked.service.process.read_pid", return_value=None),
        patch("jacked.service.process.is_process_alive", return_value=False),
        patch("jacked.service.process.is_port_available", return_value=True),
        patch("jacked.service.legacy.probe_legacy_health", return_value=False),
        patch(
            "jacked.cli._spawn_service_detached", return_value=tmp_path / "svc.log"
        ) as spawn,
        patch(
            "jacked.cli._wait_owned_service_ready",
            return_value={"state": "running", "port": 8321},
        ),
    ):
        result = CliRunner().invoke(main, ["start"])

    assert result.exit_code == 0, result.output
    spawn.assert_called_once()
    assert not breaker.exists()


class TestServiceRecoverLiveOwnership:
    """Recovery resolves the live owner instead of dying on ServiceLeaseBusy."""

    def _manifest(self, supervisor, generation="a" * 64):
        return MagicMock(supervisor=supervisor, generation=generation)

    def test_live_manual_instance_is_handed_off_then_the_supervisor_installs(self):
        from jacked.cli import main

        spec = MagicMock(generation="b" * 64)
        with (
            patch(
                "jacked.service.instance.read_manifest",
                return_value=self._manifest("manual"),
            ),
            patch(
                "jacked.service.instance.manifest_is_proven_stale", return_value=False
            ),
            patch(
                "jacked.service.ipc.send_native_control", return_value={"ok": True}
            ) as shutdown,
            patch(
                "jacked.service.lifecycle.quarantine_invalid_ownership",
                return_value=None,
            ),
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, {}),
            ),
            patch(
                "jacked.service.lifecycle.native_artifact_path",
                return_value="/owned/path/jacked.plist",
            ),
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ) as install,
            patch("jacked.cli._wait_owned_service_ready", return_value=_ready_status()),
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code == 0, result.output
        assert "manually started service holds ownership" in result.output
        shutdown.assert_called_once()
        install.assert_called_once()
        assert "Recovered exact service generation" in result.output

    def test_manual_handoff_refusal_stops_recovery(self):
        from jacked.cli import main

        with (
            patch(
                "jacked.service.instance.read_manifest",
                return_value=self._manifest("manual"),
            ),
            patch(
                "jacked.service.instance.manifest_is_proven_stale", return_value=False
            ),
            patch(
                "jacked.service.ipc.send_native_control", return_value={"ok": False}
            ),
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ) as install,
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code != 0
        assert "could not hand off ownership" in result.output
        install.assert_not_called()

    def test_healthy_supervised_instance_reports_success(self):
        from jacked.cli import main
        from jacked.service.autostart import AutostartInspection, AutostartState

        spec = MagicMock(generation="c" * 64)
        with (
            patch(
                "jacked.service.instance.read_manifest",
                return_value=self._manifest("launchd", generation="c" * 64),
            ),
            patch(
                "jacked.service.instance.manifest_is_proven_stale", return_value=False
            ),
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, {}),
            ),
            patch(
                "jacked.service.autostart.inspect_autostart",
                return_value=AutostartInspection(AutostartState.OWNED_ENABLED),
            ),
            patch(
                "jacked.service.lifecycle.quarantine_invalid_ownership"
            ) as quarantine,
            patch("jacked.service.lifecycle.install_native_owned") as install,
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code == 0, result.output
        assert "already owned and running" in result.output
        assert "cccccccccccc" in result.output
        quarantine.assert_not_called()
        install.assert_not_called()

    def test_drifted_generation_still_reinstalls(self):
        """A live supervised instance from an older build is NOT already-owned."""
        from jacked.cli import main
        from jacked.service.autostart import AutostartInspection, AutostartState

        spec = MagicMock(generation="d" * 64)
        with (
            patch(
                "jacked.service.instance.read_manifest",
                return_value=self._manifest("launchd", generation="0" * 64),
            ),
            patch(
                "jacked.service.instance.manifest_is_proven_stale", return_value=False
            ),
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, {}),
            ),
            patch(
                "jacked.service.autostart.inspect_autostart",
                return_value=AutostartInspection(AutostartState.OWNED_ENABLED),
            ),
            patch(
                "jacked.service.lifecycle.quarantine_invalid_ownership",
                return_value=None,
            ),
            patch(
                "jacked.service.lifecycle.native_artifact_path",
                return_value="/owned/path/jacked.plist",
            ),
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ) as install,
            patch("jacked.cli._wait_owned_service_ready", return_value=_ready_status()),
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code == 0, result.output
        assert "already owned and running" not in result.output
        install.assert_called_once()

    def test_disabled_login_item_still_reinstalls(self):
        from jacked.cli import main
        from jacked.service.autostart import AutostartInspection, AutostartState

        spec = MagicMock(generation="e" * 64)
        with (
            patch(
                "jacked.service.instance.read_manifest",
                return_value=self._manifest("launchd", generation="e" * 64),
            ),
            patch(
                "jacked.service.instance.manifest_is_proven_stale", return_value=False
            ),
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, {}),
            ),
            patch(
                "jacked.service.autostart.inspect_autostart",
                return_value=AutostartInspection(AutostartState.OWNED_DISABLED),
            ),
            patch(
                "jacked.service.lifecycle.quarantine_invalid_ownership",
                return_value=None,
            ),
            patch(
                "jacked.service.lifecycle.native_artifact_path",
                return_value="/owned/path/jacked.plist",
            ),
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ) as install,
            patch("jacked.cli._wait_owned_service_ready", return_value=_ready_status()),
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code == 0, result.output
        assert "already owned and running" not in result.output
        install.assert_called_once()

    def test_proven_stale_manifest_is_quarantined_not_treated_as_live(self):
        from jacked.cli import main

        spec = MagicMock(generation="f" * 64)
        with (
            patch(
                "jacked.service.instance.read_manifest",
                return_value=self._manifest("manual"),
            ),
            patch(
                "jacked.service.instance.manifest_is_proven_stale", return_value=True
            ),
            patch(
                "jacked.service.ipc.send_native_control", return_value={"ok": True}
            ) as shutdown,
            patch(
                "jacked.service.lifecycle.quarantine_invalid_ownership",
                return_value="/tmp/api-v2.instance.json.invalid-1",
            ),
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, {}),
            ),
            patch(
                "jacked.service.lifecycle.native_artifact_path",
                return_value="/owned/path/jacked.plist",
            ),
            patch(
                "jacked.service.lifecycle.install_native_owned",
                return_value=MagicMock(ok=True, reason="installed"),
            ) as install,
            patch("jacked.cli._wait_owned_service_ready", return_value=_ready_status()),
        ):
            result = CliRunner().invoke(main, ["service", "recover"])

        assert result.exit_code == 0, result.output
        assert "Quarantined invalid ownership evidence" in result.output
        shutdown.assert_not_called()
        install.assert_called_once()


class TestServicePreflight:
    """`jacked service preflight` is the upgrade transaction gate.

    It must answer one question - can THIS build provision and boot its
    service contract - and it must answer it without starting the service or
    touching a supervisor. Its one process is the short boot probe.
    """

    @pytest.fixture(autouse=True)
    def _probe_passes(self):
        """The boot probe has its own tests. Here it passes, so each test
        reads only the provisioning half of the gate."""
        from jacked.service.preflight_probe import ProbeResult

        with patch(
            "jacked.service.preflight_probe.run_service_probe",
            return_value=ProbeResult(True),
        ) as probe:
            self.probe = probe
            yield

    def _spec(self):
        return MagicMock(
            runtime_path="/opt/jacked/bin/python",
            runtime_target_path="/opt/jacked/bin/python3.11",
            supervisor=MagicMock(value="launchd"),
            generation="abcdef0123456789",
        )

    def test_reports_ok_with_the_provisioned_contract(self):
        from jacked.cli import main

        with patch(
            "jacked.service.lifecycle.provision_service_contract",
            return_value=(self._spec(), {}),
        ) as provision:
            result = CliRunner().invoke(main, ["service", "preflight"])

        assert result.exit_code == 0, result.output
        assert "Service contract OK" in result.output
        assert "/opt/jacked/bin/python" in result.output
        assert "launchd" in result.output
        assert "abcdef012345" in result.output
        provision.assert_called_once()

    @pytest.mark.parametrize(
        "exc",
        [
            ValueError("runtime_path has an untrusted writable directory"),
            OSError("permission denied writing the launcher"),
        ],
    )
    def test_a_refused_contract_exits_1_and_names_the_reason(self, exc):
        """The message must carry the exception TYPE and text: the upgrade
        transaction pastes this straight into its recovery file."""
        from jacked.cli import main

        with patch(
            "jacked.service.lifecycle.provision_service_contract", side_effect=exc
        ):
            result = CliRunner().invoke(main, ["service", "preflight"])

        assert result.exit_code == 1
        assert "[FAIL]" in result.output
        assert type(exc).__name__ in result.output
        assert str(exc) in result.output
        assert "jacked service status" in result.output

    def test_json_ok_shape(self):
        import json

        from jacked.cli import main

        with patch(
            "jacked.service.lifecycle.provision_service_contract",
            return_value=(self._spec(), {}),
        ):
            result = CliRunner().invoke(main, ["service", "preflight", "--json"])

        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data == {
            "ok": True,
            "runtime_path": "/opt/jacked/bin/python",
            "runtime_target_path": "/opt/jacked/bin/python3.11",
            "supervisor": "launchd",
            "generation": "abcdef0123456789",
            "probe_step": None,
            "note": None,
            "error": None,
        }

    def test_json_failure_shape(self):
        import json

        from jacked.cli import main

        with patch(
            "jacked.service.lifecycle.provision_service_contract",
            side_effect=ValueError("runtime_path has an untrusted writable directory"),
        ):
            result = CliRunner().invoke(main, ["service", "preflight", "--json"])

        assert result.exit_code == 1
        data = json.loads(result.output)
        assert data["ok"] is False
        assert data["runtime_path"] is None
        assert data["supervisor"] is None
        assert data["error"].startswith("ValueError: ")

    def test_starts_no_service_and_drives_no_supervisor(self):
        """The gate runs while the OLD service is still live. Starting or
        stopping anything here would defeat the whole transaction. The one
        process it runs is the boot probe, with the exact service
        environment and the spec runtime."""
        import subprocess

        from jacked.cli import main

        spec = self._spec()
        environment = {"SENTINEL": "service-environment"}
        with (
            patch(
                "jacked.service.lifecycle.provision_service_contract",
                return_value=(spec, environment),
            ),
            patch.object(subprocess, "run") as run,
            patch.object(subprocess, "Popen") as popen,
            patch("jacked.service.platform.ensure_native_lifecycle") as ensure,
            patch("jacked.service.platform.native_restart") as restart,
        ):
            result = CliRunner().invoke(main, ["service", "preflight"])

        from jacked.service.lifecycle import default_service_paths

        assert result.exit_code == 0, result.output
        run.assert_not_called()
        popen.assert_not_called()
        ensure.assert_not_called()
        restart.assert_not_called()
        self.probe.assert_called_once()
        probe_spec, probe_environment, cwd, options = self.probe.call_args.args
        assert probe_spec is spec
        assert probe_environment is environment
        assert cwd == default_service_paths().root
        assert 0 < options.timeout <= 120


class TestServicePreflightTimeout:
    def test_a_hung_provisioning_call_is_refused_within_the_timeout(self):
        import threading
        import time

        from click.testing import CliRunner

        from jacked.cli import main

        release = threading.Event()

        def _hang(paths=None):
            release.wait(30)
            raise AssertionError("should not be reached")

        started = time.monotonic()
        try:
            with (
                patch("jacked.service.lifecycle.provision_service_contract", _hang),
                # In-process: the real hard exit would kill pytest. The
                # subprocess test below proves the real exit.
                patch("jacked.cli._exit_hard", side_effect=SystemExit(1)),
            ):
                result = CliRunner().invoke(
                    main, ["service", "preflight", "--timeout", "0.5", "--json"]
                )
        finally:
            release.set()
        assert result.exit_code == 1, result.output
        assert "TimeoutError" in result.output
        assert time.monotonic() - started < 10

    def test_a_hung_provisioning_call_does_not_keep_the_process_alive(self, tmp_path):
        """ThreadPoolExecutor workers are joined at exit; a daemon thread is not.

        Runs a real interpreter: CliRunner swallows SystemExit in-process and
        never observes interpreter exit, which is what the batches depend on.
        """
        import subprocess
        import sys
        import time

        script = (
            "import threading\n"
            "import jacked.service.lifecycle as lc\n"
            "lc.provision_service_contract = lambda paths=None: threading.Event().wait(30)\n"
            "from jacked.cli import main\n"
            "main(['service', 'preflight', '--timeout', '0.5', '--json'])\n"
        )
        # The child is a fresh interpreter, so the conftest isolation does not
        # apply. Point HOME at tmp so nothing can reach the real ~/.claude.
        import os

        env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
        started = time.monotonic()
        completed = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
            cwd=str(tmp_path),
        )
        assert completed.returncode == 1, completed.stdout + completed.stderr
        assert "TimeoutError" in completed.stdout
        assert time.monotonic() - started < 10

    def test_batches_bound_the_preflight(self):
        from pathlib import Path as _P

        cli_src = _P("jacked/cli.py").read_text(encoding="utf-8")
        upd_src = _P("jacked/service/updater.py").read_text(encoding="utf-8")
        assert "jacked service preflight 2>&1" not in cli_src
        assert "jacked service preflight 2>&1" not in upd_src
        assert "jacked service preflight --timeout 120 2>&1" in cli_src
        assert "jacked service preflight --timeout 120 2>&1" in upd_src




def test_status_init_shim_fails_closed_on_any_error(monkeypatch):
    """The batches abort only on exit 2, so every failure must map to it."""
    from click.testing import CliRunner

    from jacked.cli import main
    from jacked.service import update_status as us

    def _boom(*a, **k):
        raise PermissionError("no")

    monkeypatch.setattr(us, "init_or_adopt_status", _boom)
    result = CliRunner().invoke(main, ["_update_status_init", "1.0", "next", "uv"])
    assert result.exit_code == 2


class TestRestartRearmsNativeOwner:
    """After an upgrade the old job exits cleanly and takes its manifest with
    it; `service restart` must re-arm the owned supervisor, not spawn a manual
    tray that lives only until the next login (2026-09-05)."""

    def _restart(self, monkeypatch, state, ensure_result):
        from types import SimpleNamespace

        from jacked.cli import main
        from jacked.service.spec import SupervisorKind

        calls = []
        monkeypatch.setattr(
            "jacked.service.lifecycle.supervisor_for_platform",
            lambda: SupervisorKind.LAUNCHD,
        )
        monkeypatch.setattr(
            "jacked.service.platform.inspect_autostart",
            lambda: SimpleNamespace(state=state),
        )
        monkeypatch.setattr(
            "jacked.cli._ensure_autostart_and_running",
            lambda port, label="Service", **kw: calls.append(port) or ensure_result,
        )
        with (
            patch("jacked.cli._spawn_service_detached") as spawn,
            patch("jacked.cli._wait_owned_service_ready", return_value={"port": 8321}),
        ):
            result = CliRunner().invoke(main, ["service", "restart"])
        return result, calls, spawn

    def test_owned_definition_is_rearmed_instead_of_a_manual_spawn(self, monkeypatch):
        from jacked.service.autostart import AutostartState

        result, calls, spawn = self._restart(monkeypatch, AutostartState.OWNED_ENABLED, True)
        assert result.exit_code == 0, result.output
        assert calls == [8321]
        spawn.assert_not_called()

    def test_refused_rearm_falls_back_to_the_detached_spawn(self, monkeypatch):
        from jacked.service.autostart import AutostartState

        result, calls, spawn = self._restart(monkeypatch, AutostartState.OWNED_ENABLED, False)
        assert result.exit_code == 0, result.output
        assert calls == [8321]
        spawn.assert_called_once()

    def test_no_definition_keeps_the_detached_spawn(self, monkeypatch):
        from jacked.service.autostart import AutostartState

        result, calls, spawn = self._restart(monkeypatch, AutostartState.ABSENT, True)
        assert result.exit_code == 0, result.output
        assert calls == []
        spawn.assert_called_once()



class TestProxyHeaderTrustIsPinned:
    """The credential gate reads request.client.host, and uvicorn substitutes
    a forwarded address there when it trusts the peer. `tailscale serve`
    proxies from loopback and rewrites X-Forwarded-For to the real tailnet
    source, so trusting loopback forwarding is what keeps a serve viewer from
    looking like loopback. What must never happen is the trusted set widening
    silently: uvicorn reads FORWARDED_ALLOW_IPS from the environment, so both
    kwargs are pinned explicitly at every launch site."""

    def test_webux_pins_proxy_headers_on_the_socket_path(self, monkeypatch):
        import uvicorn
        from jacked.cli import main
        from jacked.service.bind import BindPlan

        plan = BindPlan(
            mode="loopback", addresses=("127.0.0.1",), port=8321,
            primary_host="127.0.0.1",
        )
        captured = {}

        class _FakeServer:
            def __init__(self, config):
                captured["config"] = config

            def run(self, sockets=None):
                pass

        monkeypatch.setattr("jacked.service.bind.resolve_bind", lambda h, p: plan)
        monkeypatch.setattr("jacked.service.bind.create_sockets", lambda _p: [])
        monkeypatch.setattr(uvicorn, "Config", lambda *a, **k: {"a": a, "k": k})
        monkeypatch.setattr(uvicorn, "Server", _FakeServer)
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")

        result = CliRunner().invoke(main, ["webux", "--no-browser"])

        assert result.exit_code == 0, result.output
        kwargs = captured["config"]["k"]
        assert kwargs["proxy_headers"] is False  # the app runs the step (R3-d)
        assert kwargs["forwarded_allow_ips"] == "127.0.0.1"  # inert while proxy_headers is False; test_socket_peer pins the app step

    def test_webux_reload_pins_proxy_headers_too(self, monkeypatch):
        import uvicorn
        from jacked.cli import main

        captured = {}
        monkeypatch.setattr(
            uvicorn, "run", lambda *a, **k: captured.update(kwargs=k)
        )
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")

        result = CliRunner().invoke(main, ["webux", "--no-browser", "--reload"])

        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["proxy_headers"] is False  # the app runs the step (R3-d)
        assert captured["kwargs"]["forwarded_allow_ips"] == "127.0.0.1"  # inert while proxy_headers is False; test_socket_peer pins the app step


class TestStartupExposureWarning:
    def test_webux_logs_the_exposure_line_after_resolving_the_plan(self, monkeypatch):
        import uvicorn
        from jacked.cli import main
        from jacked.service.bind import BindPlan

        plan = BindPlan(
            mode="cli", addresses=("0.0.0.0",), port=8321, primary_host="0.0.0.0",
        )
        seen = []

        class _FakeServer:
            def __init__(self, config):
                pass

            def run(self, sockets=None):
                pass

        monkeypatch.setattr("jacked.service.bind.resolve_bind", lambda h, p: plan)
        monkeypatch.setattr("jacked.service.bind.create_sockets", lambda _p: [])
        monkeypatch.setattr(
            "jacked.service.bind.log_remote_exposure", lambda p, db=None: seen.append(p)
        )
        monkeypatch.setattr(uvicorn, "Config", lambda *a, **k: {"a": a, "k": k})
        monkeypatch.setattr(uvicorn, "Server", _FakeServer)

        result = CliRunner().invoke(main, ["webux", "--no-browser", "--host", "0.0.0.0"])

        assert result.exit_code == 0, result.output
        assert seen == [plan]


def test_status_flags_a_launchd_job_that_never_ran(tmp_path, monkeypatch):
    """#178i: "Autostart: enabled" while launchd had the job loaded with
    runs = 0 read as fine; nothing was going to start the service."""
    import subprocess
    from types import SimpleNamespace

    from jacked.cli import main
    from jacked.service.autostart import AutostartState

    monkeypatch.setattr(
        "jacked.service.platform.inspect_autostart",
        lambda: SimpleNamespace(state=AutostartState.OWNED_ENABLED, reason=""),
    )
    # The drift probe asks launchd before it reads the manifest: the job is
    # loaded, so it has nothing to report and the never-ran hint shows.
    monkeypatch.setattr(subprocess, "run", _Launchctl(loaded=True))  # macOS only
    monkeypatch.setattr(
        "jacked.service.platform.launchd_job_never_ran", lambda **_kwargs: True
    )
    with patch("jacked.service.PID_FILE", tmp_path / "nope.pid"):
        result = CliRunner().invoke(main, ["service", "status"])
    text = " ".join(result.output.split())  # Rich wraps at the console width
    assert "loaded but never ran" in text
    assert "jacked service restart" in text


# ---------------------------------------------------------------------------
# #128i: "Autostart: enabled" must mean the definition supervises the
# running service, not only that an owned definition exists.
# ---------------------------------------------------------------------------

_LIVE_PROCESS = {
    "pid": 4242,
    "creation_id": "test-creation",
    "executable": "/opt/jacked/python",
}


def _publish_live_manifest(monkeypatch, spec, *, alive=True, paths=None):
    """Publish a signed manifest for ``spec`` and fake its process liveness."""
    from jacked.service import instance_storage
    from jacked.service.instance import (
        BindIdentity,
        InstanceManifest,
        ProcessIdentity,
        current_user_identity,
        publish_manifest,
    )
    from jacked.service.lifecycle import default_service_paths

    paths = paths or default_service_paths()
    process = ProcessIdentity(**_LIVE_PROCESS)
    manifest = InstanceManifest.create(
        spec=spec,
        process=process,
        user_id=current_user_identity(),
        machine_id="machine-test",
        bind=BindIdentity(host="127.0.0.1", port=8321),
        control_address=str(paths.root / "control.sock"),
    )
    publish_manifest(paths.manifest, manifest)

    def identity(pid):
        if not alive:
            raise ProcessLookupError(pid)
        return process

    monkeypatch.setattr(instance_storage, "process_identity", identity)
    return manifest


def _running_status(manifest):
    return {
        "ok": True,
        "result": {
            "state": "running",
            "quarantine": False,
            "build_version": manifest.build_version,
            "protocol_version": manifest.protocol_version,
            "generation": manifest.generation,
            "port": 8321,
        },
    }


class _Launchctl:
    """Stand in for launchctl; refuse every other command."""

    def __init__(self, *, loaded):
        self.loaded = loaded
        self.calls = []

    def __call__(self, argv, **_kwargs):
        from types import SimpleNamespace

        argv = list(argv)
        self.calls.append(argv)
        if argv[:2] == ["launchctl", "print-disabled"]:
            return SimpleNamespace(
                returncode=0, stdout="disabled services = {\n}\n", stderr=""
            )
        if argv[:2] == ["launchctl", "print"]:
            if self.loaded:
                return SimpleNamespace(
                    returncode=0,
                    stdout="gui/501/ai.hank.jacked = {\n\tstate = running\n\truns = 1\n}\n",
                    stderr="",
                )
            return SimpleNamespace(
                returncode=113, stdout="", stderr="Could not find service"
            )
        raise AssertionError(f"unexpected command: {argv}")


def _owned_enabled(generation):
    from jacked.service.autostart import AutostartInspection, AutostartState

    return AutostartInspection(AutostartState.OWNED_ENABLED, generation=generation)


def _flat(output):
    return " ".join(output.split())  # Rich wraps at the console width


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS only")
def test_status_says_an_unloaded_launchd_job_does_not_supervise_the_service(
    tmp_path, monkeypatch
):
    """#128i: an owned plist, `launchctl print` exits 113, and a manual
    service runs. "Autostart: enabled" alone hid that nothing restarts it."""
    import subprocess
    from pathlib import Path

    from jacked.cli import main
    from jacked.service.spec import SupervisorKind
    from tests.unit.service.supervisor_test_support import installed_artifact, make_spec

    render = tmp_path / "render"
    render.mkdir()
    _spec, _environment, rendered, _path = installed_artifact(
        render, SupervisorKind.LAUNCHD
    )
    plist = Path.home() / "Library" / "LaunchAgents" / "ai.hank.jacked.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(rendered.content)
    manifest = _publish_live_manifest(monkeypatch, make_spec(SupervisorKind.MANUAL))
    launchctl = _Launchctl(loaded=False)
    monkeypatch.setattr(subprocess, "run", launchctl)

    with patch(
        "jacked.service.ipc.send_native_control",
        return_value=_running_status(manifest),
    ):
        result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert (
        "Autostart: enabled (not supervising the running service: launchd job "
        "not loaded; run `jacked service restart`)"
    ) in _flat(result.output)
    # The probe reuses the inspection that status already made: on Windows a
    # second native manager query is a second PowerShell COM call.
    assert [call[:2] for call in launchctl.calls].count(
        ["launchctl", "print-disabled"]
    ) == 1


def test_status_names_a_manual_supervisor_beside_a_loaded_definition(monkeypatch):
    import subprocess

    from jacked.cli import main
    from jacked.service.spec import SupervisorKind
    from tests.unit.service.supervisor_test_support import make_spec

    manifest = _publish_live_manifest(monkeypatch, make_spec(SupervisorKind.MANUAL))
    monkeypatch.setattr(
        "jacked.service.platform.inspect_autostart",
        lambda run=None: _owned_enabled(manifest.generation),
    )
    monkeypatch.setattr(subprocess, "run", _Launchctl(loaded=True))  # macOS only

    with patch(
        "jacked.service.ipc.send_native_control",
        return_value=_running_status(manifest),
    ):
        result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert (
        "Autostart: enabled (not supervising the running service: the running "
        "service is under a manual supervisor; run `jacked service restart`)"
    ) in _flat(result.output)


def test_status_names_a_generation_the_definition_does_not_run(monkeypatch):
    import subprocess

    from jacked.cli import main
    from jacked.service.lifecycle import supervisor_for_platform
    from tests.unit.service.supervisor_test_support import make_spec

    manifest = _publish_live_manifest(
        monkeypatch, make_spec(supervisor_for_platform(), launcher_hash="d" * 64)
    )
    on_disk = "e" * 64
    monkeypatch.setattr(
        "jacked.service.platform.inspect_autostart",
        lambda run=None: _owned_enabled(on_disk),
    )
    monkeypatch.setattr(subprocess, "run", _Launchctl(loaded=True))  # macOS only

    with patch(
        "jacked.service.ipc.send_native_control",
        return_value=_running_status(manifest),
    ):
        result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert (
        "(not supervising the running service: generation "
        f"{on_disk[:12]} on disk, {manifest.generation[:12]} running; "
        "run `jacked service restart`)"
    ) in _flat(result.output)


def test_status_stays_plain_enabled_when_the_definition_runs_the_service(
    monkeypatch,
):
    import subprocess

    from jacked.cli import main
    from jacked.service.lifecycle import supervisor_for_platform
    from tests.unit.service.supervisor_test_support import make_spec

    manifest = _publish_live_manifest(monkeypatch, make_spec(supervisor_for_platform()))
    monkeypatch.setattr(
        "jacked.service.platform.inspect_autostart",
        lambda run=None: _owned_enabled(manifest.generation),
    )
    monkeypatch.setattr(subprocess, "run", _Launchctl(loaded=True))  # macOS only

    with patch(
        "jacked.service.ipc.send_native_control",
        return_value=_running_status(manifest),
    ):
        result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert "Autostart: enabled" in [line.strip() for line in result.output.splitlines()]
    assert "not supervising" not in result.output
    assert "never ran" not in result.output


_LIVE_UNLOADED_LABEL = (
    "Autostart: enabled (not supervising the running service: launchd job "
    "not loaded; run `jacked service restart`)"
)
_STOPPED_UNLOADED_LABEL = (
    "Autostart: enabled (will not start the service until the next login: "
    "launchd job not loaded; run `jacked service restart`)"
)


def test_status_shows_the_drift_reason_instead_of_the_never_ran_hint(monkeypatch):
    """The never-ran hint is kept only for the state the probe cannot see."""
    from jacked.cli import main

    monkeypatch.setattr(
        "jacked.service.platform.inspect_autostart",
        lambda run=None: _owned_enabled(None),
    )
    monkeypatch.setattr("jacked.service.platform.launchd_job_probe", lambda: None)
    monkeypatch.setattr(
        "jacked.service.platform.supervision_drift",
        lambda **_kwargs: "launchd job not loaded",
    )
    monkeypatch.setattr(
        "jacked.service.platform.launchd_job_never_ran", lambda **_kwargs: True
    )

    result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    text = _flat(result.output)
    assert "Jacked Service: stopped" in text
    assert _STOPPED_UNLOADED_LABEL in text
    assert "never ran" not in text


@pytest.mark.parametrize("verdict", ["stopped", "indeterminate", "running"])
def test_status_words_an_unloaded_job_by_the_printed_verdict(monkeypatch, verdict):
    """Only a live service is "the running service". A stopped service, and
    a manifest whose control call fails (a dead process leaves one too), get
    the words that are true either way: launchd loads the plist again at the
    next login, and until then nothing starts the service."""
    from jacked.cli import main
    from jacked.service.platform import LAUNCHD_JOB_NOT_LOADED
    from jacked.service.spec import SupervisorKind
    from tests.unit.service.supervisor_test_support import make_spec

    monkeypatch.setattr(
        "jacked.service.platform.inspect_autostart",
        lambda run=None: _owned_enabled(None),
    )
    monkeypatch.setattr("jacked.service.platform.launchd_job_probe", lambda: None)
    monkeypatch.setattr(
        "jacked.service.platform.supervision_drift",
        lambda **_kwargs: LAUNCHD_JOB_NOT_LOADED,
    )
    control = {}
    if verdict != "stopped":
        manifest = _publish_live_manifest(monkeypatch, make_spec(SupervisorKind.MANUAL))
        if verdict == "running":
            control["return_value"] = _running_status(manifest)
        else:
            control["side_effect"] = ConnectionRefusedError("no listener")

    with patch("jacked.service.ipc.send_native_control", **control):
        result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    text = _flat(result.output)
    heading = {
        "stopped": "Jacked Service: stopped",
        "indeterminate": "Jacked Service: ownership indeterminate",
        "running": "Jacked Service: running",
    }[verdict]
    assert heading in text
    expected = _LIVE_UNLOADED_LABEL if verdict == "running" else _STOPPED_UNLOADED_LABEL
    assert expected in text


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS only")
@pytest.mark.parametrize("answer", ["loaded, never ran", "timed out"])
def test_status_asks_launchctl_once_for_both_launchd_checks(
    monkeypatch, caplog, answer
):
    """The drift check and the never-ran check asked launchctl the same
    question, so a launchctl that could not answer logged two WARNINGs. One
    shared probe now serves both."""
    import logging
    import subprocess
    from types import SimpleNamespace

    from jacked.cli import main

    monkeypatch.setattr(
        "jacked.service.platform.inspect_autostart",
        lambda run=None: _owned_enabled(None),
    )
    calls = []

    def launchctl(argv, **_kwargs):
        argv = list(argv)
        calls.append(argv)
        if argv[:2] != ["launchctl", "print"]:
            raise AssertionError(f"unexpected command: {argv}")
        if answer == "timed out":
            raise subprocess.TimeoutExpired(argv, 10)
        return SimpleNamespace(
            returncode=0,
            stdout="gui/501/ai.hank.jacked = {\n\tstate = not running\n\truns = 0\n}\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", launchctl)
    with caplog.at_level(logging.WARNING, logger="jacked.service.platform"):
        result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert len(calls) == 1, calls
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == "jacked.service.platform" and record.levelno == logging.WARNING
    ]
    text = _flat(result.output)
    if answer == "timed out":
        assert warnings == [
            "launchctl could not be asked about the jacked job (TimeoutExpired); "
            "autostart supervision was not checked"
        ]
        assert "Autostart: enabled" in text
    else:
        assert warnings == []
        assert "(the launchd job is loaded but never ran; run `jacked service restart`)" in text


# ---------------------------------------------------------------------------
# #161i: `jacked install` applies the shared liveness rule to the manifest of
# a manual owner. The presence of a manifest is not proof of a live owner.
# ---------------------------------------------------------------------------


def _raise(error):
    def fail(*_args, **_kwargs):
        raise error

    return fail


class _InstallFlow:
    """Record the install steps that matter here; fake the native manager."""

    def __init__(self, monkeypatch, tmp_path, *, control_error=None):
        import jacked.cli as cli
        from jacked.service.spec import SupervisorKind
        from jacked.service.supervisors import ArtifactDisposition, ArtifactInspection

        self.order = []
        spec = MagicMock(
            supervisor=SupervisorKind.LAUNCHD,
            service_id="ai.hank.jacked",
            generation="b" * 64,
        )
        monkeypatch.setattr(
            "jacked.service.lifecycle.provision_service_contract",
            lambda **_k: (spec, {}),
        )
        monkeypatch.setattr(
            "jacked.service.lifecycle.native_artifact_path",
            lambda *_a, **_k: tmp_path / "ai.hank.jacked.plist",
        )
        monkeypatch.setattr(
            "jacked.service.lifecycle.inspect_native_artifact",
            lambda *_a, **_k: MagicMock(
                artifact=ArtifactInspection(ArtifactDisposition.MATCHING)
            ),
        )

        def control(manifest_path, _action, **_kwargs):
            self.order.append("shutdown")
            if control_error is not None:
                raise control_error
            manifest_path.unlink()  # the owner exits and removes its manifest
            return {"ok": True}

        monkeypatch.setattr("jacked.service.ipc.send_native_control", control)
        monkeypatch.setattr(
            "jacked.service.lifecycle.install_native_owned",
            lambda *_a, **_k: (
                self.order.append("activate") or MagicMock(ok=True, reason="ok")
            ),
        )
        monkeypatch.setattr(
            cli,
            "_wait_owned_service_ready",
            lambda *_a, **_k: {"state": "running", "port": 8321},
        )


def _manual_spec():
    from jacked.service.spec import SupervisorKind
    from tests.unit.service.supervisor_test_support import make_spec

    return make_spec(SupervisorKind.MANUAL)


def test_install_starts_over_a_dead_manual_owner_without_a_handoff(
    tmp_path, monkeypatch, capsys
):
    """#161i: the manual service died without removing its manifest, so its
    control pipe is gone. Install used to send SHUTDOWN to it anyway."""
    import jacked.cli as cli

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=False)
    flow = _InstallFlow(
        monkeypatch, tmp_path, control_error=FileNotFoundError(2, "No such file")
    )

    assert cli._ensure_autostart_and_running(8321) is True

    assert flow.order == ["activate"]  # no SHUTDOWN to a dead owner
    output = capsys.readouterr().out
    assert "refused handoff" not in output
    assert "Autostart registered from exact ServiceSpec" in output


@pytest.mark.usefixtures("tray_service_can_start")
def test_service_install_command_starts_over_a_dead_manual_owner(
    tmp_path, monkeypatch
):
    from jacked.cli import main

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=False)
    flow = _InstallFlow(
        monkeypatch, tmp_path, control_error=FileNotFoundError(2, "No such file")
    )

    result = CliRunner().invoke(main, ["service", "install"])

    assert result.exit_code == 0, result.output
    assert flow.order == ["activate"]
    assert "refused handoff" not in result.output
    assert "Autostart registered from exact ServiceSpec" in result.output


def test_install_still_reports_a_live_manual_owner_it_cannot_reach(
    tmp_path, monkeypatch, capsys
):
    import jacked.cli as cli

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=True)
    flow = _InstallFlow(
        monkeypatch, tmp_path, control_error=FileNotFoundError(2, "No such file")
    )

    assert cli._ensure_autostart_and_running(8321) is False

    assert flow.order == ["shutdown"]  # nothing activated beside a live owner
    assert "manual service refused handoff (FileNotFoundError)" in _flat(
        capsys.readouterr().out
    )


def test_install_hands_off_from_a_live_manual_owner_that_accepts(
    tmp_path, monkeypatch
):
    import jacked.cli as cli

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=True)
    flow = _InstallFlow(monkeypatch, tmp_path)

    assert cli._ensure_autostart_and_running(8321) is True

    assert flow.order == ["shutdown", "activate"]


def test_install_leaves_a_live_supervised_owner_to_the_native_manager(
    tmp_path, monkeypatch
):
    """Only a manual owner gets SHUTDOWN; the supervisor install replaces a
    supervised one through the native manager."""
    import jacked.cli as cli
    from jacked.service.lifecycle import supervisor_for_platform
    from tests.unit.service.supervisor_test_support import make_spec

    _publish_live_manifest(monkeypatch, make_spec(supervisor_for_platform()))
    flow = _InstallFlow(monkeypatch, tmp_path)

    assert cli._ensure_autostart_and_running(8321) is True

    assert flow.order == ["activate"]


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError(2, "No such file"), ConnectionRefusedError(61, "refused")],
    ids=["FileNotFoundError", "ConnectionRefusedError"],
)
def test_release_reports_a_dead_owner_without_a_control_endpoint_as_gone(
    monkeypatch, error
):
    from jacked.cli import _release_manual_owner
    from jacked.service.lifecycle import default_service_paths

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=False)
    monkeypatch.setattr("jacked.service.ipc.send_native_control", _raise(error))

    assert _release_manual_owner(default_service_paths()) == (
        True,
        "previous service is gone",
    )


def test_release_treats_a_removed_manifest_as_a_gone_owner(monkeypatch):
    """The owner exited cleanly after the liveness read: it took its manifest
    and its control endpoint with it."""
    from jacked.cli import _release_manual_owner
    from jacked.service.lifecycle import default_service_paths

    paths = default_service_paths()
    assert not paths.manifest.exists()
    monkeypatch.setattr(
        "jacked.service.ipc.send_native_control",
        _raise(FileNotFoundError(2, "No such file")),
    )

    assert _release_manual_owner(paths) == (True, "previous service is gone")


def test_release_keeps_the_refusal_for_a_live_owner(monkeypatch):
    from jacked.cli import _release_manual_owner
    from jacked.service.lifecycle import default_service_paths

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=True)
    monkeypatch.setattr(
        "jacked.service.ipc.send_native_control",
        _raise(FileNotFoundError(2, "No such file")),
    )

    assert _release_manual_owner(default_service_paths()) == (
        False,
        "manual service refused handoff (FileNotFoundError)",
    )


def test_release_keeps_the_refusal_when_the_manifest_cannot_be_read(monkeypatch):
    from jacked.cli import _release_manual_owner
    from jacked.service.lifecycle import default_service_paths

    paths = default_service_paths()
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.manifest.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(
        "jacked.service.ipc.send_native_control",
        _raise(ConnectionRefusedError(61, "refused")),
    )

    assert _release_manual_owner(paths) == (
        False,
        "manual service refused handoff (ConnectionRefusedError)",
    )


def test_release_rechecks_liveness_only_when_the_endpoint_is_gone(monkeypatch):
    """A control error that is not "no endpoint" stays a refusal."""
    from jacked.cli import _release_manual_owner
    from jacked.service.lifecycle import default_service_paths

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=False)
    monkeypatch.setattr(
        "jacked.service.ipc.send_native_control",
        _raise(PermissionError(13, "Permission denied")),
    )

    assert _release_manual_owner(default_service_paths()) == (
        False,
        "manual service refused handoff (PermissionError)",
    )


def test_live_manifest_is_none_when_the_owner_exits_between_the_reads(monkeypatch):
    """The liveness rule reads the manifest a second time. An owner that
    exits in between takes the manifest with it: that is no live owner, not
    an exception for `jacked install` or `jacked service recover`."""
    from jacked.cli import _live_manifest
    from jacked.service.lifecycle import default_service_paths

    _publish_live_manifest(monkeypatch, _manual_spec(), alive=True)
    monkeypatch.setattr(
        "jacked.service.instance.manifest_is_proven_stale",
        _raise(FileNotFoundError(2, "No such file")),
    )

    assert _live_manifest(default_service_paths()) is None


def test_status_reports_a_truncated_launchd_plist_as_unowned(tmp_path, monkeypatch):
    """An interrupted write leaves a truncated plist. plistlib raises expat's
    ExpatError for it, which is not a ValueError, so inspect_autostart()
    raised and `jacked service status` crashed with a traceback."""
    from pathlib import Path

    from jacked.cli import main
    from jacked.service.autostart import AutostartState
    from jacked.service.platform import inspect_autostart
    from jacked.service.spec import SupervisorKind
    from tests.unit.service.supervisor_test_support import installed_artifact

    monkeypatch.setattr(sys, "platform", "darwin")
    render = tmp_path / "render"
    render.mkdir()
    _spec, _environment, rendered, _path = installed_artifact(
        render, SupervisorKind.LAUNCHD
    )
    plist = Path.home() / "Library" / "LaunchAgents" / "ai.hank.jacked.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(rendered.content[: len(rendered.content) // 2])

    inspection = inspect_autostart()

    assert inspection.state is AutostartState.FOREIGN
    assert inspection.reason == "unowned launchd definition"
    result = CliRunner().invoke(main, ["service", "status"])
    assert result.exit_code == 0, result.output
    assert "Autostart: foreign (unowned launchd definition)" in _flat(result.output)


def test_spawn_service_detached_falls_back_to_python_m_jacked_when_find_bin_is_none(
    tmp_path, monkeypatch
):
    import subprocess as _subprocess
    from jacked.cli import _spawn_service_detached

    captured = []
    monkeypatch.setattr("jacked.findbin.find_bin", lambda _name: None)
    monkeypatch.setattr("jacked.service.CLAUDE_DIR", tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        _subprocess,
        "Popen",
        lambda cmd, **kwargs: captured.append((cmd, kwargs)),
    )

    _spawn_service_detached(None, 8321)

    assert len(captured) == 1
    cmd, kwargs = captured[0]
    assert cmd == [sys.executable, "-I", "-m", "jacked", "service", "start", "--port", "8321"]
    assert kwargs["start_new_session"] is True
