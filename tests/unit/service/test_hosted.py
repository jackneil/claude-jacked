"""``jacked webux --hosted``: the contract with the app that starts it.

The parent app parses the first stdout line and the exit code, and it closes
the stdin pipe to stop the service. No test starts a server: ``uvicorn.Server``
and ``create_sockets`` are fakes, and the watch of stdin runs on ``os.pipe()``
with a fake exit (a real ``os._exit`` would end the pytest process with code 0).
The service conftest puts the lease and the manifest in ``tmp_path``.
"""

import io
import json
import logging
import os
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import uvicorn
from click.testing import CliRunner

from jacked import __version__, hosted
from jacked.cli import main
from jacked.headless import _NullStream
from jacked.service.instance import (
    ServiceLease,
    ServiceLeaseBusy,
    ServicePaths,
    current_process_identity,
    publish_manifest,
)
from jacked.service.instance_ownership import ServiceLeaseUnusable
from jacked.service.instance_storage import publish_private_json, read_private_json
from jacked.service.lifecycle import default_service_paths
from tests.unit.service.test_instance import _manifest, _spec


@pytest.fixture
def launch(monkeypatch):
    """Run the command with a fake server. ``seen`` says what the server got."""
    seen = {}

    class FakeServer:
        def __init__(self, config):
            seen["config"] = config

        def run(self, sockets=None):
            seen["sockets"] = sockets
            seen["env"] = {k: os.environ.get(k) for k in ("JACKED_HOSTED", "JACKED_HOST", "JACKED_PORT")}
            seen["hosted"] = hosted.is_hosted()
            paths = default_service_paths()
            seen["manifest"] = paths.manifest.exists()
            seen["owner"] = (hosted.owner_port(paths), hosted.hosted_owner_notice())
            with pytest.raises(ServiceLeaseBusy):
                ServiceLease(paths.lease).acquire()

    def create_sockets(plan):
        seen["addresses"] = plan.addresses
        return ["SOCKET"]

    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr("jacked.service.bind.create_sockets", create_sockets)
    monkeypatch.setattr(hosted, "watch_parent", lambda server: seen.update(watched=server))
    monkeypatch.setattr("webbrowser.open", lambda url: seen.update(browser=url))
    monkeypatch.setattr("jacked.service.bind._active_plan", None)
    # The command sets the flag and these variables: monkeypatch restores them.
    monkeypatch.setattr(hosted, "_hosted", False)
    monkeypatch.delenv("JACKED_HOSTED", raising=False)
    for name in ("JACKED_HOST", "JACKED_PORT"):
        monkeypatch.setenv(name, "before")

    def run(*args):
        return CliRunner().invoke(main, ["webux", "--hosted", "--port", "8399", *args]), seen

    return run


NOTICE = (
    f"jacked is running inside another app on port 8399 (pid {os.getpid()}). "
    "Quit that app to use the jacked service."
)


def _assert_released():
    paths = default_service_paths()
    with ServiceLease(paths.lease):
        assert not hosted._owner_record(paths).exists()


@pytest.fixture
def app_hosts_jacked():
    """This process looks like a hosted service on port 8399. Gives its paths."""
    paths = default_service_paths()
    hosted._write_owner(paths, 8399)
    return paths


def test_a_hosted_start_is_loopback_only_and_holds_the_lease_while_it_serves(launch):
    from jacked.web.database import Database

    db = Database()
    db.set_settings({"remote_access_enabled": "true", "remote_access_scope": "all"})
    db.close()

    result, seen = launch()

    assert result.exit_code == 0, result.output
    assert result.stdout == json.dumps({"jacked_hosted": "starting", "port": 8399, "version": __version__}) + "\n"
    assert seen["addresses"] == ("127.0.0.1",)
    assert seen["sockets"] == ["SOCKET"]
    # No JACKED_HOSTED: a child process would inherit it.
    assert seen["env"] == {"JACKED_HOSTED": None, "JACKED_HOST": "127.0.0.1", "JACKED_PORT": "8399"}
    assert seen["hosted"] is True
    assert seen["manifest"] is False
    assert seen["owner"] == (8399, NOTICE)
    assert "watched" in seen and "browser" not in seen
    _assert_released()


def test_a_busy_lease_prints_one_line_and_exits_3_before_it_binds(launch):
    """The holder left no evidence yet (a tray that is still starting).
    Discovery then answers its default port, 8321: a guess that would send the
    parent app to a port that nothing serves."""
    with ServiceLease(default_service_paths().lease):
        result, seen = launch()

    assert result.exit_code == 3
    assert result.stdout == '{"jacked_hosted": "busy", "port": null}\n'
    assert "addresses" not in seen


def test_a_port_that_cannot_be_bound_exits_1_with_no_json_and_frees_the_lease(launch, monkeypatch):
    def refuse(_plan):
        raise OSError("Failed to bind 127.0.0.1:8399")

    monkeypatch.setattr("jacked.service.bind.create_sockets", refuse)

    result, seen = launch()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "8399" in result.stderr
    assert "config" not in seen
    _assert_released()


def test_a_server_that_cannot_start_exits_1_and_not_the_busy_code(launch, monkeypatch):
    """uvicorn exits 3 when the app does not load or its startup fails. The
    parent app reads 3 as "another service runs" and would wait for it."""
    def cannot_start(_self, sockets=None):
        raise SystemExit(3)

    launch_server = uvicorn.Server
    monkeypatch.setattr(launch_server, "run", cannot_start)

    result, _seen = launch()

    assert result.exit_code == 1
    assert "could not start" in result.stderr
    _assert_released()


def test_a_lease_that_cannot_be_used_is_not_reported_as_busy(launch, monkeypatch):
    """No service holds it, so a parent app that waits for the port of a busy
    one waits forever."""
    def refuse(_self):
        raise ServiceLeaseUnusable("the existing service lease is unsafe")

    monkeypatch.setattr(ServiceLease, "acquire", refuse)

    result, seen = launch()

    assert result.exit_code == 1
    assert result.stdout == "" and "lease is unsafe" in result.stderr
    assert seen == {}


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--reload"], "--hosted cannot be combined"),
        (["--host", "0.0.0.0"], "--hosted cannot be combined"),
        (["--port", "0"], "between 1 and 65535"),
        (["--port", "65536"], "between 1 and 65535"),
    ],
)
def test_hosted_refuses_options_that_break_its_contract(launch, extra, message):
    result, seen = launch(*extra)

    assert result.exit_code == 2
    assert message in result.stderr
    assert result.stdout == "" and seen == {}


@pytest.mark.parametrize("live", [True, False])
def test_the_busy_port_comes_only_from_a_manifest_of_a_live_process(tmp_path, live):
    """A tray that crashed leaves its manifest behind. While another process
    holds the lease, that manifest still names the dead tray's port."""
    paths = ServicePaths.in_directory(tmp_path / "service")
    with ServiceLease(paths.lease):  # makes the private folder
        manifest = _manifest(_spec())  # its process identity matches no process
        if live:
            now = current_process_identity()
            manifest = manifest.replace_process(creation_id=now.creation_id, executable=now.executable)
        publish_manifest(paths.manifest, manifest)

        assert hosted.owner_port(paths) == (8321 if live else None)


def test_an_unreadable_manifest_gives_no_port(tmp_path):
    paths = ServicePaths.in_directory(tmp_path / "service")
    with ServiceLease(paths.lease):
        paths.manifest.write_bytes(b"{}")
        assert hosted.owner_port(paths) is None


@pytest.mark.parametrize(
    "change",
    [{"creation_id": "an earlier process with this pid"}, {"port": 0}, {"port": "8399"}, {"pid": "12"}],
    ids=["dead", "port 0", "text port", "text pid"],
)
def test_a_record_that_names_no_live_service_counts_as_absent(app_hosts_jacked, change):
    """A killed process leaves its record behind, and its pid can be used again."""
    paths = app_hosts_jacked
    assert hosted.hosted_owner_notice(paths) == NOTICE
    record = hosted._owner_record(paths)
    publish_private_json(record, {**read_private_json(record), **change})

    assert hosted.hosted_owner_notice(paths) is None
    assert hosted.owner_port(paths) is None


@pytest.fixture
def lifecycle_calls(monkeypatch):
    """Every step by which a service command could act. No real one runs."""
    calls = MagicMock()
    for target in (
        "jacked.cli._clear_start_failure_breaker",
        "jacked.cli._persist_remote_access_from_host",
        "jacked.cli._resolve_service_start_host",
        "jacked.cli._rearm_native_owner",
        "jacked.cli._spawn_service_detached",
        "jacked.cli._live_manifest",
        "jacked.service.ipc.send_native_control",
        "jacked.service.lifecycle.quarantine_invalid_ownership",
        "jacked.service.lifecycle.provision_service_contract",
        "jacked.service.tray.ServiceRunner",
    ):
        monkeypatch.setattr(target, getattr(calls, target.rsplit(".", 1)[1]))
    monkeypatch.delenv("JACKED_SERVICE_GENERATION", raising=False)
    return calls


@pytest.mark.parametrize("command", [["start"], ["restart", "--host", "0.0.0.0"], ["stop"], ["recover"]])
def test_a_service_command_names_the_app_and_does_nothing(app_hosts_jacked, lifecycle_calls, command):
    result = CliRunner().invoke(main, ["service", *command])

    assert result.exit_code == 1
    assert result.output == NOTICE + "\n"
    assert lifecycle_calls.mock_calls == []


def test_a_supervised_start_still_reaches_the_tray(app_hosts_jacked, lifecycle_calls, monkeypatch):
    """launchd, systemd and Task Scheduler run `jacked service start` too, and
    they retry an exit 1. The tray yields with exit 0, which ends the retries."""
    monkeypatch.setenv("JACKED_SERVICE_GENERATION", "a-generation")

    result = CliRunner().invoke(main, ["service", "start"])

    assert result.exit_code == 0, result.output
    lifecycle_calls.ServiceRunner.return_value.run.assert_called_once_with()


@pytest.mark.parametrize("crashed_tray", [False, True])
def test_status_names_the_app_in_place_of_stopped(app_hosts_jacked, absent_autostart, monkeypatch, crashed_tray):
    if crashed_tray:  # its manifest stays, and no control channel answers
        publish_manifest(app_hosts_jacked.manifest, _manifest(_spec()))
    monkeypatch.setattr("jacked.service.PID_FILE", app_hosts_jacked.legacy_pid)

    result = CliRunner().invoke(main, ["service", "status"])

    assert result.exit_code == 0, result.output
    assert " ".join(result.output.split()).startswith(NOTICE)
    assert "stopped" not in result.output and "indeterminate" not in result.output


def test_the_tray_logs_the_app_when_it_yields_the_lease(app_hosts_jacked, caplog):
    from jacked.service.tray import ServiceRunner

    with (
        patch("jacked.service.lifecycle.provision_service_contract", return_value=(MagicMock(), {})),
        patch("jacked.service.lifecycle.claim_service_ownership", side_effect=ServiceLeaseBusy("held")),
        caplog.at_level(logging.INFO, logger="jacked.service.tray"),
        pytest.raises(SystemExit) as exit_info,
    ):
        ServiceRunner().run()

    assert exit_info.value.code == 0  # the supervisor must not retry
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [NOTICE]


def test_the_server_stops_when_the_parent_closes_the_pipe():
    read_end, write_end = os.pipe()
    server = SimpleNamespace(should_exit=False)
    exits = []
    watch = threading.Thread(
        target=hosted.stop_with_parent, args=(read_end, server),
        kwargs={"grace": 0, "exit_now": lambda code: exits.append((code, server.should_exit))},
    )
    try:
        watch.start()
        os.write(write_end, b"a byte is not the end\n")
        watch.join(timeout=0.5)  # a watch that stops on data ends in this time
        assert watch.is_alive() and server.should_exit is False
    finally:
        os.close(write_end)
        watch.join(timeout=30)
        os.close(read_end)

    assert not watch.is_alive()
    # The server is asked to stop first. The hard exit is only the fallback.
    assert exits == [(0, True)]


def test_the_parent_pipe_moves_off_the_descriptor_that_children_inherit():
    """On Windows each child process that inherited the watched pipe hung at
    its start, so every provider CLI, git and tailscale call would hang."""
    read_end, write_end = os.pipe()
    with open(read_end, "r") as stream:
        private = hosted.take_parent_pipe(stream)
        try:
            assert os.get_inheritable(private) is False
            os.write(write_end, b"x")
            # The old descriptor is at its end while the pipe is still open.
            assert os.read(stream.fileno(), 16) == b""
            assert os.read(private, 16) == b"x"
            os.close(write_end)
            assert os.read(private, 16) == b""
        finally:
            os.close(private)


class _Terminal(io.StringIO):
    def isatty(self):
        return True

    def fileno(self):
        raise AssertionError("a terminal must not be watched")


@pytest.mark.parametrize("stream", [None, _NullStream(), _Terminal()], ids=["none", "headless", "terminal"])
def test_there_is_no_watch_without_a_parent_pipe(stream):
    """A headless start has a stand-in stdin that reads as ended: a watch on it
    would stop the server at once."""
    assert hosted.take_parent_pipe(stream) is None
