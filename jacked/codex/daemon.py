"""Codex's background service after an account switch (#516).

Each ``codex`` window is a client of one app-server daemon for its
``CODEX_HOME``. The daemon reads ``auth.json`` when it starts and keeps the
login in memory. A swap of the file changes nothing in Codex until the
daemon restarts, and closing every window does not stop it.

This module asks the daemon which account it answers as (``codex app-server
proxy``: a WebSocket on the daemon's control socket) and stops it (``codex
app-server daemon stop``). Both are best effort. The proxy is an experimental
interface, so a read that fails gives "unverified": it never fails the
switch. A stop ends the Codex work that is running, so each caller asks the
person first.

jacked stops the daemon and never starts one. A daemon gets the environment
of the process that starts it, and Codex runs the person's commands in it;
the jacked service has no user PATH. The next Codex window starts the daemon
again, with the login that is on disk then.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import struct
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Mapping, Optional

from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.winproc import NO_WINDOW

from .credentials import codex_home
from .daemon_record import daemon_record, is_alive, is_marked_stale, mark_stale

if TYPE_CHECKING:
    from .switching import CodexSwapResult

logger = logging.getLogger(__name__)

# What the daemon is, after a switch. The API sends the word; switch_message
# turns it into the sentence.
ABSENT = "absent"                # no daemon runs: the next Codex window reads the file
CURRENT = "current"              # it answers as the target, and jacked did not replace its login
NEEDS_RESTART = "needs_restart"  # it still holds the login it started with
STOPPED = "stopped"              # stopped: the next Codex window starts a new one
RESTARTED = "restarted"          # after the stop a new one came up, and it answers as the target
UNVERIFIED = "unverified"        # the account that it answers as could not be read
FAILED = "failed"                # the stop did not end it: the same process still runs

# A read takes about half a second and an idle stop about as long. Codex can
# wait a minute for a busy daemon before it stops it by force. After the
# command the old process gets a moment to go.
_PROBE_TIMEOUT = 8.0
_STOP_TIMEOUT = 100.0
_GONE_WAIT = 15.0
_MAX_FRAME = 4 * 1024 * 1024
# One stop at a time in this process. An idle stop is done in a second, so a
# second click waits that long and reads again; behind a stop that hangs it
# gets "unverified" and does not hold a worker thread for minutes.
_STOP_LOCK = threading.Lock()
_LOCK_WAIT = 5.0


@dataclass(frozen=True)
class DaemonLogin:
    """Whether a daemon answers, and the email of the account that it holds."""

    running: bool
    email: Optional[str] = None


class _Closed(Exception):
    """The proxy closed the stream, or sent what this client does not read."""


def _same_email(left: Optional[str], right: Optional[str]) -> bool:
    """True when both are the same email. Case and outer spaces do not count.

    >>> _same_email("A@x.com ", "a@X.com"), _same_email(None, "a@x.com"), _same_email("", "")
    (True, False, False)
    """
    return bool(left and right) and left.strip().lower() == right.strip().lower()


def _frame(text: str, mask: bytes) -> bytes:
    """One masked WebSocket text frame (a client must mask what it sends).

    >>> _frame("hi", b"\\x00\\x00\\x00\\x00")
    b'\\x81\\x82\\x00\\x00\\x00\\x00hi'
    >>> len(_frame("x" * 200, b"abcd")), _frame("x" * 200, b"abcd")[1]
    (208, 254)
    """
    payload = text.encode("utf-8")
    size = len(payload)
    if size < 126:
        head = bytes([0x81, 0x80 | size])
    elif size < 65536:
        head = bytes([0x81, 0x80 | 126]) + struct.pack(">H", size)
    else:
        head = bytes([0x81, 0x80 | 127]) + struct.pack(">Q", size)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def _read_exact(stream, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            raise _Closed()
        data += chunk
    return data


def _read_message(stream) -> bytes:
    """The next whole text or binary message. Ping and pong frames are skipped."""
    data = b""
    while True:
        first, second = _read_exact(stream, 2)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack(">H", _read_exact(stream, 2))[0]
        elif size == 127:
            size = struct.unpack(">Q", _read_exact(stream, 8))[0]
        if size + len(data) > _MAX_FRAME:
            raise _Closed()
        mask = _read_exact(stream, 4) if second & 0x80 else b""
        chunk = _read_exact(stream, size)
        if mask:
            chunk = bytes(b ^ mask[i % 4] for i, b in enumerate(chunk))
        opcode = first & 0x0F
        if opcode == 8:
            raise _Closed()
        if opcode in (9, 10):
            continue
        data += chunk
        if first & 0x80:
            return data


def _reply(stream, want_id: int) -> dict:
    """The JSON-RPC answer with ``id == want_id``. Notifications are skipped."""
    while True:
        try:
            message = json.loads(_read_message(stream))
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == want_id:
            return message


def _ask(proc: subprocess.Popen) -> DaemonLogin:
    """Speak to the daemon through a started proxy. Raises ``_Closed``."""
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    try:
        proc.stdin.write(
            (
                "GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode("ascii")
        )
    except OSError:
        return DaemonLogin(False)  # the proxy found no socket and has exited
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        byte = proc.stdout.read(1)
        if not byte:
            if head:
                raise _Closed()
            return DaemonLogin(False)  # nothing answered: no daemon on the socket
        head += byte
        if len(head) > 8192:
            raise _Closed()
    if b" 101 " not in head.split(b"\r\n", 1)[0]:
        raise _Closed()

    def send(obj: dict) -> None:
        proc.stdin.write(_frame(json.dumps(obj), os.urandom(4)))

    client = {"name": "jacked", "title": "jacked", "version": "0"}
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": client}})
    if _reply(proc.stdout, 1).get("error"):
        raise _Closed()
    send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
    # refreshToken stays False: a refresh spends the single-use token.
    send({"jsonrpc": "2.0", "id": 2, "method": "account/read", "params": {"refreshToken": False}})
    result = _reply(proc.stdout, 2).get("result")
    account = result.get("account") if isinstance(result, dict) else None
    email = account.get("email") if isinstance(account, dict) else None
    return DaemonLogin(True, email if isinstance(email, str) and email else None)


def _codex_command(base: Optional[Path], env, codex_bin: Optional[str]):
    """``(codex path or None, environment with CODEX_HOME set)``."""
    codex = codex_bin or find_bin("codex")
    if not codex:
        return None, {}
    run_env = build_cli_env(codex, env)
    run_env["CODEX_HOME"] = str(base or codex_home(env))
    return codex, run_env


def read_daemon_login(
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    codex_bin: Optional[str] = None,
    timeout: float = _PROBE_TIMEOUT,
) -> DaemonLogin:
    """Ask the daemon of ``base`` which account it answers as.

    ``running=False`` when no daemon answers on the control socket (the proxy
    starts none). ``running=True`` with no email when a daemon answers but the
    account could not be read. Never raises.
    """
    codex, run_env = _codex_command(base, env, codex_bin)
    if not codex:
        return _unreached(Path(base or codex_home(env)), "no codex program")
    try:
        proc = subprocess.Popen(
            cli_exec_argv(codex, "app-server", "proxy"),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=run_env,
            creationflags=NO_WINDOW,
            bufsize=0,  # raw pipes: no buffer lock for _stop_proxy to wait on
        )
    except (OSError, ValueError) as exc:
        return _unreached(Path(run_env["CODEX_HOME"]), type(exc).__name__)
    answer: list[DaemonLogin] = []
    broke: list[str] = []

    def talk() -> None:
        try:
            answer.append(_ask(proc))
        except (_Closed, OSError, ValueError) as exc:
            broke.append(type(exc).__name__)
            answer.append(DaemonLogin(True))

    # A worker with a deadline: a daemon that accepts and never answers must
    # not hold the switch. Then the read is "running, account not read".
    worker = threading.Thread(target=talk, daemon=True)
    worker.start()
    worker.join(timeout)
    finished = not worker.is_alive()
    _stop_proxy(proc, finished)
    # Decided at the deadline: the hang-up in _stop_proxy lets a late worker
    # read "nothing answered", and that is not "no daemon".
    login = answer[0] if finished and answer else DaemonLogin(True)
    # Values-free: an error name or fixed words. A read that works logs nothing.
    # At the deadline the hang-up above can make a late worker report an error: that is still the deadline.
    if not finished or broke or not answer:  # no answer and no error: the worker died on something else
        why = "no answer before the deadline" if not finished else (broke[0] if broke else "the read died")
        logger.info("Codex daemon read: %s", why)
    if not login.running:
        return _unreached(Path(run_env["CODEX_HOME"]), "nothing on the socket")
    return login


def _unreached(home: Path, why: str) -> DaemonLogin:
    """The read when nothing answered: no daemon, unless its pid file names a live process.

    The proxy is an experimental interface, and the service can fail to find
    or launch Codex. A daemon that runs is then "account not read", never
    "no daemon": that would bring back "Restart Codex" for a Codex no
    window restart changes.
    """
    if not is_alive(daemon_record(home)):
        return DaemonLogin(False)
    # Values-free: fixed words or an error name.
    logger.info("Codex daemon read: %s, but the pid file names a live process", why)
    return DaemonLogin(True)


def _stop_proxy(proc: subprocess.Popen, finished: bool) -> None:
    """End the proxy. Its end of file on stdin is the clean way out."""
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=3 if finished else 0.2)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
    if finished:  # else the worker still reads stdout, and a close could block
        try:
            proc.stdout.close()
        except OSError:
            pass


def stop_daemon(
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    codex_bin: Optional[str] = None,
) -> None:
    """Ask Codex to stop the daemon of ``base``.

    The caller reads the daemon afterwards: that read is the result, not the
    exit code of this command.
    """
    codex, run_env = _codex_command(base, env, codex_bin)
    outcome: object = "no codex program"
    if codex:
        try:
            outcome = subprocess.run(
                cli_exec_argv(codex, "app-server", "daemon", "stop"),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=run_env,
                timeout=_STOP_TIMEOUT,
                creationflags=NO_WINDOW,
            ).returncode
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            outcome = type(exc).__name__
    # Values-free: an exit code, an error name or fixed words.
    logger.info("Codex daemon stop: %s", outcome)


def _state_now(target_email, changed: bool, db, home: Path, env, codex_bin):
    """``(state, process)`` of the daemon of ``home``, with no stop.

    A daemon that ran while jacked replaced the login needs a restart,
    whatever email it answers with: a new sign-in of the same account, or the
    same person in another workspace, changes the login and not the email.
    jacked remembers that process until it is gone.
    """
    login = read_daemon_login(home, env, codex_bin)
    if not login.running:
        return ABSENT, None
    process = daemon_record(home)
    if changed:
        mark_stale(db, home, process)
    if changed or is_marked_stale(db, home, process):
        return NEEDS_RESTART, process
    if login.email is None:
        return UNVERIFIED, process
    return (CURRENT if _same_email(login.email, target_email) else NEEDS_RESTART), process


def _state_after_stop(target_email, before: Optional[dict], home: Path, env, codex_bin) -> str:
    """What the daemon is after ``stop_daemon``. ``before`` is the process that ran."""
    deadline = time.monotonic() + _GONE_WAIT
    # Codex answers "shutdown requested" before the process is gone, and a
    # read in that moment can still reach the old one.
    while is_alive(before) and time.monotonic() < deadline:
        time.sleep(0.25)
    after = read_daemon_login(home, env, codex_bin)
    if not after.running:
        return STOPPED
    now = daemon_record(home)
    if before and now == before and is_alive(before):
        return FAILED  # the same process still runs
    # A new daemon that answers as another account did stop and start: the
    # login on disk is not what jacked expected, and that is "unverified".
    if not before or not now or not _same_email(after.email, target_email):
        return UNVERIFIED
    return RESTARTED


def sync_daemon(
    target_email: Optional[str],
    *,
    restart: bool,
    changed: bool,
    db=None,
    if_stale: bool = False,
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    codex_bin: Optional[str] = None,
) -> str:
    """Say what the daemon is after a switch, and stop it when asked.

    ``changed`` says that the switch wrote a different ``auth.json``; ``db``
    remembers the daemon process that ran then. With ``restart`` a running
    daemon is stopped, and the state is what a new read finds. ``if_stale``
    is the yes to an old question: it leaves alone a process that jacked
    knows and that is not behind, so a second click does not end Codex work
    a second time. A process that jacked cannot name is stopped: the person
    said yes, and nothing shows that it is a new one.
    """
    home = Path(base or codex_home(env))
    if not restart:
        return _state_now(target_email, changed, db, home, env, codex_bin)[0]
    if not _STOP_LOCK.acquire(timeout=_LOCK_WAIT):
        logger.info("Codex daemon stop: another stop is still running")
        return UNVERIFIED
    try:
        state, process = _state_now(target_email, changed, db, home, env, codex_bin)
        if state == ABSENT or (if_stale and process and state != NEEDS_RESTART):
            return state
        stop_daemon(home, env, codex_bin)
        return _state_after_stop(target_email, process, home, env, codex_bin)
    finally:
        _STOP_LOCK.release()


def _login_in(path: Path):
    """The login in ``path`` for an equality check: parsed, so layout does not count."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _already_live(db, target_id: int, root: Path) -> bool:
    """True when ``target_id`` is the active account and the root login is its own."""
    from .credentials import extract_identity
    from .switching import find_codex_account_id

    live = _login_in(root)
    if not isinstance(live, dict) or db.get_active_account_id("codex") != target_id:
        return False
    return find_codex_account_id(db, extract_identity(live)) == target_id


def swap_and_sync(
    db,
    target_id: int,
    restart: bool = False,
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    codex_bin: Optional[str] = None,
    restart_only: bool = False,
) -> tuple[CodexSwapResult, str]:
    """Swap the root login to ``target_id``, then deal with the daemon.

    Returns ``(CodexSwapResult, daemon state)``. A refused swap raises
    ``CodexSwapError`` as before. The daemon step runs after the swap lock is
    released (a stop can take over a minute) and never fails the swap.

    ``restart_only`` is the answer to jacked's question, some time after the
    switch: it never writes the login. If another account became the live
    one since, it refuses, and it leaves a daemon alone that is no longer
    behind.
    """
    from .switching import CodexSwapError, CodexSwapResult, swap_codex_account

    base = base or codex_home(env)
    root = base / "auth.json"
    live = restart and _already_live(db, target_id, root)
    if restart_only and not live:
        raise CodexSwapError(
            "The active Codex account changed after jacked asked to stop Codex, so nothing "
            "was stopped. Switch to the account again.",
            reason="restart_target_not_live",
        )
    if live:
        # The second step of a switch: the login is in place and only the
        # daemon is behind. A second write could meet a login that Codex
        # renewed in between, and the swap refuses that.
        result, changed = CodexSwapResult(True, target_id, target_id, True, False), False
    else:
        before = _login_in(root)
        result = swap_codex_account(db, target_id, base, env)
        changed = _login_in(root) != before
    try:
        row = db.get_account(target_id) or {}
        state = sync_daemon(
            row.get("email"), restart=restart, changed=changed, db=db, if_stale=restart_only,
            base=base, env=env, codex_bin=codex_bin,
        )
    except Exception as exc:  # the login is switched: report, do not fail
        logger.warning("Codex daemon check failed after a switch: %s", type(exc).__name__)
        state = UNVERIFIED
    # Values-free: an account id and a state word.
    logger.info("Codex daemon after the switch to account %s: %s", target_id, state)
    return result, state
