"""The signs that Tailscale is on this machine (``tailscale_cli.tailscaled_signs``).

``serve_config`` asks for them when no tailscale CLI is found (ruling F3 of
Task 7b fix round 2). Each test gives the sign check a fake file system, so
no test reads the real paths.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jacked.service import tailscale_cli
from jacked.service.serve_forward import FORWARDED

from tests.unit.service.serve_fakes import TOP_LEVEL_TCP, _answer, _Clock, _no_cli, _probe, _reads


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

    calls = []

    def run(args, timeout):
        calls.append(1)
        return (_answer(TOP_LEVEL_TCP) if len(calls) == 1 else _no_cli)(args, timeout)

    clock = _Clock()

    assert _reads(_probe(run, clock), clock, 4) == [FORWARDED] * 4
    assert len(calls) == 4
