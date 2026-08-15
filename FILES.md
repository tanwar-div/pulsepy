# Project File Reference

This document walks through every file in the `api-gateway/` project, what
it's responsible for, and how it connects to everything else. Read this
alongside `README.md` (which covers *running* the project) — this file
covers *what's inside it*.

## How the pieces fit together

```
                         ┌─────────────────────────────┐
                         │        docker-compose.yml    │
                         │  (wires gateway + 3 backends) │
                         └───────────────┬───────────────┘
                                          │
                    ┌─────────────────────┴─────────────────────┐
                    │                                             │
            ┌───────▼────────┐                          ┌─────────▼─────────┐
            │    gateway/     │                          │ backends/mock_service/ │
            │  (the product)  │  ── proxies requests to ──▶  (demo backends x3)   │
            └───────┬────────┘                          └────────────────────┘
                    │
      ┌─────────────┼──────────────────────────────────────────────┐
      │             │                                               │
┌─────▼─────┐ ┌─────▼──────┐ ┌──────────────┐ ┌─────────────────┐  │
│  main.py   │ │  config.py │ │   proxy.py    │ │ health_checker.py│  │
│ (FastAPI   │ │ (settings, │ │ (forwarding + │ │ (concurrent      │  │
│  app, glue)│ │  env vars) │ │  failover)    │ │  /health polling)│  │
└─────┬─────┘ └────────────┘ └───────┬───────┘ └─────────────────┘  │
      │                              │                                │
      │        ┌─────────────────────┼───────────────┬────────────┐  │
      │        │                     │                │            │  │
┌─────▼──────┐ ┌▼─────────────┐ ┌────▼────────┐ ┌─────▼──────┐ ┌───▼──▼─────┐
│ ws_manager │ │load_balancer │ │circuit_      │ │rate_limiter│ │  metrics   │
│  .py       │ │  .py         │ │breaker.py    │ │  .py       │ │  .py       │
│ (WebSocket │ │ (round-robin/│ │ (per-backend │ │ (per-client│ │ (counters, │
│  broadcast)│ │  least-conn) │ │  breaker)    │ │  token     │ │  latency,  │
│            │ │              │ │              │ │  bucket)   │ │  /metrics) │
└────────────┘ └──────────────┘ └──────────────┘ └────────────┘ └────────────┘
      │
┌─────▼───────────────┐
│ static/dashboard.html│
│ (live UI, connects to │
│  /ws/status)          │
└───────────────────────┘
```

`main.py` is the hub: it constructs one instance of every component above
into a shared `GatewayState` object, then every request handler (including
`proxy.py`) reads from and writes to that shared state.

---

## Root files

### `docker-compose.yml`

Defines the full deployable system as four services:

- **`backend-a`, `backend-b`, `backend-c`** — three instances of the same
  `backends/mock_service` image, each parameterized differently via
  environment variables (`SERVICE_NAME`, `FAILURE_RATE`, `LATENCY_MS`) so
  they behave like distinct, imperfect backends. `backend-b` is deliberately
  given `FAILURE_RATE=0.1` (10% simulated 500s) so the circuit breaker and
  failover logic have something to react to out of the box. They expose
  port `8001` internally only (`expose`, not `ports`) — they're not meant to
  be reachable from outside the Docker network, only through the gateway.
- **`gateway`** — builds `./gateway`, publishes port `8000` to the host
  (`ports: 8000:8000`), and is configured via the `BACKENDS` environment
  variable to know the internal Docker DNS names of the three backends
  (`http://backend-a:8001`, etc.). `depends_on` ensures the backends start
  first, though the gateway's own health checker is what actually detects
  when they're ready to receive traffic — `depends_on` only orders container
  *startup*, not application readiness.

Running `docker compose up --build` builds and starts all four containers
on a shared Docker network, where each service can reach the others by
service name.

### `README.md`

The user-facing guide: feature summary, directory layout, how to run the
project both with Docker Compose and locally without Docker, the full table
of configuration environment variables, the list of HTTP/WebSocket
endpoints, and a "design notes" section explaining a few decisions (e.g.
why health checks and circuit breaking are kept as separate signals).

### `FILES.md`

This file.

---

## `gateway/` — the API gateway service

### `gateway/Dockerfile`

Builds the gateway's container image:

1. `FROM python:3.11-slim` — a minimal Python base image.
2. Copies `requirements.txt` and runs `pip install` first (before copying
   application code), so Docker's layer cache reuses the installed
   dependencies unless `requirements.txt` itself changes — application code
   edits alone don't trigger a full reinstall.
3. Copies the `app/` directory in.
4. Declares a `HEALTHCHECK` that curls the container's own `/health`
   endpoint every 10s — this is what lets `docker ps` and orchestrators
   report the container as healthy/unhealthy.
5. `CMD` starts the app with `uvicorn app.main:app --host 0.0.0.0 --port 8000`.

### `gateway/requirements.txt`

Pinned dependencies for the gateway:

```
fastapi==0.115.0        # web framework — routing, WebSocket support, middleware
uvicorn[standard]==0.30.6  # ASGI server that actually runs FastAPI; [standard] pulls in
                            # uvloop + websockets for better performance
httpx==0.27.2            # async HTTP client used to forward requests to backends
                            # and to poll their /health endpoints
websockets==13.1         # WebSocket protocol implementation (used transitively by
                            # uvicorn[standard] and FastAPI's WebSocket support)
pydantic==2.9.2           # data validation — used for the Settings/BackendConfig models
```

### `gateway/app/__init__.py`

Empty. Its only job is to make `app/` importable as a Python package so
`uvicorn app.main:app` and the relative imports inside the package (e.g.
`from .config import settings`) work.

### `gateway/app/config.py`

Defines and loads all runtime configuration.

- **`BackendConfig`** (Pydantic model) — a single backend's identity:
  `name: str`, `url: str`.
- **`Settings`** (Pydantic model) — every tunable in the system:
  `backends`, health check interval/timeout, circuit breaker thresholds,
  rate limiter capacity/refill rate, request timeout, and max retries. See
  the README's configuration table for the full list of defaults.
- **`load_settings() -> Settings`** — the actual loader, called once at
  import time. Reads the `BACKENDS` environment variable, which is a
  comma-separated `name=url` list (e.g.
  `"backend-a=http://backend-a:8001,backend-b=http://backend-b:8001"`), and
  parses it into a list of `BackendConfig`. If `BACKENDS` isn't set, it
  falls back to three `localhost:9001-9003` entries — useful for running the
  gateway locally against manually started backend processes (this is
  exactly what was used to smoke-test the project during development).
  Every other setting is read from its own env var with a typed default.
- **`settings`** — a module-level singleton built by calling
  `load_settings()` once. Every other module imports this same object
  (`from .config import settings`) rather than re-reading the environment,
  so configuration is consistent and read exactly once per process.

### `gateway/app/circuit_breaker.py`

Implements a **per-backend** circuit breaker — the mechanism that stops
sending traffic to a backend that's actively erroring, independent of
whether its `/health` endpoint says it's up.

- **`CircuitState`** (str Enum) — `CLOSED`, `OPEN`, `HALF_OPEN`.
- **`CircuitBreaker`** — one instance is created per backend name (see
  `main.py`, `state.circuit_breakers`). Constructor args:
  `failure_threshold` (consecutive failures before tripping),
  `recovery_timeout` (seconds to stay open before probing again),
  `half_open_max_calls` (how many trial requests are allowed through while
  probing).
  - `await allow_request() -> bool` — called before routing a request to
    this backend. In `CLOSED` state, always `True`. In `OPEN` state,
    returns `False` until `recovery_timeout` has elapsed since it opened,
    at which point it flips itself to `HALF_OPEN` and allows a limited
    number of probe requests through. In `HALF_OPEN`, only
    `half_open_max_calls` requests are allowed before further calls are
    rejected until the outcome of the trial is known.
  - `await record_success()` — resets the failure counter and forces the
    breaker back to `CLOSED`.
  - `await record_failure()` — increments the failure counter; if in
    `HALF_OPEN`, a single failure immediately re-opens the circuit (the
    trial failed); if in `CLOSED` and the counter reaches
    `failure_threshold`, it opens.
  - `snapshot()` — a plain dict (`name`, `state`, `failure_count`) used by
    `/status` and the WebSocket stream.
  - Internally guarded by an `asyncio.Lock` since multiple concurrent
    requests can be evaluating/updating the same breaker at once.
- Used by: `main.py` (creates one per backend at startup), `proxy.py`
  (checks `allow_request()` before routing, calls `record_success()` /
  `record_failure()` after each attempt).

### `gateway/app/rate_limiter.py`

Implements **token-bucket** rate limiting, keyed per client.

- **`TokenBucket`** — a single bucket: `capacity` (max tokens),
  `refill_rate` (tokens added per second). `await acquire(tokens=1) -> bool`
  lazily refills the bucket based on elapsed wall-clock time since the last
  check (`time.monotonic()`), then either deducts and returns `True`, or
  returns `False` if there aren't enough tokens. This "lazy refill" approach
  avoids needing a background timer task per bucket. Guarded by an
  `asyncio.Lock`.
- **`RateLimiterRegistry`** — hands out one independent `TokenBucket` per
  client key (in practice, the client's IP address), created lazily on
  first use (`_get_bucket`). `await allow(key) -> bool` is the entry point
  used by the middleware. `snapshot()` returns every known bucket's current
  token count — useful for debugging, not currently exposed on any
  endpoint.
- Used by: `main.py`'s `rate_limit_middleware`, which calls
  `state.rate_limiter.allow(client_ip)` before letting a proxied request
  through.

### `gateway/app/load_balancer.py`

Implements traffic distribution across the currently healthy backends.

- **`LoadBalancer`** — constructed once with the full list of configured
  backend names and a `strategy` (`"round_robin"` or `"least_connections"`).
  - `await pick(healthy: set[str])` — given the current set of healthy
    backend names (supplied by the caller each time, since health can
    change between calls), returns the chosen backend name or `None` if
    none are available.
    - `round_robin`: advances an `itertools.cycle` over *all* configured
      backends, skipping any not in `healthy`, up to one full lap — this
      keeps the rotation stable even as backends go in and out of the
      healthy set, rather than rebuilding the cycle each time.
    - `least_connections`: picks whichever healthy backend currently has
      the fewest in-flight requests, using the `_in_flight` counters below.
  - `await mark_start(name)` / `await mark_end(name)` — increment/decrement
    the in-flight counter for a backend; called by `proxy.py` around each
    forwarded request so `least_connections` and the dashboard's "in-flight"
    stat both stay accurate.
  - `snapshot()` — the current in-flight count per backend, used by
    `/status` and the dashboard.
- Used by: `main.py` (one shared instance in `state`), `proxy.py` (calls
  `pick`, `mark_start`, `mark_end` around each attempt).

### `gateway/app/health_checker.py`

Runs **concurrent** background health polling of every backend.

- **`HealthChecker`** — constructed with the list of `BackendConfig`s, a
  poll `interval`, a per-check `timeout`, and an optional async
  `on_update` callback fired after each sweep.
  - `healthy_set` (property) — the current set of backend names considered
    healthy, derived from the internal `_healthy` dict.
  - `await check_all()` — the core routine: opens one shared `httpx.AsyncClient`
    and calls `_check_one` for every backend **concurrently** via
    `asyncio.gather`, rather than looping and awaiting each one in turn —
    this is the literal implementation of "concurrent health checks" from
    the spec. Each check GETs `{backend.url}/health` and treats a `200`
    response as healthy, any exception or non-200 as unhealthy. After the
    sweep, calls `on_update(results)` if one was provided.
  - `await start()` / `await stop()` — start/cancel a background
    `asyncio.Task` (`_run_loop`) that calls `check_all()` on a fixed
    `interval`. `stop()` awaits the cancellation to complete cleanly.
  - `snapshot()` — per-backend `{healthy, last_checked}`, used by `/status`.
- Used by: `main.py`, which runs one *synchronous* `check_all()` at startup
  (so the gateway never starts "blind" with everything assumed healthy
  before the first real check) and then starts the background loop; the
  `on_update` callback is wired to broadcast a `{"type": "health", ...}`
  frame over the WebSocket. `proxy.py` reads `healthy_set` to know which
  backends are eligible for routing.

### `gateway/app/metrics.py`

In-memory metrics collection, exposed two ways: Prometheus text format and
a JSON summary.

- **`MetricsStore`** — holds:
  - `requests_total`: a `dict[(backend, status_class), count]`, e.g.
    `("backend-a", "2xx") -> 5`.
  - `requests_failed`: failed (5xx or connection error) count per backend.
  - `requests_rate_limited`, `requests_circuit_rejected`: global counters.
  - `latencies`: a `dict[backend, deque(maxlen=200)]` of recent request
    durations, used to compute a rolling average — bounded so memory usage
    doesn't grow unbounded over a long-running process.
  - `await record_request(backend, status_code, duration)` — called once
    per proxied attempt (success or failure) from `proxy.py`.
  - `await record_rate_limited()` / `await record_circuit_rejected()` —
    called from the rate-limit middleware and `proxy.py` respectively.
  - `await prometheus_format(backends) -> str` — renders every counter/gauge
    above as Prometheus exposition text (`# HELP`, `# TYPE`, then the metric
    lines), which is exactly what `GET /metrics` returns. This is the format
    a Prometheus server (or anything compatible, like Grafana Agent) expects
    to scrape.
  - `await json_summary(backends) -> dict` — a more compact, dashboard-
    friendly view: uptime, rate-limited/circuit-rejected totals, and
    per-backend average latency + failure count. This is what's embedded in
    `/status` and every WebSocket status frame.
  - All mutation/read methods are guarded by a single `asyncio.Lock` since
    many concurrent requests update the same counters.
- Used by: `proxy.py` (records every attempt), the rate-limit middleware in
  `main.py`, and the `/metrics` / `/status` / `/ws/status` handlers in
  `main.py`.

### `gateway/app/ws_manager.py`

A minimal WebSocket connection registry and broadcaster.

- **`WSManager`**
  - `await connect(ws)` — accepts the incoming WebSocket handshake and adds
    it to an internal `set`.
  - `await disconnect(ws)` — removes it (called on client disconnect).
  - `await broadcast(data: dict)` — JSON-serializes `data` once and sends it
    to every currently connected client; if sending to a given socket
    raises (client gone, network blip), that socket is collected into a
    `dead` list and pruned after the loop rather than mutating the
    connection set while iterating it.
  - Guarded by an `asyncio.Lock` around reads/writes of the connection set
    (not around the actual `send_text` calls, so one slow client can't
    block broadcasts to everyone else).
- Used by: `main.py`'s `/ws/status` endpoint (`connect`/`disconnect`) and
  everywhere something needs to push a live update — the health checker's
  `on_update` callback, the periodic status broadcaster, and `proxy.py`
  after every forwarded request.

### `gateway/app/proxy.py`

The actual reverse-proxy / forwarding logic — this is where load balancing,
circuit breaking, failover, and metrics all come together for a single
inbound request.

- **`await proxy_request(request: Request, path: str, state) -> Response`**
  — the sole function in the module, called from `main.py`'s catch-all
  route for every path that isn't one of the gateway's own control-plane
  endpoints. Logic, per attempt (up to `settings.max_retries + 1` times):
  1. Compute the currently healthy backends minus any already `tried` this
     request, and ask `state.load_balancer.pick(...)` for one.
  2. If none available, stop and return a `503`.
  3. Check that backend's circuit breaker with `allow_request()`; if it's
     open (or half-open and out of trial slots), mark this backend as
     `tried`, record a circuit-rejected metric, and loop to try another
     backend.
  4. Otherwise, forward the request with `httpx`: same method, same body,
     same query params, headers copied over (except `Host`, which must be
     rebuilt per-target), against `{backend.url}/{path}`.
  5. On a `5xx` response: record the failure on that backend's circuit
     breaker, mark it `tried`, record the metric, and loop to try the next
     backend (this is the actual **failover** — the caller never sees this
     intermediate 5xx).
  6. On success (`< 500`): record success on the circuit breaker, broadcast
     a `{"type": "request", ...}` event over the WebSocket (this is what
     drives the dashboard's live "pulse" animation and log feed), and
     return the backend's response to the original caller, stripping
     hop-by-hop headers (`content-encoding`, `transfer-encoding`,
     `content-length`) that shouldn't be forwarded verbatim.
  7. On a network-level exception (timeout, connection refused, etc.):
     treat it exactly like a failure — record it, mark the backend tried,
     and loop.
  - `load_balancer.mark_start`/`mark_end` bracket the actual HTTP call so
    in-flight counts (used by `least_connections` and the dashboard) stay
    accurate even when requests fail.
  - If every attempt is exhausted without a success, broadcasts a
    `{"type": "request_failed", ...}` event and returns a `503` with a JSON
    body describing the last error.

### `gateway/app/main.py`

The FastAPI application itself — where every component above is
instantiated once and wired into route handlers.

- **`GatewayState`** — a bare namespace class; one instance (`state`) holds
  references to `settings`, `backend_map` (name → `BackendConfig`),
  `circuit_breakers` (name → `CircuitBreaker`), `load_balancer`,
  `rate_limiter`, `metrics`, `ws_manager`, `health_checker`, and (once the
  app starts) `http_client`. Every request handler and `proxy.py` reads
  from this single shared object instead of using globals scattered across
  modules.
- **`on_health_update(results)`** — the callback passed into
  `HealthChecker`; broadcasts a `{"type": "health", ...}` frame whenever a
  health-check sweep completes.
- **`build_status()`** — assembles the full JSON status document: per-backend
  `healthy` / `circuit_state` / `in_flight`, plus the metrics JSON summary.
  Shared by the `/status` endpoint, the initial frame sent to new WebSocket
  clients, and the periodic broadcaster.
- **`periodic_status_broadcast()`** — an infinite loop, `await asyncio.sleep(2.0)`
  then broadcast `build_status()`, so connected dashboards get a full
  refresh every 2 seconds even if no requests are flowing.
- **`lifespan(app)`** — an `asynccontextmanager` used as FastAPI's
  `lifespan` hook. On startup: creates the shared `httpx.AsyncClient`
  (reused for every proxied request rather than opening a new connection
  pool per request), runs one synchronous `health_checker.check_all()`
  pass, starts the health checker's background loop, and starts the
  periodic status broadcaster task. On shutdown: cancels the broadcaster,
  stops the health checker, and closes the HTTP client cleanly.
- **`rate_limit_middleware`** — an `@app.middleware("http")` function that
  runs before every request. Lets the gateway's own control-plane paths
  (`/metrics`, `/status`, `/health`, `/dashboard`, anything under `/ws`)
  through unconditionally (`INTERNAL_PATHS`), so monitoring traffic can
  never be rate-limited into invisibility. For everything else, keys the
  rate limiter by `request.client.host` (the caller's IP) and returns `429`
  if the bucket's empty.
- **Routes:**
  - `GET /health` — the gateway's own liveness check (not to be confused
    with backend health); returns the currently healthy backend list.
  - `GET /status` — returns `build_status()`.
  - `GET /metrics` — returns `state.metrics.prometheus_format(...)` as
    `PlainTextResponse`.
  - `GET /dashboard` — serves `app/static/dashboard.html` directly as a
    file response.
  - `WEBSOCKET /ws/status` — accepts the connection via `ws_manager.connect`,
    sends one initial full status frame, then just awaits
    `receive_text()` in a loop to keep the connection open and detect
    disconnects (the gateway doesn't expect the client to send anything
    meaningful back — this is a push-only stream). On disconnect, calls
    `ws_manager.disconnect`.
  - `@app.api_route("/{path:path}", methods=[...])` — the catch-all proxy
    route, registered last so all the specific routes above take priority
    over it during matching. Delegates directly to `proxy_request`.

### `gateway/app/static/dashboard.html`

A single self-contained HTML/CSS/JS file (no build step, no framework) that
renders the live status dashboard served at `/dashboard`.

- **Visual design**: dark "network operations center" aesthetic — near-black
  background with a faint grid texture, `IBM Plex Mono` for all data/labels
  (technical, tabular feel) paired with `Inter` for body text, and a
  semaphore color convention (green/amber/red) for backend health and
  circuit state, since that's the domain-standard meaning of those colors
  in infrastructure monitoring rather than an arbitrary palette choice.
- **Connection handling**: `connect()` opens a `WebSocket` to `/ws/status`,
  updates a "live / disconnected" indicator in the header, and
  auto-reconnects with a 2-second backoff on close.
- **`updateStatus(msg)`** — handles `{"type": "status", ...}` frames: updates
  the uptime/rate-limited/circuit-rejected stat chips, and for each backend
  updates (or creates, via `ensureCard`) a card showing its health dot,
  circuit-state badge, in-flight count, average latency, and failed count.
- **`addLogRow(msg)`** / **`firePulse(backend, statusCode)`** — handle
  `{"type": "request"}` and `{"type": "request_failed"}` frames: prepend a
  row to the live scrolling request log (capped at 60 rows), and — the
  dashboard's signature visual element — fire a small colored dot that
  animates across that backend's card along a thin "wire" line, giving a
  literal, per-request heartbeat of live traffic distribution across
  backends, colored by whether the response was a success, client error, or
  server error.
- No build tooling, no external JS dependencies beyond Google Fonts —
  everything is vanilla DOM manipulation, so it's servable as a static file
  with zero extra infrastructure.

---

## `backends/mock_service/` — demo backend used for local testing and Compose

This is **not** part of the gateway itself — it's a disposable stand-in
service used to exercise and demo the gateway's behavior (load balancing,
failover, circuit breaking) without needing real backend services on hand.

### `backends/mock_service/Dockerfile`

Same structure as the gateway's Dockerfile: `python:3.11-slim` base,
install `requirements.txt` first for layer caching, copy `app.py`, declare
a `HEALTHCHECK` against its own `/health`, run with `uvicorn app:app --port 8001`.

### `backends/mock_service/requirements.txt`

Just `fastapi` and `uvicorn[standard]` — this service doesn't proxy
anything or make outbound HTTP calls, so it doesn't need `httpx`.

### `backends/mock_service/app.py`

A tiny FastAPI app parameterized entirely by environment variables, so the
same image can play the role of several differently-behaved backends (as
`docker-compose.yml` does for `backend-a/b/c`):

- `SERVICE_NAME` — included in responses so you can see which instance
  actually handled a given request.
- `FAILURE_RATE` (0.0–1.0) — the probability that `/api/hello` and
  `/api/data` raise an `HTTPException(500)` instead of succeeding; this is
  what simulates a flaky backend for exercising failover and the circuit
  breaker.
- `LATENCY_MS` — an `asyncio.sleep()` injected into both endpoints to
  simulate realistic response times (and give the average-latency metric
  something meaningful to show).

Routes:
- `GET /health` — returns `200 {"status": "ok", ...}` unless `_forced_down`
  has been toggled on, in which case it returns `503`. This is the endpoint
  the gateway's `HealthChecker` polls.
- `GET /api/hello`, `GET /api/data` — the two "business" endpoints used in
  testing/demoing the proxy; each independently rolls against
  `FAILURE_RATE`.
- `POST /api/toggle-outage` — a demo convenience: flips the module-level
  `_forced_down` flag, so you can manually take an instance's health check
  down (and back up) without restarting the container, to watch the
  gateway's failover and circuit breaker react in real time on the
  dashboard.
