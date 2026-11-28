"""Read the ``tailscale serve`` config and find each raw TCP forward to this machine.

``jacked.service.serve_forward`` runs :func:`read_serve_config` in a
background thread. The source of the shape, in tailscale's repository:

- ``ipn/serve.go``, type ``ServeConfig``: ``TCP`` (port to
  ``TCPPortHandler``), ``Web``, ``Services`` (each with its own ``TCP``) and
  ``Foreground`` (one ``ServeConfig`` for each foreground session).
- ``ipn/serve.go``, type ``TCPPortHandler``: ``HTTPS`` or ``HTTP`` (HTTP
  mode), or ``TCPForward`` (a ``host:port`` or a ``unix:`` path), with
  ``TerminateTLS`` for ``--tls-terminated-tcp``.
- ``cmd/tailscale/cli/serve_legacy.go``, function ``runServeStatus``: with
  ``--json`` it prints the whole stored config, Foreground sessions too.
- ``client/local/serve.go``, function ``GetServeConfig``: with no config it
  gives an empty config, so the CLI prints ``{}``.
- ``client/local/local.go`` and ``cmd/tailscale/cli/diag.go``: the CLI says
  "failed to connect to local Tailscale ..." when tailscaled does not run.

The parser walks the whole JSON tree and reads every ``TCPForward`` value,
so a handler at any depth counts. It reads no ``Web`` proxy target: an
HTTP-mode proxy to the same port adds headers, so it is not a raw forward.

A host-name target counts as a forward to this machine, without a lookup:
tailscaled resolves the name itself, and split DNS or a name that changes its
answer can give tailscaled another address than jacked would see.

No CLI and no sign of tailscaled (``tailscale_cli.tailscaled_signs``) is a
good answer: nothing can relay. No CLI with a sign is no answer: the CLI
exists, but this process does not find it. "tailscaled is not running" is a
good answer only when no forward was seen: jacked cannot read the config
then, and a background forward (``--bg``) can come back when tailscaled
starts (ruling V1, ``serve_forward``). A time-out,
an error exit and JSON that does not read are no answer.

The check also reads the TUN mode (``jacked.service.tun_mode``). In
userspace-networking mode, tailscaled relays every port of this machine from
127.0.0.1, so the service port counts as forwarded (review V1 of PR-2). A
status answer that does not say the mode is no answer.
"""

from __future__ import annotations

import errno
import ipaddress
import json
import logging
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from jacked.service.tun_mode import read_userspace

logger = logging.getLogger(__name__)

CLI_TIMEOUT_SECONDS = 3.0
SERVE_STATUS_ARGS = ["serve", "status", "--json"]

# Why a good answer has no forward. Values-free.
NO_CLI = "no tailscale CLI"
NO_DAEMON = "tailscaled is not running"
# The cause of no answer: no CLI found, but a sign that Tailscale is here.
CLI_NOT_FOUND = "no tailscale CLI on the service PATH"

# The CLI text when tailscaled does not answer, lower case. A text that
# says tailscaled runs (a refused connection to a running daemon) is no answer.
_DAEMON_DOWN = "failed to connect to local tailscale"
_DAEMON_UP = ("appears to be running as", "permission denied", "access is denied", "failed to enumerate")


# The bind() errors that prove an address is not one of this machine, with
# the Windows codes (WSAEADDRNOTAVAIL, WSAEAFNOSUPPORT). Every other error
# fails closed (ruling F2 of Task 7b fix round 2).
_NOT_OWN_ERRNOS = frozenset({errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, 10049, 10047})
# (address, error name) -> (time of the last line, folded count, a good bind
# or a foreign answer came after the count): at most one bind error line per
# key per interval (rulings R4-g, R5-d and PR2-B). The address stays in memory
# only: each line is values-free.
_bind_warnings: dict[tuple[str, str], tuple[float, int, bool]] = {}
_bind_lock = threading.Lock()
_clock = time.monotonic


def _interval() -> float:
    from jacked.api.mutation_gate import DENIAL_LOG_INTERVAL_SECONDS

    return DENIAL_LOG_INTERVAL_SECONDS


def _log_folded(counts: list[tuple[int, str, bool]]) -> None:
    for count, name, ended in counts:
        end = "before a bind of that address worked" if ended else "since the last line"
        logger.warning("%d more bind tests failed (%s) %s.", count, name, end)


def flush_bind_warnings(*, every: bool = False) -> None:
    """Write the folded count of each key whose interval has passed, or of every key (``every``).

    The 30 s check loop of ``serve_forward`` calls this at each tick, and the
    app lifespan stop calls it with ``every``, so no folded count is lost
    (ruling PR2-B). A count line is the line of its key: the key starts a new
    interval at that time with count 0. A key with count 0 whose interval has
    passed is deleted.
    """
    counts = []
    with _bind_lock:
        now, interval = _clock(), _interval()
        for key, (at, count, ended) in list(_bind_warnings.items()):
            if count and (every or now - at >= interval):
                counts.append((count, key[1], ended))
                _bind_warnings[key] = (now, 0, ended)
            elif not count and now - at >= interval:
                del _bind_warnings[key]
    _log_folded(counts)


def flush_folded(*, every: bool = False) -> None:
    """Write the folded counts of the bind lines and of the DENIED lines of ``mutation_gate`` (review L8)."""
    from jacked.api.mutation_gate import flush_denial_throttle

    flush_bind_warnings(every=every)
    flush_denial_throttle(every=every)


def _end_bind_errors(address: str) -> None:
    """A good bind or a foreign answer for ``address`` ends its stretches of errors.

    The interval clock of each key stays, and a folded count waits for the
    next line that the interval allows (ruling PR2-B). A key of ``address``
    with count 0 whose interval has passed is deleted.
    """
    with _bind_lock:
        now, interval = _clock(), _interval()
        for key, (at, count, _) in list(_bind_warnings.items()):
            if key[0] != address:
                continue
            if count:
                _bind_warnings[key] = (at, count, True)
            elif now - at >= interval:
                del _bind_warnings[key]


def _warn_bind_error(address: str, name: str) -> None:
    """One values-free WARNING per address and error name per interval, with the folded count.

    The line names "an address": the same test reads a client address
    (``is_this_machine``) and the target of a raw TCP forward in the serve
    config (``_reaches_this_machine``), and both count as this machine (review L5).
    The interval is ``mutation_gate.DENIAL_LOG_INTERVAL_SECONDS``, the fold of
    the denial lines, counted from the last line of the key. An error inside
    that interval is folded. Each key is independent: an error of one key
    never writes a line of another key (ruling PR2-B).
    """
    with _bind_lock:
        now = _clock()
        key = (address, name)
        at, folded, _ = _bind_warnings.get(key, (None, 0, False))
        if at is not None and now - at < _interval():
            _bind_warnings[key] = (at, folded + 1, False)
            return
        _bind_warnings[key] = (now, 0, False)
    logger.warning(
        "Could not test whether an address is on this machine (%s). jacked counts it as this machine.%s",
        name,
        f" ({folded} more since the last line)" if folded else "",
    )


def _address(ip: str):
    """The IP address in ``ip`` (an IPv4-mapped one as IPv4, a zone kept), else None."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def _family(address) -> int:
    return socket.AF_INET6 if address.version == 6 else socket.AF_INET


def can_bind(ip: str) -> bool:
    """Whether a socket can bind to ``ip``, so that it is an address of this machine.

    Only EADDRNOTAVAIL and EAFNOSUPPORT prove that the address is foreign.
    Any other error (EMFILE, ENFILE, EADDRINUSE, ...) counts as this machine
    (fail closed), with one values-free WARNING for each address and error
    name per interval (:func:`_warn_bind_error`). A bind of that address that
    works, or a foreign answer for it, ends its stretch, and the next line of
    the key says so (rulings R3-e, R4-g and PR2-B). An
    IPv4-mapped IPv6 address is tested as its IPv4 form. Anything that is not
    an IP address is not.
    """
    address = _address(ip)
    if address is None:
        return False
    try:
        with socket.socket(_family(address), socket.SOCK_STREAM) as sock:
            sock.bind((str(address), 0))
    except OSError as exc:
        if exc.errno in _NOT_OWN_ERRNOS:
            _end_bind_errors(str(address))
            return False
        _warn_bind_error(str(address), errno.errorcode.get(exc.errno or 0, type(exc).__name__))
        return True
    _end_bind_errors(str(address))
    return True


def _nonlocal_bind(version: int) -> bool:
    """Whether Linux lets a socket bind any address (``net.ipv4.ip_nonlocal_bind``)."""
    if not sys.platform.startswith("linux"):
        return False
    family = "ipv4" if version == 4 else "ipv6"
    try:
        return Path(f"/proc/sys/net/{family}/ip_nonlocal_bind").read_text().strip() == "1"
    except OSError:
        return False


def is_own_address(ip: str) -> bool:
    """Whether ``ip`` is an address of this machine.

    The bind test (:func:`can_bind`) decides. With ``ip_nonlocal_bind`` on
    (Linux: keepalived and HAProxy hosts), a bind works for any address.
    Then a UDP socket connects to ``ip`` (this sends no packet): an address
    of this machine is its own source address. That test can only change a
    "this machine" answer to "not this machine". An error in it keeps the
    bind answer.
    """
    if not can_bind(ip):
        return False
    address = _address(ip)
    if not _nonlocal_bind(address.version):
        return True
    try:
        with socket.socket(_family(address), socket.SOCK_DGRAM) as sock:
            sock.connect((str(address), 9))
            source = sock.getsockname()[0]
    except OSError:
        return True
    return _address(str(source).split("%", 1)[0]) == _address(str(address).split("%", 1)[0])


@dataclass(frozen=True)
class LocalAddresses:
    """Where this dashboard listens (the bind plan).

    ``any_address`` is True when the plan listens on ``0.0.0.0``: then every
    address of this machine (``is_local``, else :func:`is_own_address`)
    reaches the dashboard. ``port`` is the service port: a target with a
    named port counts on it.
    """

    addresses: frozenset[str] = frozenset()
    any_address: bool = False
    is_local: Callable[[str], bool] | None = None
    port: int | None = None


@dataclass(frozen=True)
class ServeAnswer:
    """What one check found.

    ``ports``: the fix of each port that a raw TCP forward reaches (see
    :func:`forwarded_ports`). ``note``: why no config was read
    (:data:`NO_CLI`, :data:`NO_DAEMON`), else None. ``userspace``: tailscaled
    runs in userspace-networking mode, so it relays every port of this
    machine from 127.0.0.1 (``jacked.service.tun_mode``). The fix of the
    service port then has ``"userspace": True``.
    """

    ports: dict[int, dict] = field(default_factory=dict)
    note: str | None = None
    userspace: bool = False


def _forwards(node, scope: str = "top", key: str | None = None) -> list[tuple[str, str | None, str, bool]]:
    """``(scope, serve port, target, TLS ends here)`` for every ``TCPForward`` in the tree.

    The scope is ``top``, ``foreground`` (under ``Foreground``) or ``service``
    (under ``Services``). The serve port is the key of the handler in its
    ``TCP`` map.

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


def _split(target: str) -> tuple[str, str] | None:
    """``(host, port text)`` of a ``host:port`` target, else None (a ``unix:`` path, no port)."""
    if target.startswith("unix:"):
        return None
    host, sep, port_text = target.rpartition(":")
    if not sep or not port_text:
        return None
    return host.strip("[]"), port_text


def _plain(address) -> str:
    return str(address).split("%", 1)[0]


def _reaches_this_machine(address, local: LocalAddresses) -> bool:
    """Whether a connection to ``address`` reaches a listener of this dashboard.

    Loopback and unspecified addresses (``0.0.0.0``, ``::``) dial this
    machine. A bind-plan address is this dashboard. With a plan on
    ``0.0.0.0``, any address of this machine is. Both sides of the plan test
    drop the IPv6 zone (ruling R3-g). The address test gets the address with
    its zone.
    """
    forms = [address]
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        forms.append(mapped)
    if any(form.is_loopback or form.is_unspecified for form in forms):
        return True
    plan = {_plain(text) for text in local.addresses}
    if any(_plain(form) in plan for form in forms):
        return True
    return local.any_address and (local.is_local or is_own_address)(str(address))


def target_reach(target: str, local: LocalAddresses = LocalAddresses()) -> tuple[int, bool] | None:
    """``(port, by name)`` when ``target`` reaches this machine, else None.

    An empty host dials this machine. A host name (anything that is not an
    IP literal, such as ``localhost``, ``127.1`` or ``2130706433``) counts,
    with no lookup, and ``by name`` is True. An IP literal counts when it
    reaches a listener of this dashboard (:func:`_reaches_this_machine`). A
    port that is not a number (a service name such as ``http-alt``, which
    Go resolves) counts on the service port (``local.port``), with no lookup.

    >>> [target_reach(t) for t in ("127.0.0.1:8321", "[::1]:8321", ":8321", "0.0.0.0:8321")]
    [(8321, False), (8321, False), (8321, False), (8321, False)]
    >>> [target_reach(t) for t in ("localhost:8321", "127.1:8321", "db.example:8321")]
    [(8321, True), (8321, True), (8321, True)]
    >>> [target_reach(t) for t in ("unix:/run/x.sock", "100.64.0.9:8321", "127.0.0.1", "h:port")]
    [None, None, None, None]
    >>> target_reach("h:port", LocalAddresses(port=8321)), target_reach("127.0.0.1:http-alt", LocalAddresses(port=8321))
    ((8321, True), (8321, False))
    >>> target_reach("100.64.12.7:8321", LocalAddresses(frozenset({"127.0.0.1", "100.64.12.7"})))
    (8321, False)
    """
    split = _split(target)
    if split is None:
        return None
    host, port_text = split
    port = int(port_text) if port_text.isascii() and port_text.isdigit() else local.port
    if port is None:
        return None
    if not host:
        return port, False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return port, True
    return (port, False) if _reaches_this_machine(address, local) else None


def forwarded_ports(config, local: LocalAddresses = LocalAddresses()) -> dict[int, dict]:
    """The fix of each port that a raw TCP forward reaches.

    ``off`` holds the commands that turn off each background forward, sorted.
    A forward of a service names the service as ``<service>``. ``foreground``
    is True when a foreground ``tailscale serve`` session has such a forward:
    it ends when that command stops, and it has no off command. ``by_name``
    is True when a forward names a host instead of an address.

    >>> forwarded_ports({"TCP": {"443": {"TCPForward": "localhost:8321", "TerminateTLS": "h"},
    ...                          "8321": {"TCPForward": "127.0.0.1:8321"}}})
    {8321: {'off': ('tailscale serve --tcp=8321 off', 'tailscale serve --tls-terminated-tcp=443 off'), 'foreground': False, 'by_name': True}}
    >>> forwarded_ports({"Services": {"svc:a": {"TCP": {"443": {"TCPForward": "[::1]:8321"}}}},
    ...                  "Foreground": {"s": {"TCP": {"9": {"TCPForward": "127.0.0.1:8321"}}}}})
    {8321: {'off': ('tailscale serve --service=<service> --tcp=443 off',), 'foreground': True, 'by_name': False}}
    """
    found: dict[int, dict] = {}
    for scope, serve_port, target, terminates_tls in _forwards(config):
        reach = target_reach(target, local)
        if reach is None:
            continue
        port, by_name = reach
        entry = found.setdefault(port, {"off": set(), "foreground": False, "by_name": False})
        entry["by_name"] = entry["by_name"] or by_name
        if scope == "foreground":
            entry["foreground"] = True
            continue
        flag = "--tls-terminated-tcp" if terminates_tls else "--tcp"
        where = serve_port if serve_port and serve_port.isdigit() else "<port>"
        service = "--service=<service> " if scope == "service" else ""
        entry["off"].add(f"tailscale serve {service}{flag}={where} off")
    return {
        port: {"off": tuple(sorted(entry["off"])), "foreground": entry["foreground"], "by_name": entry["by_name"]}
        for port, entry in found.items()
    }


def _daemon_not_running(stderr: str | None) -> bool:
    """Whether the CLI says that tailscaled does not run. The text is never kept."""
    text = (stderr or "").lower()
    return _DAEMON_DOWN in text and not any(sign in text for sign in _DAEMON_UP)


def read_serve_config(
    run: Callable, local: LocalAddresses = LocalAddresses(), *, seen_signs: list | None = None
) -> tuple[ServeAnswer | None, str | None]:
    """``(answer, None)``, or ``(None, cause)`` when the check has no answer.

    The cause is values-free: an exception type name, the exit code, or
    "not a JSON object". The CLI's own text is not kept, because it can hold
    host names. When no CLI is found, the signs of Tailscale that decided the
    answer go into ``seen_signs`` (ruling R4-h), so the log and the card name
    those signs and no later scan.
    """
    try:
        result = run(SERVE_STATUS_ARGS, CLI_TIMEOUT_SECONDS)
    except FileNotFoundError:
        from jacked.service import tailscale_cli

        signs = tailscale_cli.tailscaled_signs()
        if seen_signs is not None:
            seen_signs.extend(signs)
        if signs:
            return None, CLI_NOT_FOUND
        return ServeAnswer(note=NO_CLI), None
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__
    if result.returncode != 0:
        if _daemon_not_running(result.stderr):
            return ServeAnswer(note=NO_DAEMON), None
        return None, f"exit {result.returncode}"
    try:
        config = json.loads(result.stdout or "")
    except ValueError as exc:
        return None, type(exc).__name__
    if config is None:
        config = {}
    if not isinstance(config, dict):
        return None, "not a JSON object"
    ports = forwarded_ports(config, local)
    # Userspace-networking mode relays every port from 127.0.0.1 (review V1, tun_mode).
    userspace, cause = read_userspace(run, CLI_TIMEOUT_SECONDS)
    if cause is not None:
        return None, cause
    if userspace and local.port is not None:
        ports[local.port] = {**ports.get(local.port, {"off": (), "foreground": False, "by_name": False}), "userspace": True}
    return ServeAnswer(ports, userspace=bool(userspace)), None
