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
    """Real client IP behind Render's proxy.

    X-Forwarded-For is a client-controllable header, but the platform proxy
    appends the true peer address, so the LAST entry is the trustworthy one.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"
