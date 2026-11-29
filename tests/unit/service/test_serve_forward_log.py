"""The serve forward log follows each change of state, also across a restart (L-F5).

Fake CLI, fake clock and a store under tmp_path only: no test reaches the
real tailscale CLI or the real jacked data folder.
"""

from __future__ import annotations

import logging

import pytest

from jacked.service import serve_fix, serve_forward
from jacked.service.serve_forward import NOT_FORWARDED, SeenStore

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


# --- L-F5: the log follows each change of state, also across a restart ------------


def _messages(caplog):
    return [r.getMessage() for r in caplog.records if r.name == LOGGER]


def test_a_stored_forward_that_a_good_read_clears_logs_that_it_is_gone(store, caplog):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER)

    restarted = _probe(_answer({}), _Clock(), store)

    assert restarted.state(PORT) == NOT_FORWARDED
    gone = [m for m in _messages(caplog) if "is gone" in m]
    assert len(gone) == 1


def test_a_stored_forward_and_a_failed_first_check_logs_the_cause_type(store, caplog):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER)
    clock = _Clock()

    restarted = _probe(_timeout, clock, store)
    _reads(restarted, clock, 3)

    assert len([m for m in _messages(caplog) if "(TimeoutExpired)" in m]) == 1
    loaded = [m for m in _messages(caplog) if "was seen before this start" in m]
    assert len(loaded) == 1
    assert "every change that comes in through this machine" in loaded[0]
    assert "local-only" not in loaded[0]
    # The fix line still names the commands after a restart.
    assert len([m for m in _messages(caplog) if f"tailscale serve --tcp={PORT} off" in m]) == 1


def test_the_forward_line_gives_http_mode_as_a_second_step(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    _probe(_answer(TOP_LEVEL_TCP)).state(PORT)

    line = next(m for m in _messages(caplog) if "counts a raw TCP forward" in m)
    assert "or use HTTP mode" not in line
    assert f"Then, to keep remote access, use HTTP mode: `tailscale serve --bg {PORT}`." in line


def test_the_forward_line_of_an_unreadable_store_still_names_a_fix(store, tmp_path, caplog):
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    _stored(tmp_path).write_text("{not json")
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER)

    _probe(_timeout, _Clock(), store).state(PORT)

    line = next(m for m in _messages(caplog) if "counts a raw TCP forward" in m)
    assert "Fix: ." not in line and "Fix: , " not in line
    assert "tailscale serve status" in line


def test_the_forward_line_claims_only_what_jacked_read(store, tmp_path, caplog, monkeypatch):
    """N5 (ruling R3-c): an unreadable store and tailscaled down. jacked read
    no config and no record, so the line does not say that serve forwards raw
    TCP, and the fix starts Tailscale first (an off command fails while it is down)."""
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    _stored(tmp_path).write_text("{not json")
    caplog.clear()
    caplog.set_level(logging.INFO, logger=LOGGER)

    restarted = _probe(_daemon_down, _Clock(), store)
    restarted.state(PORT)

    monkeypatch.setattr(serve_forward, "PROBE", restarted)
    monkeypatch.setattr(serve_forward, "service_port", lambda: PORT)
    fix = serve_fix.raw_tcp_forward_fix()
    assert fix["unreadable_store"] is True and fix["daemon_down"] is True
    # jacked read no record: the start line does not say that a forward was seen.
    assert not [m for m in _messages(caplog) if "was seen before this start" in m]
    lines = [m for m in _messages(caplog) if "raw TCP" in m and "Fix:" in m]
    assert len(lines) == 1
    assert "forwards raw TCP" not in lines[0]
    assert f"jacked counts a raw TCP forward of tailscale serve to port {PORT}." in lines[0]
    assert "Fix: start Tailscale, then run `tailscale serve status`" in lines[0]
