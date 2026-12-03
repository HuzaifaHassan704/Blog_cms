"""A tiny in-memory sliding-window rate limiter.

It lives in process memory, so with several workers each one counts separately.
That is fine for a single-server blog; use Redis (or a reverse proxy) if you scale out.
"""

import time
from collections import deque
from threading import Lock

from app.config import get_settings


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = Lock()

    def _recent(self, key: str, window: float, now: float) -> deque[float]:
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - window:
            hits.popleft()
        if not hits:
            self._hits.pop(key, None)
            return deque()
        return hits

    def count(self, key: str, window: float) -> int:
        with self._lock:
            return len(self._recent(key, window, time.monotonic()))

    def hit(self, key: str, window: float) -> None:
        with self._lock:
            now = time.monotonic()
            self._recent(key, window, now)
            self._hits.setdefault(key, deque()).append(now)
            if len(self._hits) > 20000:  # keep memory bounded under attack
                for stale in list(self._hits)[:10000]:
                    self._hits.pop(stale, None)

    def blocked(self, key: str, limit: int, window: float) -> bool:
        return self.count(key, window) >= limit

    def allow(self, key: str, limit: int, window: float) -> bool:
        """Count one attempt; return False when the limit is already used up."""
        if not get_settings().rate_limit_enabled:
            return True
        if self.blocked(key, limit, window):
            return False
        self.hit(key, window)
        return True

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()
