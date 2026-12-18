"""Investigation lifecycle: start (with duplicate protection), background
execution of the LangGraph agent, persistence of results, restart recovery."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.agents.graph import AgentDeps, build_graph
from app.agents.llm import LLMCallInfo, OllamaLLM, ollama_status
from app.agents.planner import DeterministicPlanner, LLMPlanner, Planner
from app.agents.recorder import DBRecorder
from app.core.config import AgentMode, Settings
from app.core.errors import APIError, not_found
from app.database import models as m
from app.database.session import Database
from app.diagnostics import catalog
from app.diagnostics.registry import ToolRegistry
from app.schemas.agent import InvestigationState

log = logging.getLogger("opslens.investigations")


class InvestigationService:
    def __init__(self, settings: Settings, db: Database, http: httpx.AsyncClient, registry: ToolRegistry) -> None:
        self.settings = settings
        self.db = db
        self.http = http
        self.registry = registry
        self.tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._slots = asyncio.Semaphore(settings.agent_max_concurrent_investigations)
        self.planner_factory: Any = None  # test hook: (settings, recorder) -> Planner

    async def recover_interrupted(self) -> int:
        """Investigations cannot resume mid-graph after a restart; mark them failed (honestly)."""
        async with self.db.sessions() as session, session.begin():
            result = await session.execute(
                update(m.Investigation).where(m.Investigation.status.in_(("pending", "running")))
                .values(status="failed", error="interrupted by backend restart; re-run the investigation",
                        completed_at=datetime.now(UTC)).returning(m.Investigation.incident_id))
            incident_ids = [r[0] for r in result.all()]
            if incident_ids:
                await session.execute(update(m.Incident).where(m.Incident.id.in_(incident_ids))
                                      .values(status="failed"))
        return len(incident_ids)

    async def start(self, incident_id: uuid.UUID, mode: AgentMode | None = None) -> m.Investigation:
        mode = mode or self.settings.agent_mode
        async with self.db.sessions() as session:
            incident = await session.get(m.Incident, incident_id)
            if incident is None:
                raise not_found("incident", incident_id)
        if mode == AgentMode.LIVE:
            status = await ollama_status(self.settings, self.http)
            if not status["reachable"]:
                raise APIError(503, "llm_unavailable", status["error"] or "Ollama is not reachable",
                               {"hint": "start Ollama or set AGENT_MODE=deterministic_demo explicitly"})
            if not status["model_installed"]:
                raise APIError(503, "llm_model_missing",
                               f"model '{self.settings.ollama_model}' is not installed in Ollama",
                               {"hint": f"ollama pull {self.settings.ollama_model}"})
        investigation = m.Investigation(
            incident_id=incident_id, status="pending", mode=mode.value,
            model_name=self.settings.ollama_model if mode == AgentMode.LIVE else None)
        try:
            async with self.db.sessions() as session, session.begin():
                session.add(investigation)
                await session.flush()
                await session.execute(update(m.Incident).where(m.Incident.id == incident_id)
                                      .values(status="investigating"))
        except IntegrityError:
            raise APIError(409, "investigation_in_progress",
                           "an investigation for this incident is already pending or running") from None
        task = asyncio.create_task(self._run(investigation.id, mode))
        self.tasks[investigation.id] = task
        task.add_done_callback(lambda _: self.tasks.pop(investigation.id, None))
        return investigation

    def _planner(self, mode: AgentMode, recorder: DBRecorder) -> Planner:
        if self.planner_factory is not None:
            return self.planner_factory(self.settings, recorder)  # type: ignore[no-any-return]
        if mode == AgentMode.DETERMINISTIC_DEMO:
            return DeterministicPlanner()

        async def observe(info: LLMCallInfo) -> None:
            await recorder.event("llm", "llm_call", "completed",
                                 f"{info.model}: {info.purpose} ({info.attempts} attempt(s))",
                                 duration_ms=info.duration_ms)

        return LLMPlanner(OllamaLLM(self.settings), observer=observe)

    async def _run(self, investigation_id: uuid.UUID, mode: AgentMode) -> None:
        async with self.db.sessions() as session:
            inv = await session.get(m.Investigation, investigation_id)
            assert inv is not None
            incident = await session.get(m.Incident, inv.incident_id)
            assert incident is not None
        recorder = DBRecorder(self.db.sessions, str(incident.id), str(investigation_id))
        if self._slots.locked():
            await recorder.event("queue", "node", "pending", "waiting for a free investigation slot")
        async with self._slots:
            started = datetime.now(UTC)
            async with self.db.sessions() as session, session.begin():
                await session.execute(update(m.Investigation).where(m.Investigation.id == investigation_id)
                                      .values(status="running", started_at=started))
            state = InvestigationState(
                incident_id=str(incident.id), investigation_id=str(investigation_id),
                incident_title=incident.title, incident_description=incident.description,
                affected_service=incident.affected_service, severity=incident.severity,
                start_time=incident.start_time, end_time=incident.end_time or datetime.now(UTC),
                service_inventory=catalog.app_services())
            final: InvestigationState | None = None
            error: str | None = None
            try:
                deps = AgentDeps(settings=self.settings, registry=self.registry,
                                 planner=self._planner(mode, recorder), recorder=recorder, http=self.http,
                                 readonly_sessions=self.db.readonly_sessions, started_at=started,
                                 detection_time=incident.created_at)
                graph = build_graph(deps)
                result = await graph.ainvoke(state, config={"recursion_limit": 80})
                final = result if isinstance(result, InvestigationState) else InvestigationState.model_validate(
                    result)
                error = final.error
            except asyncio.CancelledError:
                error = "cancelled (backend shutdown)"
                raise
            except Exception as exc:
                log.exception("investigation crashed", extra={"investigation_id": str(investigation_id)})
                error = f"{type(exc).__name__}: {str(exc)[:400]}"
            finally:
                await self._finish(investigation_id, incident.id, final, error)

    async def _finish(self, investigation_id: uuid.UUID, incident_id: uuid.UUID, final: InvestigationState | None,
                      error: str | None) -> None:
        ok = final is not None and final.execution_status == "completed" and final.final_report is not None
        async with self.db.sessions() as session, session.begin():
            if ok:
                assert final is not None and final.final_report is not None
                report = final.final_report
                root = report.get("root_cause") or {}
                session.add(m.Report(investigation_id=investigation_id, incident_id=incident_id,
                                     verification=report["verification_category"],
                                     root_cause_category=root.get("category"),
                                     root_cause_service=root.get("service"),
                                     narrative_source=report["narrative_source"], content=report))
            await session.execute(update(m.Investigation).where(m.Investigation.id == investigation_id).values(
                status="completed" if ok else "failed", error=None if ok else (error or "investigation failed"),
                completed_at=datetime.now(UTC), current_node="complete" if ok else "failed",
                current_action="Investigation complete" if ok else (error or "failed")[:300],
                rounds_completed=final.investigation_round if final else 0,
                tool_calls_used=final.tool_calls_used if final else 0))
            await session.execute(update(m.Incident).where(m.Incident.id == incident_id)
                                  .values(status="completed" if ok else "failed"))

    async def wait(self, investigation_id: uuid.UUID, timeout: float = 600) -> None:
        task = self.tasks.get(investigation_id)
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

    async def shutdown(self) -> None:
        for task in list(self.tasks.values()):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    async def latest_for_incident(self, incident_id: uuid.UUID) -> m.Investigation | None:
        async with self.db.sessions() as session:
            return (await session.execute(
                select(m.Investigation).where(m.Investigation.incident_id == incident_id)
                .order_by(m.Investigation.created_at.desc()).limit(1))).scalar_one_or_none()
