import time
import httpx
from fastapi import Request
from fastapi.responses import Response


async def proxy_request(request: Request, path: str, state):
    """
    Routes an incoming request to a healthy, circuit-closed backend.
    On failure (5xx, timeout, connection error) it marks the circuit breaker,
    excludes that backend, and retries against another one (failover) up to
    settings.max_retries times.
    """
    client: httpx.AsyncClient = state.http_client
    tried: set[str] = set()
    last_error = "no healthy backend available"

    for _ in range(state.settings.max_retries + 1):
        healthy = state.health_checker.healthy_set - tried
        backend_name = await state.load_balancer.pick(healthy)
        if backend_name is None:
            break

        breaker = state.circuit_breakers[backend_name]
        if not await breaker.allow_request():
            tried.add(backend_name)
            await state.metrics.record_circuit_rejected()
            last_error = f"circuit open for {backend_name}"
            continue

        backend = state.backend_map[backend_name]
        url = f"{backend.url}/{path}"
        start = time.monotonic()
        await state.load_balancer.mark_start(backend_name)
        try:
            resp = await client.request(
                request.method,
                url,
                headers={k: v for k, v in request.headers.items() if k.lower() != "host"},
                content=await request.body(),
                params=request.query_params,
                timeout=state.settings.request_timeout,
            )
            duration = time.monotonic() - start
            await state.load_balancer.mark_end(backend_name)
            await state.metrics.record_request(backend_name, resp.status_code, duration)

            if resp.status_code >= 500:
                await breaker.record_failure()
                tried.add(backend_name)
                last_error = f"{backend_name} returned {resp.status_code}"
                continue

            await breaker.record_success()
            await state.ws_manager.broadcast({
                "type": "request",
                "backend": backend_name,
                "status": resp.status_code,
                "duration_ms": round(duration * 1000, 2),
                "timestamp": time.time(),
            })
            excluded = {"content-encoding", "transfer-encoding", "content-length"}
            return Response(
                content=resp.content,
                status_code=resp.status_code,
                headers={k: v for k, v in resp.headers.items() if k.lower() not in excluded},
            )
        except Exception as exc:
            duration = time.monotonic() - start
            await state.load_balancer.mark_end(backend_name)
            await breaker.record_failure()
            await state.metrics.record_request(backend_name, 0, duration)
            tried.add(backend_name)
            last_error = f"{backend_name} error: {exc}"
            continue

    await state.ws_manager.broadcast({
        "type": "request_failed",
        "error": last_error,
        "timestamp": time.time(),
    })
    return Response(
        content=f'{{"error": "bad_gateway", "detail": "{last_error}"}}',
        status_code=503,
        media_type="application/json",
    )
