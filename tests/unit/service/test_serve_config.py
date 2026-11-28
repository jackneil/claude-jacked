"""The parser of ``jacked.service.serve_config``: which targets reach this machine.

A fake CLI only: no test reaches tailscale or DNS.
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


# --- The address test fails closed (S-F2, L-F9, ruling F2) and ignores ----------
# --- ip_nonlocal_bind (S-F9) -----------------------------------------------------


def _patch_sockets(monkeypatch, fake):
    """Replace the socket module that serve_config sees, never the process-wide one."""
    import socket
    from types import SimpleNamespace

    from jacked.service import serve_config

    names = ("AF_INET", "AF_INET6", "SOCK_STREAM", "SOCK_DGRAM")
    monkeypatch.setattr(serve_config, "socket", SimpleNamespace(socket=fake, **{n: getattr(socket, n) for n in names}))


class _Socket:
    """A fake socket: ``bind`` and ``connect`` raise or record, ``getsockname`` answers."""

    def __init__(self, bind_error=None, source=None, connect_error=None):
        self.bind_error, self.source, self.connect_error = bind_error, source, connect_error

    def __call__(self, family=None, kind=None):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def bind(self, address):
        if self.bind_error is not None:
            raise self.bind_error

    def connect(self, address):
        if self.connect_error is not None:
            raise self.connect_error

    def getsockname(self):
        return (self.source, 50000)


@pytest.mark.parametrize("code", ["EMFILE", "ENFILE", "EADDRINUSE", "EACCES", "ENOBUFS"])
def test_a_bind_error_that_is_not_about_the_address_counts_as_this_machine(monkeypatch, caplog, code):
    """Ruling F2: only EADDRNOTAVAIL and EAFNOSUPPORT prove an address is foreign."""
    import errno
    import logging

    from jacked.service import serve_config

    number = getattr(errno, code)
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(number, "test")))
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")

    assert serve_config.can_bind("100.64.0.9") is True
    assert serve_config.can_bind("100.64.0.9") is True
    lines = [r.getMessage() for r in caplog.records if r.name == "jacked.service.serve_config"]
    assert len(lines) == 1 and f"({code})" in lines[0]
    assert "100.64" not in lines[0]


@pytest.mark.parametrize("code", ["EADDRNOTAVAIL", "EAFNOSUPPORT"])
def test_only_a_foreign_address_error_says_not_this_machine(monkeypatch, code):
    import errno

    from jacked.service import serve_config

    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(getattr(errno, code), "test")))

    assert serve_config.can_bind("100.64.0.9") is False


@pytest.mark.parametrize("code", [10049, 10047])
def test_the_windows_codes_of_a_foreign_address_say_not_this_machine(monkeypatch, code):
    from jacked.service import serve_config

    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(code, "test")))

    assert serve_config.can_bind("100.64.0.9") is False


def test_with_nonlocal_bind_on_a_foreign_address_is_not_this_machine(monkeypatch):
    """S-F9: with ip_nonlocal_bind on, bind() works for any address. The UDP
    route test (no packet) then says which address is really this machine."""
    from jacked.service import serve_config, serve_forward

    monkeypatch.setattr(serve_config, "_nonlocal_bind", lambda version: True)
    _patch_sockets(monkeypatch, _Socket(source="192.0.2.5"))

    assert serve_forward.is_this_machine("192.0.2.123") is False
    assert serve_forward.is_this_machine("192.0.2.5") is True


def test_with_nonlocal_bind_on_a_route_error_keeps_the_bind_answer(monkeypatch):
    import errno

    from jacked.service import serve_config

    monkeypatch.setattr(serve_config, "_nonlocal_bind", lambda version: True)
    _patch_sockets(monkeypatch, _Socket(connect_error=OSError(errno.EHOSTUNREACH, "test")))

    assert serve_config.is_own_address("192.0.2.123") is True


def test_the_address_test_knows_loopback_and_a_foreign_address():
    from jacked.service.serve_config import is_own_address

    assert is_own_address("127.0.0.1") is True
    assert is_own_address("::ffff:127.0.0.1") is True
    assert is_own_address("192.0.2.123") is False
    assert is_own_address("not an address") is False


# --- Hand-written serve config (S-F8) ------------------------------------------


def test_a_named_port_counts_as_a_forward_to_the_service_port():
    """Go's dialer resolves a service name such as http-alt. jacked does not
    look it up: a forward with a named port counts on the service port."""
    from jacked.service import serve_forward

    config = {"TCP": {"443": {"TCPForward": "127.0.0.1:http-alt"}}}
    probe = serve_forward.ServeForwardProbe(
        run=lambda args, timeout: subprocess.CompletedProcess(args, 0, json.dumps(config), ""),
        spawn=lambda check: check(), watch_spawn=lambda loop: None,
        port=lambda: PORT, local=LocalAddresses,
    )

    assert probe.state(PORT) == serve_forward.FORWARDED
    assert probe.fix_for(PORT)["off"] == ("tailscale serve --tcp=443 off",)


def test_a_zoned_address_reaches_the_address_test_with_its_zone():
    seen = []
    own = LocalAddresses(frozenset({"::"}), any_address=True, is_local=lambda ip: seen.append(ip) or True)

    assert target_reach(f"[fe80::1%en0]:{PORT}", own) == (PORT, False)
    assert seen == ["fe80::1%en0"]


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


def test_no_cli_with_a_sign_of_tailscale_is_no_answer(monkeypatch):
    """Ruling F3: a CLI that this process does not find is not evidence."""
    from jacked.service import tailscale_cli
    from jacked.service.serve_config import CLI_NOT_FOUND

    sign = tailscale_cli.Sign("installer path", "/snap/bin/tailscale")
    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", lambda: (sign,))
    seen = []

    assert read_serve_config(_run(raises=FileNotFoundError(2, "No such file", "tailscale")), seen_signs=seen) == (
        None,
        CLI_NOT_FOUND,
    )
    assert seen == [sign]  # R4-h: the signs that decided the answer go back to the probe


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


# --- R3-e (N6): one bind-error line for each stretch of errors ------------------


def _fixed_clock(monkeypatch):
    from jacked.service import serve_config

    now = [1000.0]
    monkeypatch.setattr(serve_config, "_clock", lambda: now[0])
    return now


def test_a_bind_error_that_comes_back_after_a_good_bind_is_logged_again(monkeypatch, caplog):
    """EMFILE, a good bind, then EMFILE after the interval: two WARNINGs (R3-e, R5-d)."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    for bind_error in (OSError(errno.EMFILE, "test"), None):
        _patch_sockets(monkeypatch, _Socket(bind_error=bind_error))
        assert serve_config.can_bind("100.64.0.9") is True
    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    assert serve_config.can_bind("100.64.0.9") is True

    lines = [r.getMessage() for r in caplog.records if r.name == "jacked.service.serve_config"]
    assert len(lines) == 2 and all("(EMFILE)" in line and "more" not in line for line in lines)


def test_a_foreign_address_ends_a_stretch_of_bind_errors_too(monkeypatch, caplog):
    """EMFILE, EADDRNOTAVAIL (the address is not on this machine), then EMFILE
    after the interval: the stretch ended, and the next error has its own line."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    for bind_error in (OSError(errno.EMFILE, "test"), OSError(errno.EADDRNOTAVAIL, "test")):
        _patch_sockets(monkeypatch, _Socket(bind_error=bind_error))
        serve_config.can_bind("100.64.0.9")
    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    serve_config.can_bind("100.64.0.9")

    assert len([r for r in caplog.records if r.name == "jacked.service.serve_config"]) == 2


# --- R5-d (F4, L-6, BIND-FOLD-RESIDUAL): a good bind keeps the interval clock ---


def test_a_flapping_error_writes_one_line_per_interval(monkeypatch, caplog):
    """L-6: EMFILE and a good bind of the same address, 100 times in one interval."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    for _ in range(100):
        for bind_error in (OSError(errno.EMFILE, "test"), None):
            _patch_sockets(monkeypatch, _Socket(bind_error=bind_error))
            serve_config.can_bind("100.64.0.9")
        now[0] += 0.1
    assert len(_bind_lines(caplog)) == 1

    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    _patch_sockets(monkeypatch, _Socket())
    serve_config.can_bind("100.64.0.9")
    assert len(_bind_lines(caplog)) == 1  # a good bind writes no line (PR2-B)
    serve_config.flush_bind_warnings()  # the tick of the check loop

    lines = _bind_lines(caplog)
    assert lines[1:] == ["99 more bind tests failed (EMFILE) before a bind of that address worked."]


def test_the_folded_count_of_a_stretch_that_a_good_bind_ends_is_written(monkeypatch, caplog):
    """F4 and R6-3: 5 EMFILE, a good bind, then the loop flush after the interval:
    the 4 are written. That count line is the line of the new interval, so the
    next EMFILE folds and writes no line."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    for _ in range(5):
        serve_config.can_bind("100.64.0.9")
    _patch_sockets(monkeypatch, _Socket())
    serve_config.can_bind("100.64.0.9")
    assert len(_bind_lines(caplog)) == 1

    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    serve_config.can_bind("100.64.0.9")
    serve_config.flush_bind_warnings()
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    serve_config.can_bind("100.64.0.9")

    lines = _bind_lines(caplog)
    assert lines[1:] == ["4 more bind tests failed (EMFILE) before a bind of that address worked."]


def test_a_count_is_written_by_the_loop_flush_and_never_by_another_key(monkeypatch, caplog):
    """PR2-B: each key is independent, so a bind test of another address writes no
    line of this key. The loop flush writes the count and starts a new interval."""
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = _fixed_clock(monkeypatch)
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _ByAddress({"fe80::1": OSError(errno.EINVAL, "test")}))
    for _ in range(3):
        serve_config.can_bind("fe80::1")
    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    serve_config.can_bind("100.64.0.9")
    assert len(_bind_lines(caplog)) == 1
    serve_config.flush_bind_warnings()

    assert _bind_lines(caplog)[1:] == ["2 more bind tests failed (EINVAL) since the last line."]
    assert serve_config._bind_warnings == {("fe80::1", "EINVAL"): (now[0], 0, False)}


def test_each_test_starts_with_no_bind_error_logged():
    """The conftest fixture resets the logged errors, so no test depends on the order."""
    from jacked.service import serve_config

    assert serve_config._bind_warnings == {}


# --- R4-g (BIND-LOG-1, L-6): one line per address and error, per interval -------


class _ByAddress(_Socket):
    """A fake socket whose bind raises the error that ``errors`` gives for the address."""

    def __init__(self, errors):
        super().__init__()
        self.errors = errors

    def bind(self, address):
        error = self.errors.get(address[0])
        if error is not None:
            raise error


def _bind_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "jacked.service.serve_config"]


def test_a_foreign_address_does_not_end_the_stretch_of_another_address(monkeypatch, caplog):
    """BIND-LOG-1: fe80::1 always fails with EINVAL. A tailnet peer between the
    checks gets EADDRNOTAVAIL. That answer is about another address."""
    import errno
    import logging

    from jacked.service import serve_config

    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _ByAddress({"fe80::1": OSError(errno.EINVAL, "test"),
                                            "100.64.0.9": OSError(errno.EADDRNOTAVAIL, "test")}))
    for _ in range(5):
        assert serve_config.can_bind("fe80::1") is True
        assert serve_config.can_bind("100.64.0.9") is False

    lines = _bind_lines(caplog)
    assert len(lines) == 1 and "(EINVAL)" in lines[0]


def test_one_bind_error_line_per_interval_with_the_folded_count(monkeypatch, caplog):
    import errno
    import logging

    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS
    from jacked.service import serve_config

    now = [1000.0]
    monkeypatch.setattr(serve_config, "_clock", lambda: now[0])
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    for _ in range(100):
        serve_config.can_bind("100.64.0.9")
        now[0] += 0.1
    assert len(_bind_lines(caplog)) == 1

    now[0] += DENIAL_LOG_INTERVAL_SECONDS
    serve_config.can_bind("100.64.0.9")

    lines = _bind_lines(caplog)
    assert len(lines) == 2
    assert "(99 more since the last line)" in lines[1]  # R5-d: no window that can be old
    assert "100.64" not in " ".join(lines)


def test_another_address_with_the_same_error_has_its_own_line(monkeypatch, caplog):
    import errno
    import logging

    from jacked.service import serve_config

    caplog.set_level(logging.WARNING, logger="jacked.service.serve_config")
    _patch_sockets(monkeypatch, _Socket(bind_error=OSError(errno.EMFILE, "test")))
    for ip in ("100.64.0.9", "100.64.0.10", "100.64.0.9", "100.64.0.10"):
        serve_config.can_bind(ip)

    assert len(_bind_lines(caplog)) == 2


# --- R3-g (F-2, N9): both sides compare the address without its IPv6 zone --------


def test_a_zoned_plan_address_matches_a_zoned_or_plain_forward_target():
    from jacked.service.serve_config import LocalAddresses, target_reach

    local = LocalAddresses(frozenset({"fe80::1%en0"}))

    assert target_reach("[fe80::1%en0]:8321", local) == (8321, False)
    assert target_reach("[fe80::1]:8321", local) == (8321, False)


def test_a_zoned_jacked_host_with_no_plan_counts_a_forward_to_it(monkeypatch, tailscale_serve_config):
    from jacked.service import serve_forward

    probe = tailscale_serve_config({"TCP": {"443": {"TCPForward": "[fe80::1%en0]:8321"}}}, local=serve_forward.plan_addresses)
    monkeypatch.setenv("JACKED_HOST", "fe80::1%en0")

    assert serve_forward.plan_addresses().addresses == frozenset({"fe80::1"})
    assert probe.state(8321) == serve_forward.FORWARDED
    assert serve_forward.is_this_machine("fe80::1%en0") is True
