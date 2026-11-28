"""Fakes that the serve forward probe tests share: a fake CLI, a fake clock, a probe.

No fake reaches the real tailscale CLI or the real jacked data folder.
"""

from __future__ import annotations

import json
import subprocess

from jacked.service import serve_forward
from jacked.service.serve_config import LocalAddresses
from jacked.service.serve_forward import ServeForwardProbe
from tests._tailscale_fixtures import STATUS_ARGS, status_text, with_status  # noqa: F401 - shared fakes

PORT = 8321
TOP_LEVEL_TCP = {"TCP": {str(PORT): {"TCPForward": f"127.0.0.1:{PORT}"}}}
OTHER_PORT = {"TCP": {"5432": {"TCPForward": "127.0.0.1:5432"}}}
LOGGER = "jacked.service.serve_forward"


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _answer(config):
    def run(args, timeout):
        return subprocess.CompletedProcess(["tailscale", *args], 0, json.dumps(config), "")

    return with_status(run)


def _timeout(args, timeout):
    raise subprocess.TimeoutExpired(["tailscale", *args], timeout)


def _no_cli(args, timeout):
    raise FileNotFoundError(2, "No such file", "tailscale")


def _daemon_down(args, timeout):
    return subprocess.CompletedProcess(
        ["tailscale", *args], 1, "", "failed to connect to local tailscaled; it doesn't appear to be running\n"
    )


def _sequence(*runs):
    calls = []

    def run(args, timeout):
        current = runs[min(len(calls), len(runs) - 1)]
        calls.append(1)
        return current(args, timeout)

    return with_status(run)


def _probe(run, clock=None, store=None):
    return ServeForwardProbe(
        run=run,
        clock=clock or _Clock(),
        spawn=lambda check: check(),
        watch_spawn=lambda loop: None,
        port=lambda: PORT,
        local=LocalAddresses,
        store=store,
    )


def _reads(probe, clock, count):
    states = []
    for _ in range(count):
        states.append(probe.state(PORT))
        clock.now += serve_forward.WINDOW_SECONDS
    return states


def _kept_lines(caplog):
    return [r for r in caplog.records if r.name == LOGGER and "keeping the raw TCP forward" in r.getMessage()]


def _stored(tmp_path):
    """The file that the store keeps for the service port."""
    return tmp_path / ".claude" / f"jacked-serve-forward-{PORT}.json"
