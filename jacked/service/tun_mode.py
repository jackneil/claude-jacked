"""Whether tailscaled runs in userspace-networking mode (review V1 of PR-2).

In that mode tailscaled has no TUN device. Its netstack accepts each tailnet
connection to a Tailscale address of this machine and dials 127.0.0.1 on the
same port itself (tailscale ``wgengine/netstack/netstack.go``, function
``acceptTCP``: ``dialIP = ipv4Loopback`` for a Tailscale IP, with
``ProcessLocalIPs`` set only for ``--tun=userspace-networking`` in
``cmd/tailscaled/netstack.go``). So every tailnet device reaches a
loopback-bound dashboard from 127.0.0.1, with no forwarding header and no
serve config. It is a raw TCP forward of every port.

``tailscale status --json`` gives the mode as ``TUN``
(``ipn/ipnstate/ipnstate.go``: "If false, it's running in userspace mode"),
set from ``!b.sys.IsNetstack()`` in ``ipn/ipnlocal/local.go``. The mode is set
when tailscaled starts, whatever the backend state. Tailscale 1.36 and later
report it (commit 61dfbc0a, 2023-01-13). The official container image
defaults to userspace (``TS_USERSPACE``), and Synology tries a TUN device
first and falls back to userspace.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable

# --peers=false: the answer holds this node only (cmd/tailscale/cli/status.go).
STATUS_ARGS = ["status", "--json", "--peers=false"]
# The cause of a status answer with no TUN mode. Values-free.
NO_TUN_FIELD = "no TUN mode in the status"
# The first labels of this node's names in the last status that held them:
# its MagicDNS name (Self.DNSName) and its host name (Self.HostName). The Host
# guard accepts them (``jacked.api.security.own_host_names``, review V2). Kept
# in memory only, never logged.
_self_names: frozenset[str] = frozenset()


def self_names() -> frozenset[str]:
    """The first labels of this node's MagicDNS name and host name, from the last status read."""
    return _self_names


def _keep_self_names(status: dict) -> None:
    global _self_names
    node = status.get("Self")
    if not isinstance(node, dict):
        return
    labels = {
        value.strip(".").split(".", 1)[0].lower()
        for value in (node.get("DNSName"), node.get("HostName"))
        if isinstance(value, str) and value.strip(".")
    }
    if labels:
        _self_names = frozenset(labels)


def read_userspace(run: Callable, timeout: float) -> tuple[bool | None, str | None]:
    """``(True, None)`` in userspace-networking mode, ``(False, None)`` with a TUN device, else ``(None, cause)``.

    ``run(args, timeout)`` runs the tailscale CLI. The cause is values-free
    (an exception type name, the exit code, "not a JSON object" or
    :data:`NO_TUN_FIELD`): the CLI text can hold host names, so jacked never
    keeps it, apart from the first labels of this node's own names
    (:func:`self_names`). An answer that does not say the mode is no answer
    (fail closed).

    >>> import subprocess, json
    >>> def cli(text, code=0):
    ...     return lambda args, timeout: subprocess.CompletedProcess(args, code, text, "")
    >>> read_userspace(cli(json.dumps({"TUN": False, "BackendState": "Running"})), 3)
    (True, None)
    >>> read_userspace(cli(json.dumps({"TUN": True})), 3)
    (False, None)
    >>> read_userspace(cli("{}"), 3), read_userspace(cli("[]"), 3), read_userspace(cli("", 1), 3)
    ((None, 'no TUN mode in the status'), (None, 'not a JSON object'), (None, 'exit 1'))
    """
    try:
        result = run(STATUS_ARGS, timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__
    if result.returncode != 0:
        return None, f"exit {result.returncode}"
    try:
        status = json.loads(result.stdout or "")
    except ValueError as exc:
        return None, type(exc).__name__
    if not isinstance(status, dict):
        return None, "not a JSON object"
    _keep_self_names(status)
    tun = status.get("TUN")
    if not isinstance(tun, bool):
        return None, NO_TUN_FIELD
    return not tun, None
