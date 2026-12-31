"""Codex's background service after an account switch (#516).

The stand-in Codex below does what the real daemon does: it keeps the login
that it read when it started. A swapped ``auth.json`` changes nothing in it.
``app-server daemon stop`` ends it, and its ``app-server proxy`` speaks the
WebSocket that the real control socket speaks. jacked never starts a daemon,
so every other ``daemon`` verb fails here.
"""

import json
import os
from types import SimpleNamespace

import pytest

from jacked.codex import daemon
from jacked.codex import switching as sw
from jacked.codex import use_cli
from jacked.codex.daemon import (
    ABSENT,
    CURRENT,
    FAILED,
    NEEDS_RESTART,
    RESTARTED,
    STOPPED,
    UNVERIFIED,
    DaemonLogin,
)
from jacked.web.database import Database
from tests._platform import write_python_shim
from tests.unit.test_codex_switching import _auth, _write

_FAKE_CODEX = r"""
import base64, json, os, struct, sys

home = os.environ["CODEX_HOME"]
state_path = os.path.join(home, "fake-daemon.json")


def load():
    with open(state_path, encoding="utf-8") as fh:
        return json.load(fh)


def save(state):
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh)


def file_email():
    with open(os.path.join(home, "auth.json"), encoding="utf-8") as fh:
        token = json.load(fh)["tokens"]["id_token"].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))["email"]


args = sys.argv[1:]
state = load()
state.setdefault("calls", []).append(" ".join(args))
save(state)

if args[:2] == ["app-server", "daemon"]:
    if args[2] != "stop" or state.get("stop_fails"):
        sys.exit(1)  # a stop that fails leaves the daemon as it was
    state["running"] = False
    pid_file = os.path.join(home, "app-server-daemon", "daemon.pid")
    if os.path.exists(pid_file):
        os.remove(pid_file)
    save(state)
    sys.exit(0)

if not state.get("running"):
    sys.stderr.write("failed to connect to socket\n")
    sys.exit(1)

inp, out = sys.stdin.buffer, sys.stdout.buffer
head = b""
while not head.endswith(b"\r\n\r\n"):
    byte = inp.read(1)
    if not byte:
        sys.exit(1)
    head += byte
if state.get("mute"):
    inp.read()  # accepts, never answers, leaves when the client hangs up
    sys.exit(0)
out.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
out.flush()


def read_frame():
    first = inp.read(2)
    if len(first) < 2:
        sys.exit(0)
    size = first[1] & 0x7F
    if size == 126:
        size = struct.unpack(">H", inp.read(2))[0]
    mask = inp.read(4)
    return bytes(b ^ mask[i % 4] for i, b in enumerate(inp.read(size)))


def send(obj):
    data = json.dumps(obj).encode()
    size = len(data)
    lead = bytes([0x81, size]) if size < 126 else bytes([0x81, 126]) + struct.pack(">H", size)
    out.write(lead + data)
    out.flush()


while True:
    msg = json.loads(read_frame())
    if msg.get("method") == "initialize":
        send({"id": msg["id"], "result": {"userAgent": "fake"}})
        send({"method": "remoteControl/status/changed", "params": {}})
    elif msg.get("method") == "account/read":
        if msg["params"] != {"refreshToken": False}:
            # A refresh spends the single-use token: the client must never ask.
            send({"id": msg["id"], "error": {"message": "refresh asked"}})
        elif state.get("no_account"):
            send({"id": msg["id"], "result": {"account": None, "requiresOpenaiAuth": True}})
        else:
            account = {"type": "chatgpt", "email": state["held"], "planType": "team"}
            send({"id": msg["id"], "result": {"account": account}})
"""


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "jacked.db"))
    yield d
    d.close()


@pytest.fixture
def base(tmp_path):
    home = tmp_path / ".codex"
    home.mkdir()
    return home


@pytest.fixture
def fake(tmp_path):
    return str(write_python_shim(tmp_path, "codex_fake", _FAKE_CODEX))


def _daemon(base, **state):
    """A stand-in daemon. One that runs has a pid file that names this test process."""
    (base / "fake-daemon.json").write_text(json.dumps(state), encoding="utf-8")
    if state.get("running"):
        (base / "app-server-daemon").mkdir(exist_ok=True)
        (base / "app-server-daemon" / "daemon.pid").write_text(
            json.dumps({"pid": os.getpid(), "processStartTime": "t1"}), encoding="utf-8"
        )


def _state(base):
    return json.loads((base / "fake-daemon.json").read_text(encoding="utf-8"))


def _two_accounts(db, base):
    """A is saved in its slot. B is the live root login and the active account."""
    a = db.create_account("a@x.com", "atok", 9999999999, provider="codex", organization_uuid="acct-A")
    _write(sw.codex_slot_auth_path(a["id"], base), _auth("acct-A", email="a@x.com"))
    b = db.create_account("b@x.com", "btok", 9999999999, provider="codex", organization_uuid="acct-B")
    _write(base / "auth.json", _auth("acct-B", email="b@x.com"))
    db.set_active_account_id(b["id"], provider="codex")
    return a["id"], b["id"]


def test_a_swapped_login_reaches_a_running_daemon_only_when_it_stops(db, base, fake, monkeypatch):
    monkeypatch.setattr(daemon, "_GONE_WAIT", 0.0)  # the pid file names this test, which stays alive
    a, b = _two_accounts(db, base)
    _daemon(base, running=True, held="b@x.com")

    result, state = daemon.swap_and_sync(db, a, base=base, codex_bin=fake)

    assert result.ok and state == NEEDS_RESTART
    assert json.loads((base / "auth.json").read_text())["tokens"]["account_id"] == "acct-A"
    assert _state(base)["held"] == "b@x.com"  # the file moved, Codex did not
    assert not any("daemon" in call for call in _state(base)["calls"])  # never unasked

    # Codex renews the login before the person answers. A second swap would
    # refuse it (snapshot_older): the answer to the question writes no login.
    renewed = _auth("acct-A", email="a@x.com", last_refresh="2026-07-01T00:00:00Z")
    renewed["tokens"]["refresh_token"] = "renewed"
    _write(base / "auth.json", renewed)

    # A yes that names an account that is not the live one stops nothing.
    with pytest.raises(sw.CodexSwapError) as refused:
        daemon.swap_and_sync(db, b, restart=True, restart_only=True, base=base, codex_bin=fake)
    assert refused.value.reason == "restart_target_not_live"

    _result, state = daemon.swap_and_sync(db, a, restart=True, restart_only=True, base=base, codex_bin=fake)
    # A second yes, from another tab: nothing runs any more, so nothing is stopped.
    _result, again = daemon.swap_and_sync(db, a, restart=True, restart_only=True, base=base, codex_bin=fake)

    assert (state, again) == (STOPPED, ABSENT)
    assert [call for call in _state(base)["calls"] if "daemon" in call] == ["app-server daemon stop"]
    assert json.loads((base / "auth.json").read_text())["tokens"]["refresh_token"] == "renewed"


def test_with_no_daemon_nothing_is_stopped(base, fake):
    _write(base / "auth.json", _auth("acct-A", email="a@x.com"))
    _daemon(base, running=False)

    assert daemon.sync_daemon("a@x.com", restart=True, changed=True, base=base, codex_bin=fake) == ABSENT
    assert _state(base)["calls"] == ["app-server proxy"]


def test_a_stop_that_fails_is_failed_even_when_the_daemon_answers_with_the_target_email(
    db, base, fake, monkeypatch
):
    """A new sign-in of the live account: the same email before and after. The
    email cannot say that the stop worked. The process that still runs can."""
    monkeypatch.setattr(daemon, "_GONE_WAIT", 0.0)
    _write(base / "auth.json", _auth("acct-A", email="a@x.com"))
    _daemon(base, running=True, held="a@x.com", stop_fails=True)

    asked = daemon.sync_daemon("a@x.com", restart=False, changed=True, db=db, base=base, codex_bin=fake)
    # "Not now", then Use on the same account: the file does not change this time.
    later = daemon.sync_daemon("a@x.com", restart=False, changed=False, db=db, base=base, codex_bin=fake)
    stopped = daemon.sync_daemon("a@x.com", restart=True, changed=False, db=db, base=base, codex_bin=fake)

    assert (asked, later, stopped) == (NEEDS_RESTART, NEEDS_RESTART, FAILED)


def test_a_daemon_that_never_answers_reads_as_running_with_no_account(base, fake):
    _daemon(base, running=True, held="b@x.com", mute=True)

    assert daemon.read_daemon_login(base, codex_bin=fake, timeout=0.5) == DaemonLogin(True, None)


def test_a_proxy_that_reaches_nothing_is_not_no_daemon_while_the_pid_file_names_a_live_process(
    base, fake
):
    """The proxy is an experimental interface. If it stops reaching a daemon
    that runs, "no daemon" would bring back the false "Restart Codex" line."""
    _daemon(base, running=True)
    _daemon(base, running=False)  # the pid file of the first call stays

    assert daemon.read_daemon_login(base, codex_bin=fake) == DaemonLogin(True, None)
    # The same when the service finds no Codex program to ask with.
    assert daemon.read_daemon_login(base) == DaemonLogin(True, None)


_P1, _P2 = {"pid": 1, "start": "t1"}, {"pid": 2, "start": "t2"}


@pytest.mark.parametrize(
    "reads, records, restart, if_stale, stops, expected",
    [
        ([DaemonLogin(True, "A@x.com")], [_P1], False, False, 0, CURRENT),
        ([DaemonLogin(True, "b@x.com")], [_P1], False, False, 0, NEEDS_RESTART),
        # The account was not read and jacked wrote nothing: it does not know.
        ([DaemonLogin(True, None)], [_P1], False, False, 0, UNVERIFIED),
        # The dashboard's yes arrives after the daemon caught up: Codex work is left alone.
        ([DaemonLogin(True, "a@x.com")], [_P1], True, True, 0, CURRENT),
        # The same yes, and the new daemon's account cannot be read: it is not the one asked about.
        ([DaemonLogin(True, None)], [_P1], True, True, 0, UNVERIFIED),
        # The same yes with no pid file to name the process: nothing shows a new daemon, so it stops.
        ([DaemonLogin(True, "a@x.com"), DaemonLogin(False)], [None], True, True, 1, STOPPED),
        # `--restart` stops a daemon that runs, whatever jacked thinks of it.
        ([DaemonLogin(True, "a@x.com"), DaemonLogin(False)], [_P1], True, False, 1, STOPPED),
        # A Codex window started a new daemon at once.
        ([DaemonLogin(True, "b@x.com"), DaemonLogin(True, "a@x.com")], [_P1, _P2], True, False, 1, RESTARTED),
        # It did stop: a new process runs. Why it answers as another account, jacked cannot say.
        ([DaemonLogin(True, "b@x.com"), DaemonLogin(True, "b@x.com")], [_P1, _P2], True, False, 1, UNVERIFIED),
        ([DaemonLogin(True, "b@x.com"), DaemonLogin(True, None)], [_P1, _P2], True, False, 1, UNVERIFIED),
    ],
)
def test_the_state_follows_what_the_daemon_answers(
    monkeypatch, reads, records, restart, if_stale, stops, expected
):
    answers, processes, stopped = iter(reads), iter(records), []
    monkeypatch.setattr(daemon, "read_daemon_login", lambda *a, **k: next(answers))
    monkeypatch.setattr(daemon, "daemon_record", lambda home: next(processes))
    monkeypatch.setattr(daemon, "is_alive", lambda record: False)
    monkeypatch.setattr(daemon, "stop_daemon", lambda *a, **k: stopped.append(1))

    state = daemon.sync_daemon("a@x.com", restart=restart, changed=False, if_stale=if_stale)

    assert (state, len(stopped)) == (expected, stops)


def test_the_use_route_reports_the_daemon_and_stops_it_only_from_this_computer(
    db, base, monkeypatch
):
    import asyncio

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from jacked.api import provider_accounts, remote_access
    from jacked.api.routes.auth import router

    monkeypatch.setenv("CODEX_HOME", str(base))
    monkeypatch.setattr(remote_access, "request_is_local", lambda conn: conn.client.host == "127.0.0.1")
    a, _b = _two_accounts(db, base)
    asked = []

    def sync(email, *, restart, changed, if_stale, **_kwargs):
        asked.append((email, restart, changed, if_stale))
        return STOPPED if restart else NEEDS_RESTART

    monkeypatch.setattr(daemon, "sync_daemon", sync)
    app = FastAPI()
    app.include_router(router, prefix="/api/auth")
    app.state.db = db
    here = TestClient(app, client=("127.0.0.1", 50000))
    # The owner can let another computer switch accounts, and such a request
    # passes the route's gate. The stop is still refused for it.
    elsewhere = SimpleNamespace(
        query_params={"restart_codex": "1"}, client=SimpleNamespace(host="100.64.0.9")
    )

    first = here.post(f"/api/auth/accounts/{a}/use").json()
    refused = asyncio.run(provider_accounts.switch(db, db.get_account(a), None, elsewhere))
    second = here.post(f"/api/auth/accounts/{a}/use?restart_codex=1").json()

    assert asked == [("a@x.com", False, True, False), ("a@x.com", True, False, True)]
    assert (first["codex_daemon"], first["codex_daemon_stale"]) == (NEEDS_RESTART, True)
    assert f"`jacked codex use {a} --restart`" in first["message"]
    assert (refused.status_code, json.loads(refused.body)["error"]["code"]) == (403, "CODEX_STOP_ON_HOST")
    assert (second["codex_daemon"], second["codex_daemon_stale"]) == (STOPPED, False)
    assert second["message"].startswith("Stopped Codex's background service.")


@pytest.mark.parametrize(
    "flag, answer, steps, questions, phrase",
    [
        # (restart, restart_only) of each step. The yes is its own step, and it writes no login.
        (None, True, [(False, False), (True, True)], 1, "Stopped Codex's background service"),
        (None, False, [(False, False)], 1, "--restart"),
        (False, None, [(False, False)], 0, "--restart"),
        (True, None, [(True, False)], 0, "Stopped Codex's background service"),
    ],
)
def test_codex_use_stops_the_daemon_only_with_a_yes_or_the_flag(
    db, monkeypatch, flag, answer, steps, questions, phrase
):
    target = db.create_account("a@x.com", "t", 9999999999, provider="codex")["id"]
    result = sw.CodexSwapResult(True, target, None, True, False)
    done, asked = [], []

    def swap(db, id, restart, restart_only=False):
        done.append((restart, restart_only))
        return result, (STOPPED if restart else NEEDS_RESTART)

    def confirm(question):
        asked.append(question)
        return answer

    monkeypatch.setattr(use_cli, "swap_and_sync", swap)

    message = use_cli.use_from_cli(db, target, flag, confirm)

    assert (done, len(asked)) == (steps, questions)
    assert phrase in message


def test_a_question_that_nobody_answers_still_reports_the_switch(db, monkeypatch):
    """Seen on Windows: a script's empty stdin (NUL) counts as a terminal, the
    question aborted, and the command exited 1 with no word on the finished switch."""
    import click

    target = db.create_account("a@x.com", "t", 9999999999, provider="codex")["id"]
    result = sw.CodexSwapResult(True, target, None, True, False)
    monkeypatch.setattr(use_cli, "swap_and_sync", lambda db, id, restart: (result, NEEDS_RESTART))
    terminal = SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(use_cli, "sys", terminal)

    def no_answer(*_args, **_kwargs):
        raise click.Abort()

    monkeypatch.setattr(click, "confirm", no_answer)

    assert f"`jacked codex use {target} --restart`" in use_cli.use_from_cli(db, target, None)


@pytest.mark.parametrize(
    "argv, flag", [([], None), (["--restart"], True), (["--no-restart"], False)]
)
def test_the_codex_use_command_passes_its_restart_flag(db, monkeypatch, argv, flag):
    from click.testing import CliRunner

    from jacked import cli

    seen = []
    monkeypatch.setattr(cli, "_codex_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(use_cli, "use_from_cli", lambda db, id, restart: seen.append((id, restart)) or "ok")

    shown = CliRunner().invoke(cli.main, ["codex", "use", "7", *argv])

    assert shown.exit_code == 0 and seen == [(7, flag)]
