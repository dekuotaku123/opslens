"""Shared fixtures for repository-level integration / scenario / end-to-end tests.

These tests talk to running processes. Each test module skips (with a reason)
when the component it needs is not reachable, so results distinguish
"executed" from "not executed". Configuration via environment variables:

  OPSLENS_API_URL       (default http://127.0.0.1:8000)
  USER_SERVICE_URL ...  (defaults 127.0.0.1:8101-8104)
  FAULT_ADMIN_TOKEN     (needed for fault-injection tests)
  PROMETHEUS_URL / LOKI_URL / TEMPO_URL
  SHOP_REDIS_URL        (default redis://127.0.0.1:6379/0)
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

API = os.getenv("OPSLENS_API_URL", "http://127.0.0.1:8000")
SERVICES = {
    "user-service": os.getenv("USER_SERVICE_URL", "http://127.0.0.1:8101"),
    "order-service": os.getenv("ORDER_SERVICE_URL", "http://127.0.0.1:8102"),
    "payment-service": os.getenv("PAYMENT_SERVICE_URL", "http://127.0.0.1:8103"),
    "payment-worker": os.getenv("PAYMENT_WORKER_URL", "http://127.0.0.1:8104"),
}
PROMETHEUS = os.getenv("PROMETHEUS_URL", "http://127.0.0.1:9090")
LOKI = os.getenv("LOKI_URL", "http://127.0.0.1:3100")
TEMPO = os.getenv("TEMPO_URL", "http://127.0.0.1:3200")
TOKEN = os.getenv("FAULT_ADMIN_TOKEN", "")


def reachable(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code < 500
    except httpx.HTTPError:
        return False


def require(url: str, what: str) -> None:
    if not reachable(url):
        pytest.skip(f"{what} not reachable at {url}")


@pytest.fixture(scope="session")
def http() -> Iterator[httpx.Client]:
    with httpx.Client(timeout=30) as client:
        yield client


@pytest.fixture
def admin(http: httpx.Client) -> Iterator[Callable[..., Any]]:
    """Fault admin helper with guaranteed cleanup (never leaves a fault active)."""
    if len(TOKEN) < 8:
        pytest.skip("FAULT_ADMIN_TOKEN not set")
    headers = {"X-OpsLens-Admin-Token": TOKEN}

    def call(method: str, service: str, path: str, body: dict[str, Any] | None = None) -> Any:
        resp = http.request(method, f"{SERVICES[service]}/admin{path}", json=body, headers=headers)
        if resp.status_code == 404 and path.startswith("/faults") and method == "GET":
            pytest.skip(f"fault injection disabled on {service}")
        resp.raise_for_status()
        return resp.json()

    yield call
    for service in SERVICES:
        try:
            http.post(f"{SERVICES[service]}/admin/faults/reset", headers=headers)
        except httpx.HTTPError:
            pass


def wait_until(predicate: Callable[[], Any], timeout: float, interval: float = 0.5) -> Any:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last


def metric_value(text: str, name: str, **labels: str) -> float | None:
    """Read one sample from Prometheus exposition text (sum over matching series)."""
    total, found = 0.0, False
    for line in text.splitlines():
        if not line.startswith(name + "{") and not line.startswith(name + " "):
            continue
        if all(f'{k}="{v}"' in line for k, v in labels.items()):
            total += float(line.rsplit(" ", 1)[1])
            found = True
    return total if found else None


def checkout(http: httpx.Client, user_id: int = 7, items: int = 1) -> httpx.Response:
    return http.post(f"{SERVICES['order-service']}/orders", json={
        "user_id": user_id, "items": [{"sku": "SKU-TEST-1", "quantity": 1, "unit_price_cents": 999}] * items})
