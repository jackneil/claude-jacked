"""Who may mutate credentials over the network.

The dashboard has no login, so "which client is talking to us?" is the only
authentication the credential-switching routes get. This module holds that
decision and nothing else: pure functions over a client address plus the
persisted remote-access setting, with no DB handle inside the policy itself
and no I/O. :func:`request_is_local` is the one function that reads a
connection, and it is the only answer to "is this client on the host?".
Every authorization site calls it with the connection, never with a host
string.

The policy, in one sentence: a local request may always switch accounts, and
a remote client may switch accounts exactly when remote access is turned on
AND its address falls inside the scope that was turned on. That makes the Settings
toggle the single, visible switch that grants credential control, which is
what both remote-access confirmation dialogs already promise ("anyone on your
tailnet ... will have full control, including switching accounts").

Everything fails closed: an address that will not parse, a missing client, an
absent DB, or a scope string nobody recognizes all land on local-only.
"""

import ipaddress
import logging
from collections.abc import Callable

from jacked.api.switch_rate_limit import SwitchRateLimiter  # noqa: F401 - re-exported
from jacked.hosted import is_hosted
from jacked.service.bind import TAILSCALE_CGNAT

logger = logging.getLogger(__name__)

# Tailscale's IPv6 half. A tailnet node gets both a CGNAT v4 address and an
# address inside this ULA prefix. The tailscale-scope bind is IPv4-only today
# (resolve_bind binds the detected 100.x address), so no live client arrives
# from this prefix; the branch is defensive, for a future v6 bind or a v6
# forwarded address, and costs nothing. It must never be read as a range we
# actively serve.
TAILSCALE_ULA = ipaddress.ip_network("fd7a:115c:a1e0::/48")

# A request with one of these headers came through a proxy. Its client is
# behind the proxy, so the request is never local (see request_is_local).
# tailscale serve sets X-Forwarded-Host on every proxied request,
# X-Forwarded-Proto over TLS, and X-Forwarded-For only with its serve context:
# tailscale's ipn/ipnlocal/serve.go, function addProxyForwardedHeaders. So
# X-Forwarded-For alone is not enough to see the proxy. The other names are
# what common proxies set (review L2 of PR-2): Via (RFC 9110, tinyproxy,
# Squid), X-Real-IP (an nginx proxy_set_header, Traefik), the X-Forwarded-*
# set of Apache mod_proxy and Traefik, the client-address headers of
# Cloudflare (and cloudflared), Akamai and Fastly, Envoy's external address,
# and CDN-Loop (RFC 8586). A browser sends none of them. A proxy that sets no
# header at all cannot be seen by this rule (README, the remote access section).
FORWARDING_HEADERS = (
    "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded",
    "via", "x-real-ip", "x-forwarded-server", "x-forwarded-port", "x-forwarded-prefix",
    "x-forwarded-ssl", "x-forwarded-scheme", "x-forwarded-uri", "x-original-forwarded-for",
    "x-client-ip", "x-cluster-client-ip", "true-client-ip", "cf-connecting-ip",
    "fastly-client-ip", "x-envoy-external-address", "cdn-loop",
)

# The two scope values the settings UI can persist. Anything else (a corrupted
# row, a hand-edited DB, an older build) is read as the narrow one.
DEFAULT_SCOPE = "tailscale"
VALID_SCOPES = ("tailscale", "all")

# Machine-readable reasons a mutation was refused. Published on
# GET /api/auth/active-credential and used to pick the 403 copy, because the
# three denials have different fixes: flip a toggle, widen a scope, or turn
# off a raw TCP forward of tailscale serve.
REASON_REMOTE_ACCESS_OFF = "remote_access_off"
REASON_OUTSIDE_SCOPE = "outside_scope"
REASON_RAW_TCP_FORWARD = "raw_tcp_forward"
# A request from a loopback client that came through a proxy, or by a Host
# name that is not loopback (review L12): the fix is a direct connection on the
# host, never a toggle or a wider scope.
REASON_NOT_DIRECT = "not_direct"

# The copy of a raw_tcp_forward denial, for every action: the fix is the same.
# It names both relays that jacked counts (a --tcp forward of tailscale serve,
# and userspace-networking mode, review V1). It claims only a forward that
# jacked counts, so it is true in each state (a
# read, tailscaled down, a store that did not read). Its first step is the card,
# because the steps differ by state: with no CLI found, turning off the forward
# does not lift the lock (ruling R4-e). HTTP mode is a second step: it does not
# lift the lock. No em-dash: the text is user-facing.
_RAW_TCP_FORWARD_LEAD = (
    "jacked counts a raw TCP forward to this dashboard (tailscale serve in TCP mode, "
    "or tailscaled in userspace-networking mode), so it cannot tell where this change "
    "comes from and refuses it. "
)
RAW_TCP_FORWARD_MESSAGE = _RAW_TCP_FORWARD_LEAD + (
    "Settings > Advanced shows the steps that remove the "
    "lock in this state. Then, to keep remote access, use HTTP mode."
)
# The fix where another app hosts the dashboard (jacked.hosted) and shows no
# Settings page. It is true in each state: the lock clears when a check reads
# the serve config and finds neither relay. No HTTP mode: a hosted dashboard has
# no remote access. account-switch-hint.js has the same words.
RAW_TCP_FORWARD_HOSTED_FIX = (
    "To remove the lock, turn off each TCP forward of tailscale serve to the port of this "
    "dashboard, and run tailscaled without userspace-networking mode. Tailscale must be running, "
    "and jacked must be able to run its tailscale command, so that jacked can see the change."
)


# The one copy of a remote_access_off and an outside_scope denial there: a hosted
# dashboard has no remote access to turn on. account-switch-hint.js has the same words.
HOSTED_REMOTE_MESSAGE = "Make this change in the app on the computer that runs jacked."


def raw_tcp_forward_message() -> str:
    """The copy of a raw_tcp_forward denial for this dashboard."""
    return _RAW_TCP_FORWARD_LEAD + RAW_TCP_FORWARD_HOSTED_FIX if is_hosted() else RAW_TCP_FORWARD_MESSAGE


# The copy of a not_direct denial, for every action. ``{port}`` is the service
# port. A tailnet viewer behind a proxy that does not forward its address reads
# it too, so it names both cases. No em-dash: the text is user-facing.
NOT_DIRECT_MESSAGE = (
    "This request came through a proxy, or by a name that is not a loopback address, "
    "so jacked cannot tell where it comes from and counts it as remote. To make this "
    "change on the host, open http://localhost:{port} with no proxy between."
)


def read_enabled_scope(db) -> tuple[bool, str]:
    """Read ``(enabled, scope)`` from the settings DB.

    Uses the bare-string convention (``'true'``/``'false'``) the rest of the
    settings table uses; absent keys, an unrecognized scope, or no DB at all
    mean off plus the narrow default. Shared by the remote-access GET/PUT
    response body, the restart broadcast payload, and the credential-mutation
    gate, so all three read the setting the same way.

    >>> read_enabled_scope(None)
    (False, 'tailscale')
    >>> class _DB:
    ...     def __init__(self, **kv):
    ...         self._kv = kv
    ...     def get_settings(self, keys):
    ...         return {key: self._kv.get(key) for key in keys}
    >>> read_enabled_scope(_DB())
    (False, 'tailscale')
    >>> read_enabled_scope(_DB(remote_access_enabled='true', remote_access_scope='all'))
    (True, 'all')
    >>> read_enabled_scope(_DB(remote_access_enabled='true', remote_access_scope='lan'))
    (True, 'tailscale')
    >>> read_enabled_scope(_DB(remote_access_enabled='yes'))
    (False, 'tailscale')

    A settings DB that cannot be read denies rather than raises:

    >>> class _BrokenDB:
    ...     def get_settings(self, keys):
    ...         raise RuntimeError('database is locked')
    >>> read_enabled_scope(_BrokenDB())
    (False, 'tailscale')
    """
    if db is None:
        return False, DEFAULT_SCOPE
    try:
        # One snapshot: the flag and its scope are one policy. Two reads
        # could straddle a save and pair the new flag with the old scope.
        values = db.get_settings(["remote_access_enabled", "remote_access_scope"])
        enabled = values["remote_access_enabled"] == "true"
        stored_scope = values["remote_access_scope"]
    except Exception as exc:  # locked/corrupt sqlite, unreadable path ...
        # Fail closed, and do NOT propagate: this read now runs on /use,
        # /credential-operations/* and the polled /active-credential, so a
        # raising DB would turn a locked settings file into a 500 storm.
        # Only the exception type and message are logged; no setting values,
        # no tokens.
        logger.warning(
            "Could not read remote-access settings (%s: %s); "
            "treating remote credential mutation as off.",
            type(exc).__name__,
            exc,
        )
        return False, DEFAULT_SCOPE
    scope = stored_scope if stored_scope in VALID_SCOPES else DEFAULT_SCOPE
    return enabled, scope


def client_in_scope(host: str | None, scope: str) -> bool:
    """Whether ``host`` is inside the network ``scope`` remote access was
    enabled for.

    ``'all'`` means every address, because that scope binds every interface.
    Any other scope (including the documented ``'tailscale'``) means the
    tailnet only: IPv4 in 100.64.0.0/10 or IPv6 in ``fd7a:115c:a1e0::/48``.
    Unknown scopes collapse to tailnet-only to match ``read_enabled_scope``'s
    own fallback, so a corrupted settings row narrows access instead of
    widening it.

    A host that is not a parsable IP literal is never in scope.
    ``request.client.host`` is a socket peer address, or a forwarded token
    substituted by a trusted loopback proxy (the proxy-header step of
    ``security.SocketPeerMiddleware``, with ``serving.PROXY_TRUSTED_HOSTS``),
    so a name here means an exotic proxy or a stub, and guessing is not a
    thing a credential gate should do.

    >>> client_in_scope('100.64.47.72', 'tailscale')
    True
    >>> client_in_scope('192.168.42.5', 'tailscale')
    False
    >>> client_in_scope('192.168.42.5', 'all')
    True
    >>> client_in_scope('fd7a:115c:a1e0::1', 'tailscale')
    True
    >>> client_in_scope('2001:db8::1', 'tailscale')
    False
    >>> client_in_scope('gpu-box', 'all')
    False
    >>> client_in_scope(None, 'all')
    False
    """
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host.strip().lower())
    except (ValueError, TypeError):
        return False
    if scope == "all":
        return True
    return address in TAILSCALE_CGNAT or address in TAILSCALE_ULA


def is_loopback_address(host: str | None) -> bool:
    """Whether ``host`` is a loopback IP address, written as an address.

    ``host`` is ``request.client.host`` after uvicorn's proxy step. A name
    is never loopback here, not even ``localhost``. A socket peer is always
    an address, so a name can only come from an ``X-Forwarded-For`` header.
    uvicorn copies the forwarded value of a trusted loopback peer into the
    client address with no check, so any proxy on loopback can make it a
    name. A name does not prove where the client is. A forwarded loopback
    ADDRESS is no proof either, and this function cannot see that it was
    forwarded. Do not call it for an authorization decision: call
    :func:`request_is_local`, which also refuses a forwarded request.

    >>> is_loopback_address('127.0.0.1')
    True
    >>> is_loopback_address('::1')
    True
    >>> is_loopback_address('::ffff:127.0.0.1')
    True
    >>> is_loopback_address('localhost')
    False
    >>> is_loopback_address('testclient')
    False
    >>> is_loopback_address('100.101.102.103')
    False
    >>> is_loopback_address(None)
    False
    """
    try:
        address = ipaddress.ip_address((host or "").strip())
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return address.is_loopback or bool(mapped and mapped.is_loopback)


# The values-free causes that why_not_local gives. An audit line uses them.
ADDRESS_NOT_LOCAL = "not loopback"
HOST_NAME_NOT_LOCAL = "host not loopback"
RAW_TCP_FORWARD = "raw tcp forward from tailscale serve"


def _raw_tcp_forward_found() -> bool:
    from jacked.service.serve_forward import raw_tcp_forward_found

    return raw_tcp_forward_found()


def why_not_local(conn, *, raw_tcp_forward: Callable[[], bool] | None = None) -> str | None:
    """None when the request on ``conn`` came direct from this machine, else why not.

    ``conn`` is a Starlette ``HTTPConnection`` (a ``Request`` or a
    ``WebSocket``), after uvicorn's proxy step. The request is local only
    when all three are true:

    - It carries none of the forwarding headers of :data:`FORWARDING_HEADERS`
      (``X-Forwarded-For``, ``X-Forwarded-Host``, ``Forwarded``, ``Via``, ...).
      A request with one came through a proxy, and its client is behind the
      proxy. uvicorn copies the value that a loopback proxy forwards into
      ``conn.client`` with no check, so that value does not prove where the
      client is, even when it is a loopback address. ``tailscale serve``
      sets ``X-Forwarded-Host`` on every proxied request but
      ``X-Forwarded-For`` only when it has its serve context (tailscale's
      ``ipn/ipnlocal/serve.go``, function ``addProxyForwardedHeaders``).
      Without ``X-Forwarded-For``, uvicorn leaves the 127.0.0.1 peer as the
      client, so only the other headers show the proxy. The cause is
      ``forwarded: <header names>``.
    - ``conn.client.host`` is a loopback IP address (:func:`is_loopback_address`).
      A name, such as ``localhost`` or Starlette's ``testclient``, is never
      local. The cause is :data:`ADDRESS_NOT_LOCAL`.
    - The ``Host`` header names this machine by loopback only
      (``security.host_is_loopback``). A page that a rebinding attack
      served keeps its own name (``evil.local``) in the Host header, also
      when its requests reach jacked from loopback (review V2). The cause
      is :data:`HOST_NAME_NOT_LOCAL`.
    - No raw TCP forward of ``tailscale serve`` goes to this service's port
      (``jacked.service.serve_forward``). Such a forward relays raw TCP with
      no header, so every tailnet device connects from 127.0.0.1. The cause
      is :data:`RAW_TCP_FORWARD`. When the serve config cannot be read, this
      check does not refuse. ``raw_tcp_forward`` replaces the check (tests).

    A caller on the host connects direct, by a loopback name, and sends no
    forwarding header.

    >>> from types import SimpleNamespace as Conn
    >>> def conn(peer, **headers):
    ...     return Conn(client=Conn(host=peer) if peer else None, headers={'host': '127.0.0.1:8321', **headers})
    >>> none_found, found = (lambda: False), (lambda: True)
    >>> why_not_local(conn('127.0.0.1'), raw_tcp_forward=none_found) is None
    True
    >>> why_not_local(conn('127.0.0.1', **{'x-forwarded-host': 'studio.example.ts.net'}))
    'forwarded: x-forwarded-host'
    >>> why_not_local(conn('localhost')), why_not_local(conn(None))
    ('not loopback', 'not loopback')
    >>> why_not_local(conn('127.0.0.1', host='evil.local:8321'), raw_tcp_forward=none_found)
    'host not loopback'
    >>> why_not_local(conn('127.0.0.1'), raw_tcp_forward=found)
    'raw tcp forward from tailscale serve'
    """
    from jacked.api.security import host_is_loopback

    names = forwarding_header_names(conn)
    if names:
        return f"forwarded: {', '.join(names)}"
    client = conn.client
    if not is_loopback_address(client.host if client else None):
        return ADDRESS_NOT_LOCAL
    if not host_is_loopback(conn.headers.get("host")):
        return HOST_NAME_NOT_LOCAL
    if (raw_tcp_forward or _raw_tcp_forward_found)():
        return RAW_TCP_FORWARD
    return None


def request_is_local(conn, *, raw_tcp_forward: Callable[[], bool] | None = None) -> bool:
    """Whether the request on ``conn`` came direct from this machine.

    The one rule for every authorization site: see :func:`why_not_local`.

    >>> from types import SimpleNamespace as Conn
    >>> def conn(host, **headers):
    ...     return Conn(client=Conn(host=host) if host else None, headers={'host': 'localhost', **headers})
    >>> none_found = lambda: False
    >>> request_is_local(conn('127.0.0.1'), raw_tcp_forward=none_found)
    True
    >>> request_is_local(conn('::1'), raw_tcp_forward=none_found)
    True
    >>> request_is_local(conn('127.0.0.1', **{'x-forwarded-for': '127.0.0.1'}))
    False
    >>> request_is_local(conn('127.0.0.1', forwarded='for=127.0.0.1'))
    False
    >>> request_is_local(conn('127.0.0.1', **{'x-forwarded-host': 'studio.example.ts.net'}))
    False
    >>> request_is_local(conn('localhost')), request_is_local(conn('testclient'))
    (False, False)
    >>> request_is_local(conn('100.64.47.72')), request_is_local(conn(None))
    (False, False)
    >>> request_is_local(conn('127.0.0.1'), raw_tcp_forward=lambda: True)
    False
    """
    return why_not_local(conn, raw_tcp_forward=raw_tcp_forward) is None


def forwarding_header_names(conn) -> list[str]:
    """The names of the forwarding headers on ``conn``, never their values.

    An audit line uses them to say why a request is not local.

    >>> from types import SimpleNamespace as Conn
    >>> forwarding_header_names(Conn(headers={'forwarded': 'for=x', 'accept': '*'}))
    ['forwarded']
    >>> forwarding_header_names(Conn(headers={}))
    []
    """
    return [name for name in FORWARDING_HEADERS if name in conn.headers]


def came_through_this_machine(conn, is_this_machine: Callable[[str], bool]) -> bool:
    """Whether the request on ``conn`` came in through this machine.

    True when it carries a forwarding header (uvicorn then replaced the
    socket peer with a value that the relayed client chose), when its client
    is a loopback address, or when ``is_this_machine(client)`` is True
    (``serve_forward.is_this_machine``: tailscaled dials a raw TCP forward
    from an address of this machine). While a raw TCP forward exists, such a
    request gets no remote authorization from its address.

    >>> from types import SimpleNamespace as Conn
    >>> def conn(host, **headers):
    ...     return Conn(client=Conn(host=host) if host else None, headers=headers)
    >>> own = {'100.64.12.7'}.__contains__
    >>> came_through_this_machine(conn('127.0.0.1'), own)
    True
    >>> came_through_this_machine(conn('100.64.0.9', **{'x-forwarded-for': '100.64.0.9'}), own)
    True
    >>> came_through_this_machine(conn('100.64.12.7'), own)
    True
    >>> came_through_this_machine(conn('100.64.0.9'), own), came_through_this_machine(conn(None), own)
    (False, False)
    """
    if forwarding_header_names(conn):
        return True
    client = conn.client
    host = client.host if client else None
    if is_loopback_address(host):
        return True
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return is_this_machine(str(mapped or address))


def credential_mutation_decision(
    local: bool, host: str | None, enabled: bool, scope: str
) -> tuple[bool, str | None]:
    """``(allowed, reason)`` for a credential mutation by a client at ``host``.

    ``local`` is :func:`request_is_local` for the request. ``enabled`` and
    ``scope`` are the persisted remote-access setting (see
    :func:`read_enabled_scope`). A local request is always allowed, since
    that is someone sitting at the machine. Everyone else needs remote
    access turned on *and* an address inside the enabled scope. ``host``
    decides the scope only, never locality: a remote request whose host is
    a loopback address or a name is outside every scope but ``'all'``.

    ``reason`` is ``None`` when allowed, otherwise the machine-readable
    ``'remote_access_off'`` (the feature is off entirely) or
    ``'outside_scope'`` (it is on, but not for this address). The dashboard
    turns those two into different sentences, because the fix differs: one is
    a toggle, the other is a scope.

    >>> credential_mutation_decision(True, '127.0.0.1', False, 'tailscale')
    (True, None)
    >>> credential_mutation_decision(False, '127.0.0.1', False, 'tailscale')
    (False, 'remote_access_off')
    >>> credential_mutation_decision(False, 'localhost', True, 'tailscale')
    (False, 'outside_scope')
    >>> credential_mutation_decision(False, '100.64.47.72', False, 'tailscale')
    (False, 'remote_access_off')
    >>> credential_mutation_decision(False, '100.64.47.72', True, 'tailscale')
    (True, None)
    >>> credential_mutation_decision(False, '192.168.42.5', True, 'tailscale')
    (False, 'outside_scope')
    >>> credential_mutation_decision(False, '192.168.42.5', True, 'all')
    (True, None)
    >>> credential_mutation_decision(False, None, True, 'all')
    (False, 'outside_scope')
    """
    if local:
        return True, None
    if not enabled:
        return False, REASON_REMOTE_ACCESS_OFF
    if client_in_scope(host, scope):
        return True, None
    return False, REASON_OUTSIDE_SCOPE


def credential_mutation_allowed(
    local: bool, host: str | None, enabled: bool, scope: str
) -> bool:
    """Boolean half of :func:`credential_mutation_decision`.

    >>> credential_mutation_allowed(True, '127.0.0.1', False, 'tailscale')
    True
    >>> credential_mutation_allowed(False, '127.0.0.1', False, 'tailscale')
    False
    >>> credential_mutation_allowed(False, '100.64.47.72', True, 'tailscale')
    True
    >>> credential_mutation_allowed(False, '192.168.42.5', True, 'tailscale')
    False
    >>> credential_mutation_allowed(False, '192.168.42.5', True, 'all')
    True
    >>> credential_mutation_allowed(False, None, True, 'all')
    False
    """
    return credential_mutation_decision(local, host, enabled, scope)[0]
