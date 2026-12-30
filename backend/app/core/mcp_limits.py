"""Bounded, process-local admission control for MCP HTTP."""

from collections import OrderedDict
from dataclasses import dataclass
from math import ceil
from threading import Lock
from time import monotonic


@dataclass
class _Bucket:
    tokens: float
    updated: float
    active: int = 0


class MCPAdmission:
    def __init__(
        self, *, per_minute: int, burst: int, concurrency: int, capacity: int = 2048
    ):
        if min(per_minute, burst, concurrency, capacity) <= 0:
            raise ValueError("MCP admission limits must be positive.")
        self.rate = per_minute / 60
        self.burst = burst
        self.concurrency = concurrency
        self.capacity = capacity
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = Lock()

    @property
    def retry_after_seconds(self) -> int:
        return max(1, ceil(1 / self.rate))

    def acquire(self, scope: str) -> bool:
        now = monotonic()
        with self._lock:
            bucket = self._buckets.get(scope)
            if bucket is None:
                if len(self._buckets) >= self.capacity:
                    stale = next(
                        (
                            key
                            for key, item in self._buckets.items()
                            if not item.active
                            and now - item.updated >= self.burst / self.rate
                        ),
                        None,
                    )
                    if stale is None:
                        return False
                    del self._buckets[stale]
                bucket = self._buckets[scope] = _Bucket(self.burst, now)
            bucket.tokens = min(
                self.burst, bucket.tokens + self.rate * (now - bucket.updated)
            )
            bucket.updated = now
            self._buckets.move_to_end(scope)
            if bucket.tokens < 1 or bucket.active >= self.concurrency:
                return False
            bucket.tokens -= 1
            bucket.active += 1
            return True

    def release(self, scope: str) -> None:
        with self._lock:
            self._buckets[scope].active -= 1
