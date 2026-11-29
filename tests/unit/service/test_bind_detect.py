"""Tailscale IP detection of jacked.service.bind: the UDP route trick, then `tailscale ip`.

Moved from test_bind.py (pure move).
"""

import subprocess
from unittest import mock

import pytest

from jacked.service.bind import detect_tailscale_ip


@pytest.fixture(autouse=True)
def _located_cli(monkeypatch):
    """The CLI detection tests mock tailscale_cli.run_tree. jacked never runs a bare
    name (S-F10), so the locator must find a CLI on every host, also a CI
    runner with no tailscale."""
    from jacked.service import tailscale_cli
    from jacked.service.tailscale_locate import Located

    monkeypatch.setattr(tailscale_cli, "locate_cli", lambda: Located("/opt/example/tailscale", "/opt/example/tailscale"))


def _mock_udp_socket(local_ip="192.168.1.50", raise_oserror=False):
    """Build a mock stdlib socket for the UDP route-trick detection path."""
    m = mock.MagicMock()
    if raise_oserror:
        m.connect.side_effect = OSError("network is unreachable")
    m.getsockname.return_value = (local_ip, 41234)
    return m



# ---------------------------------------------------------------------------
# Tailscale detection
# ---------------------------------------------------------------------------


def test_detect_udp_in_range_short_circuits_cli():
    sock = _mock_udp_socket(local_ip="100.64.12.7")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree") as run:
            assert detect_tailscale_ip() == "100.64.12.7"
    run.assert_not_called()
    sock.close.assert_called_once()


def test_detect_udp_out_of_range_falls_to_cli():
    """A LAN IP from the default route is a miss; fall through to the CLI."""
    sock = _mock_udp_socket(local_ip="192.168.1.50")
    cli = mock.Mock(returncode=0, stdout="100.64.9.9\n")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree", return_value=cli):
            assert detect_tailscale_ip() == "100.64.9.9"


def test_detect_udp_oserror_falls_to_cli():
    sock = _mock_udp_socket(raise_oserror=True)
    cli = mock.Mock(returncode=0, stdout="100.64.5.5\n")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree", return_value=cli):
            assert detect_tailscale_ip() == "100.64.5.5"
    # Socket still closed even when connect() raised.
    sock.close.assert_called_once()


def test_detect_cli_success():
    sock = _mock_udp_socket(local_ip="192.168.1.50")
    cli = mock.Mock(returncode=0, stdout="100.64.7.7\n")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree", return_value=cli):
            assert detect_tailscale_ip() == "100.64.7.7"


def test_detect_cli_file_not_found():
    sock = _mock_udp_socket(local_ip="192.168.1.50")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch(
            "jacked.service.tailscale_cli.run_tree", side_effect=FileNotFoundError
        ):
            assert detect_tailscale_ip() is None


def test_detect_cli_timeout():
    sock = _mock_udp_socket(local_ip="192.168.1.50")
    err = subprocess.TimeoutExpired(cmd="tailscale", timeout=3)
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree", side_effect=err):
            assert detect_tailscale_ip() is None


def test_detect_cli_nonzero_exit():
    sock = _mock_udp_socket(local_ip="192.168.1.50")
    cli = mock.Mock(returncode=1, stdout="")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree", return_value=cli):
            assert detect_tailscale_ip() is None


def test_detect_cli_garbage_stdout():
    sock = _mock_udp_socket(local_ip="192.168.1.50")
    cli = mock.Mock(returncode=0, stdout="not-an-ip-address\n")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree", return_value=cli):
            assert detect_tailscale_ip() is None


def test_detect_cli_out_of_range_stdout():
    """CLI returns a real IP, but outside CGNAT — reject it."""
    sock = _mock_udp_socket(local_ip="192.168.1.50")
    cli = mock.Mock(returncode=0, stdout="10.0.0.5\n")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch("jacked.service.tailscale_cli.run_tree", return_value=cli):
            assert detect_tailscale_ip() is None


def test_detect_rejects_cgnat_boundary():
    """100.63.x is just below the 100.64.0.0/10 range and must be rejected."""
    sock = _mock_udp_socket(local_ip="100.63.255.255")
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch(
            "jacked.service.tailscale_cli.run_tree", side_effect=FileNotFoundError
        ):
            assert detect_tailscale_ip() is None


def test_detect_both_fail_returns_none():
    sock = _mock_udp_socket(raise_oserror=True)
    with mock.patch("jacked.service.bind.socket.socket", return_value=sock):
        with mock.patch(
            "jacked.service.tailscale_cli.run_tree", side_effect=FileNotFoundError
        ):
            assert detect_tailscale_ip() is None
