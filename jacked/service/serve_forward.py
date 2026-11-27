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
event loop, and the CLI can take seconds. While the server is bound
(``jacked.service.bind.set_active_plan``), a watch thread checks once per
window, so an answer is never older than one window and one CLI run. A read
also starts a check when the answer is old, for a process with no bind plan
(``webux --reload``). Until the first check ends, the answer is unknown.

The three answers:

- ``forwarded``: a raw TCP forward goes to this port. Local actions are
  refused, and a WARNING line names the fix.
- ``not_forwarded``: no such forward.
- ``unknown``: no answer yet, or no CLI, an error exit, a time-out, or JSON
  that does not read. Local requests keep their old rule (a loopback address
  with no forwarding header is local), and an INFO line names the cause type.

After a check found a forward, a check with no answer does not change that
state: the forward stays until a check that reads says it is gone (fail
closed). One WARNING line says that the state is kept.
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
# The cause while no check has ended yet. It is not logged.
PENDING = "no check yet"
CLI_TIMEOUT_SECONDS = 3.0
SERVE_STATUS_ARGS = ["serve", "status", "--json"]


def _run_cli(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    from jacked.service.bind import run_tailscale

    return run_tailscale(args, timeout)


def _forwards(node, scope: str = "top", key: str | None = None) -> list[tuple[str, str | None, str, bool]]:
    """``(scope, serve port, target, TLS ends here)`` for every ``TCPForward`` in the tree.

    It walks the whole JSON tree, so a handler at any depth counts. The
    scope is ``top``, ``foreground`` (under ``Foreground``) or ``service``
    (under ``Services``). The serve port is the key under which the handler
    sits in its ``TCP`` map.

    >>> _forwards({"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}},
    ...            "Foreground": {"s": {"TCP": {"443": {"TCPForward": "x:9", "TerminateTLS": "h"}}}}})
    [('top', '8321', '127.0.0.1:8321', False), ('foreground', '443', 'x:9', True)]
    >>> _forwards({"Web": {"h:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8321"}}}}})
    []
    """
    found = []
    if isinstance(node, dict):
        target = node.get("TCPForward")
        if isinstance(target, str) and target:
            found.append((scope, key, target, bool(node.get("TerminateTLS"))))
        for child_key, value in node.items():
            child_scope = scope
            if scope == "top" and child_key == "Foreground":
                child_scope = "foreground"
            elif scope == "top" and child_key == "Services":
                child_scope = "service"
            found.extend(_forwards(value, child_scope, str(child_key)))
    elif isinstance(node, list):
        for value in node:
            found.extend(_forwards(value, scope, key))
    return found


def _local_target_port(target: str) -> int | None:
    """The port of a forward target that can reach a loopback listener, else None.

    A loopback address, an unspecified address (``0.0.0.0``, ``::``) and an
    empty host count: Go dials this machine for each, and the connection
    comes from loopback. A host NAME counts too, fail-closed, because a name
    can resolve to 127.0.0.1 (``localhost`` does). A ``unix:`` socket and any
    other address do not count: a connection to another address of this
    machine comes from that address, and request_is_local refuses it anyway.

    >>> [_local_target_port(t) for t in ("127.0.0.1:8321", "[::1]:8321", "localhost:8321", ":8321")]
    [8321, 8321, 8321, 8321]
    >>> [_local_target_port(t) for t in ("0.0.0.0:8321", "[::]:8321", "[::ffff:0.0.0.0]:8321", "[::ffff:127.0.0.1]:8321")]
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
    reaches_this_machine = [address]
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        reaches_this_machine.append(mapped)
    if any(a.is_loopback or a.is_unspecified for a in reaches_this_machine):
        return port
    return None


def forwarded_ports(config) -> dict[int, dict]:
    """The fix for each port that a raw TCP forward sends to a loopback listener.

    ``off`` holds the commands that turn off each background forward, sorted.
    A forward of a service names the service as ``<service>``. ``foreground``
    is True when a foreground ``tailscale serve`` session has such a forward:
    it ends when that command stops, and it has no off command.

    >>> forwarded_ports({"TCP": {"443": {"TCPForward": "localhost:8321", "TerminateTLS": "h"},
    ...                          "8321": {"TCPForward": "127.0.0.1:8321"}}})
    {8321: {'off': ('tailscale serve --tcp=8321 off', 'tailscale serve --tls-terminated-tcp=443 off'), 'foreground': False}}
    >>> forwarded_ports({"Services": {"svc:a": {"TCP": {"443": {"TCPForward": "[::1]:8321"}}}},
    ...                  "Foreground": {"s": {"TCP": {"9": {"TCPForward": "127.0.0.1:8321"}}}}})
    {8321: {'off': ('tailscale serve --service=<service> --tcp=443 off',), 'foreground': True}}
    """
    found: dict[int, dict] = {}
    for scope, serve_port, target, terminates_tls in _forwards(config):
        port = _local_target_port(target)
        if port is None:
            continue
        entry = found.setdefault(port, {"off": set(), "foreground": False})
        if scope == "foreground":
            entry["foreground"] = True
            continue
        flag = "--tls-terminated-tcp" if terminates_tls else "--tcp"
        where = serve_port if serve_port and serve_port.isdigit() else "<port>"
        service = "--service=<service> " if scope == "service" else ""
        entry["off"].add(f"tailscale serve {service}{flag}={where} off")
    return {
        port: {"off": tuple(sorted(entry["off"])), "foreground": entry["foreground"]}
        for port, entry in found.items()
    }


def read_serve_config(run: Callable | None = None) -> tuple[dict[int, dict] | None, str | None]:
    """``(the fix for each forwarded port, None)``, or ``(None, cause)``.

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

    ``run``, ``clock``, ``spawn`` and ``watch_spawn`` are for tests: a fake
    CLI, a fake monotonic clock, a spawn that runs a read-started check at
    once, and a spawn for the watch loop.
    """

    def __init__(
        self,
        run: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
        window: float = WINDOW_SECONDS,
        spawn: Callable[[Callable[[], None]], None] = _spawn_daemon,
        watch_spawn: Callable[[Callable[[], None]], None] = _spawn_daemon,
    ) -> None:
        self._run = run
        self._clock = clock
        self._window = window
        self._spawn = spawn
        self._watch_spawn = watch_spawn
        self._lock = threading.Lock()
        self._ports: dict[int, dict] | None = None
        self._cause: str | None = PENDING
        self._checked_at: float | None = None
        self._checking = False
        # True while a check with no answer keeps the last forward.
        self._keeping = False
        self._watch_stop: threading.Event | None = None
        self._logged: dict[int, str] = {}

    def refresh(self) -> None:
        """Run the CLI once and keep the answer. This call blocks.

        A check with no answer after one that found a forward keeps that
        forward (fail closed): only a check that reads can clear it.
        """
        try:
            ports, cause = read_serve_config(self._run)
        except Exception as exc:  # noqa: BLE001 - a check must never stay "running"
            ports, cause = None, type(exc).__name__
        with self._lock:
            keep = ports is None and bool(self._ports)
            start_keeping = keep and not self._keeping
            self._keeping = keep
            if keep:
                self._cause = cause
            else:
                self._ports, self._cause = ports, cause
            self._checked_at = self._clock()
            self._checking = False
        if start_keeping:
            logger.warning(
                "Could not re-read the tailscale serve config (%s); keeping the "
                "raw TCP forward state until a check reads the config again.",
                cause,
            )

    def _claim(self, *, only_when_old: bool) -> bool:
        """Mark a check as running, unless one runs (or the answer is new)."""
        with self._lock:
            if self._checking:
                return False
            if only_when_old and self._checked_at is not None:
                if self._clock() - self._checked_at < self._window:
                    return False
            self._checking = True
            return True

    def prime(self) -> None:
        """Start a check in the background when the answer is old or missing."""
        if self._claim(only_when_old=True):
            self._spawn(self.refresh)

    def watch(self) -> None:
        """Check now and then once per window, on a background thread, until :meth:`stop_watch`."""
        with self._lock:
            if self._watch_stop is not None:
                return
            stop = self._watch_stop = threading.Event()
        self._watch_spawn(lambda: self._watch_loop(stop))

    def stop_watch(self) -> None:
        with self._lock:
            stop, self._watch_stop = self._watch_stop, None
        if stop is not None:
            stop.set()

    def _watch_loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            if self._claim(only_when_old=False):
                self.refresh()
            if stop.wait(self._window):
                return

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

    def fix_for(self, port: int) -> dict:
        """The fix for the raw TCP forwards to ``port`` (last answer): see :func:`forwarded_ports`."""
        with self._lock:
            return (self._ports or {}).get(port, {"off": (), "foreground": False})

    def _fix_text(self, port: int) -> str:
        fix = self.fix_for(port)
        steps = []
        if fix["off"]:
            steps.append("run " + " and ".join(f"`{command}`" for command in fix["off"]))
        if fix["foreground"]:
            steps.append("stop the `tailscale serve` command that runs in the foreground")
        return ", and ".join(steps)

    def _log_change(self, port: int, state: str, cause: str | None) -> None:
        if state == UNKNOWN and cause == PENDING:
            # Nothing is known yet. The first check that ends is logged.
            return
        with self._lock:
            before = self._logged.get(port)
            if before == state:
                return
            self._logged[port] = state
        if state == FORWARDED:
            logger.warning(
                "tailscale serve forwards raw TCP to port %d. Tailnet devices then "
                "connect as 127.0.0.1, so jacked refuses local-only actions from "
                "every browser. Fix: %s, or use HTTP mode: `tailscale serve --bg %d`.",
                port,
                self._fix_text(port),
                port,
            )
        elif state == NOT_FORWARDED and before == FORWARDED:
            logger.warning(
                "The raw TCP forward of tailscale serve to port %d is gone. "
                "Local actions from this machine are allowed again.",
                port,
            )
        elif state == UNKNOWN:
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


def watch() -> None:
    """Keep the answer fresh while the server is bound. ``bind.set_active_plan`` calls it."""
    PROBE.watch()


def stop_watch() -> None:
    """Stop the watch thread. ``bind.set_active_plan(None)`` calls it."""
    PROBE.stop_watch()


def raw_tcp_forward_found() -> bool:
    """Whether a raw TCP forward of tailscale serve goes to this service's port."""
    return PROBE.state(service_port()) == FORWARDED


def raw_tcp_forward_fix() -> dict | None:
    """How to fix a raw TCP forward to this port, or None when none is found.

    ``off`` holds the commands that turn off each background forward.
    ``foreground`` says that a foreground ``tailscale serve`` command has
    one, which ends when that command stops. ``http_mode`` serves the
    dashboard in HTTP mode instead, which keeps remote access and adds the
    headers.
    """
    port = service_port()
    if PROBE.state(port) != FORWARDED:
        return None
    fix = PROBE.fix_for(port)
    return {
        "off": list(fix["off"]),
        "foreground": fix["foreground"],
        "http_mode": f"tailscale serve --bg {port}",
    }
