"""Approved PromQL templates. The agent selects a metric name and a validated
service id; it can never supply PromQL. Service ids are enum-validated before
substitution, so label values cannot be injected."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class MetricName(StrEnum):
    REQUEST_RATE = "request_rate"
    ERROR_RATE = "error_rate"
    LATENCY_P50 = "latency_p50"
    LATENCY_P95 = "latency_p95"
    LATENCY_P99 = "latency_p99"
    MEMORY_RSS = "memory_rss"
    DB_POOL_UTILIZATION = "db_pool_utilization"
    DB_POOL_WAIT_P95 = "db_pool_wait_p95"
    QUEUE_BACKLOG = "queue_backlog"
    QUEUE_PENDING = "queue_pending"
    QUEUE_OLDEST_AGE = "queue_oldest_age"
    WORKER_PROCESSING_P95 = "worker_processing_p95"


@dataclass(frozen=True)
class MetricTemplate:
    name: MetricName
    promql: str
    unit: str
    description: str


def _q(quantile: str) -> str:
    return (
        f"histogram_quantile({quantile}, sum by (le) "
        '(rate(http_server_request_duration_seconds_bucket{{service="{service}"}}[1m])))'
    )


TEMPLATES: dict[MetricName, MetricTemplate] = {
    MetricName.REQUEST_RATE: MetricTemplate(
        MetricName.REQUEST_RATE,
        'sum(rate(http_server_requests_total{{service="{service}"}}[1m]))',
        "req/s",
        "HTTP request rate",
    ),
    MetricName.ERROR_RATE: MetricTemplate(
        MetricName.ERROR_RATE,
        'sum(rate(http_server_requests_total{{service="{service}",status_code=~"5.."}}[1m])) '
        '/ clamp_min(sum(rate(http_server_requests_total{{service="{service}"}}[1m])), 1e-9)',
        "ratio",
        "Fraction of HTTP responses with 5xx status",
    ),
    MetricName.LATENCY_P50: MetricTemplate(MetricName.LATENCY_P50, _q("0.5"), "seconds", "p50 HTTP latency"),
    MetricName.LATENCY_P95: MetricTemplate(MetricName.LATENCY_P95, _q("0.95"), "seconds", "p95 HTTP latency"),
    MetricName.LATENCY_P99: MetricTemplate(MetricName.LATENCY_P99, _q("0.99"), "seconds", "p99 HTTP latency"),
    MetricName.MEMORY_RSS: MetricTemplate(
        MetricName.MEMORY_RSS,
        'max(service_process_resident_memory_bytes{{service="{service}"}})',
        "bytes",
        "Resident set size",
    ),
    MetricName.DB_POOL_UTILIZATION: MetricTemplate(
        MetricName.DB_POOL_UTILIZATION,
        'max(max_over_time(db_pool_checked_out{{service="{service}"}}[1m])) '
        '/ clamp_min(max(db_pool_capacity{{service="{service}"}}), 1)',
        "ratio",
        "Peak checked-out connections / pool capacity (1m)",
    ),
    MetricName.DB_POOL_WAIT_P95: MetricTemplate(
        MetricName.DB_POOL_WAIT_P95,
        "histogram_quantile(0.95, sum by (le) "
        '(rate(db_pool_acquire_duration_seconds_bucket{{service="{service}"}}[1m])))',
        "seconds",
        "p95 time to acquire a pooled DB connection",
    ),
    MetricName.QUEUE_BACKLOG: MetricTemplate(
        MetricName.QUEUE_BACKLOG,
        'max(redis_stream_consumer_lag{{service="{service}"}})',
        "messages",
        "Stream entries not yet delivered to the consumer group",
    ),
    MetricName.QUEUE_PENDING: MetricTemplate(
        MetricName.QUEUE_PENDING,
        'max(redis_stream_pending_messages{{service="{service}"}})',
        "messages",
        "Delivered but unacknowledged entries",
    ),
    MetricName.QUEUE_OLDEST_AGE: MetricTemplate(
        MetricName.QUEUE_OLDEST_AGE,
        'max(redis_stream_oldest_unprocessed_age_seconds{{service="{service}"}})',
        "seconds",
        "Age of the oldest unprocessed stream entry",
    ),
    MetricName.WORKER_PROCESSING_P95: MetricTemplate(
        MetricName.WORKER_PROCESSING_P95,
        "histogram_quantile(0.95, sum by (le) "
        '(rate(worker_processing_duration_seconds_bucket{{service="{service}"}}[1m])))',
        "seconds",
        "p95 per-message processing time",
    ),
}


def render(metric: MetricName, service: str) -> str:
    return TEMPLATES[metric].promql.format(service=service)
