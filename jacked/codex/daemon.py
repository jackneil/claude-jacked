"""Codex's background service after an account switch (#516).

Each ``codex`` window is a client of one app-server daemon for its
``CODEX_HOME``. The daemon reads ``auth.json`` when it starts and keeps the
login in memory. A swap of the file changes nothing in Codex until the
daemon restarts, and closing every window does not stop it.

This module asks the daemon which account it answers as (``codex app-server
proxy``: a WebSocket on the daemon's control socket) and restarts it
(``codex app-server daemon restart``). Both are best effort. The proxy is an
experimental interface, so a read that fails gives "unverified": it never
fails the switch. A restart stops the Codex work that is running, so each
caller asks the person first.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import struct
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.winproc import NO_WINDOW

from .credentials import codex_home

logger = logging.getLogger(__name__)

# What the daemon is, after a switch. The API sends the word; switch_message
# turns it into the sentence.
ABSENT = "absent"                # no daemon runs: the next Codex window reads the file
CURRENT = "current"              # it answers as the target, and the file did not change
NEEDS_RESTART = "needs_restart"  # it still holds the login it started with
RESTARTED = "restarted"          # restarted, and it answers as the target
STOPPED = "stopped"              # stopped: the next Codex window starts a new one
UNVERIFIED = "unverified"        # the account that it answers as could not be read
FAILED = "failed"                # after the restart it still answers as another account

# A read takes about half a second. The restart is Codex's own: it waits up
# to a minute for a busy daemon, stops it by force, and can then exit 1 with
# no daemon running. `daemon start` covers that case.
_PROBE_TIMEOUT = 8.0
_RESTART_TIMEOUT = 100.0
_START_TIMEOUT = 30.0
_MAX_FRAME = 4 * 1024 * 1024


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
        return DaemonLogin(False)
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
    except (OSError, ValueError):
        return DaemonLogin(False)
    answer: list[DaemonLogin] = []

    def talk() -> None:
        try:
            answer.append(_ask(proc))
        except (_Closed, OSError, ValueError):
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
    if not login.running and _pid_file_names_a_live_process(Path(run_env["CODEX_HOME"])):
        return DaemonLogin(True)
    return login


def _pid_file_names_a_live_process(home: Path) -> bool:
    """True when the daemon's pid file names a process that runs.

    The proxy is an experimental interface. If it stops reaching a daemon
    that runs, the read must be "account not read", never "no daemon": that
    answer would bring back "Restart Codex" for a Codex that no window
    restart changes.
    """
    try:
        record = json.loads((home / "app-server-daemon" / "daemon.pid").read_text(encoding="utf-8"))
        pid = record.get("pid")
    except (OSError, ValueError, AttributeError):
        return False
    from jacked.service.process import is_process_alive

    return is_process_alive(pid)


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


def _run_daemon_command(codex: str, run_env: dict, verb: str, timeout: float) -> Optional[int]:
    """The exit code of ``codex app-server daemon <verb>``, or None."""
    try:
        done = subprocess.run(
            cli_exec_argv(codex, "app-server", "daemon", verb),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=run_env,
            timeout=timeout,
            creationflags=NO_WINDOW,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return done.returncode


def restart_daemon(
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    codex_bin: Optional[str] = None,
) -> bool:
    """Restart the daemon of ``base``. True when Codex reported a running daemon.

    A busy daemon makes ``restart`` wait, stop it by force and exit 1 with no
    daemon running, so a failed restart is followed by ``start``. The caller
    reads the daemon afterwards: that read is the result, not this answer.
    """
    codex, run_env = _codex_command(base, env, codex_bin)
    if not codex:
        return False
    restarted = _run_daemon_command(codex, run_env, "restart", _RESTART_TIMEOUT)
    started = None
    if restarted != 0:
        started = _run_daemon_command(codex, run_env, "start", _START_TIMEOUT)
    # Values-free: two exit codes.
    logger.info("Codex daemon restart: restart=%s start=%s", restarted, started)
    return restarted == 0 or started == 0


def sync_daemon(
    target_email: Optional[str],
    *,
    restart: bool,
    changed: bool,
    base: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    codex_bin: Optional[str] = None,
) -> str:
    """Say what the daemon is after a switch, and restart it when asked.

    ``changed`` says that the switch wrote a different ``auth.json``. Without
    ``restart`` a running daemon needs one when the file changed or when it
    answers as another account (a new sign-in of the same account changes the
    file and not the email). With ``restart`` a running daemon is restarted
    and read again.
    """
    login = read_daemon_login(base, env, codex_bin)
    if not login.running:
        return ABSENT
    if not restart:
        fresh = not changed and _same_email(login.email, target_email)
        return CURRENT if fresh else NEEDS_RESTART
    restart_daemon(base, env, codex_bin)
    after = read_daemon_login(base, env, codex_bin)
    if not after.running:
        return STOPPED
    if after.email is None:
        return UNVERIFIED
    return RESTARTED if _same_email(after.email, target_email) else FAILED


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
):
    """Swap the root login to ``target_id``, then deal with the daemon.

    Returns ``(CodexSwapResult, daemon state)``. A refused swap raises
    ``CodexSwapError`` as before. The daemon step runs after the swap lock is
    released (a restart can take over a minute) and never fails the swap.
    """
    from .switching import CodexSwapResult, swap_codex_account

    base = base or codex_home(env)
    root = base / "auth.json"
    if restart and _already_live(db, target_id, root):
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
            row.get("email"), restart=restart, changed=changed, base=base, env=env, codex_bin=codex_bin
        )
    except Exception as exc:  # the login is switched: report, do not fail
        logger.warning("Codex daemon check failed after a switch: %s", type(exc).__name__)
        state = UNVERIFIED
    # Values-free: an account id and a state word.
    logger.info("Codex daemon after the switch to account %s: %s", target_id, state)
    return result, state
