# SPDX-License-Identifier: Apache-2.0
"""Bounded in-memory sliding-window rate limiter preventing unbounded key growth."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque


class BoundedRateLimiter:
    """Thread-safe per-key sliding-window rate limiter with LRU eviction."""

    def __init__(
        self,
        *,
        max_requests: int = 60,
        window_seconds: float = 60.0,
        max_clients: int = 4096,
    ) -> None:
        """Validate window parameters and initialize the bounded LRU bucket table."""
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        if max_clients < 1:
            raise ValueError("max_clients must be >= 1")
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._max_clients = max_clients
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: str, *, now: float | None = None) -> tuple[bool, float]:
        """Check and record one request for key. Returns (allowed, retry_after_seconds)."""
        current = time.monotonic() if now is None else now
        cutoff = current - self._window_seconds

        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= self._max_clients:
                    self._buckets.popitem(last=False)
                bucket = deque()
                self._buckets[key] = bucket
            else:
                self._buckets.move_to_end(key)

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self._max_requests:
                retry_after = max(0.0, (bucket[0] + self._window_seconds) - current)
                return False, retry_after

            bucket.append(current)
            return True, 0.0

    def reset(self) -> None:
        """Clear all tracked client buckets."""
        with self._lock:
            self._buckets.clear()
