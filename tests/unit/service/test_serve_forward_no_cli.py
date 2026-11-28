"""No tailscale CLI clears a seen forward only on evidence that no tailscaled runs (ruling F3).

Fake CLI, fake clock and a store under tmp_path only: no test reaches the
real tailscale CLI or the real jacked data folder.
"""

from __future__ import annotations

import logging

import pytest

from jacked.service import serve_fix, serve_forward, tailscale_cli
from jacked.service.serve_forward import FORWARDED, NOT_FORWARDED, UNKNOWN, SeenStore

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


def _signs(monkeypatch, *found):
    """The tailscaled evidence (installer path, LocalAPI socket, app bundle, service)."""
    from jacked.service import tailscale_cli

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
    _signs(monkeypatch, "LocalAPI socket")
    caplog.set_level(logging.INFO, logger=LOGGER)
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    clock = _Clock()
    restarted = _probe(_no_cli, clock, store)

    assert _reads(restarted, clock, 4) == [FORWARDED] * 4
    assert _stored(tmp_path).exists()
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and "found no tailscale CLI" in r.getMessage()]
    assert len(warned) == 1
    assert "LocalAPI socket" in warned[0].getMessage()
    # R3-b: the log and the card use the same folders and the same fix text.
    assert ", ".join(tailscale_cli.cli_folders()) in warned[0].getMessage()
    assert tailscale_cli.cli_fix() in warned[0].getMessage()


def test_no_cli_with_a_sign_and_no_forward_seen_is_unknown(monkeypatch):
    _signs(monkeypatch, "app bundle")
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
    _signs(monkeypatch, "tailscaled binary /usr/sbin/tailscaled")

    fix = _kept_by(monkeypatch, store, _no_cli)

    assert fix["kept"] is True and fix["cli_not_found"] is True
    assert fix["kept_reason"] == "jacked found no tailscale CLI, but Tailscale is on this machine"
    assert fix["cli_signs"] == ["tailscaled binary /usr/sbin/tailscaled"]
    assert fix["cli_folders"] == tailscale_cli.cli_folders()
    assert fix["cli_fix"] == tailscale_cli.cli_fix()
    assert fix["off"] == [f"tailscale serve --tcp={PORT} off"]


@pytest.mark.parametrize("run", [_timeout, _daemon_down], ids=["time-out", "tailscaled down"])
def test_another_kept_cause_has_no_cli_fix(store, monkeypatch, run):
    fix = _kept_by(monkeypatch, store, run)

    assert fix["kept"] is True and fix["cli_not_found"] is False
    assert fix["cli_signs"] == [] and fix["cli_folders"] == [] and fix["cli_fix"] is None
