"""The raw TCP forward check of ``jacked.service.serve_forward``.

Every test uses a fake ``tailscale`` CLI, never the real one. The configs
follow tailscale's ``ipn/serve.go`` types (``ServeConfig``,
``TCPPortHandler``) with example host names.
"""

from __future__ import annotations

import json
import logging
import subprocess
from unittest import mock

import pytest

from jacked.service import bind, serve_forward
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


def _probe(run, clock=None):
    return ServeForwardProbe(run=run, clock=clock or _Clock(), spawn=lambda check: check())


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
        # Go dials the local system for an empty host.
        ({"TCP": {"9000": {"TCPForward": f":{PORT}"}}}, FORWARDED),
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
    ],
)
def test_the_state_of_each_serve_config(config, expected):
    assert _probe(_cli(config)).state(PORT) == expected


def test_null_from_the_cli_is_no_serve_config():
    assert _probe(_cli("null\n")).state(PORT) == NOT_FORWARDED


def test_each_forward_gets_its_own_off_command():
    config = {
        "TCP": {str(PORT): {"TCPForward": f"127.0.0.1:{PORT}"}},
        **FOREGROUND_TLS,
    }
    probe = _probe(_cli(config))

    assert probe.state(PORT) == FORWARDED
    assert probe.off_commands(PORT) == (
        f"tailscale serve --tcp={PORT} off",
        "tailscale serve --tls-terminated-tcp=443 off",
    )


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
        (_missing, "FileNotFoundError"),
        (_exit_one, "exit 1"),
        (_timeout, "TimeoutExpired"),
        (_cli("not json {"), "JSONDecodeError"),
        (_cli("[1, 2]"), "not a JSON object"),
    ],
    ids=["no CLI", "non-zero exit", "time-out", "bad JSON", "not an object"],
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
    assert "`tailscale serve --tls-terminated-tcp=443 off`" in first
    assert f"`tailscale serve --bg {PORT}`" in first
    assert "is gone" in gone
    assert f"`tailscale serve --tcp={PORT} off`" in again
    for message in (first, gone, again):
        assert HOST not in message


def test_a_forward_that_turns_unknown_falls_back_to_the_old_rule(caplog):
    """The lead's rule: unknown keeps the old behavior. One failed check
    after a forward was seen therefore treats loopback as local again. The
    INFO line records it."""
    caplog.set_level(logging.INFO, logger="jacked.service.serve_forward")
    clock = _Clock()
    answers = [_cli(TOP_LEVEL_TCP), _timeout]
    calls = []

    def run(args, timeout):
        calls.append(1)
        return answers[len(calls) - 1](args, timeout)

    probe = _probe(run, clock)
    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == UNKNOWN

    messages = [r.getMessage() for r in caplog.records if r.name == "jacked.service.serve_forward"]
    assert "(TimeoutExpired)" in messages[-1]


# --- The wiring -----------------------------------------------------------------------


@pytest.mark.real_tailscale_seam
def test_the_cli_call_has_the_flags_of_every_tailscale_call(monkeypatch):
    """bind.run_tailscale: the located CLI, a time limit, no console window."""
    monkeypatch.setattr(bind, "tailscale_program", lambda: "/opt/example/tailscale")
    result = subprocess.CompletedProcess([], 0, "{}", "")
    with mock.patch("jacked.service.bind.subprocess.run", return_value=result) as run:
        assert serve_forward.read_serve_config() == ({}, None)

    run.assert_called_once_with(
        ["/opt/example/tailscale", "serve", "status", "--json"],
        capture_output=True,
        text=True,
        timeout=serve_forward.CLI_TIMEOUT_SECONDS,
        creationflags=bind.NO_WINDOW,
    )


def test_publishing_a_bind_plan_starts_the_first_check(monkeypatch):
    primed = []
    monkeypatch.setattr(serve_forward, "prime", lambda: primed.append(1))
    monkeypatch.setattr(bind, "_active_plan", None)

    bind.set_active_plan(bind._loopback_plan(PORT))
    bind.set_active_plan(None)

    assert primed == [1]


def test_the_service_port_is_the_bound_port_else_jacked_port(monkeypatch):
    monkeypatch.setattr(bind, "_active_plan", None)
    monkeypatch.setenv("JACKED_PORT", "9123")
    assert serve_forward.service_port() == 9123

    monkeypatch.setattr(bind, "_active_plan", bind._loopback_plan(9555))
    assert serve_forward.service_port() == 9555


def test_the_public_helpers_read_the_service_port(tailscale_serve_config):
    tailscale_serve_config(TOP_LEVEL_TCP)

    assert serve_forward.raw_tcp_forward_found() is True
    assert serve_forward.raw_tcp_forward_fix() == {
        "off": [f"tailscale serve --tcp={PORT} off"],
        "http_mode": f"tailscale serve --bg {PORT}",
    }

    tailscale_serve_config(OTHER_PORT)
    assert serve_forward.raw_tcp_forward_found() is False
    assert serve_forward.raw_tcp_forward_fix() is None


# --- Finding the CLI from the service ----------------------------------------------
# The service PATH has system folders only (service.environment._SAFE_PATHS).


def test_the_cli_on_path_comes_first(monkeypatch, tmp_path):
    installed = tmp_path / "Tailscale"
    installed.write_text("")
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: "/usr/local/bin/tailscale")
    monkeypatch.setattr(bind, "_tailscale_install_paths", lambda: [str(installed)])

    assert bind.tailscale_program() == "/usr/local/bin/tailscale"


def test_the_installer_folder_is_next(monkeypatch, tmp_path):
    installed = tmp_path / "Tailscale"
    installed.write_text("")
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: None)
    monkeypatch.setattr(bind, "_tailscale_install_paths", lambda: [str(tmp_path / "x"), str(installed)])
    monkeypatch.setattr("jacked.findbin.trusted_path_refusal", lambda path: None)

    assert bind.tailscale_program() == str(installed)


def test_an_installer_folder_that_others_can_change_is_refused(monkeypatch, tmp_path):
    installed = tmp_path / "Tailscale"
    installed.write_text("")
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: None)
    monkeypatch.setattr(bind, "_tailscale_install_paths", lambda: [str(installed)])
    monkeypatch.setattr("jacked.findbin.trusted_path_refusal", lambda path: "writable by others")

    assert bind.tailscale_program() == "tailscale"


def test_no_cli_anywhere_gives_the_bare_name(monkeypatch):
    monkeypatch.setattr("jacked.findbin.find_bin", lambda name: None)
    monkeypatch.setattr(bind, "_tailscale_install_paths", lambda: [])

    assert bind.tailscale_program() == "tailscale"


@pytest.mark.parametrize(
    ("platform", "program_files", "expected"),
    [
        ("darwin", None, ["/Applications/Tailscale.app/Contents/MacOS/Tailscale"]),
        ("win32", r"D:\Apps", [r"D:\Apps/Tailscale/tailscale.exe", r"C:\Program Files/Tailscale/tailscale.exe"]),
        ("linux", None, []),
    ],
)
def test_the_installer_folders_of_each_platform(monkeypatch, platform, program_files, expected):
    monkeypatch.setattr(bind.sys, "platform", platform)
    if program_files:
        monkeypatch.setenv("ProgramFiles", program_files)
    else:
        monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.setattr(bind.os.path, "join", lambda *parts: "/".join(parts))

    assert bind._tailscale_install_paths() == expected
