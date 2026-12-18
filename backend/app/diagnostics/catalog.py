"""Configured service inventory and dependency graph.

This mirrors the real communication implemented in services/opslens_services:
  order-service  --HTTP GET /users/{id}-->      user-service
  order-service  --HTTP POST /payments-->       payment-service
  payment-service --XADD payments:settlement--> redis --> payment-worker (XREADGROUP)
  every app service uses PostgreSQL (shop database).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.diagnostics.metric_templates import MetricName


@dataclass(frozen=True)
class ServiceInfo:
    id: str
    display_name: str
    kind: str  # "http" | "worker" | "datastore"
    description: str
    metrics: frozenset[MetricName] = field(default_factory=frozenset)


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    protocol: str
    operation: str
    sync: bool = True


_HTTP = frozenset(
    {
        MetricName.REQUEST_RATE,
        MetricName.ERROR_RATE,
        MetricName.LATENCY_P50,
        MetricName.LATENCY_P95,
        MetricName.LATENCY_P99,
        MetricName.MEMORY_RSS,
        MetricName.DB_POOL_UTILIZATION,
        MetricName.DB_POOL_WAIT_P95,
    }
)
_WORKER = frozenset(
    {
        MetricName.MEMORY_RSS,
        MetricName.DB_POOL_UTILIZATION,
        MetricName.DB_POOL_WAIT_P95,
        MetricName.QUEUE_BACKLOG,
        MetricName.QUEUE_PENDING,
        MetricName.QUEUE_OLDEST_AGE,
        MetricName.WORKER_PROCESSING_P95,
    }
)

SERVICES: dict[str, ServiceInfo] = {
    "order-service": ServiceInfo("order-service", "Order Service", "http", "Checkout orchestration", _HTTP),
    "user-service": ServiceInfo("user-service", "User Service", "http", "User lookups", _HTTP),
    "payment-service": ServiceInfo(
        "payment-service", "Payment Service", "http", "Payment authorisation + settlement enqueue", _HTTP
    ),
    "payment-worker": ServiceInfo(
        "payment-worker", "Payment Worker", "worker", "Redis Streams settlement consumer", _WORKER
    ),
}
DATASTORES: dict[str, ServiceInfo] = {
    "postgres": ServiceInfo("postgres", "PostgreSQL", "datastore", "Shop database"),
    "redis": ServiceInfo("redis", "Redis", "datastore", "Settlement stream (payments:settlement)"),
}

EDGES: tuple[Edge, ...] = (
    Edge("order-service", "user-service", "http", "GET /users/{user_id}"),
    Edge("order-service", "payment-service", "http", "POST /payments"),
    Edge("order-service", "postgres", "sql", "orders insert/update"),
    Edge("user-service", "postgres", "sql", "users select"),
    Edge("payment-service", "postgres", "sql", "payments insert"),
    Edge("payment-service", "redis", "redis-stream", "XADD payments:settlement", sync=False),
    Edge("payment-service", "payment-worker", "redis-stream", "settlement via payments:settlement", sync=False),
    Edge("payment-worker", "redis", "redis-stream", "XREADGROUP/XACK settlement-workers"),
    Edge("payment-worker", "postgres", "sql", "payments settle update"),
)

ENTRYPOINT = "order-service"


def app_services() -> list[str]:
    return list(SERVICES)


def downstream_of(service: str, include_datastores: bool = False) -> list[str]:
    return [
        e.target
        for e in EDGES
        if e.source == service and (include_datastores or e.target in SERVICES)
    ]


def upstream_of(service: str) -> list[str]:
    return [e.source for e in EDGES if e.target == service]


def supports_metric(service: str, metric: MetricName) -> bool:
    info = SERVICES.get(service)
    return info is not None and metric in info.metrics


def graph_payload() -> dict[str, object]:
    nodes = [
        {"id": s.id, "label": s.display_name, "kind": s.kind, "description": s.description}
        for s in (*SERVICES.values(), *DATASTORES.values())
    ]
    edges = [
        {"source": e.source, "target": e.target, "protocol": e.protocol, "operation": e.operation, "sync": e.sync}
        for e in EDGES
    ]
    return {"entrypoint": ENTRYPOINT, "nodes": nodes, "edges": edges}
