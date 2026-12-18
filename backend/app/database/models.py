"""OpsLens persistence model (SQLAlchemy 2.x, PostgreSQL)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


TS = DateTime(timezone=True)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("severity IN ('critical','high','medium','low')", name="ck_incident_severity"),
        CheckConstraint("status IN ('open','investigating','completed','failed')", name="ck_incident_status"),
        CheckConstraint("end_time IS NULL OR end_time > start_time", name="ck_incident_window"),
        Index("ix_incidents_created_at", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    affected_service: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open")
    start_time: Mapped[datetime] = mapped_column(TS)
    end_time: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)


class Investigation(Base):
    __tablename__ = "investigations"
    __table_args__ = (
        CheckConstraint("status IN ('pending','running','completed','failed')", name="ck_investigation_status"),
        CheckConstraint("mode IN ('live','deterministic_demo')", name="ck_investigation_mode"),
        # At most one active investigation per incident (duplicate protection).
        Index(
            "uq_investigations_active_incident",
            "incident_id",
            unique=True,
            postgresql_where=text("status IN ('pending','running')"),
        ),
        Index("ix_investigations_incident", "incident_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    mode: Mapped[str] = mapped_column(String(24))
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    current_node: Mapped[str | None] = mapped_column(String(64), nullable=True)
    current_action: Mapped[str | None] = mapped_column(String(300), nullable=True)
    rounds_completed: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls_used: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class InvestigationEvent(Base):
    __tablename__ = "investigation_events"
    __table_args__ = (
        UniqueConstraint("investigation_id", "seq", name="uq_event_seq"),
        CheckConstraint(
            "status IN ('pending','running','completed','failed','skipped')", name="ck_event_status"
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    investigation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigations.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    summary: Mapped[str] = mapped_column(String(500))
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    arguments: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    round: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('PROMETHEUS','LOKI','TEMPO','DEPLOYMENT','SERVICE_HEALTH','SYSTEM_CORRELATION')",
            name="ck_evidence_source_type",
        ),
        Index("ix_evidence_investigation", "investigation_id"),
        Index("ix_evidence_incident", "incident_id"),
    )
    evidence_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    investigation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigations.id", ondelete="CASCADE"))
    source_type: Mapped[str] = mapped_column(String(24))
    source_name: Mapped[str] = mapped_column(String(64))
    observed_at: Mapped[datetime] = mapped_column(TS)
    collected_at: Mapped[datetime] = mapped_column(TS)
    window_start: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    window_end: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    service_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    query_description: Mapped[str] = mapped_column(String(500))
    summary: Mapped[str] = mapped_column(String(600))
    relevant_fields: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    signals: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    source_reference: Mapped[str] = mapped_column(Text)
    tool_name: Mapped[str] = mapped_column(String(64))
    round: Mapped[int] = mapped_column(Integer, default=0)


class Hypothesis(Base):
    __tablename__ = "hypotheses"
    __table_args__ = (
        CheckConstraint("status IN ('candidate','verified','rejected','unverified')", name="ck_hypothesis_status"),
        CheckConstraint(
            "verification IN ('HIGH','MEDIUM','LOW','UNVERIFIED')", name="ck_hypothesis_verification"
        ),
        UniqueConstraint("investigation_id", "category", "service_name", name="uq_hypothesis_key"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    investigation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigations.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(48))
    service_name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(600))
    origin: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    verification: Mapped[str] = mapped_column(String(16))
    supporting_evidence_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    contradicting_evidence_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    missing_evidence: Mapped[list[str]] = mapped_column(JSONB, default=list)
    explanation: Mapped[str] = mapped_column(Text, default="")
    round: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE"), unique=True
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    verification: Mapped[str] = mapped_column(String(16))
    root_cause_category: Mapped[str | None] = mapped_column(String(48), nullable=True)
    root_cause_service: Mapped[str | None] = mapped_column(String(64), nullable=True)
    narrative_source: Mapped[str] = mapped_column(String(24))
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class DeploymentEvent(Base):
    __tablename__ = "deployment_events"
    __table_args__ = (
        Index("ix_deployments_service_time", "service_name", "deployment_timestamp"),
        CheckConstraint("commit_sha ~ '^[0-9a-f]{7,40}$'", name="ck_deployment_sha"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    service_name: Mapped[str] = mapped_column(String(64))
    version: Mapped[str] = mapped_column(String(32))
    deployment_timestamp: Mapped[datetime] = mapped_column(TS)
    commit_sha: Mapped[str] = mapped_column(String(40))
    change_summary: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class ScenarioRun(Base):
    __tablename__ = "scenario_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running','stopped','completed','failed','reset','expired')", name="ck_scenario_status"
        ),
        Index("ix_scenario_runs_scenario", "scenario_id", "started_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    scenario_id: Mapped[str] = mapped_column(String(48))
    run_type: Mapped[str] = mapped_column(String(16))  # manual | full_demo
    status: Mapped[str] = mapped_column(String(16))
    phase: Mapped[str | None] = mapped_column(String(48), nullable=True)
    started_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True
    )
    observations: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
