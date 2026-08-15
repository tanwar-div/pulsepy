import time
import asyncio
from collections import defaultdict, deque


class MetricsStore:
    """
    In-memory metrics store. Exposes both a Prometheus-style text format
    (for /metrics) and a JSON summary (for the WebSocket / dashboard).
    """

    def __init__(self, latency_window=200):
        self._lock = asyncio.Lock()
        self.requests_total = defaultdict(int)          # (backend, status_class) -> count
        self.requests_failed = defaultdict(int)          # backend -> count
        self.requests_rate_limited = 0
        self.requests_circuit_rejected = 0
        self.latencies = defaultdict(lambda: deque(maxlen=latency_window))
        self.start_time = time.time()

    async def record_request(self, backend: str, status_code: int, duration: float):
        async with self._lock:
            status_class = f"{status_code // 100}xx" if status_code else "err"
            self.requests_total[(backend, status_class)] += 1
            if status_code >= 500 or status_code == 0:
                self.requests_failed[backend] += 1
            self.latencies[backend].append(duration)

    async def record_rate_limited(self):
        async with self._lock:
            self.requests_rate_limited += 1

    async def record_circuit_rejected(self):
        async with self._lock:
            self.requests_circuit_rejected += 1

    def _avg_latency(self, backend):
        vals = self.latencies.get(backend)
        if not vals:
            return 0.0
        return sum(vals) / len(vals)

    async def prometheus_format(self, backends: list[str]) -> str:
        async with self._lock:
            lines = []
            lines.append("# HELP gateway_uptime_seconds Time since gateway start")
            lines.append("# TYPE gateway_uptime_seconds gauge")
            lines.append(f"gateway_uptime_seconds {time.time() - self.start_time:.2f}")

            lines.append("# HELP gateway_requests_total Total requests routed, by backend and status class")
            lines.append("# TYPE gateway_requests_total counter")
            for (backend, status_class), count in self.requests_total.items():
                lines.append(f'gateway_requests_total{{backend="{backend}",status="{status_class}"}} {count}')

            lines.append("# HELP gateway_requests_failed_total Failed (5xx/error) requests per backend")
            lines.append("# TYPE gateway_requests_failed_total counter")
            for backend in backends:
                lines.append(f'gateway_requests_failed_total{{backend="{backend}"}} {self.requests_failed.get(backend, 0)}')

            lines.append("# HELP gateway_request_latency_avg_seconds Rolling average latency per backend")
            lines.append("# TYPE gateway_request_latency_avg_seconds gauge")
            for backend in backends:
                lines.append(f'gateway_request_latency_avg_seconds{{backend="{backend}"}} {self._avg_latency(backend):.4f}')

            lines.append("# HELP gateway_requests_rate_limited_total Requests rejected by the rate limiter")
            lines.append("# TYPE gateway_requests_rate_limited_total counter")
            lines.append(f"gateway_requests_rate_limited_total {self.requests_rate_limited}")

            lines.append("# HELP gateway_requests_circuit_rejected_total Requests rejected by an open circuit breaker")
            lines.append("# TYPE gateway_requests_circuit_rejected_total counter")
            lines.append(f"gateway_requests_circuit_rejected_total {self.requests_circuit_rejected}")

            return "\n".join(lines) + "\n"

    async def json_summary(self, backends: list[str]) -> dict:
        async with self._lock:
            return {
                "uptime_seconds": round(time.time() - self.start_time, 2),
                "rate_limited_total": self.requests_rate_limited,
                "circuit_rejected_total": self.requests_circuit_rejected,
                "per_backend": {
                    b: {
                        "avg_latency_ms": round(self._avg_latency(b) * 1000, 2),
                        "failed_total": self.requests_failed.get(b, 0),
                    }
                    for b in backends
                },
            }
