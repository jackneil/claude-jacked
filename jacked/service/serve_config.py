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

No CLI installed is a good answer: nothing can relay. "tailscaled is not
running" is a good answer only when no forward was seen: tailscaled keeps its
serve config, so a seen forward comes back when it starts
(``serve_forward``). A time-out, an error exit and JSON that does not read
are no answer.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field

CLI_TIMEOUT_SECONDS = 3.0
SERVE_STATUS_ARGS = ["serve", "status", "--json"]

# Why a good answer has no forward. Values-free.
NO_CLI = "no tailscale CLI"
NO_DAEMON = "tailscaled is not running"

# The CLI text when tailscaled does not answer, lower case. A text that
# says tailscaled runs (a refused connection to a running daemon) is no answer.
_DAEMON_DOWN = "failed to connect to local tailscale"
_DAEMON_UP = ("appears to be running as", "permission denied", "access is denied", "failed to enumerate")


def can_bind(ip: str) -> bool:
    """Whether ``ip`` is an address of this machine: a socket can bind to it.

    An IPv4-mapped IPv6 address is tested as its IPv4 form. Anything that is
    not an IP address is not.
    """
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    address = mapped or address
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.bind((str(address), 0))
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class LocalAddresses:
    """The addresses that this dashboard listens on (the bind plan).

    ``any_address`` is True when the plan listens on ``0.0.0.0``: then every
    address of this machine (``is_local``) reaches the dashboard.
    """

    addresses: frozenset[str] = frozenset()
    any_address: bool = False
    is_local: Callable[[str], bool] = can_bind


@dataclass(frozen=True)
class ServeAnswer:
    """What one check found.

    ``ports``: the fix of each port that a raw TCP forward reaches (see
    :func:`forwarded_ports`). ``note``: why no config was read
    (:data:`NO_CLI`, :data:`NO_DAEMON`), else None.
    """

    ports: dict[int, dict] = field(default_factory=dict)
    note: str | None = None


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


def _split(target: str) -> tuple[str, int] | None:
    """``(host, port)`` of a ``host:port`` target, else None (a ``unix:`` path, no port)."""
    if target.startswith("unix:"):
        return None
    host, sep, port_text = target.rpartition(":")
    if not sep:
        return None
    try:
        return host.strip("[]"), int(port_text)
    except ValueError:
        return None


def _reaches_this_machine(ip_text: str, local: LocalAddresses) -> bool:
    """Whether a connection to ``ip_text`` reaches a listener of this dashboard.

    Loopback and unspecified addresses (``0.0.0.0``, ``::``) dial this
    machine. A bind-plan address is this dashboard. With a plan on
    ``0.0.0.0``, any address of this machine is.
    """
    address = ipaddress.ip_address(ip_text)
    forms = [address]
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        forms.append(mapped)
    if any(form.is_loopback or form.is_unspecified for form in forms):
        return True
    if any(str(form) in local.addresses for form in forms):
        return True
    return local.any_address and local.is_local(str(address))


def target_reach(target: str, local: LocalAddresses = LocalAddresses()) -> tuple[int, bool] | None:
    """``(port, by name)`` when ``target`` reaches this machine, else None.

    An empty host dials this machine. A host name (anything that is not an
    IP literal, such as ``localhost``, ``127.1`` or ``2130706433``) counts,
    with no lookup, and ``by name`` is True. An IP literal counts when it
    reaches a listener of this dashboard (:func:`_reaches_this_machine`).

    >>> [target_reach(t) for t in ("127.0.0.1:8321", "[::1]:8321", ":8321", "0.0.0.0:8321")]
    [(8321, False), (8321, False), (8321, False), (8321, False)]
    >>> [target_reach(t) for t in ("localhost:8321", "127.1:8321", "db.example:8321")]
    [(8321, True), (8321, True), (8321, True)]
    >>> [target_reach(t) for t in ("unix:/run/x.sock", "100.64.0.9:8321", "127.0.0.1", "h:port")]
    [None, None, None, None]
    >>> target_reach("100.64.12.7:8321", LocalAddresses(frozenset({"127.0.0.1", "100.64.12.7"})))
    (8321, False)
    """
    split = _split(target)
    if split is None:
        return None
    host, port = split
    if not host:
        return port, False
    try:
        address = str(ipaddress.ip_address(host.split("%", 1)[0]))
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


def read_serve_config(run: Callable, local: LocalAddresses = LocalAddresses()) -> tuple[ServeAnswer | None, str | None]:
    """``(answer, None)``, or ``(None, cause)`` when the check has no answer.

    The cause is values-free: an exception type name, the exit code, or
    "not a JSON object". The CLI's own text is not kept, because it can hold
    host names.
    """
    try:
        result = run(SERVE_STATUS_ARGS, CLI_TIMEOUT_SECONDS)
    except FileNotFoundError:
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
    return ServeAnswer(forwarded_ports(config, local)), None
