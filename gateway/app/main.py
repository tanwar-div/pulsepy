import asyncio
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse, JSONResponse, FileResponse

from .config import settings
from .load_balancer import LoadBalancer
from .health_checker import HealthChecker
from .circuit_breaker import CircuitBreaker
from .rate_limiter import RateLimiterRegistry
from .metrics import MetricsStore
from .ws_manager import WSManager
from .proxy import proxy_request

# Paths that bypass the proxy + rate limiter entirely (gateway's own control plane)
INTERNAL_PATHS = {"/metrics", "/status", "/health", "/dashboard"}


class GatewayState:
    """Simple namespace holding all shared gateway components."""
    pass


state = GatewayState()
state.settings = settings
state.backend_map = {b.name: b for b in settings.backends}

state.circuit_breakers = {
    b.name: CircuitBreaker(
        b.name,
        failure_threshold=settings.circuit_breaker_failure_threshold,
        recovery_timeout=settings.circuit_breaker_recovery_timeout,
        half_open_max_calls=settings.circuit_breaker_half_open_max_calls,
    )
    for b in settings.backends
}

state.load_balancer = LoadBalancer([b.name for b in settings.backends], strategy="round_robin")
state.rate_limiter = RateLimiterRegistry(settings.rate_limit_capacity, settings.rate_limit_refill_rate)
state.metrics = MetricsStore()
state.ws_manager = WSManager()


async def on_health_update(results: dict):
    await state.ws_manager.broadcast({
        "type": "health",
        "results": results,
        "timestamp": time.time(),
    })


state.health_checker = HealthChecker(
    settings.backends,
    interval=settings.health_check_interval,
    timeout=settings.health_check_timeout,
    on_update=on_health_update,
)


async def build_status():
    return {
        "type": "status",
        "timestamp": time.time(),
        "backends": {
            name: {
                "healthy": name in state.health_checker.healthy_set,
                "circuit_state": state.circuit_breakers[name].state.value,
                "in_flight": state.load_balancer.snapshot().get(name, 0),
            }
            for name in state.backend_map
        },
        "metrics": await state.metrics.json_summary(list(state.backend_map)),
    }


async def periodic_status_broadcast():
    while True:
        await asyncio.sleep(2.0)
        await state.ws_manager.broadcast(await build_status())


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.http_client = httpx.AsyncClient()
    await state.health_checker.check_all()  # synchronous initial pass so we don't start "blind"
    await state.health_checker.start()
    broadcaster_task = asyncio.create_task(periodic_status_broadcast())
    yield
    broadcaster_task.cancel()
    await state.health_checker.stop()
    await state.http_client.aclose()


app = FastAPI(title="Async API Gateway", lifespan=lifespan)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    if request.url.path in INTERNAL_PATHS or request.url.path.startswith("/ws"):
        return await call_next(request)

    client_key = request.client.host if request.client else "unknown"
    if not await state.rate_limiter.allow(client_key):
        await state.metrics.record_rate_limited()
        return JSONResponse(status_code=429, content={"error": "rate limit exceeded"})
    return await call_next(request)


@app.get("/health")
async def gateway_health():
    """Health of the gateway itself (not to be confused with backend health)."""
    return {"status": "ok", "healthy_backends": list(state.health_checker.healthy_set)}


@app.get("/status")
async def status():
    return await build_status()


@app.get("/metrics")
async def metrics():
    text = await state.metrics.prometheus_format(list(state.backend_map))
    return PlainTextResponse(text)


@app.get("/dashboard")
async def dashboard():
    return FileResponse("app/static/dashboard.html")


@app.websocket("/ws/status")
async def ws_status(websocket: WebSocket):
    await state.ws_manager.connect(websocket)
    try:
        await websocket.send_json(await build_status())
        while True:
            # Gateway doesn't need anything from the client; just keep the
            # connection open and drop it cleanly on disconnect.
            await websocket.receive_text()
    except WebSocketDisconnect:
        await state.ws_manager.disconnect(websocket)


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def gateway_proxy(path: str, request: Request):
    return await proxy_request(request, path, state)
