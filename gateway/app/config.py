import os
from typing import List
from pydantic import BaseModel


class BackendConfig(BaseModel):
    name: str
    url: str


class Settings(BaseModel):
    backends: List[BackendConfig]
    health_check_interval: float = 5.0
    health_check_timeout: float = 2.0
    circuit_breaker_failure_threshold: int = 3
    circuit_breaker_recovery_timeout: float = 10.0
    circuit_breaker_half_open_max_calls: int = 1
    rate_limit_capacity: int = 20
    rate_limit_refill_rate: float = 10.0  # tokens per second
    request_timeout: float = 5.0
    max_retries: int = 2


def load_settings() -> Settings:
    """
    Backends are configured via the BACKENDS env var:
      BACKENDS="backend-a=http://backend-a:8001,backend-b=http://backend-b:8001"
    Falls back to sane local defaults if unset.
    """
    backends_env = os.getenv("BACKENDS", "")
    if backends_env:
        backends = []
        for item in backends_env.split(","):
            name, url = item.split("=", 1)
            backends.append(BackendConfig(name=name.strip(), url=url.strip()))
    else:
        backends = [
            BackendConfig(name="backend-a", url="http://localhost:9001"),
            BackendConfig(name="backend-b", url="http://localhost:9002"),
            BackendConfig(name="backend-c", url="http://localhost:9003"),
        ]

    return Settings(
        backends=backends,
        health_check_interval=float(os.getenv("HEALTH_CHECK_INTERVAL", "5.0")),
        health_check_timeout=float(os.getenv("HEALTH_CHECK_TIMEOUT", "2.0")),
        circuit_breaker_failure_threshold=int(os.getenv("CB_FAILURE_THRESHOLD", "3")),
        circuit_breaker_recovery_timeout=float(os.getenv("CB_RECOVERY_TIMEOUT", "10.0")),
        rate_limit_capacity=int(os.getenv("RATE_LIMIT_CAPACITY", "20")),
        rate_limit_refill_rate=float(os.getenv("RATE_LIMIT_REFILL_RATE", "10.0")),
        request_timeout=float(os.getenv("REQUEST_TIMEOUT", "5.0")),
        max_retries=int(os.getenv("MAX_RETRIES", "2")),
    )


settings = load_settings()
