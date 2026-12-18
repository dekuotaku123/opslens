"""Bounded synthetic checkout traffic against the real Order Service API."""

from __future__ import annotations

import asyncio
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import httpx

MAX_RPS = 30
MAX_CONCURRENCY = 32
MAX_DURATION_S = 900
SKUS = ["SKU-BOOK-01", "SKU-MUG-02", "SKU-TEE-03", "SKU-CAP-04", "SKU-PEN-05"]


@dataclass
class TrafficStats:
    sent: int = 0
    ok: int = 0
    statuses: Counter[str] = field(default_factory=Counter)
    latencies: list[float] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        lat = sorted(self.latencies)

        def pct(p: float) -> float | None:
            return round(lat[min(len(lat) - 1, int(p * len(lat)))] * 1000, 1) if lat else None

        return {"sent": self.sent, "ok": self.ok, "statuses": dict(self.statuses),
                "client_p50_ms": pct(0.5), "client_p95_ms": pct(0.95)}


def _active_user() -> int:
    while True:
        uid = random.randint(1, 499)
        if uid % 50:  # every 50th seeded user is inactive
            return uid


async def generate(http: httpx.AsyncClient, order_url: str, duration_s: float, rps: float, concurrency: int,
                   stop: asyncio.Event | None = None) -> TrafficStats:
    duration_s = min(max(duration_s, 1), MAX_DURATION_S)
    rps = min(max(rps, 0.2), MAX_RPS)
    sem = asyncio.Semaphore(min(max(concurrency, 1), MAX_CONCURRENCY))
    stats = TrafficStats()
    tasks: set[asyncio.Task[None]] = set()

    async def one() -> None:
        async with sem:
            body = {"user_id": _active_user(), "items": [
                {"sku": random.choice(SKUS), "quantity": random.randint(1, 3),
                 "unit_price_cents": random.randint(199, 4999)} for _ in range(random.randint(1, 4))]}
            started = time.perf_counter()
            try:
                resp = await http.post(f"{order_url.rstrip('/')}/orders", json=body, timeout=15)
                stats.statuses[str(resp.status_code)] += 1
                if resp.status_code == 201:
                    stats.ok += 1
                    if random.random() < 0.2:
                        await http.get(f"{order_url.rstrip('/')}/orders/{resp.json()['id']}", timeout=5)
            except httpx.HTTPError as exc:
                stats.statuses[type(exc).__name__] += 1
            stats.latencies.append(time.perf_counter() - started)

    deadline = time.monotonic() + duration_s
    interval = 1.0 / rps
    next_at = time.monotonic()
    while time.monotonic() < deadline and not (stop and stop.is_set()):
        if len(tasks) < MAX_CONCURRENCY * 4:  # never queue unbounded work
            stats.sent += 1
            task = asyncio.create_task(one())
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        next_at += interval
        await asyncio.sleep(max(0.0, next_at - time.monotonic()))
    if tasks:
        await asyncio.wait(tasks, timeout=20)
    return stats
