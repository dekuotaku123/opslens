"""Evidence and deterministic signal schemas."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class SourceType(StrEnum):
    PROMETHEUS = "PROMETHEUS"
    LOKI = "LOKI"
    TEMPO = "TEMPO"
    DEPLOYMENT = "DEPLOYMENT"
    SERVICE_HEALTH = "SERVICE_HEALTH"
    SYSTEM_CORRELATION = "SYSTEM_CORRELATION"


# Primary sources can independently support a hypothesis. SYSTEM_CORRELATION is
# derived from other evidence and is never counted as an independent source.
PRIMARY_SOURCES = frozenset(
    {SourceType.PROMETHEUS, SourceType.LOKI, SourceType.TEMPO, SourceType.DEPLOYMENT, SourceType.SERVICE_HEALTH}
)


class SignalKind(StrEnum):
    LATENCY_ELEVATED = "latency_elevated"
    LATENCY_NORMAL = "latency_normal"
    ERROR_RATE_ELEVATED = "error_rate_elevated"
    ERROR_RATE_NORMAL = "error_rate_normal"
    TRAFFIC_DROPPED = "traffic_dropped"
    POOL_SATURATED = "pool_saturated"
    POOL_WAIT_ELEVATED = "pool_wait_elevated"
    POOL_NORMAL = "pool_normal"
    POOL_TIMEOUT_LOGS = "pool_timeout_logs"
    POOL_ACQUIRE_SLOW = "pool_acquire_slow"
    MEMORY_ELEVATED = "memory_elevated"
    MEMORY_NORMAL = "memory_normal"
    MEMORY_WARNING_LOGS = "memory_warning_logs"
    QUEUE_BACKLOG_GROWING = "queue_backlog_growing"
    QUEUE_NORMAL = "queue_normal"
    WORKER_PAUSED = "worker_paused"
    WORKER_STALL_LOGS = "worker_stall_logs"
    WORKER_PROCESSING_SLOW = "worker_processing_slow"
    SLOW_SPAN_DOMINANT = "slow_span_dominant"
    DB_QUERY_FANOUT = "db_query_fanout"
    ERROR_TRACES = "error_traces"
    ERROR_LOGS = "error_logs"
    DOWNSTREAM_ERROR_LOGS = "downstream_error_logs"
    SLOW_OPERATION_LOGS = "slow_operation_logs"
    VERSION_CHANGE_OBSERVED = "version_change_observed"
    DEPLOYMENT_PRECEDED_INCIDENT = "deployment_preceded_incident"
    NO_RECENT_DEPLOYMENT = "no_recent_deployment"
    SERVICE_UNHEALTHY = "service_unhealthy"
    SERVICE_HEALTHY = "service_healthy"
    DOWNSTREAM_ATTRIBUTION = "downstream_attribution"


class Signal(BaseModel):
    """A deterministic, machine-checkable observation extracted from evidence."""

    kind: SignalKind
    service: str
    strength: Literal["strong", "weak"]
    detail: str = Field(max_length=300)


class EvidenceDraft(BaseModel):
    """Produced by a diagnostic tool; becomes an Evidence record once persisted."""

    source_type: SourceType
    source_name: str
    observed_at: datetime
    window_start: datetime | None = None
    window_end: datetime | None = None
    service_name: str | None = None
    query_description: str = Field(max_length=500)
    summary: str = Field(max_length=600)
    relevant_fields: dict[str, Any] = Field(default_factory=dict)
    signals: list[Signal] = Field(default_factory=list)
    source_reference: str


class EvidenceRecord(EvidenceDraft):
    evidence_id: str
    incident_id: str
    investigation_id: str
    collected_at: datetime
    tool_name: str
    round: int = 0
