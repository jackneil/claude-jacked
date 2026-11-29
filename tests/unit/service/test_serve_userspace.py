"""tailscaled in userspace-networking mode is a raw TCP forward of every port (review V1).

Its netstack dials 127.0.0.1:<port> for each tailnet connection, so a
tailnet device reaches the loopback-bound dashboard from loopback, with no
forwarding header and nothing in the serve config (``jacked.service.tun_mode``).
The check reads ``tailscale status --json --peers=false`` beside the serve
config, and ``TUN: false`` locks the service port the way a ``--tcp``
forward does. The fake CLI answers in the shape of the real one
(``serve_fakes.status_text``).
"""

from __future__ import annotations

import json
import logging
import subprocess

import pytest

from jacked.service import serve_config, serve_fix, serve_forward
from jacked.service.serve_config import LocalAddresses
from jacked.service.serve_forward import FORWARDED, NOT_FORWARDED, UNKNOWN, SeenStore
from jacked.service.tun_mode import NO_TUN_FIELD, STATUS_ARGS
from tests.unit.service.serve_fakes import (
    LOGGER,
    PORT,
    TOP_LEVEL_TCP,
    _Clock,
    _probe,
    status_text,
    with_status,
)


def _serve(config):
    def run(args, timeout):
        return subprocess.CompletedProcess(["tailscale", *args], 0, json.dumps(config), "")

    return run


def _read(config, tun):
    return serve_config.read_serve_config(with_status(_serve(config), tun), LocalAddresses(port=PORT))


def test_the_status_args_are_the_ones_that_the_fakes_answer():
    assert STATUS_ARGS == ["status", "--json", "--peers=false"]


def test_userspace_mode_with_no_serve_config_is_a_forward_of_the_service_port():
    answer, cause = _read({}, tun=False)
    assert cause is None
    assert answer.ports == {PORT: {"off": (), "foreground": False, "by_name": False, "userspace": True}}


def test_a_tun_device_with_no_serve_config_is_no_forward():
    answer, cause = _read({}, tun=True)
    assert (answer.ports, cause) == ({}, None)


def test_userspace_mode_keeps_the_off_commands_of_a_tcp_forward():
    answer, _cause = _read(TOP_LEVEL_TCP, tun=False)
    assert answer.ports[PORT] == {
        "off": ("tailscale serve --tcp=8321 off",), "foreground": False, "by_name": False, "userspace": True,
    }


@pytest.mark.parametrize(
    ("status", "cause"),
    [
        (subprocess.CompletedProcess(["tailscale"], 0, status_text(None), ""), NO_TUN_FIELD),
        (subprocess.CompletedProcess(["tailscale"], 0, json.dumps({"TUN": "false"}), ""), NO_TUN_FIELD),
        (subprocess.CompletedProcess(["tailscale"], 0, "[]", ""), "not a JSON object"),
        (subprocess.CompletedProcess(["tailscale"], 0, "not json", ""), "JSONDecodeError"),
        (subprocess.CompletedProcess(["tailscale"], 1, "", "boom"), "exit 1"),
        (subprocess.TimeoutExpired(["tailscale"], 3), "TimeoutExpired"),
    ],
    ids=["no TUN key", "TUN not a bool", "not an object", "bad JSON", "exit 1", "time-out"],
)
def test_a_status_answer_that_does_not_say_the_mode_is_no_answer(status, cause):
    def run(args, timeout):
        if list(args) != STATUS_ARGS:
            return subprocess.CompletedProcess(["tailscale", *args], 0, "{}", "")
        if isinstance(status, Exception):
            raise status
        return status

    assert serve_config.read_serve_config(run, LocalAddresses(port=PORT)) == (None, cause)


def test_the_probe_locks_the_service_port_in_userspace_mode(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    store = SeenStore(lambda: tmp_path / "seen.json")
    probe = _probe(with_status(_serve({}), tun=False), store=store)

    assert probe.state(PORT) == FORWARDED
    assert probe.fix_for(PORT)["userspace"] is True
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER and r.levelno == logging.WARNING]
    assert len(lines) == 1
    assert "userspace-networking mode" in lines[0]
    assert "--tun=userspace-networking" in lines[0]
    # A restart with a CLI that fails keeps the lock (fail closed), with its fix.
    restarted = _probe(lambda args, timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired(args, 3)), store=store)
    assert restarted.state(PORT) == FORWARDED
    assert restarted.fix_for(PORT)["userspace"] is True


def test_a_tun_device_after_userspace_mode_clears_the_lock(tmp_path):
    clock = _Clock()
    modes = iter([False, True])  # the TUN mode of each check: userspace, then a TUN device
    current = {}

    def run(args, timeout):
        if list(args) == STATUS_ARGS:
            return subprocess.CompletedProcess(["tailscale", *args], 0, status_text(current["tun"]), "")
        current["tun"] = next(modes)
        return subprocess.CompletedProcess(["tailscale", *args], 0, "{}", "")

    probe = _probe(run, clock, store=SeenStore(lambda: tmp_path / "seen.json"))
    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)
    assert probe.state(PORT) == NOT_FORWARDED


def test_a_status_that_does_not_read_keeps_a_seen_userspace_lock():
    clock = _Clock()
    status = [status_text(False), "not json"]

    def run(args, timeout):
        if list(args) == STATUS_ARGS:
            return subprocess.CompletedProcess(["tailscale", *args], 0, status.pop(0), "")
        return subprocess.CompletedProcess(["tailscale", *args], 0, "{}", "")

    probe = _probe(run, clock)
    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)
    assert probe.state(PORT) == FORWARDED
    assert probe.kept() == (True, "JSONDecodeError")


def test_no_status_answer_and_no_forward_seen_keeps_the_old_rule():
    def run(args, timeout):
        if list(args) == STATUS_ARGS:
            raise subprocess.TimeoutExpired(args, 3)
        return subprocess.CompletedProcess(["tailscale", *args], 0, "{}", "")

    assert _probe(run).state(PORT) == UNKNOWN


def test_the_card_fix_says_userspace(tailscale_serve_config):
    tailscale_serve_config({}, tun=False)
    fix = serve_fix.raw_tcp_forward_fix()
    assert fix is not None
    assert fix["userspace"] is True
    assert fix["off"] == []


def test_a_tcp_forward_with_a_tun_device_says_no_userspace(tailscale_serve_config):
    tailscale_serve_config(TOP_LEVEL_TCP)
    assert serve_fix.raw_tcp_forward_fix()["userspace"] is False
