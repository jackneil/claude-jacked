"""Find a raw TCP forward of ``tailscale serve`` to the dashboard port.

``tailscale serve`` has two modes. HTTP mode (``tailscale serve --bg 8321``)
proxies each request and adds forwarding headers, so
``jacked.api.remote_access.request_is_local`` sees that the client is behind
a proxy. TCP mode (``--tcp`` or ``--tls-terminated-tcp``) relays raw TCP with
no header. Then every tailnet device connects from 127.0.0.1 with no
forwarding header, and it looks like a browser on this machine. While such a
forward to the dashboard port exists, ``request_is_local`` says no.

The source of the shape, in tailscale's repository:

- ``ipn/serve.go``, type ``ServeConfig``: ``TCP`` (port to
  ``TCPPortHandler``), ``Web``, ``Services`` (each with its own ``TCP``) and
  ``Foreground`` (one ``ServeConfig`` for each foreground session).
- ``ipn/serve.go``, type ``TCPPortHandler``: ``HTTPS`` or ``HTTP`` (HTTP
  mode), or ``TCPForward`` (a ``host:port`` or a ``unix:`` path), with
  ``TerminateTLS`` for ``--tls-terminated-tcp``.
- ``cmd/tailscale/cli/serve_legacy.go``, function ``runServeStatus``: with
  ``--json`` it prints the whole config.
- ``client/local/serve.go``, function ``GetServeConfig``: with no config it
  gives an empty config, so the CLI prints ``{}``.

The parser walks the whole JSON tree and reads every ``TCPForward`` value, so
a handler nested at any level counts. It reads no ``Web`` proxy target: an
HTTP-mode proxy to the same port adds headers and is not a raw forward.

The answer is cached for :data:`WINDOW_SECONDS`, and the CLI runs in a
background thread, never in the caller. ``request_is_local`` runs on the
event loop, and the CLI can take seconds. A read gives the last answer and
starts a new check when the answer is old. ``jacked.service.bind`` starts
the first check when the server publishes its bind plan.

The three answers:

- ``forwarded``: a raw TCP forward goes to this port. Local actions are
  refused, and a WARNING line names the fix.
- ``not_forwarded``: no such forward.
- ``unknown``: no answer yet, or no CLI, an error exit, a time-out, or JSON
  that does not read. Local requests keep their old rule (a loopback address
  with no forwarding header is local), and an INFO line names the cause type.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import subprocess
import threading
import time
from typing import Callable

logger = logging.getLogger(__name__)

FORWARDED = "forwarded"
NOT_FORWARDED = "not_forwarded"
UNKNOWN = "unknown"

WINDOW_SECONDS = 30.0
CLI_TIMEOUT_SECONDS = 3.0
SERVE_STATUS_ARGS = ["serve", "status", "--json"]


def _run_cli(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    from jacked.service.bind import run_tailscale

    return run_tailscale(args, timeout)


def _forwards(node, key: str | None = None) -> list[tuple[str | None, str, bool]]:
    """``(serve port, target, TLS ends here)`` for every ``TCPForward`` in the tree.

    It walks the whole JSON tree, so a handler at any depth counts (the top
    level, ``Foreground`` sessions, ``Services``). The serve port is the key
    under which the handler sits in its ``TCP`` map.

    >>> _forwards({"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}},
    ...            "Foreground": {"s": {"TCP": {"443": {"TCPForward": "x:9", "TerminateTLS": "h"}}}}})
    [('8321', '127.0.0.1:8321', False), ('443', 'x:9', True)]
    >>> _forwards({"Web": {"h:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8321"}}}}})
    []
    """
    found = []
    if isinstance(node, dict):
        target = node.get("TCPForward")
        if isinstance(target, str) and target:
            found.append((key, target, bool(node.get("TerminateTLS"))))
        for child_key, value in node.items():
            found.extend(_forwards(value, str(child_key)))
    elif isinstance(node, list):
        for value in node:
            found.extend(_forwards(value, key))
    return found


def _local_target_port(target: str) -> int | None:
    """The port of a forward target that can reach a loopback listener, else None.

    A loopback address and an empty host (Go dials the local system) count.
    A host NAME counts too, fail-closed, because a name can resolve to
    127.0.0.1 (``localhost`` does). A ``unix:`` socket and any other address
    do not count: a connection from them does not come from loopback.

    >>> [_local_target_port(t) for t in ("127.0.0.1:8321", "[::1]:8321", "localhost:8321", ":8321")]
    [8321, 8321, 8321, 8321]
    >>> [_local_target_port(t) for t in ("unix:/run/x.sock", "100.64.0.9:8321", "127.0.0.1", "h:port")]
    [None, None, None, None]
    """
    if target.startswith("unix:"):
        return None
    host, sep, port_text = target.rpartition(":")
    if not sep:
        return None
    try:
        port = int(port_text)
    except ValueError:
        return None
    host = host.strip("[]")
    if not host:
        return port
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return port
    mapped = getattr(address, "ipv4_mapped", None)
    return port if address.is_loopback or (mapped and mapped.is_loopback) else None


def forwarded_ports(config) -> dict[int, tuple[str, ...]]:
    """For each port that a raw TCP forward sends to a loopback listener, the
    commands that turn those forwards off, sorted.

    >>> forwarded_ports({"TCP": {"443": {"TCPForward": "localhost:8321", "TerminateTLS": "h"},
    ...                          "8321": {"TCPForward": "127.0.0.1:8321"}}})
    {8321: ('tailscale serve --tcp=8321 off', 'tailscale serve --tls-terminated-tcp=443 off')}
    """
    found: dict[int, set[str]] = {}
    for serve_port, target, terminates_tls in _forwards(config):
        port = _local_target_port(target)
        if port is None:
            continue
        flag = "--tls-terminated-tcp" if terminates_tls else "--tcp"
        where = serve_port if serve_port and serve_port.isdigit() else "<port>"
        found.setdefault(port, set()).add(f"tailscale serve {flag}={where} off")
    return {port: tuple(sorted(commands)) for port, commands in found.items()}


def read_serve_config(
    run: Callable | None = None,
) -> tuple[dict[int, tuple[str, ...]] | None, str | None]:
    """``(forwarded ports and their off commands, None)``, or ``(None, cause)``.

    The cause is values-free: an exception type name or the exit code. The
    CLI's own text is not kept, because it can hold host names.
    """
    run = run or _run_cli
    try:
        result = run(SERVE_STATUS_ARGS, CLI_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__
    if result.returncode != 0:
        return None, f"exit {result.returncode}"
    try:
        config = json.loads(result.stdout or "")
    except ValueError as exc:
        return None, type(exc).__name__
    if config is None:
        config = {}
    if not isinstance(config, dict):
        return None, "not a JSON object"
    return forwarded_ports(config), None


def _spawn_daemon(function: Callable[[], None]) -> None:
    threading.Thread(target=function, name="jacked-serve-forward", daemon=True).start()


class ServeForwardProbe:
    """The cached answer of :func:`read_serve_config`, refreshed off the caller.

    ``run``, ``clock`` and ``spawn`` are for tests: a fake CLI, a fake
    monotonic clock, and a spawn that runs the check at once.
    """

    def __init__(
        self,
        run: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
        window: float = WINDOW_SECONDS,
        spawn: Callable[[Callable[[], None]], None] = _spawn_daemon,
    ) -> None:
        self._run = run
        self._clock = clock
        self._window = window
        self._spawn = spawn
        self._lock = threading.Lock()
        self._ports: dict[int, tuple[str, ...]] | None = None
        self._cause: str | None = "no check yet"
        self._checked_at: float | None = None
        self._checking = False
        self._logged: dict[int, str] = {}

    def refresh(self) -> None:
        """Run the CLI once and keep the answer. This call blocks."""
        try:
            ports, cause = read_serve_config(self._run)
        except Exception as exc:  # noqa: BLE001 - a check must never stay "running"
            ports, cause = None, type(exc).__name__
        with self._lock:
            self._ports, self._cause = ports, cause
            self._checked_at = self._clock()
            self._checking = False

    def prime(self) -> None:
        """Start a check in the background when the answer is old or missing."""
        with self._lock:
            old = self._checked_at is None or self._clock() - self._checked_at >= self._window
            start = old and not self._checking
            if start:
                self._checking = True
        if start:
            self._spawn(self.refresh)

    def state(self, port: int) -> str:
        """:data:`FORWARDED`, :data:`NOT_FORWARDED` or :data:`UNKNOWN` for ``port``.

        It never waits for the CLI: it gives the last answer and starts a new
        check when that answer is old.
        """
        self.prime()
        with self._lock:
            ports, cause = self._ports, self._cause
        if ports is None:
            state = UNKNOWN
        else:
            state = FORWARDED if port in ports else NOT_FORWARDED
        self._log_change(port, state, cause)
        return state

    def off_commands(self, port: int) -> tuple[str, ...]:
        """The commands that turn off each raw TCP forward to ``port`` (last answer)."""
        with self._lock:
            return (self._ports or {}).get(port, ())

    def _log_change(self, port: int, state: str, cause: str | None) -> None:
        with self._lock:
            before = self._logged.get(port)
            if before == state:
                return
            self._logged[port] = state
        if state == FORWARDED:
            logger.warning(
                "tailscale serve forwards raw TCP to port %d. Tailnet devices then "
                "connect as 127.0.0.1, so jacked refuses local-only actions from "
                "every browser. Fix: run %s, or use HTTP mode: `tailscale serve --bg %d`.",
                port,
                " and ".join(f"`{command}`" for command in self.off_commands(port)),
                port,
            )
        elif state == NOT_FORWARDED and before == FORWARDED:
            logger.warning(
                "The raw TCP forward of tailscale serve to port %d is gone. "
                "Local actions from this machine are allowed again.",
                port,
            )
        elif state == UNKNOWN and cause != "no check yet":
            logger.info(
                "Could not read the tailscale serve config (%s). jacked cannot see "
                "a raw TCP forward to port %d, and keeps its usual local rule.",
                cause,
                port,
            )


PROBE = ServeForwardProbe()


def service_port() -> int:
    """The port that this service listens on: the bound plan, else JACKED_PORT."""
    from jacked.service.bind import get_active_plan

    plan = get_active_plan()
    if plan is not None:
        return plan.port
    try:
        return int(os.environ.get("JACKED_PORT", "8321"))
    except ValueError:
        return 8321


def prime() -> None:
    """Start the first check in the background. ``bind.set_active_plan`` calls it."""
    PROBE.prime()


def raw_tcp_forward_found() -> bool:
    """Whether a raw TCP forward of tailscale serve goes to this service's port."""
    return PROBE.state(service_port()) == FORWARDED


def raw_tcp_forward_fix() -> dict | None:
    """The commands that fix a raw TCP forward to this port, or None when none is found.

    ``off`` turns each forward off. ``http_mode`` serves the dashboard in
    HTTP mode instead, which keeps remote access and adds the headers.
    """
    port = service_port()
    if PROBE.state(port) != FORWARDED:
        return None
    return {"off": list(PROBE.off_commands(port)), "http_mode": f"tailscale serve --bg {port}"}
