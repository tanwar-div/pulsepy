import itertools
import asyncio


class LoadBalancer:
    """
    Distributes traffic across healthy backends.

    strategy="round_robin"       -> cycles through backends in order, skipping unhealthy ones
    strategy="least_connections" -> picks the healthy backend with the fewest in-flight requests
    """

    def __init__(self, backend_names: list[str], strategy: str = "round_robin"):
        self.backend_names = backend_names
        self.strategy = strategy
        self._rr_cycle = itertools.cycle(backend_names)
        self._in_flight = {name: 0 for name in backend_names}
        self._lock = asyncio.Lock()

    async def pick(self, healthy: set[str]):
        if not healthy:
            return None

        if self.strategy == "least_connections":
            async with self._lock:
                candidates = [b for b in self.backend_names if b in healthy]
                return min(candidates, key=lambda b: self._in_flight[b])

        # round robin, skipping unhealthy backends
        for _ in range(len(self.backend_names)):
            candidate = next(self._rr_cycle)
            if candidate in healthy:
                return candidate
        return None

    async def mark_start(self, name: str):
        async with self._lock:
            self._in_flight[name] += 1

    async def mark_end(self, name: str):
        async with self._lock:
            self._in_flight[name] = max(0, self._in_flight[name] - 1)

    def snapshot(self):
        return dict(self._in_flight)
