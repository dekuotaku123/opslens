"""Request/response schemas for /api/v1."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.config import AgentMode
from app.diagnostics import catalog

T = TypeVar("T")
Severity = Literal["critical", "high", "medium", "low"]


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class IncidentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=3, max_length=4000)
    affected_service: str
    severity: Severity = "high"
    start_time: datetime | None = None
    end_time: datetime | None = None

    @field_validator("affected_service")
    @classmethod
    def known_service(cls, value: str) -> str:
        if value not in catalog.SERVICES:
            raise ValueError(f"unknown service; expected one of {sorted(catalog.SERVICES)}")
        return value

    @model_validator(mode="after")
    def window(self) -> IncidentCreate:
        now = datetime.now(UTC)
        for name in ("start_time", "end_time"):
            value = getattr(self, name)
            if value is not None and value.tzinfo is None:
                setattr(self, name, value.replace(tzinfo=UTC))  # naive timestamps are treated as UTC
        if self.start_time is None:
            self.start_time = (self.end_time or now) - timedelta(minutes=15)
        if self.end_time is not None and self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        if self.start_time > now + timedelta(minutes=5):
            raise ValueError("start_time cannot be in the future")
        if self.end_time is not None and self.end_time - self.start_time > timedelta(hours=24):
            raise ValueError("incident window cannot exceed 24 hours")
        return self


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: Any
    title: str
    description: str
    affected_service: str
    severity: str
    status: str
    start_time: datetime
    end_time: datetime | None
    created_at: datetime
    updated_at: datetime


class InvestigateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: AgentMode | None = Field(default=None, description="Defaults to AGENT_MODE; must be set explicitly "
                                                             "to use deterministic_demo when AGENT_MODE=live")


class InvestigationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: Any
    incident_id: Any
    status: str
    mode: str
    model_name: str | None
    current_node: str | None
    current_action: str | None
    rounds_completed: int
    tool_calls_used: int
    error: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    seq: int
    node: str
    event_type: str
    status: str
    summary: str
    tool_name: str | None
    arguments: dict[str, Any] | None
    duration_ms: int | None
    evidence_ids: list[str]
    error: str | None
    round: int
    created_at: datetime


class EvidenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    evidence_id: str
    incident_id: Any
    investigation_id: Any
    source_type: str
    source_name: str
    observed_at: datetime
    collected_at: datetime
    window_start: datetime | None
    window_end: datetime | None
    service_name: str | None
    query_description: str
    summary: str
    relevant_fields: dict[str, Any]
    signals: list[dict[str, Any]]
    source_reference: str
    tool_name: str
    round: int


class HypothesisOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    category: str
    service_name: str
    description: str
    origin: str
    status: str
    verification: str
    supporting_evidence_ids: list[str]
    contradicting_evidence_ids: list[str]
    missing_evidence: list[str]
    explanation: str
    round: int


class InvestigationDetail(BaseModel):
    investigation: InvestigationOut
    hypotheses: list[HypothesisOut]
    limits: dict[str, int]


class ScenarioRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline_seconds: int = Field(default=60, ge=20, le=600)
    fault_seconds: int = Field(default=90, ge=30, le=600)
    recovery_seconds: int = Field(default=75, ge=65, le=600)
    mode: AgentMode | None = None


class ScenarioStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    duration_seconds: int | None = Field(default=None, ge=30, le=900)
