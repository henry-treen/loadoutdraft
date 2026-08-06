"""Small in-process sliding-window rate limiter.

Enough to stop one client hammering an endpoint; not a substitute for an edge
WAF. State is per-process, so it resets on deploy and would need replacing with
something shared if the app ever runs more than one instance.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, limit: int, window_seconds: int, max_tracked_keys: int = 20000):
        self.limit = limit
        self.window = window_seconds
        self.max_tracked_keys = max_tracked_keys
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _prune(self, now: float):
        """Drop keys whose whole window has expired, so the dict cannot grow
        without bound from one-off visitors."""
        empty = [key for key, hits in self._hits.items() if not hits or (now - hits[-1]) > self.window]
        for key in empty:
            self._hits.pop(key, None)

    def allow(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = deque()
                self._hits[key] = hits

            cutoff = now - self.window
            while hits and hits[0] < cutoff:
                hits.popleft()

            if len(hits) >= self.limit:
                return False

            hits.append(now)

            if len(self._hits) > self.max_tracked_keys:
                self._prune(now)
            return True

    def retry_after(self, key: str) -> int:
        """Seconds until the caller's oldest hit falls out of the window."""
        with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return 0
            return max(1, int(self.window - (time.time() - hits[0])) + 1)


def client_ip(request) -> str:
    """Best available identifier for the originating client.

    Render sits behind Cloudflare, so requests arrive with a proxy chain. An
    earlier version keyed on the LAST X-Forwarded-For entry, which is the
    nearest proxy — that address comes from a rotating edge pool, so every
    request got its own bucket and the limiter never engaged.

    Order of preference:
      1. CF-Connecting-IP  - set by Cloudflare itself, overwriting any client
         value, so it cannot be spoofed from outside.
      2. X-Forwarded-For, FIRST entry - the conventional "original client"
         position. Spoofable in principle, but the worst case is a caller
         throttling themselves under a fake key.
      3. request.client.host - direct peer (correct in local/dev runs).
    """
    for header in ("cf-connecting-ip", "true-client-ip"):
        value = request.headers.get(header)
        if value and value.strip():
            return value.strip()

    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[0]

    return request.client.host if request.client else "unknown"
