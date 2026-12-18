"""Prometheus metrics shared by all synthetic services.

Labels are deliberately bounded: service, route (template), method, status_code,
operation, stream, group, outcome. Never IDs.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from prometheus_client import Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 1.0, 1.5, 2.5, 5.0, 7.5, 10.0)
DB_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0)

HTTP_REQUESTS = Counter(
    "http_server_requests", "HTTP requests handled", ["service", "route", "method", "status_code"]
)
HTTP_DURATION = Histogram(
    "http_server_request_duration_seconds",
    "HTTP request duration",
    ["service", "route", "method"],
    buckets=LATENCY_BUCKETS,
)
HTTP_ACTIVE = Gauge("http_server_active_requests", "In-flight HTTP requests", ["service"])

DB_POOL_SIZE = Gauge("db_pool_size", "Configured pool size", ["service"])
DB_POOL_CAPACITY = Gauge("db_pool_capacity", "Pool size + max overflow", ["service"])
DB_POOL_CHECKED_OUT = Gauge("db_pool_checked_out", "Connections checked out", ["service"])
DB_POOL_CHECKED_IN = Gauge("db_pool_checked_in", "Idle connections in pool", ["service"])
DB_POOL_OVERFLOW = Gauge("db_pool_overflow", "Current overflow connections", ["service"])
DB_POOL_ACQUIRE = Histogram(
    "db_pool_acquire_duration_seconds", "Time to acquire a pooled connection", ["service"], buckets=DB_BUCKETS
)
DB_POOL_TIMEOUTS = Counter("db_pool_acquire_timeouts", "Pool acquisition timeouts", ["service"])
DB_OPERATION = Histogram(
    "db_operation_duration_seconds", "Database operation duration", ["service", "operation"], buckets=DB_BUCKETS
)

PROCESS_RSS = Gauge("service_process_resident_memory_bytes", "Resident set size", ["service"])
PROCESS_CPU = Gauge("service_process_cpu_percent", "Process CPU utilisation percent", ["service"])
BUILD_INFO = Gauge("service_build_info", "Running build version (value is always 1)", ["service", "version"])

STREAM_LENGTH = Gauge("redis_stream_length", "Entries in stream (XLEN)", ["service", "stream"])
STREAM_PENDING = Gauge(
    "redis_stream_pending_messages", "Delivered but unacknowledged", ["service", "stream", "group"]
)
STREAM_LAG = Gauge("redis_stream_consumer_lag", "Entries not yet delivered to group", ["service", "stream", "group"])
STREAM_OLDEST_AGE = Gauge(
    "redis_stream_oldest_unprocessed_age_seconds",
    "Age of the oldest undelivered or pending entry",
    ["service", "stream", "group"],
)
WORKER_PROCESSED = Counter("worker_messages_processed", "Messages processed", ["service", "outcome"])
WORKER_DURATION = Histogram(
    "worker_processing_duration_seconds", "Per-message processing time", ["service"], buckets=LATENCY_BUCKETS
)
WORKER_ACTIVE = Gauge("worker_consumer_active", "1 when the consumer loop is consuming", ["service"])
SETTLEMENT_DELAY = Histogram(
    "payment_settlement_delay_seconds",
    "Time from enqueue to settlement",
    ["service"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
)
ENQUEUE_FAILURES = Counter("payment_enqueue_failures", "Failed XADD to settlement stream", ["service"])

Scope = MutableMapping[str, Any]
ASGIApp = Callable[[Scope, Callable[[], Awaitable[Any]], Callable[[Any], Awaitable[None]]], Awaitable[None]]


class MetricsMiddleware:
    """Pure ASGI middleware recording RED metrics with the matched route template."""

    def __init__(self, app: ASGIApp, service: str, excluded_prefixes: tuple[str, ...]) -> None:
        self.app = app
        self.service = service
        self.excluded = excluded_prefixes

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or path.startswith(self.excluded):
            await self.app(scope, receive, send)
            return
        status = 500
        start = time.perf_counter()
        HTTP_ACTIVE.labels(self.service).inc()

        async def send_wrapper(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            HTTP_ACTIVE.labels(self.service).dec()
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            method = scope.get("method", "GET")
            HTTP_REQUESTS.labels(self.service, template, method, str(status)).inc()
            HTTP_DURATION.labels(self.service, template, method).observe(time.perf_counter() - start)
