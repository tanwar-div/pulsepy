import os
import random
import time
import asyncio
from fastapi import FastAPI, HTTPException

app = FastAPI()

SERVICE_NAME = os.getenv("SERVICE_NAME", "backend")
FAILURE_RATE = float(os.getenv("FAILURE_RATE", "0.0"))
LATENCY_MS = float(os.getenv("LATENCY_MS", "20"))

# Toggle to simulate a full outage on demand (used to demo failover/circuit breaking)
_forced_down = False


@app.get("/health")
async def health():
    if _forced_down:
        raise HTTPException(status_code=503, detail=f"{SERVICE_NAME} forced down")
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/api/hello")
async def hello():
    await asyncio.sleep(LATENCY_MS / 1000)
    if random.random() < FAILURE_RATE:
        raise HTTPException(status_code=500, detail=f"{SERVICE_NAME} simulated failure")
    return {"message": f"Hello from {SERVICE_NAME}", "timestamp": time.time()}


@app.get("/api/data")
async def data():
    await asyncio.sleep(LATENCY_MS / 1000)
    if random.random() < FAILURE_RATE:
        raise HTTPException(status_code=500, detail=f"{SERVICE_NAME} simulated failure")
    return {"service": SERVICE_NAME, "data": [1, 2, 3, 4, 5]}


@app.post("/api/toggle-outage")
async def toggle_outage():
    """Demo helper: flips this instance's health check to failing/passing."""
    global _forced_down
    _forced_down = not _forced_down
    return {"service": SERVICE_NAME, "forced_down": _forced_down}
