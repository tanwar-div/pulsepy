import time
import asyncio


class TokenBucket:
    """Classic token-bucket: capacity tokens, refilled continuously at refill_rate/sec."""

    def __init__(self, capacity: int, refill_rate: float):
        self.capacity = capacity
        self.refill_rate = refill_rate
        self._tokens = float(capacity)
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, tokens: int = 1) -> bool:
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_refill
            self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_rate)
            self._last_refill = now
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    def snapshot(self):
        return {"tokens": round(self._tokens, 2), "capacity": self.capacity}


class RateLimiterRegistry:
    """Hands out an independent token bucket per client key (e.g. client IP)."""

    def __init__(self, capacity: int, refill_rate: float):
        self.capacity = capacity
        self.refill_rate = refill_rate
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = asyncio.Lock()

    async def _get_bucket(self, key: str) -> TokenBucket:
        async with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = TokenBucket(self.capacity, self.refill_rate)
                self._buckets[key] = bucket
            return bucket

    async def allow(self, key: str) -> bool:
        bucket = await self._get_bucket(key)
        return await bucket.acquire()

    def snapshot(self):
        return {key: b.snapshot() for key, b in self._buckets.items()}
