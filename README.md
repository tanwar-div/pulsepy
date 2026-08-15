# Async API Gateway

An async API gateway built with **FastAPI**, **httpx**, and **asyncio** that
load-balances traffic across multiple backend services, with concurrent
health checks, automatic failover, circuit breaking, token-bucket rate
limiting, live metrics, and a real-time WebSocket status stream. Fully
containerized with Docker Compose.

## Features

- **Reverse proxy / load balancing** — round-robin or least-connections
  across any number of backend services, skipping unhealthy ones.
- **Concurrent health checks** — every backend's `/health` endpoint is
  polled in parallel (`asyncio.gather`), on a configurable interval.
- **Automatic failover** — if a backend errors or times out mid-request, the
  gateway retries against a different healthy backend before giving up.
- **Circuit breaking** — per-backend circuit breaker (closed → open →
  half-open) that fails fast against a backend that's actively erroring,
  independent of what the health check reports.
- **Token-bucket rate limiting** — per-client-IP token buckets protect
  backends from bursty or abusive traffic.
- **`/metrics`** — Prometheus-format text metrics (request counts, latency,
  failures, rate-limit/circuit rejections).
- **`/ws/status`** + **`/dashboard`** — a WebSocket stream of live backend
  health, circuit state, and per-request events, rendered as a live
  dashboard (see screenshot description below).
- **Docker Compose** — one command spins up the gateway plus three demo
  backend services.

## Project layout

```
api-gateway/
├── docker-compose.yml
├── gateway/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py            # FastAPI app, routes, lifespan wiring
│       ├── config.py          # settings, loaded from env vars
│       ├── proxy.py           # forwarding + retry/failover logic
│       ├── load_balancer.py   # round-robin / least-connections
│       ├── health_checker.py  # concurrent background health polling
│       ├── circuit_breaker.py # per-backend circuit breaker
│       ├── rate_limiter.py    # token-bucket rate limiter
│       ├── metrics.py         # in-memory metrics + Prometheus format
│       ├── ws_manager.py      # WebSocket broadcast manager
│       └── static/
│           └── dashboard.html # live status dashboard (vanilla JS)
└── backends/
    └── mock_service/          # tiny demo backend used by docker-compose
        ├── Dockerfile
        ├── requirements.txt
        └── app.py
```

## Running it

### With Docker Compose (recommended)

```bash
docker compose up --build
```

This starts three mock backend services (`backend-a/b/c`) and the gateway.

- Gateway: http://localhost:8000
- Live dashboard: http://localhost:8000/dashboard
- Metrics: http://localhost:8000/metrics
- Any request to `http://localhost:8000/api/...` is proxied to whichever
  healthy backend the load balancer picks, e.g.:

  ```bash
  curl http://localhost:8000/api/hello
  curl http://localhost:8000/api/data
  ```

`backend-b` is configured with a 10% simulated failure rate
(`FAILURE_RATE=0.1` in `docker-compose.yml`) so you can watch the circuit
breaker trip and failover happen live on the dashboard. Each mock backend
also exposes `POST /api/toggle-outage` to flip its health check on/off
manually for a full outage demo.

### Locally without Docker

```bash
# backends
pip install -r backends/mock_service/requirements.txt
SERVICE_NAME=backend-a uvicorn app:app --app-dir backends/mock_service --port 9001 &
SERVICE_NAME=backend-b uvicorn app:app --app-dir backends/mock_service --port 9002 &
SERVICE_NAME=backend-c uvicorn app:app --app-dir backends/mock_service --port 9003 &

# gateway
pip install -r gateway/requirements.txt
BACKENDS="backend-a=http://localhost:9001,backend-b=http://localhost:9002,backend-c=http://localhost:9003" \
  uvicorn app.main:app --app-dir gateway --port 8000
```

## Configuration (environment variables)

| Variable                     | Default                  | Purpose                                    |
|-------------------------------|---------------------------|---------------------------------------------|
| `BACKENDS`                    | 3 localhost demo backends | `name=url,name=url,...`                    |
| `HEALTH_CHECK_INTERVAL`       | `5.0`                     | Seconds between health check sweeps         |
| `HEALTH_CHECK_TIMEOUT`        | `2.0`                     | Per-backend health check timeout            |
| `CB_FAILURE_THRESHOLD`        | `3`                       | Consecutive failures before opening circuit |
| `CB_RECOVERY_TIMEOUT`         | `10.0`                    | Seconds an open circuit stays open          |
| `RATE_LIMIT_CAPACITY`         | `20`                      | Token bucket capacity per client            |
| `RATE_LIMIT_REFILL_RATE`      | `10.0`                    | Tokens refilled per second                  |
| `REQUEST_TIMEOUT`              | `5.0`                     | Per-request timeout to a backend             |
| `MAX_RETRIES`                 | `2`                       | Failover attempts across other backends     |

## Endpoints

| Path          | Purpose                                              |
|---------------|-------------------------------------------------------|
| `/{path}`     | Proxied to a backend (GET/POST/PUT/DELETE/PATCH)      |
| `/health`     | Gateway's own health + list of currently healthy backends |
| `/status`     | JSON snapshot: per-backend health, circuit state, metrics |
| `/metrics`    | Prometheus-format text metrics                        |
| `/dashboard`  | Live HTML status dashboard                            |
| `/ws/status`  | WebSocket stream of status + per-request events       |

## Design notes

- **Health checks vs. circuit breaking are deliberately separate signals.**
  A backend can pass `/health` (process is up) while its business endpoints
  are erroring under load — the circuit breaker catches that independently
  and fails fast, while the health checker keeps it in the load-balancing
  pool since the process itself is reachable.
- **Failover is retried within a single client request.** If a backend
  errors mid-request, the gateway excludes it and retries against another
  healthy, circuit-closed backend (up to `MAX_RETRIES`) before returning an
  error to the caller — so transient single-backend failures are invisible
  to clients.
- **Rate limiting is per-client-IP**, using an independent token bucket per
  key, so one noisy client can't exhaust another's quota.
