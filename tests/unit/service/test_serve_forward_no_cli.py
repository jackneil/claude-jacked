"""No tailscale CLI clears a seen forward only on evidence that no tailscaled runs (ruling F3).

Fake CLI, fake clock and a store under tmp_path only: no test reaches the
real tailscale CLI or the real jacked data folder.
"""

from __future__ import annotations

import logging
import os

import pytest

from jacked.service import serve_fix, serve_forward, tailscale_cli
from jacked.service.tailscale_cli import Sign
from jacked.service.serve_forward import FORWARDED, NOT_FORWARDED, UNKNOWN, SeenStore
from jacked.service.tailscale_paths import CHANGEABLE, MISSING, REFUSED_KINDS, SCRIPT

from tests.unit.service.serve_fakes import (  # noqa: F401 - shared fakes
    LOGGER,
    OTHER_PORT,
    PORT,
    TOP_LEVEL_TCP,
    _answer,
    _Clock,
    _daemon_down,
    _kept_lines,
    _no_cli,
    _probe,
    _reads,
    _sequence,
    _stored,
    _timeout,
)


@pytest.fixture
def store(tmp_path):
    return SeenStore(lambda: tmp_path / ".claude" / "jacked-serve-forward.json")


# --- Fix round 2, ruling F3: no CLI clears a seen forward only on positive -------
# --- evidence that no tailscaled runs (S-F3, L-F2) ------------------------------


SOCKET = Sign("LocalAPI socket", "/run/tailscale/tailscaled.sock")
BINARY = Sign("tailscaled binary", "/usr/sbin/tailscaled")
UNCHECKED = Sign("LocalAPI socket", "/run/tailscale/tailscaled.sock", "PermissionError")


def _signs(monkeypatch, *found):
    """The tailscaled evidence (``tailscale_cli.Sign``: an installer path, a socket, a state folder, ...)."""
    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", lambda: found)


def test_one_cli_miss_after_a_seen_forward_keeps_it_and_the_store(store, tmp_path):
    """S-F3: a locator miss (brew relinks the CLI, an app update) is not
    evidence that nothing relays."""
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli, _answer(TOP_LEVEL_TCP)), clock, store)

    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == FORWARDED
    assert _stored(tmp_path).exists(), "one miss must not clear the store"
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == FORWARDED


def test_two_cli_misses_a_window_apart_with_no_sign_clear_the_forward(store, tmp_path):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli, _no_cli), clock, store)

    assert _reads(probe, clock, 3) == [FORWARDED, FORWARDED, NOT_FORWARDED]
    assert not _stored(tmp_path).exists()


def test_a_second_cli_miss_inside_one_window_does_not_clear(store):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli), clock, store)
    probe.state(PORT)
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)  # the first miss
    clock.now += 1
    probe.refresh()  # a second miss, 1 s later

    assert probe.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    assert probe.state(PORT) == NOT_FORWARDED


def test_a_check_with_another_answer_between_two_misses_starts_again(store):
    clock = _Clock()
    probe = _probe(_sequence(_answer(TOP_LEVEL_TCP), _no_cli, _timeout, _no_cli, _no_cli), clock, store)

    assert _reads(probe, clock, 5) == [FORWARDED, FORWARDED, FORWARDED, FORWARDED, NOT_FORWARDED]


def test_no_cli_with_a_sign_of_tailscaled_keeps_a_stored_forward(store, tmp_path, monkeypatch, caplog):
    """L-F2: the CLI exists but this process does not find it (a service
    PATH without /snap/bin, a refused installer path). That is no answer."""
    _signs(monkeypatch, SOCKET)
    caplog.set_level(logging.INFO, logger=LOGGER)
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    clock = _Clock()
    restarted = _probe(_no_cli, clock, store)

    assert _reads(restarted, clock, 4) == [FORWARDED] * 4
    assert _stored(tmp_path).exists()
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and "found no tailscale CLI" in r.getMessage()]
    assert len(warned) == 1
    assert "it found these Tailscale files and settings: LocalAPI socket /run/tailscale/tailscaled.sock." in warned[0].getMessage()
    assert "Tailscale is on this machine" not in warned[0].getMessage()  # R4-b: a file is not an install
    # R3-b: the log and the card name the same folders and the same fix, and
    # both hold constants only (round 4, addition 1: the log reaches the tailnet too).
    assert ", ".join(tailscale_cli.cli_folders()) in warned[0].getMessage()
    assert tailscale_cli.cli_fix() in warned[0].getMessage()


def test_no_cli_with_a_sign_and_no_forward_seen_is_unknown(monkeypatch):
    _signs(monkeypatch, Sign("app bundle", "/Applications/Tailscale.app"))
    clock = _Clock()

    assert _reads(_probe(_no_cli, clock), clock, 2) == [UNKNOWN, UNKNOWN]


def test_no_cli_with_no_sign_and_no_forward_seen_is_local_at_once(monkeypatch):
    _signs(monkeypatch)
    clock = _Clock()

    assert _reads(_probe(_no_cli, clock), clock, 2) == [NOT_FORWARDED, NOT_FORWARDED]


# --- R3-b: the card fix of "no CLI found, but Tailscale is on this machine" -------


def _kept_by(monkeypatch, store, run):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    restarted = _probe(run, _Clock(), store)
    monkeypatch.setattr(serve_forward, "PROBE", restarted)
    monkeypatch.setattr(serve_forward, "service_port", lambda: PORT)
    restarted.state(PORT)
    return serve_fix.raw_tcp_forward_fix()


def test_the_card_fix_of_no_cli_found_names_the_signs_the_folders_and_the_fix(store, monkeypatch):
    _signs(monkeypatch, BINARY, UNCHECKED)

    fix = _kept_by(monkeypatch, store, _no_cli)

    assert fix["kept"] is True and fix["cli_not_found"] is True
    assert fix["kept_reason"] == "jacked found no tailscale CLI, and it cannot prove that Tailscale is not on this machine"
    # R4-b: the signs that jacked found, apart from the paths that it could not check.
    assert fix["cli_signs"] == ["tailscaled binary /usr/sbin/tailscaled"]
    assert fix["cli_unchecked"] == ["LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)"]
    assert fix["cli_folders"] == tailscale_cli.cli_folders()  # constants (round 4, addition 1)
    assert fix["cli_fix"] == tailscale_cli.cli_fix()
    assert fix["cli_refused"] == []
    assert fix["clear_seconds"] == int(serve_forward.WINDOW_SECONDS)
    assert fix["off"] == [f"tailscale serve --tcp={PORT} off"]


@pytest.mark.parametrize("run", [_timeout, _daemon_down], ids=["time-out", "tailscaled down"])
def test_another_kept_cause_has_no_cli_fix(store, monkeypatch, run):
    fix = _kept_by(monkeypatch, store, run)

    assert fix["kept"] is True and fix["cli_not_found"] is False
    assert fix["cli_signs"] == [] and fix["cli_unchecked"] == [] and fix["cli_folders"] == [] and fix["cli_fix"] is None
    assert fix["cli_refused"] == []


# --- R4-h (SIGNS-1): the signs of the check, kept on the probe -------------------


def test_the_log_and_the_card_name_the_signs_that_decided_the_check(store, monkeypatch, caplog):
    """A socket that is gone by the time of the GET: the WARNING and the card
    still name the sign that decided the state, and the GET does no scan."""
    reads = []

    def signs():
        reads.append(1)
        return (SOCKET,) if len(reads) == 1 else ()

    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", signs)
    caplog.set_level(logging.WARNING, logger=LOGGER)

    fix = _kept_by(monkeypatch, store, _no_cli)

    warned = [r.getMessage() for r in caplog.records if "found no tailscale CLI" in r.getMessage()]
    assert len(warned) == 1 and "LocalAPI socket /run/tailscale/tailscaled.sock" in warned[0]
    assert fix["cli_signs"] == ["LocalAPI socket /run/tailscale/tailscaled.sock"]
    assert len(reads) == 1, "the WARNING or the card scanned again"

    def no_scan():
        raise AssertionError("a GET must not scan the file system")

    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", no_scan)
    assert serve_fix.raw_tcp_forward_fix()["cli_signs"] == ["LocalAPI socket /run/tailscale/tailscaled.sock"]


def test_a_path_that_jacked_could_not_check_is_not_named_as_found(store, monkeypatch, caplog):
    _signs(monkeypatch, UNCHECKED)
    caplog.set_level(logging.WARNING, logger=LOGGER)

    fix = _kept_by(monkeypatch, store, _no_cli)

    (warned,) = [r.getMessage() for r in caplog.records if "found no tailscale CLI" in r.getMessage()]
    assert "it could not check these paths: LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)." in warned
    assert "found these Tailscale files" not in warned
    assert fix["cli_signs"] == [] and fix["cli_unchecked"] == [str(UNCHECKED)]


def test_every_viewer_gets_the_same_constant_lists(store, monkeypatch):
    """R5-i: every field is a constant of the code, and the server log shows the
    same lists to every viewer. So a direct tailnet viewer gets the same fix as
    a browser that came in through this machine."""
    from fastapi.testclient import TestClient

    from jacked.api.main import app

    _signs(monkeypatch, BINARY, UNCHECKED)
    _kept_by(monkeypatch, store, _no_cli)

    direct = TestClient(app, client=("100.64.47.72", 50000)).get("/api/settings/remote-access").json()
    relayed = TestClient(app, client=("127.0.0.1", 50000)).get("/api/settings/remote-access").json()

    assert relayed["raw_tcp_forward_relayed"] is True and direct["raw_tcp_forward_relayed"] is False
    assert direct["raw_tcp_forward_fix"] == relayed["raw_tcp_forward_fix"]
    assert direct["raw_tcp_forward_fix"]["cli_signs"] == [str(BINARY)]
    assert direct["raw_tcp_forward_fix"]["cli_unchecked"] == [str(UNCHECKED)]


# --- R5-b: a CLI that the trust check refuses -----------------------------------


@pytest.mark.parametrize(
    ("category", "why"),
    [
        (CHANGEABLE, "because another user can change it"),
        (MISSING, "because a file that it runs is not there or cannot be read"),
        (SCRIPT, "because it is a launcher script that jacked cannot check"),
    ],
)
def test_a_refused_cli_names_its_category_and_a_reinstall_fix(store, monkeypatch, caplog, category, why):
    """R5-b and PR2-A rule 6: the card and the WARNING name the category that jacked read, and no other one."""
    refused = Sign(REFUSED_KINDS[category], "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    _signs(monkeypatch, refused)
    caplog.set_level(logging.WARNING, logger=LOGGER)

    fix = _kept_by(monkeypatch, store, _no_cli)

    assert fix["cli_refused"] == [category]
    assert fix["cli_fix"] == tailscale_cli.cli_fix(refused=[category])
    assert fix["cli_signs"] == [str(refused)]
    (warned,) = [r.getMessage() for r in caplog.records if "does not run the tailscale CLI" in r.getMessage()]
    assert f"jacked does not run the tailscale CLI that it found, {why}" in warned
    assert tailscale_cli.cli_fix(refused=[category]) in warned
    for word in ("shell script", "Add Now", "a link to it"):
        assert word not in warned
    others = {CHANGEABLE: "another user can change", MISSING: "not there or cannot be read", SCRIPT: "launcher script"}
    for other, words in others.items():
        assert (words in warned) == (other == category), (other, warned)


# --- R5-g (F7): the card reads one snapshot of the probe -------------------------


class _SnapshotSpy:
    """A probe that gives one real snapshot and counts the calls. Any other read raises (PR2-D)."""

    def __init__(self, probe):
        self.snapshots = 0
        self._probe = probe

    def snapshot(self, port):
        self.snapshots += 1
        return self._probe.snapshot(port)

    def __getattr__(self, name):
        raise AssertionError(f"the card read the probe outside its one snapshot: {name}")


def test_the_card_reads_exactly_one_snapshot_and_nothing_else(store, monkeypatch):
    """R5-g (F7) and R6-7: the card takes state, fix, cause and evidence from one
    snapshot, so a check that ends between two reads cannot mix two checks. Each
    other reader of the probe (kept, cli_evidence, fix_for, state, ...) raises."""
    _signs(monkeypatch, BINARY)
    _kept_by(monkeypatch, store, _no_cli)
    spy = _SnapshotSpy(serve_forward.PROBE)
    monkeypatch.setattr(serve_forward, "PROBE", spy)

    fix = serve_fix.raw_tcp_forward_fix()

    assert spy.snapshots == 1
    assert fix["cli_not_found"] is True and fix["cli_signs"] == [str(BINARY)]


# --- Round 4, addition 1: the card gets constants of the code only --------------


def test_the_card_and_the_log_never_name_the_live_path_or_an_environment_value(store, monkeypatch, caplog):
    """Under a raw TCP forward, a relayed tailnet device reads both the GET and
    the server log as 127.0.0.1. So both name constants of the code only."""
    import json

    from fastapi.testclient import TestClient

    from jacked.api.main import app

    home = os.environ["HOME"]
    monkeypatch.setenv("PATH", os.pathsep.join(["/opt/private/bin", os.path.join(home, ".grok", "bin")]))
    _signs(monkeypatch, Sign("installer path", "Tailscale\\tailscale.exe " + tailscale_cli.IN_PROGRAM_FILES), BINARY)
    caplog.set_level(logging.WARNING, logger=LOGGER)

    fix = _kept_by(monkeypatch, store, _no_cli)
    relayed = TestClient(app, client=("127.0.0.1", 50000)).get("/api/settings/remote-access").json()
    (warned,) = [r.getMessage() for r in caplog.records if "found no tailscale CLI" in r.getMessage()]

    shown = json.dumps([fix, relayed["raw_tcp_forward_fix"]]) + warned
    for value in ("/opt/private/bin", ".grok", home, "~/"):
        assert value not in shown, value
    assert fix["cli_folders"] == tailscale_cli.cli_folders()
    assert fix["cli_fix"] == tailscale_cli.cli_fix()
    assert fix["cli_signs"] == ["installer path Tailscale\\tailscale.exe in the folder that ProgramFiles names", str(BINARY)]
    assert ", ".join(tailscale_cli.cli_folders()) in warned
