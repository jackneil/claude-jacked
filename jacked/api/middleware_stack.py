"""The middleware of the dashboard app, in one place and in one order.

:func:`install` adds each layer. Starlette runs the layer that it got last
first, so this list goes from the inside out:

1. CORS, with :data:`cors_origins`. The app lifespan refreshes that list in
   place (``jacked.api.main``), so CORS and the request-time origin checks
   use the same allowlist.
2. Host validation: the DNS-rebinding guard and the cross-site write guard
   (``jacked.api.security.HostValidationMiddleware``).
3. With the web folder only: no browser cache for ``/js/`` and ``/css/``, and
   the security headers of each HTML page (CSP and framing).
4. Outermost: ``jacked.api.security.SocketPeerMiddleware``. It keeps the
   socket peer, then runs the proxy-header step (``jacked.api.serving``).
   No layer may come outside it, because each layer after it must see the
   client after the proxy-header step (ruling R3-d of Task 7b fix round 3).
"""

from __future__ import annotations

import os

from fastapi.middleware.cors import CORSMiddleware

from jacked.api.security import HostValidationMiddleware, SocketPeerMiddleware, build_allowed_origins

# The CORS allowlist. CORSMiddleware keeps a reference to this list, so the
# app lifespan refreshes it in place (test_cors_middleware_honors_in_place_refresh).
cors_origins = build_allowed_origins(
    os.environ.get("JACKED_HOST", "127.0.0.1"),
    int(os.environ.get("JACKED_PORT", "8321")),
)

# The pages use inline <script> blocks, inline on* handlers and injected
# <style> (SweetAlert2) and style attributes, so script-src and style-src keep
# 'unsafe-inline'; nothing needs eval. The policy still stops any script,
# style, image, frame or connection from another origin, <base> hijacks and
# plugins (tests/unit/test_web_vendor_scripts.py keeps the pages honest).
_DOCUMENT_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'"
)
# The update progress page is framed by the local file the tray writes
# (update_bootstrap.html), an ancestor frame-ancestors cannot name. It only
# reads status, so it keeps the CSP without the framing ban.
_FRAMEABLE_PAGES = frozenset({"/update.html"})


async def no_cache_static(request, call_next):
    """No browser cache for static assets: a reinstall then needs no hard refresh."""
    response = await call_next(request)
    path = request.url.path
    if path.startswith(("/js/", "/css/")):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


async def document_security_headers(request, call_next):
    """Every HTML page the dashboard serves runs only same-origin code and
    cannot be framed by another site (clickjacking: a framing page could
    trick clicks onto account, OAuth or remote-access controls)."""
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/html"):
        framed = request.url.path in _FRAMEABLE_PAGES
        response.headers["Content-Security-Policy"] = (
            _DOCUMENT_CSP if framed else _DOCUMENT_CSP + "; frame-ancestors 'none'"
        )
        if not framed:
            response.headers["X-Frame-Options"] = "DENY"
    return response


def install(app, *, web: bool) -> None:
    """Add every middleware layer to ``app``, in the order of this module's docstring.

    ``web`` says that the web folder exists, so the app serves HTML pages.
    """
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Covers HTTP and WebSocket handshakes (DNS-rebinding guard).
    app.add_middleware(HostValidationMiddleware)
    if web:
        app.middleware("http")(no_cache_static)
        app.middleware("http")(document_security_headers)
    # Last, so it is the outermost layer.
    app.add_middleware(SocketPeerMiddleware)
