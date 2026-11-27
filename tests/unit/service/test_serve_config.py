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
    forwarded_ports,
    read_serve_config,
    target_reach,
)

PORT = 8321
OWN_TAILNET = "100.64.12.7"
OTHER_TAILNET = "100.64.99.1"


def _names(table):
    def resolver(name, port):
        return table.get(name)

    return resolver


# --- Host names (review M5) ----------------------------------------------------


@pytest.mark.parametrize(
    ("addresses", "counts"),
    [
        (["127.0.0.1"], True),
        (["::1"], True),
        (["0.0.0.0"], True),
        (["192.0.2.10", "127.0.0.1"], True),
        (None, True),  # does not resolve: fail closed
        (["192.0.2.10"], False),  # another machine
        ([OTHER_TAILNET], False),
    ],
    ids=["loopback", "IPv6 loopback", "unspecified", "one of several", "no answer", "remote", "other tailnet"],
)
def test_a_host_name_counts_by_what_it_resolves_to(addresses, counts):
    reach = target_reach(f"db.example:{PORT}", resolver=_names({"db.example": addresses}))

    assert (reach is not None) is counts


def test_a_forward_by_name_to_another_machine_is_no_forward():
    config = {"TCP": {"5432": {"TCPForward": f"db.example:{PORT}"}}}

    ports, _ = forwarded_ports(config, resolver=_names({"db.example": ["192.0.2.10"]}))

    assert ports == {}


@pytest.mark.parametrize("name", ["127.1", "2130706433", "localhost.", "0"])
def test_forms_that_ipaddress_rejects_go_through_the_resolver(name):
    """A C resolver maps these to this machine; ipaddress does not parse them."""
    seen = []

    def resolver(host, port):
        seen.append(host)
        return ["127.0.0.1"]

    assert target_reach(f"{name}:{PORT}", resolver=resolver) == (PORT, frozenset())
    assert seen == [name]


# --- The addresses of this dashboard (review I1, variant c) ---------------------


def test_a_forward_to_a_bind_plan_address_counts_and_names_its_source():
    own = LocalAddresses(frozenset({"127.0.0.1", OWN_TAILNET}))
    config = {"TCP": {"443": {"TCPForward": f"{OWN_TAILNET}:{PORT}"}}}

    ports, sources = forwarded_ports(config, own)

    assert PORT in ports
    assert sources == frozenset({OWN_TAILNET})


def test_a_forward_to_another_tailnet_address_is_no_forward():
    own = LocalAddresses(frozenset({"127.0.0.1", OWN_TAILNET}))
    config = {"TCP": {"443": {"TCPForward": f"{OTHER_TAILNET}:{PORT}"}}}

    assert forwarded_ports(config, own) == ({}, frozenset())


def test_a_plan_on_every_interface_counts_any_address_of_this_machine():
    lan = "192.0.2.44"
    own = LocalAddresses(frozenset({"0.0.0.0"}), any_address=True, is_local=lambda ip: ip == lan)

    assert target_reach(f"{lan}:{PORT}", own) == (PORT, frozenset({lan}))
    assert target_reach(f"192.0.2.45:{PORT}", own) is None


def test_a_name_that_resolves_to_a_plan_address_counts():
    own = LocalAddresses(frozenset({OWN_TAILNET}))

    reach = target_reach(f"me.example:{PORT}", own, _names({"me.example": [OWN_TAILNET]}))

    assert reach == (PORT, frozenset({OWN_TAILNET}))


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


def test_a_good_read_carries_the_ports_and_sources():
    own = LocalAddresses(frozenset({OWN_TAILNET}))
    config = {"TCP": {"443": {"TCPForward": f"{OWN_TAILNET}:{PORT}"}}}

    answer, cause = read_serve_config(_run(stdout=json.dumps(config)), own)

    assert cause is None
    assert answer.ports == {PORT: {"off": ("tailscale serve --tcp=443 off",), "foreground": False}}
    assert answer.sources == frozenset({OWN_TAILNET})
    assert answer.note is None
