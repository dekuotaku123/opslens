"""Persistence of agent activity: events (audit timeline), evidence, hypotheses.

`Recorder` is the protocol the graph depends on; `DBRecorder` writes to
PostgreSQL, `MemoryRecorder` is used by deterministic agent tests.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import models as m
from app.schemas.agent import HypothesisState
from app.schemas.evidence import EvidenceDraft, EvidenceRecord


def new_evidence_id() -> str:
    return f"ev_{secrets.token_hex(4)}"


class Recorder(Protocol):
    async def event(self, node: str, event_type: str, status: str, summary: str, **fields: Any) -> None: ...
    async def progress(self, node: str, action: str, rounds: int | None = None,
                       tool_calls: int | None = None) -> None: ...
    async def persist_evidence(self, drafts: list[EvidenceDraft], tool_name: str,
                               round_no: int) -> list[EvidenceRecord]: ...
    async def save_hypotheses(self, hypotheses: list[HypothesisState]) -> None: ...
    async def timeline(self) -> list[dict[str, Any]]: ...


def _records(drafts: list[EvidenceDraft], incident_id: str, investigation_id: str, tool_name: str,
             round_no: int) -> list[EvidenceRecord]:
    now = datetime.now(UTC)
    return [EvidenceRecord(**d.model_dump(), evidence_id=new_evidence_id(), incident_id=incident_id,
                           investigation_id=investigation_id, collected_at=now, tool_name=tool_name,
                           round=round_no) for d in drafts]


class MemoryRecorder:
    def __init__(self, incident_id: str, investigation_id: str) -> None:
        self.incident_id, self.investigation_id = incident_id, investigation_id
        self.events: list[dict[str, Any]] = []
        self.evidence: list[EvidenceRecord] = []
        self.hypotheses: list[HypothesisState] = []
        self.progress_log: list[tuple[str, str]] = []

    async def event(self, node: str, event_type: str, status: str, summary: str, **fields: Any) -> None:
        self.events.append({"seq": len(self.events) + 1, "node": node, "event_type": event_type,
                            "status": status, "summary": summary, "created_at": datetime.now(UTC).isoformat(),
                            **fields})

    async def progress(self, node: str, action: str, rounds: int | None = None,
                       tool_calls: int | None = None) -> None:
        self.progress_log.append((node, action))

    async def persist_evidence(self, drafts: list[EvidenceDraft], tool_name: str,
                               round_no: int) -> list[EvidenceRecord]:
        records = _records(drafts, self.incident_id, self.investigation_id, tool_name, round_no)
        self.evidence.extend(records)
        return records

    async def save_hypotheses(self, hypotheses: list[HypothesisState]) -> None:
        self.hypotheses = list(hypotheses)

    async def timeline(self) -> list[dict[str, Any]]:
        return [{"time": e["created_at"], "node": e["node"], "status": e["status"], "summary": e["summary"],
                 "tool_name": e.get("tool_name")} for e in self.events if e["status"] != "running"]


class DBRecorder:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], incident_id: str,
                 investigation_id: str) -> None:
        self.sessions = sessions
        self.incident_id = incident_id
        self.investigation_id = investigation_id
        self._inv_uuid = uuid.UUID(investigation_id)
        self._seq: int | None = None

    async def _next_seq(self, session: AsyncSession) -> int:
        if self._seq is None:
            current = (await session.execute(
                select(func.coalesce(func.max(m.InvestigationEvent.seq), 0))
                .where(m.InvestigationEvent.investigation_id == self._inv_uuid))).scalar_one()
            self._seq = int(current)
        self._seq += 1
        return self._seq

    async def event(self, node: str, event_type: str, status: str, summary: str, **fields: Any) -> None:
        async with self.sessions() as session, session.begin():
            session.add(m.InvestigationEvent(
                investigation_id=self._inv_uuid, seq=await self._next_seq(session), node=node,
                event_type=event_type, status=status, summary=summary[:500],
                tool_name=fields.get("tool_name"), arguments=fields.get("arguments"),
                duration_ms=fields.get("duration_ms"), evidence_ids=fields.get("evidence_ids") or [],
                error=(fields.get("error") or None), round=fields.get("round", 0)))

    async def progress(self, node: str, action: str, rounds: int | None = None,
                       tool_calls: int | None = None) -> None:
        values: dict[str, Any] = {"current_node": node, "current_action": action[:300]}
        if rounds is not None:
            values["rounds_completed"] = rounds
        if tool_calls is not None:
            values["tool_calls_used"] = tool_calls
        async with self.sessions() as session, session.begin():
            await session.execute(update(m.Investigation).where(m.Investigation.id == self._inv_uuid)
                                  .values(**values))

    async def persist_evidence(self, drafts: list[EvidenceDraft], tool_name: str,
                               round_no: int) -> list[EvidenceRecord]:
        records = _records(drafts, self.incident_id, self.investigation_id, tool_name, round_no)
        if not records:
            return records
        async with self.sessions() as session, session.begin():
            for r in records:
                session.add(m.Evidence(
                    evidence_id=r.evidence_id, incident_id=uuid.UUID(r.incident_id),
                    investigation_id=self._inv_uuid, source_type=r.source_type.value, source_name=r.source_name,
                    observed_at=r.observed_at, collected_at=r.collected_at, window_start=r.window_start,
                    window_end=r.window_end, service_name=r.service_name, query_description=r.query_description,
                    summary=r.summary, relevant_fields=r.relevant_fields,
                    signals=[s.model_dump(mode="json") for s in r.signals],
                    source_reference=r.source_reference, tool_name=tool_name, round=round_no))
        return records

    async def save_hypotheses(self, hypotheses: list[HypothesisState]) -> None:
        async with self.sessions() as session, session.begin():
            await session.execute(delete(m.Hypothesis).where(m.Hypothesis.investigation_id == self._inv_uuid))
            for h in hypotheses:
                session.add(m.Hypothesis(
                    investigation_id=self._inv_uuid, category=h.category.value, service_name=h.service,
                    description=h.description[:600], origin=h.origin, status=h.status,
                    verification=h.verification.value, supporting_evidence_ids=h.supporting_evidence_ids,
                    contradicting_evidence_ids=h.contradicting_evidence_ids,
                    missing_evidence=h.missing_evidence, explanation=h.explanation, round=h.round))

    async def timeline(self) -> list[dict[str, Any]]:
        async with self.sessions() as session:
            rows = (await session.execute(
                select(m.InvestigationEvent).where(m.InvestigationEvent.investigation_id == self._inv_uuid,
                                                   m.InvestigationEvent.status != "running")
                .order_by(m.InvestigationEvent.seq))).scalars().all()
        return [{"time": r.created_at.isoformat(), "node": r.node, "status": r.status, "summary": r.summary,
                 "tool_name": r.tool_name, "duration_ms": r.duration_ms} for r in rows]
