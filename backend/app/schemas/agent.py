"""Agent state, planning, hypothesis and report schemas."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.evidence import EvidenceDraft, EvidenceRecord


class HypothesisCategory(StrEnum):
    SERVICE_LATENCY_REGRESSION = "service_latency_regression"
    DB_POOL_CONTENTION = "db_pool_contention"
    MEMORY_PRESSURE = "memory_pressure"
    QUEUE_BACKLOG = "queue_backlog"
    DEPLOYMENT_REGRESSION = "deployment_regression"
    DEPENDENCY_FAILURE = "dependency_failure"


class Verification(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNVERIFIED = "UNVERIFIED"


VERIFICATION_RANK = {Verification.HIGH: 3, Verification.MEDIUM: 2, Verification.LOW: 1, Verification.UNVERIFIED: 0}


class PlannedToolCall(BaseModel):
    tool_name: str = Field(max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="", max_length=300)
    expected_value: str = Field(default="", max_length=300)
    related_hypothesis: str | None = Field(default=None, max_length=160)


class ToolExecution(BaseModel):
    tool_name: str
    arguments: dict[str, Any]
    status: Literal["completed", "failed", "skipped"]
    round: int
    reason: str = ""
    duration_ms: int = 0
    summary: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    error: str | None = None


class HypothesisState(BaseModel):
    category: HypothesisCategory
    service: str
    description: str = Field(max_length=600)
    origin: Literal["rule", "llm"]
    status: Literal["candidate", "verified", "rejected", "unverified"] = "candidate"
    verification: Verification = Verification.UNVERIFIED
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    explanation: str = ""
    independent_sources: list[str] = Field(default_factory=list)
    round: int = 0

    @property
    def key(self) -> tuple[str, str]:
        return (self.category.value, self.service)


class StagedEvidence(BaseModel):
    tool_name: str
    execution_index: int
    draft: EvidenceDraft


class InvestigationState(BaseModel):
    """Typed LangGraph state. Only plain data lives here (no clients)."""

    incident_id: str
    investigation_id: str
    incident_title: str
    incident_description: str
    affected_service: str
    severity: str
    start_time: datetime
    end_time: datetime
    service_inventory: list[str]
    investigation_round: int = 0
    investigation_plan: list[PlannedToolCall] = Field(default_factory=list)
    pending_plan: list[PlannedToolCall] = Field(default_factory=list)
    executed_tools: list[ToolExecution] = Field(default_factory=list)
    collected_evidence: list[EvidenceRecord] = Field(default_factory=list)
    staged_evidence: list[StagedEvidence] = Field(default_factory=list)
    deferred_calls: list[PlannedToolCall] = Field(default_factory=list)
    unrecorded_executions: list[int] = Field(default_factory=list)
    candidate_hypotheses: list[HypothesisState] = Field(default_factory=list)
    rejected_hypotheses: list[HypothesisState] = Field(default_factory=list)
    verified_hypotheses: list[HypothesisState] = Field(default_factory=list)
    needs_more_evidence: bool = False
    evidence_interpretation: str = ""
    final_report: dict[str, Any] | None = None
    execution_status: Literal["running", "completed", "failed"] = "running"
    error: str | None = None
    tool_calls_used: int = 0

    def all_hypotheses(self) -> list[HypothesisState]:
        return [*self.verified_hypotheses, *self.candidate_hypotheses, *self.rejected_hypotheses]


# ------------------------------------------------------------------ LLM output schemas
class LLMPlanStep(BaseModel):
    tool_name: str = Field(description="One of the listed tool names")
    arguments: dict[str, Any] = Field(description="Arguments matching the tool's argument schema")
    reason: str = Field(description="Why this step is useful (one sentence)", max_length=300)
    expected_value: str = Field(description="What the result will tell us (one sentence)", max_length=300)
    related_hypothesis: str | None = Field(default=None, max_length=160)


class LLMPlan(BaseModel):
    steps: list[LLMPlanStep] = Field(max_length=8)


class LLMHypothesis(BaseModel):
    category: HypothesisCategory
    service: str
    description: str = Field(max_length=400)
    supporting_evidence_ids: list[str] = Field(default_factory=list, max_length=8)


class LLMHypothesisSet(BaseModel):
    interpretation: str = Field(description="2-4 sentence interpretation of the evidence", max_length=800)
    hypotheses: list[LLMHypothesis] = Field(max_length=6)


class LLMReportNarrative(BaseModel):
    title: str = Field(max_length=160)
    root_cause_summary: str = Field(max_length=900)
    remediation: list[str] = Field(max_length=6)
    verification_steps: list[str] = Field(max_length=6)
    remaining_uncertainty: list[str] = Field(max_length=6)
    cited_evidence_ids: list[str] = Field(max_length=16)
