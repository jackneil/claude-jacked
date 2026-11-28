"""The raw TCP forward check of ``jacked.service.serve_forward``.

Every test uses a fake ``tailscale`` CLI, never the real one. The configs
follow tailscale's ``ipn/serve.go`` types (``ServeConfig``,
``TCPPortHandler``) with example host names.
"""

from __future__ import annotations

import json
import logging
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

from jacked.service import bind, serve_fix, serve_forward, tailscale_cli
from jacked.service.serve_config import LocalAddresses, ServeAnswer
from jacked.service.serve_forward import (
    FORWARDED,
    NOT_FORWARDED,
    UNKNOWN,
    ServeForwardProbe,
)

PORT = 8321
HOST = "studio.tailnet-example.ts.net"

# `tailscale serve --bg 8321`: HTTP mode. The Web proxy goes to the same
# port, but each request carries forwarding headers, so it is not a raw forward.
HTTP_MODE = {
    "TCP": {"443": {"HTTPS": True}},
    "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{PORT}"}}}},
}
TOP_LEVEL_TCP = {"TCP": {str(PORT): {"TCPForward": f"127.0.0.1:{PORT}"}}}
FOREGROUND_TLS = {
    "Foreground": {
        "session-1": {"TCP": {"443": {"TCPForward": f"localhost:{PORT}", "TerminateTLS": HOST}}}
    }
}
SERVICE_TCP = {"Services": {"svc:dashboard": {"TCP": {"443": {"TCPForward": f"[::1]:{PORT}"}}}}}
OTHER_PORT = {"TCP": {"5432": {"TCPForward": "127.0.0.1:5432"}}}


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _cli(config, calls=None):
    text = config if isinstance(config, str) else json.dumps(config)

    def run(args, timeout):
        if calls is not None:
            calls.append((list(args), timeout))
        return subprocess.CompletedProcess(["tailscale", *args], 0, text, "")

    return run


def _probe(run, clock=None, **options):
    options = {"local": LocalAddresses, **options}
    return ServeForwardProbe(
        run=run, clock=clock or _Clock(), spawn=lambda check: check(), watch_spawn=lambda loop: None,
        **options,
    )


# --- The parser ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, NOT_FORWARDED),
        (HTTP_MODE, NOT_FORWARDED),
        (OTHER_PORT, NOT_FORWARDED),
        ({"TCP": {str(PORT): {"TCPForward": "unix:/run/app.sock"}}}, NOT_FORWARDED),
        ({"TCP": {str(PORT): {"TCPForward": f"100.64.0.9:{PORT}"}}}, NOT_FORWARDED),
        (TOP_LEVEL_TCP, FORWARDED),
        (FOREGROUND_TLS, FORWARDED),
        (SERVICE_TCP, FORWARDED),
        # A Foreground session of HTTP mode next to a raw forward still counts.
        ({**HTTP_MODE, "Foreground": {"s": TOP_LEVEL_TCP}}, FORWARDED),
        # Go dials the local system for an empty host and an unspecified address.
        ({"TCP": {"9000": {"TCPForward": f":{PORT}"}}}, FORWARDED),
        ({"TCP": {"9000": {"TCPForward": f"0.0.0.0:{PORT}"}}}, FORWARDED),
        ({"TCP": {"9000": {"TCPForward": f"[::]:{PORT}"}}}, FORWARDED),
        ({"TCP": {"9000": {"TCPForward": f"[::ffff:127.0.0.1]:{PORT}"}}}, FORWARDED),
    ],
    ids=[
        "no serve config",
        "HTTP mode",
        "another port",
        "unix socket",
        "a tailnet address",
        "top-level TCPForward",
        "Foreground TLS-terminated",
        "Services",
        "Foreground next to HTTP mode",
        "empty host",
        "0.0.0.0",
        "::",
        "IPv4-mapped loopback",
    ],
)
def test_the_state_of_each_serve_config(config, expected):
    assert _probe(_cli(config)).state(PORT) == expected


def test_null_from_the_cli_is_no_serve_config():
    assert _probe(_cli("null\n")).state(PORT) == NOT_FORWARDED


def test_each_background_forward_gets_its_own_off_command():
    config = {
        "TCP": {
            str(PORT): {"TCPForward": f"127.0.0.1:{PORT}"},
            "443": {"TCPForward": f"localhost:{PORT}", "TerminateTLS": HOST},
        },
        **SERVICE_TCP,
    }
    probe = _probe(_cli(config))

    assert probe.state(PORT) == FORWARDED
    assert probe.fix_for(PORT) == {
        "off": (
            "tailscale serve --service=<service> --tcp=443 off",
            f"tailscale serve --tcp={PORT} off",
            "tailscale serve --tls-terminated-tcp=443 off",
        ),
        "foreground": False,
        "by_name": True,
    }


def test_a_foreground_forward_has_no_off_command():
    """A foreground session ends when its `tailscale serve` command stops:
    `--tcp=<port> off` does not reach it."""
    probe = _probe(_cli(FOREGROUND_TLS))

    assert probe.state(PORT) == FORWARDED
    assert probe.fix_for(PORT) == {"off": (), "foreground": True, "by_name": True}


# --- No answer: the old rule stays --------------------------------------------


def _missing(args, timeout):
    raise FileNotFoundError(2, "No such file or directory", "tailscale")


def _timeout(args, timeout):
    raise subprocess.TimeoutExpired(["tailscale", *args], timeout)


def _exit_one(args, timeout):
    return subprocess.CompletedProcess(["tailscale", *args], 1, "", f"error for {HOST}\n")


@pytest.mark.parametrize(
    ("run", "cause"),
    [
        (_exit_one, "exit 1"),
        (_timeout, "TimeoutExpired"),
        (_cli("not json {"), "JSONDecodeError"),
        (_cli("[1, 2]"), "not a JSON object"),
    ],
    ids=["non-zero exit", "time-out", "bad JSON", "not an object"],
)
def test_no_answer_is_unknown_and_logs_the_cause_once(caplog, run, cause):
    caplog.set_level(logging.INFO, logger="jacked.service.serve_forward")
    probe = _probe(run)

    assert probe.state(PORT) == UNKNOWN
    assert probe.state(PORT) == UNKNOWN

    lines = [r for r in caplog.records if r.name == "jacked.service.serve_forward"]
    assert len(lines) == 1
    assert lines[0].levelno == logging.INFO
    assert f"({cause})" in lines[0].getMessage()
    # Values-free: the CLI's own text (it can hold host names) is not logged.
    assert HOST not in lines[0].getMessage()


def test_a_check_that_raises_anything_is_unknown_and_never_stays_running():
    def broken(args, timeout):
        raise ValueError("boom")

    clock = _Clock()
    calls = []

    def counting(args, timeout):
        calls.append(1)
        return broken(args, timeout)

    probe = _probe(counting, clock)
    assert probe.state(PORT) == UNKNOWN
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)
    assert len(calls) == 2


# --- The cache and the thread ---------------------------------------------------


def test_the_cli_runs_once_per_window():
    clock = _Clock()
    calls = []
    probe = _probe(_cli(TOP_LEVEL_TCP, calls), clock)

    for _ in range(50):
        assert probe.state(PORT) == FORWARDED
    assert len(calls) == 1
    assert calls[0] == (["serve", "status", "--json"], serve_forward.CLI_TIMEOUT_SECONDS)

    clock.now += serve_forward.WINDOW_SECONDS - 1
    probe.state(PORT)
    assert len(calls) == 1

    clock.now += 1
    probe.state(PORT)
    assert len(calls) == 2


def test_a_read_never_runs_the_cli_in_the_caller():
    """state() runs on the event loop: it gives the last answer and starts
    one background check, never more than one at a time."""
    spawned = []
    calls = []
    probe = ServeForwardProbe(run=_cli(TOP_LEVEL_TCP, calls), clock=_Clock(), spawn=spawned.append)

    assert probe.state(PORT) == UNKNOWN
    assert probe.state(PORT) == UNKNOWN
    assert calls == []
    assert len(spawned) == 1

    spawned[0]()
    assert probe.state(PORT) == FORWARDED


def test_the_default_spawn_runs_the_check_on_a_daemon_thread():
    started = []

    class _Thread:
        def __init__(self, target, name, daemon):
            started.append((target, name, daemon))

        def start(self):
            pass

    with mock.patch.object(serve_forward.threading, "Thread", _Thread):
        ServeForwardProbe(run=_cli({})).prime()

    assert len(started) == 1
    assert started[0][1:] == ("jacked-serve-forward", True)


class _Stop:
    """A stand-in for the watch loop's stop event: ``ticks`` waits time out, then it is set."""

    def __init__(self, ticks, clock, window):
        self.ticks, self.clock, self.window, self.waits = ticks, clock, window, 0

    def is_set(self):
        return False

    def wait(self, timeout):
        assert timeout == self.window
        self.waits += 1
        if self.waits > self.ticks:
            return True  # stop_watch: the loop ends before the next check
        self.clock.now += timeout
        return False


def test_the_watch_checks_at_once_then_once_per_window():
    clock = _Clock()
    calls = []
    probe = _probe(_cli({}, calls), clock)

    probe._watch_loop(_Stop(3, clock, serve_forward.WINDOW_SECONDS))

    assert len(calls) == 4


def test_the_watch_sees_a_new_forward_with_no_request_in_between():
    """A forward made during a quiet hour: the next request must not get the
    hour-old answer. The watch refreshes it, so the first read refuses."""
    clock = _Clock()
    answers = [{}, {}, TOP_LEVEL_TCP]
    calls = []

    def run(args, timeout):
        calls.append(1)
        return _cli(answers[min(len(calls), len(answers)) - 1])(args, timeout)

    started_reads = []
    probe = ServeForwardProbe(
        run=run, clock=clock, spawn=started_reads.append, watch_spawn=lambda loop: None
    )
    probe._watch_loop(_Stop(2, clock, serve_forward.WINDOW_SECONDS))

    assert probe.state(PORT) == FORWARDED
    # The read found a new answer, so it started no check of its own.
    assert started_reads == []


def test_without_the_watch_a_read_after_a_quiet_hour_starts_a_check():
    """With no bind plan (no watch), the stale answer is served once while
    the read-started check runs. That is the backup path, not the service path."""
    clock = _Clock()
    started_reads = []
    probe = ServeForwardProbe(
        run=_cli(TOP_LEVEL_TCP), clock=clock, spawn=started_reads.append, watch_spawn=lambda loop: None
    )
    probe.refresh()
    clock.now += 3600

    probe.state(PORT)
    assert len(started_reads) == 1


def test_watch_starts_one_loop_and_stop_watch_ends_it():
    loops = []
    probe = ServeForwardProbe(run=_cli({}), clock=_Clock(), spawn=lambda check: check(),
                              watch_spawn=loops.append)

    probe.watch()
    probe.watch()
    assert len(loops) == 1

    probe.stop_watch()
    loops[0]()  # the stop event is set: the loop ends at once
    probe.watch()
    assert len(loops) == 2
    probe.stop_watch()


def test_a_read_before_the_first_check_does_not_hide_its_info_line(caplog):
    """A request during the startup check reads "pending". When the check
    then finds no CLI, the INFO line is still written."""
    caplog.set_level(logging.INFO, logger="jacked.service.serve_forward")
    started = []
    probe = ServeForwardProbe(run=_timeout, clock=_Clock(), spawn=started.append,
                              watch_spawn=lambda loop: None, local=LocalAddresses)

    assert probe.state(PORT) == UNKNOWN
    started[0]()
    assert probe.state(PORT) == UNKNOWN

    lines = [r.getMessage() for r in caplog.records if r.name == "jacked.service.serve_forward"]
    assert len(lines) == 1
    assert "(TimeoutExpired)" in lines[0]


# --- The log lines ------------------------------------------------------------------


def test_one_warning_per_state_change_that_names_the_fix(caplog):
    caplog.set_level(logging.INFO, logger="jacked.service.serve_forward")
    clock = _Clock()
    answers = [FOREGROUND_TLS, FOREGROUND_TLS, HTTP_MODE, TOP_LEVEL_TCP]
    calls = []

    def run(args, timeout):
        calls.append(1)
        return _cli(answers[len(calls) - 1])(args, timeout)

    probe = _probe(run, clock)
    for _ in answers:
        probe.state(PORT)
        probe.state(PORT)
        clock.now += serve_forward.WINDOW_SECONDS

    lines = [r for r in caplog.records if r.name == "jacked.service.serve_forward"]
    assert [r.levelno for r in lines] == [logging.WARNING] * 3
    first, gone, again = (r.getMessage() for r in lines)
    assert "stop the `tailscale serve` command that runs in the foreground" in first
    assert f"`tailscale serve --bg {PORT}`" in first
    assert "is gone" in gone
    assert f"`tailscale serve --tcp={PORT} off`" in again
    for message in (first, gone, again):
        assert HOST not in message


def _sequence(*answers):
    """A fake CLI that gives each answer in turn: a config dict or a failing CLI."""
    calls = []

    def run(args, timeout):
        answer = answers[min(len(calls), len(answers) - 1)]
        calls.append(1)
        return answer(args, timeout) if callable(answer) else _cli(answer)(args, timeout)

    return run


def _states(run, reads):
    clock = _Clock()
    probe = _probe(run, clock)
    states = []
    for _ in range(reads):
        states.append(probe.state(PORT))
        clock.now += serve_forward.WINDOW_SECONDS
    return states


@pytest.mark.parametrize(
    "failure", [_timeout, _exit_one, _cli("not json {")],
    ids=["time-out", "non-zero exit", "bad JSON"],
)
def test_a_forward_stays_while_the_cli_gives_no_answer(caplog, failure):
    """Fail closed: a forward that was seen stays until a check reads the
    config again. One WARNING says that the state is kept."""
    caplog.set_level(logging.INFO, logger="jacked.service.serve_forward")

    states = _states(_sequence(TOP_LEVEL_TCP, failure, failure), 3)

    assert states == [FORWARDED, FORWARDED, FORWARDED]
    kept = [r for r in caplog.records if "keeping the raw TCP forward state" in r.getMessage()]
    assert len(kept) == 1
    assert kept[0].levelno == logging.WARNING
    assert HOST not in kept[0].getMessage()


def test_a_good_check_clears_a_kept_forward():
    states = _states(_sequence(TOP_LEVEL_TCP, _timeout, {}), 3)

    assert states == [FORWARDED, FORWARDED, NOT_FORWARDED]


def test_no_forward_ever_seen_and_no_answer_keeps_the_old_rule():
    states = _states(_sequence({}, _timeout), 2)

    assert states == [NOT_FORWARDED, UNKNOWN]


def test_a_cleared_forward_is_not_kept_by_a_later_failure():
    states = _states(_sequence(TOP_LEVEL_TCP, {}, _timeout), 3)

    assert states == [FORWARDED, NOT_FORWARDED, UNKNOWN]


def test_a_kept_forward_logs_again_after_a_good_check(caplog):
    caplog.set_level(logging.INFO, logger="jacked.service.serve_forward")

    _states(_sequence(TOP_LEVEL_TCP, _timeout, TOP_LEVEL_TCP, _timeout), 4)

    kept = [r for r in caplog.records if "keeping the raw TCP forward state" in r.getMessage()]
    assert len(kept) == 2


# --- The wiring -----------------------------------------------------------------------


@pytest.mark.real_tailscale_seam
def test_the_cli_call_has_the_flags_of_every_tailscale_call(monkeypatch):
    """tailscale_cli.run_tailscale: the located CLI, a time limit, no console window."""
    monkeypatch.setattr(tailscale_cli, "tailscale_program", lambda: "/opt/example/tailscale")
    result = subprocess.CompletedProcess([], 0, "{}", "")
    with mock.patch("jacked.service.tailscale_cli.subprocess.run", return_value=result) as run:
        assert serve_forward.read_serve_config() == (ServeAnswer(), None)

    run.assert_called_once_with(
        ["/opt/example/tailscale", "serve", "status", "--json"],
        capture_output=True,
        text=True,
        timeout=serve_forward.CLI_TIMEOUT_SECONDS,
        creationflags=tailscale_cli.NO_WINDOW,
    )


def test_the_service_port_is_the_bound_port_else_jacked_port(monkeypatch):
    monkeypatch.setattr(bind, "_active_plan", None)
    monkeypatch.setenv("JACKED_PORT", "9123")
    assert serve_forward.service_port() == 9123

    monkeypatch.setattr(bind, "_active_plan", bind._loopback_plan(9555))
    assert serve_forward.service_port() == 9555


def test_the_public_helpers_read_the_service_port(tailscale_serve_config):
    tailscale_serve_config(TOP_LEVEL_TCP)

    assert serve_forward.raw_tcp_forward_found() is True
    assert serve_fix.raw_tcp_forward_fix() == {
        "off": [f"tailscale serve --tcp={PORT} off"],
        "foreground": False,
        "http_mode": f"tailscale serve --bg {PORT}",
        "by_name": False,
        "kept": False,
        "kept_reason": None,
        "daemon_down": False,
        "unreadable_store": False,
    }

    tailscale_serve_config(OTHER_PORT)
    assert serve_forward.raw_tcp_forward_found() is False
    assert serve_fix.raw_tcp_forward_fix() is None


# --- Finding the CLI from the service ----------------------------------------------
# The service PATH has system folders only (service.environment._SAFE_PATHS).


def _no_install(monkeypatch, *, on_path=None, home=None, installed=(), refusal=None):
    monkeypatch.setattr("jacked.findbin.find_on_path", lambda name: on_path)
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: home)
    monkeypatch.setattr(tailscale_cli, "_tailscale_install_paths", lambda: [str(path) for path in installed])
    monkeypatch.setattr("jacked.findbin.trusted_path_refusal", lambda path: refusal)


def test_the_cli_on_path_comes_first(monkeypatch, tmp_path):
    installed = tmp_path / "Tailscale"
    installed.write_text("")
    _no_install(monkeypatch, on_path="/usr/local/bin/tailscale", home="/home/u/.local/bin/tailscale",
                installed=[installed])

    assert tailscale_cli.tailscale_program() == "/usr/local/bin/tailscale"


def test_the_installer_folder_comes_before_the_home_folders(monkeypatch, tmp_path):
    """No Tailscale installer uses ~/.local/bin or ~/.cargo/bin, and on
    Windows find_bin does not check them, so a stray copy there must not win."""
    installed = tmp_path / "Tailscale"
    installed.write_text("")
    _no_install(monkeypatch, home="/home/u/.local/bin/tailscale",
                installed=[tmp_path / "missing", installed])

    assert tailscale_cli.tailscale_program() == str(installed)


def test_an_installer_folder_that_others_can_change_is_refused(monkeypatch, tmp_path):
    installed = tmp_path / "Tailscale"
    installed.write_text("")
    _no_install(monkeypatch, installed=[installed], refusal="writable by others")

    assert tailscale_cli.tailscale_program() is None


def test_the_home_folders_come_last(monkeypatch):
    _no_install(monkeypatch, home="/home/u/.local/bin/tailscale")

    assert tailscale_cli.tailscale_program() == "/home/u/.local/bin/tailscale"


def test_no_cli_anywhere_gives_none(monkeypatch):
    _no_install(monkeypatch)

    assert tailscale_cli.tailscale_program() is None


@pytest.mark.parametrize(
    ("platform", "program_files", "expected"),
    [
        ("darwin", None, ["/Applications/Tailscale.app/Contents/MacOS/Tailscale"]),
        ("win32", r"D:\Apps", [r"D:\Apps\Tailscale\tailscale.exe", r"C:\Program Files\Tailscale\tailscale.exe"]),
        ("win32", None, [r"C:\Program Files\Tailscale\tailscale.exe"]),
        ("linux", None, list(tailscale_cli._LINUX_CLI_PATHS)),
    ],
)
def test_the_installer_folders_of_each_platform(monkeypatch, platform, program_files, expected):
    # Patch the module under test only: tailscale_cli.sys, not the process-wide sys.
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))
    if program_files:
        monkeypatch.setenv("ProgramFiles", program_files)
    else:
        monkeypatch.delenv("ProgramFiles", raising=False)

    assert tailscale_cli._tailscale_install_paths() == expected


# --- Where this dashboard listens: names and webux --reload (S-F7, L-F7) ----------

OWN_TAILNET = "100.64.12.7"
LAN = "192.0.2.44"


def _forward_to(address):
    return {"TCP": {"443": {"TCPForward": f"{address}:{PORT}"}}}


def test_a_plan_host_that_is_a_name_lets_the_address_test_decide(monkeypatch, tailscale_serve_config):
    """`jacked webux --host studio.local`: resolve_bind keeps the name, and
    the socket binds whatever it resolves to. The forward target is tested."""
    import dataclasses

    from jacked.service import serve_config

    probe = tailscale_serve_config(_forward_to(LAN), local=serve_forward.plan_addresses)
    plan = dataclasses.replace(bind._loopback_plan(PORT), mode="cli", addresses=("studio.local",),
                               primary_host="studio.local")
    monkeypatch.setattr(bind, "_active_plan", plan)
    monkeypatch.setattr(serve_config, "is_own_address", lambda ip: ip == LAN)

    assert probe.state(PORT) == FORWARDED


@pytest.mark.parametrize(
    ("jacked_host", "target", "expected"),
    [
        (OWN_TAILNET, OWN_TAILNET, FORWARDED),  # webux --reload --host <tailnet address>
        ("0.0.0.0", LAN, FORWARDED),  # webux --reload --host 0.0.0.0
        ("studio.local", LAN, FORWARDED),  # a name: the address test decides
        ("127.0.0.1", LAN, NOT_FORWARDED),  # loopback only: a LAN target reaches nothing
    ],
)
def test_with_no_plan_the_jacked_host_says_where_the_dashboard_listens(
    monkeypatch, tailscale_serve_config, jacked_host, target, expected
):
    from jacked.service import serve_config

    probe = tailscale_serve_config(_forward_to(target), local=serve_forward.plan_addresses)
    monkeypatch.setenv("JACKED_HOST", jacked_host)
    monkeypatch.setattr(serve_config, "is_own_address", lambda ip: ip == LAN)

    assert probe.state(PORT) == expected


def test_with_no_plan_a_client_at_the_jacked_host_address_is_this_machine(monkeypatch, tailscale_serve_config):
    tailscale_serve_config({})
    monkeypatch.setenv("JACKED_HOST", OWN_TAILNET)

    assert serve_forward.is_this_machine(OWN_TAILNET) is True
    assert serve_forward.is_this_machine("100.64.99.1") is False


# --- S-F10: jacked never runs a bare name --------------------------------------


@pytest.mark.real_tailscale_seam
@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_with_no_cli_found_nothing_runs(monkeypatch, platform):
    """A bare name lets CreateProcess search the interpreter's folder and
    the current folder on Windows, which find_on_path skips on purpose."""
    _no_install(monkeypatch)
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))

    with mock.patch("jacked.service.tailscale_cli.subprocess.run") as run:
        with pytest.raises(FileNotFoundError):
            tailscale_cli.run_tailscale(["serve", "status", "--json"], 3)

    run.assert_not_called()


# --- The signs of tailscaled (ruling F3) ------------------------------------------

_REAL_SIGNS = tailscale_cli.tailscaled_signs  # conftest fakes it for every other test


@pytest.mark.parametrize(
    ("platform", "present", "expected"),
    [
        ("darwin", {"/var/run/tailscaled.socket"}, ("LocalAPI socket",)),
        ("darwin", {"/Applications/Tailscale.app"}, ("app bundle",)),
        (
            "darwin",
            {"/Applications/Tailscale.app", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"},
            ("installer path", "app bundle"),
        ),
        ("linux", {"/var/run/tailscale/tailscaled.sock"}, ("LocalAPI socket",)),
        ("linux", {"/var/packages/Tailscale/var/tailscaled.sock"}, ("LocalAPI socket",)),
        ("linux", {"/snap/bin/tailscale"}, ("installer path",)),
        ("linux", {"/tmp/tailscale/tailscaled.sock"}, ("LocalAPI socket",)),  # QNAP: fail closed
        ("linux", set(), ()),
        ("freebsd14", {"/var/run/tailscale/tailscaled.sock"}, ("LocalAPI socket",)),
        ("darwin", set(), ()),
    ],
)
def test_the_signs_of_tailscaled_on_each_platform(monkeypatch, platform, present, expected):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))

    assert _REAL_SIGNS(exists=present.__contains__, isdir=lambda path: False, service=lambda: False) == expected


@pytest.mark.parametrize(
    ("folders", "service", "expected"),
    [
        ({r"C:\Program Files\Tailscale"}, True, ("install folder", "Windows service")),
        (set(), True, ("Windows service",)),
        (set(), False, ()),
    ],
)
def test_the_signs_of_tailscaled_on_windows(monkeypatch, folders, service, expected):
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.delenv("ProgramFiles", raising=False)

    assert _REAL_SIGNS(exists=lambda path: False, isdir=folders.__contains__, service=lambda: service) == expected


def test_the_windows_service_test_is_false_where_there_is_no_registry():
    if tailscale_cli.sys.platform == "win32":
        pytest.skip("the real registry decides on Windows")
    assert tailscale_cli._windows_service_installed() is False


def test_a_qnap_socket_keeps_a_seen_forward_through_both_cli_misses(monkeypatch):
    """The lead's ruling on reading 6: the QNAP path (/tmp) is a sign. If it
    were not, a QNAP host where tailscaled runs and the CLI is not found
    would clear the lock while the forward is there (fail open)."""
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="linux"))
    present = {"/tmp/tailscale/tailscaled.sock"}
    monkeypatch.setattr(
        tailscale_cli,
        "tailscaled_signs",
        lambda: _REAL_SIGNS(exists=present.__contains__, isdir=lambda path: False, service=lambda: False),
    )

    def no_cli(args, timeout):
        raise FileNotFoundError(2, "No such file", "tailscale")

    answers = [_cli(TOP_LEVEL_TCP), no_cli, no_cli, no_cli]
    calls = []

    def run(args, timeout):
        calls.append(1)
        return answers[min(len(calls), len(answers)) - 1](args, timeout)

    clock = _Clock()
    probe = ServeForwardProbe(run=run, clock=clock, spawn=lambda check: check(),
                              watch_spawn=lambda loop: None, port=lambda: PORT, local=LocalAddresses)
    states = []
    for _ in range(4):
        states.append(probe.state(PORT))
        clock.now += serve_forward.WINDOW_SECONDS

    assert states == [FORWARDED] * 4
    assert len(calls) == 4
