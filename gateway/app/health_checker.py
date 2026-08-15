import asyncio
import time
import httpx


class HealthChecker:
    """
    Concurrently pings every backend's /health endpoint on a fixed interval
    using asyncio.gather, so N backends are checked in parallel rather than
    serially. Publishes results via an optional async on_update callback
    (used to push live updates over the WebSocket status stream).
    """

    def __init__(self, backends, interval=5.0, timeout=2.0, on_update=None):
        self.backends = backends  # list[BackendConfig]
        self.interval = interval
        self.timeout = timeout
        self.on_update = on_update
        self._healthy: dict[str, bool] = {b.name: True for b in backends}
        self._last_checked: dict[str, float] = {}
        self._task = None

    @property
    def healthy_set(self) -> set[str]:
        return {name for name, ok in self._healthy.items() if ok}

    def snapshot(self):
        return {
            name: {"healthy": ok, "last_checked": self._last_checked.get(name)}
            for name, ok in self._healthy.items()
        }

    async def _check_one(self, client: httpx.AsyncClient, backend):
        try:
            resp = await client.get(f"{backend.url}/health", timeout=self.timeout)
            ok = resp.status_code == 200
        except Exception:
            ok = False
        self._healthy[backend.name] = ok
        self._last_checked[backend.name] = time.time()
        return backend.name, ok

    async def check_all(self):
        async with httpx.AsyncClient() as client:
            results = await asyncio.gather(
                *[self._check_one(client, b) for b in self.backends]
            )
        if self.on_update:
            await self.on_update(dict(results))

    async def start(self):
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run_loop(self):
        while True:
            await asyncio.sleep(self.interval)
            await self.check_all()
