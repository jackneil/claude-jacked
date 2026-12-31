"""Codex's background service after an account switch (#516).

The stand-in Codex below does what the real daemon does: it keeps the login
that it read when it started. A swapped ``auth.json`` changes nothing in it
until ``app-server daemon restart`` (or ``start``) runs. Its ``app-server
proxy`` speaks the WebSocket that the real control socket speaks.
"""

import json
import os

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
    verb = args[2]
    if state.get(verb + "_fails"):
        # The real restart of a busy daemon: stopped by force, exit 1, nothing runs.
        state["running"] = False
        save(state)
        sys.exit(1)
    state["running"] = True
    state["held"] = file_email()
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
    (base / "fake-daemon.json").write_text(json.dumps(state), encoding="utf-8")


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


def test_a_swapped_login_reaches_a_running_daemon_only_when_it_restarts(db, base, fake):
    a, _b = _two_accounts(db, base)
    _daemon(base, running=True, held="b@x.com")

    result, state = daemon.swap_and_sync(db, a, base=base, codex_bin=fake)

    assert result.ok and state == NEEDS_RESTART
    assert json.loads((base / "auth.json").read_text())["tokens"]["account_id"] == "acct-A"
    assert _state(base)["held"] == "b@x.com"  # the file moved, Codex did not
    assert not any("daemon" in call for call in _state(base)["calls"])  # never unasked

    # Codex renews the login before the person answers. A second swap would
    # refuse it (snapshot_older): the restart step must not write the login.
    renewed = _auth("acct-A", email="a@x.com", last_refresh="2026-07-01T00:00:00Z")
    renewed["tokens"]["refresh_token"] = "renewed"
    _write(base / "auth.json", renewed)

    _result, state = daemon.swap_and_sync(db, a, restart=True, base=base, codex_bin=fake)

    assert state == RESTARTED
    assert _state(base)["held"] == "a@x.com"
    assert json.loads((base / "auth.json").read_text())["tokens"]["refresh_token"] == "renewed"


def test_with_no_daemon_nothing_is_restarted_or_started(base, fake):
    _write(base / "auth.json", _auth("acct-A", email="a@x.com"))
    _daemon(base, running=False)

    assert daemon.sync_daemon("a@x.com", restart=True, changed=True, base=base, codex_bin=fake) == ABSENT
    assert _state(base)["calls"] == ["app-server proxy"]


@pytest.mark.parametrize("start_fails, expected", [(False, RESTARTED), (True, STOPPED)])
def test_a_restart_that_exits_1_with_nothing_running_is_followed_by_start(
    base, fake, start_fails, expected
):
    """The live restart of 2026-12-31: a busy daemon was stopped by force, the
    command exited 1, and no daemon ran until ``daemon start``."""
    _write(base / "auth.json", _auth("acct-A", email="a@x.com"))
    _daemon(base, running=True, held="b@x.com", restart_fails=True, start_fails=start_fails)

    state = daemon.sync_daemon("a@x.com", restart=True, changed=False, base=base, codex_bin=fake)

    assert state == expected
    assert _state(base)["calls"][1:3] == ["app-server daemon restart", "app-server daemon start"]


def test_a_daemon_that_never_answers_reads_as_running_with_no_account(base, fake):
    _daemon(base, running=True, held="b@x.com", mute=True)

    assert daemon.read_daemon_login(base, codex_bin=fake, timeout=0.5) == DaemonLogin(True, None)


def test_a_proxy_that_reaches_nothing_is_not_no_daemon_while_the_pid_file_names_a_live_process(
    base, fake
):
    """The proxy is an experimental interface. If it stops reaching a daemon
    that runs, "no daemon" would bring back the false "Restart Codex" line."""
    _daemon(base, running=False)
    (base / "app-server-daemon").mkdir()
    (base / "app-server-daemon" / "daemon.pid").write_text(json.dumps({"pid": os.getpid()}))

    assert daemon.read_daemon_login(base, codex_bin=fake) == DaemonLogin(True, None)


@pytest.mark.parametrize(
    "reads, restart, changed, expected",
    [
        ([DaemonLogin(True, "A@x.com")], False, False, CURRENT),
        # A new sign-in of the same account: the same email, another token.
        ([DaemonLogin(True, "a@x.com")], False, True, NEEDS_RESTART),
        ([DaemonLogin(True, "b@x.com")], False, False, NEEDS_RESTART),
        ([DaemonLogin(True, None)], False, False, NEEDS_RESTART),
        ([DaemonLogin(True, "b@x.com"), DaemonLogin(True, None)], True, False, UNVERIFIED),
        ([DaemonLogin(True, "b@x.com"), DaemonLogin(True, "b@x.com")], True, False, FAILED),
    ],
)
def test_the_state_follows_what_the_daemon_answers(monkeypatch, reads, restart, changed, expected):
    answers = iter(reads)
    monkeypatch.setattr(daemon, "read_daemon_login", lambda *a, **k: next(answers))
    monkeypatch.setattr(daemon, "restart_daemon", lambda *a, **k: True)

    assert daemon.sync_daemon("a@x.com", restart=restart, changed=changed) == expected


def test_the_use_route_reports_the_daemon_and_restarts_it_only_when_asked(
    db, base, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from jacked.api.routes.auth import router

    monkeypatch.setenv("CODEX_HOME", str(base))
    a, _b = _two_accounts(db, base)
    asked = []

    def sync(email, *, restart, changed, **_kwargs):
        asked.append((email, restart, changed))
        return RESTARTED if restart else NEEDS_RESTART

    monkeypatch.setattr(daemon, "sync_daemon", sync)
    app = FastAPI()
    app.include_router(router, prefix="/api/auth")
    app.state.db = db
    client = TestClient(app)

    first = client.post(f"/api/auth/accounts/{a}/use").json()
    second = client.post(f"/api/auth/accounts/{a}/use?restart_codex=1").json()

    assert asked == [("a@x.com", False, True), ("a@x.com", True, False)]
    assert (first["codex_daemon"], first["codex_daemon_stale"]) == (NEEDS_RESTART, True)
    assert f"`jacked codex use {a} --restart`" in first["message"]
    assert (second["codex_daemon"], second["codex_daemon_stale"]) == (RESTARTED, False)
    assert second["message"].startswith("Switched the Codex account and restarted")


@pytest.mark.parametrize(
    "flag, answer, restarts, questions, phrase",
    [
        (None, True, [True], 1, "and restarted its background service"),
        (None, False, [], 1, "--restart"),
        (False, None, [], 0, "--restart"),
    ],
)
def test_codex_use_restarts_the_daemon_only_with_a_yes(
    db, monkeypatch, flag, answer, restarts, questions, phrase
):
    target = db.create_account("a@x.com", "t", 9999999999, provider="codex")["id"]
    result = sw.CodexSwapResult(True, target, None, True, False)
    monkeypatch.setattr(use_cli, "swap_and_sync", lambda db, id, restart: (result, NEEDS_RESTART))
    done, asked = [], []

    def sync(email, *, restart, changed):
        done.append(restart)
        return RESTARTED

    def confirm(question):
        asked.append(question)
        return answer

    monkeypatch.setattr(use_cli, "sync_daemon", sync)

    message = use_cli.use_from_cli(db, target, flag, confirm)

    assert (done, len(asked)) == (restarts, questions)
    assert phrase in message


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
