"""Settings that every jacked uvicorn server shares.

Three places start a server: the tray service (``jacked/service/tray.py``),
the foreground ``jacked webux`` command, and its ``--reload`` dev mode
(``jacked/cli.py``). They spread ``SERVER_SETTINGS`` so that a setting cannot
drift between them; ``tests/unit/api/test_server_settings.py`` scans for any
server that does not.
"""

from __future__ import annotations

from types import MappingProxyType

# The only proxy that jacked trusts: `tailscale serve` in HTTP mode proxies
# from loopback and, when it has its serve context, writes the real tailnet
# source in X-Forwarded-For, so the scope check sees the tailnet address.
# Locality does NOT rest on this: jacked.api.remote_access.request_is_local
# refuses any request with a forwarding header, because serve always sets
# X-Forwarded-Host but not always X-Forwarded-For.
PROXY_TRUSTED_HOSTS = "127.0.0.1"

SERVER_SETTINGS = MappingProxyType(
    {
        # uvicorn runs no proxy-header step: the app runs it
        # (jacked.api.security.SocketPeerMiddleware, the outermost layer), so
        # the app keeps the socket peer that uvicorn's step would replace
        # (ruling R3-d of Task 7b fix round 3). False is explicit: uvicorn's
        # default is True, and a second step outside the app would rewrite
        # the peer before jacked keeps it. The trusted set stays pinned, never
        # inherited from FORWARDED_ALLOW_IPS, in case the step comes back.
        "proxy_headers": False,
        "forwarded_allow_ips": PROXY_TRUSTED_HOSTS,
        # The dashboard socket (/api/ws) runs on the websockets Sans-I/O
        # protocol. "auto" picks uvicorn's legacy implementation before 0.50,
        # and websockets deprecated that API in 14.0 and plans to remove it.
        # jacked's subclass adds a limit on the fragments of one message
        # (jacked/api/ws_protocol.py). uvicorn imports it when a server starts.
        "ws": "jacked.api.ws_protocol:BoundedFragmentsProtocol",
        # The dashboard client only reads from /api/ws; it never sends a
        # message. 64 KiB stops one client from holding uvicorn's default
        # 16 MiB per connection.
        "ws_max_size": 64 * 1024,
    }
)
