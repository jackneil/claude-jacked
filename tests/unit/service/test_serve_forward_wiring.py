"""The wiring of the raw TCP forward check: the CLI call, the service port and the CLI search.

Moved from test_serve_forward.py.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

from jacked.service import bind, serve_fix, serve_forward, tailscale_cli, tailscale_locate
from jacked.service.serve_config import ServeAnswer
from jacked.service.tailscale_locate import Located
from tests._tailscale_fixtures import status_text
from jacked.service.serve_forward import (
    FORWARDED,
    NOT_FORWARDED,
)
from tests.unit.service.test_serve_forward import (
    OTHER_PORT,
    PORT,
    TOP_LEVEL_TCP,
)


# --- The wiring -----------------------------------------------------------------------


@pytest.mark.real_tailscale_seam
def test_the_cli_call_has_the_flags_of_every_tailscale_call(monkeypatch):
    """tailscale_cli.run_tailscale: the checked real path runs (PR2-A rule 2), argv[0] is the
    path as found, a time limit, and its own process group (``proctree.run_tree``, review
    V10), which also gives no console window on Windows."""
    monkeypatch.setattr(tailscale_cli, "locate_cli", lambda: Located("/opt/example/bin/tailscale", "/opt/example/real/tailscale"))
    answers = [subprocess.CompletedProcess([], 0, "{}", ""), subprocess.CompletedProcess([], 0, status_text(True), "")]
    with mock.patch("jacked.service.tailscale_cli.run_tree", side_effect=answers) as run:
        assert serve_forward.read_serve_config() == (ServeAnswer(), None)

    # Each check runs the serve status and the TUN mode (review V1), with the same flags.
    # Never compare or print the whole call: its env holds every variable of the process.
    assert run.call_count == 2
    assert [call.args for call in run.call_args_list] == [
        (["/opt/example/bin/tailscale", "serve", "status", "--json"],),
        (["/opt/example/bin/tailscale", "status", "--json", "--peers=false"],),
    ]
    for call in run.call_args_list:
        kwargs = dict(call.kwargs)
        env = kwargs.pop("env")
        assert kwargs == {
            "executable": "/opt/example/real/tailscale",
            "capture": True,
            "timeout": serve_forward.CLI_TIMEOUT_SECONDS,
        }
        be_cli = env.get("TAILSCALE_BE_CLI")  # bound first: a failed assert then prints no env (L11)
        assert be_cli == "1"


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
        "userspace": False,
        "kept": False,
        "kept_reason": None,
        "daemon_down": False,
        "unreadable_store": False,
        "cli_not_found": False,
        "cli_signs": [],
        "cli_unchecked": [],
        "cli_folders": [],
        "cli_refused": [],
        "cli_fix": None,
        "cli_fix_steps": None,
        "clear_seconds": int(serve_forward.WINDOW_SECONDS),
    }

    tailscale_serve_config(OTHER_PORT)
    assert serve_forward.raw_tcp_forward_found() is False
    assert serve_fix.raw_tcp_forward_fix() is None


# --- Finding the CLI from the service ----------------------------------------------
# The service PATH has system folders only (service.environment._SAFE_PATHS).


def _no_install(monkeypatch, *, on_path=None, home=None, installed=(), refusal=None):
    """The candidates of each step, and a trust check that gives ``refusal`` for each one."""
    monkeypatch.setattr("jacked.findbin.path_hits", lambda name: [on_path] if on_path else [])
    monkeypatch.setattr("jacked.findbin.fallback_candidates", lambda name: [home] if home else [])
    monkeypatch.setattr(tailscale_cli, "_tailscale_install_paths", lambda: [str(path) for path in installed])
    monkeypatch.setattr(tailscale_locate, "check", lambda path: (None, refusal) if refusal else (path, None))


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
        (
            "darwin",
            None,
            ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/home/owner/Applications/Tailscale.app/Contents/MacOS/Tailscale"],
        ),
        ("win32", r"D:\Apps", [r"D:\Apps\Tailscale\tailscale.exe", r"C:\Program Files\Tailscale\tailscale.exe"]),
        ("win32", None, [r"C:\Program Files\Tailscale\tailscale.exe"]),
        ("linux", None, list(tailscale_cli._LINUX_CLI_PATHS)),
    ],
)
def test_the_installer_folders_of_each_platform(monkeypatch, platform, program_files, expected):
    # Patch the module under test only: tailscale_cli.sys, not the process-wide sys.
    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("HOME", "/home/owner")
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

    with mock.patch("jacked.service.tailscale_cli.run_tree") as run:
        with pytest.raises(FileNotFoundError):
            tailscale_cli.run_tailscale(["serve", "status", "--json"], 3)

    assert run.call_count == 0  # not assert_not_called: its message would print the env of a call
