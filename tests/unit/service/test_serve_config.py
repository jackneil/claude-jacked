"""The parser of ``jacked.service.serve_config``: which targets reach this machine.

A fake CLI and a fake resolver only: no test reaches tailscale or DNS.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from jacked.service.serve_config import (
    NO_CLI,
    NO_DAEMON,
    LocalAddresses,
    ServeAnswer,
    can_bind,
    forwarded_ports,
    read_serve_config,
    target_reach,
)

PORT = 8321
OWN_TAILNET = "100.64.12.7"
OTHER_TAILNET = "100.64.99.1"


# --- Host names (ruling V2) ------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["localhost", "db.example", "localhost.", "127.1", "2130706433", "0", "studio.tailnet-example.ts.net"],
)
def test_a_host_name_on_the_service_port_counts_with_no_lookup(monkeypatch, name):
    """tailscaled resolves the name itself; split DNS or a name that changes
    its answer can differ from a lookup here. So every name counts."""

    def no_lookup(*args, **kwargs):
        raise AssertionError("serve_config must not resolve a forward target")

    monkeypatch.setattr("socket.getaddrinfo", no_lookup)

    assert target_reach(f"{name}:{PORT}") == (PORT, True)
    ports = forwarded_ports({"TCP": {"443": {"TCPForward": f"{name}:{PORT}"}}})
    assert ports[PORT]["by_name"] is True


def test_a_name_on_another_port_is_no_forward_to_the_service_port():
    ports = forwarded_ports({"TCP": {"5432": {"TCPForward": "db.example:5432"}}})

    assert PORT not in ports


def test_an_address_target_is_not_marked_by_name():
    assert forwarded_ports({"TCP": {"8321": {"TCPForward": f"127.0.0.1:{PORT}"}}})[PORT]["by_name"] is False


# --- The addresses of this dashboard (review I1, variant c) ---------------------


def test_a_forward_to_a_bind_plan_address_counts():
    own = LocalAddresses(frozenset({"127.0.0.1", OWN_TAILNET}))
    config = {"TCP": {"443": {"TCPForward": f"{OWN_TAILNET}:{PORT}"}}}

    assert PORT in forwarded_ports(config, own)


def test_a_forward_to_another_tailnet_address_is_no_forward():
    own = LocalAddresses(frozenset({"127.0.0.1", OWN_TAILNET}))
    config = {"TCP": {"443": {"TCPForward": f"{OTHER_TAILNET}:{PORT}"}}}

    assert forwarded_ports(config, own) == {}


def test_a_plan_on_every_interface_counts_any_address_of_this_machine():
    lan = "192.0.2.44"
    own = LocalAddresses(frozenset({"0.0.0.0"}), any_address=True, is_local=lambda ip: ip == lan)

    assert target_reach(f"{lan}:{PORT}", own) == (PORT, False)
    assert target_reach(f"192.0.2.45:{PORT}", own) is None


def test_can_bind_knows_loopback_and_refuses_a_foreign_address():
    assert can_bind("127.0.0.1") is True
    assert can_bind("::ffff:127.0.0.1") is True
    assert can_bind("192.0.2.123") is False  # TEST-NET-1: never assigned here
    assert can_bind("not an address") is False


# --- No CLI and no tailscaled are good answers (review M4) ----------------------


def _run(returncode=0, stdout="", stderr="", raises=None):
    def run(args, timeout):
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(["tailscale", *args], returncode, stdout, stderr)

    return run


def test_no_cli_is_a_good_answer_with_no_forward():
    answer, cause = read_serve_config(_run(raises=FileNotFoundError(2, "No such file", "tailscale")))

    assert (answer, cause) == (ServeAnswer(note=NO_CLI), None)


@pytest.mark.parametrize(
    "stderr",
    [
        "Failed to connect to local Tailscale daemon for /localapi/v0/serve-config; not running? "
        "Error: dial unix /var/run/tailscaled.socket: connect: no such file or directory\n",
        "failed to connect to local tailscaled; it doesn't appear to be running\n",
        "failed to connect to local Tailscale service; is Tailscale running?\n",
        "failed to connect to local tailscaled (no tailscaled process found): dial tcp: refused\n",
    ],
    ids=["local api", "diag not running", "diag service", "diag no process"],
)
def test_tailscaled_not_running_is_a_good_answer_with_no_forward(stderr):
    """client/local/local.go and cli/diag.go word it this way."""
    answer, cause = read_serve_config(_run(returncode=1, stderr=stderr))

    assert (answer, cause) == (ServeAnswer(note=NO_DAEMON), None)


@pytest.mark.parametrize(
    "stderr",
    [
        "failed to connect to local tailscaled (which appears to be running as tailscaled, pid 77). "
        "Got error: permission denied\n",
        "Failed to connect to local Tailscale daemon for /localapi/v0/serve-config; not running? "
        "Error: dial unix /var/run/tailscaled.socket: connect: permission denied\n",
        "failed to connect to local Tailscaled process and failed to enumerate processes while looking for it\n",
        "some other error\n",
    ],
    ids=["runs as pid", "permission denied", "cannot enumerate", "other"],
)
def test_a_failure_with_a_running_or_unknown_daemon_is_no_answer(stderr):
    answer, cause = read_serve_config(_run(returncode=1, stderr=stderr))

    assert (answer, cause) == (None, "exit 1")


def test_a_permission_error_on_the_cli_is_no_answer():
    assert read_serve_config(_run(raises=PermissionError(13, "denied"))) == (None, "PermissionError")


def test_a_good_read_carries_the_ports():
    own = LocalAddresses(frozenset({OWN_TAILNET}))
    config = {"TCP": {"443": {"TCPForward": f"{OWN_TAILNET}:{PORT}"}}}

    answer, cause = read_serve_config(_run(stdout=json.dumps(config)), own)

    assert cause is None
    assert answer.ports == {PORT: {"off": ("tailscale serve --tcp=443 off",), "foreground": False, "by_name": False}}
    assert answer.note is None
