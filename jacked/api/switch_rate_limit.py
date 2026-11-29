"""A per-client rolling-window cap on credential switches (moved from ``remote_access``).

``jacked.api.remote_access`` re-exports :class:`SwitchRateLimiter`.
"""

import threading
import time
from collections import deque


class SwitchRateLimiter:
    """Per-client-host rolling-window cap on credential switches.

    Only requests that are not local are metered (the route decides that); someone at
    the machine is not a threat model. An in-scope remote peer is, though:
    every accepted switch drives a Keychain write plus settings writes on the
    host, and a fresh action id per attempt defeats the idempotency replay, so
    without a cap a single tailnet peer can thrash the live credential store.

    Deliberately in-memory and per-process: this bounds abuse from a reachable
    peer, it is not an auth boundary (the scope gate is), and a restart
    clearing it is fine. ``clock`` is injectable so the window is testable
    without sleeping.

    >>> clock = iter([0.0, 1.0, 2.0, 3.0])
    >>> limiter = SwitchRateLimiter(limit=2, window=60.0, clock=lambda: next(clock))
    >>> limiter.check('100.64.0.9')[0], limiter.check('100.64.0.9')[0]
    (True, True)
    >>> allowed, retry_after = limiter.check('100.64.0.9')
    >>> allowed, round(retry_after)
    (False, 58)
    >>> limiter.check('100.64.0.10')[0]
    True
    """

    def __init__(self, limit: int = 6, window: float = 60.0, clock=time.monotonic):
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def check(self, host: str) -> tuple[bool, float]:
        """Record an attempt by ``host``; return ``(allowed, retry_after)``.

        ``retry_after`` is ``0.0`` when allowed, else whole seconds (at least
        1) until the oldest hit in the window expires. A blocked attempt does
        NOT extend the window: the caller is rate limited, not punished.
        """
        now = self._clock()
        cutoff = now - self.window
        with self._lock:
            # Drop hosts whose whole window has expired so a peer rotating
            # source addresses cannot grow this map without bound.
            for stale in [
                h
                for h, hits in self._hits.items()
                if not hits or hits[-1] <= cutoff
            ]:
                del self._hits[stale]

            hits = self._hits.setdefault(host, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return False, max(1.0, round(hits[0] + self.window - now, 3))
            hits.append(now)
            return True, 0.0
