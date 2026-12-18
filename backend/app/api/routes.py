"""/api/v1 routes."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select

from app.agents.llm import LLMError, OllamaLLM, ollama_status
from app.core.errors import APIError, not_found
from app.database import models as m
from app.diagnostics import catalog
from app.schemas.api import (
    EventOut,
    EvidenceOut,
    HypothesisOut,
    IncidentCreate,
    IncidentOut,
    InvestigateRequest,
    InvestigationDetail,
    InvestigationOut,
    Page,
    ScenarioRunRequest,
    ScenarioStartRequest,
)
from app.services.scenarios import SCENARIOS, describe, run_dict

router = APIRouter(prefix="/api/v1")


def c(request: Request) -> Any:
    return request.app.state.container


# ------------------------------------------------------------------ health
@router.get("/health", tags=["health"])
async def health(request: Request) -> dict[str, Any]:
    s = c(request).settings
    return {"status": "ok", "service": "opslens-backend", "environment": s.environment,
            "agent_mode": s.agent_mode.value, "fault_injection_enabled": s.faults_allowed}


@router.get("/health/dependencies", tags=["health"])
async def health_dependencies(request: Request) -> dict[str, Any]:
    return await c(request).platform.dependencies()  # type: ignore[no-any-return]


# ------------------------------------------------------------------ services
@router.get("/services", tags=["services"])
async def list_services(request: Request) -> dict[str, Any]:
    health = await c(request).platform.service_health()
    return {"items": [{"id": s.id, "display_name": s.display_name, "kind": s.kind, "description": s.description,
                       "depends_on": catalog.downstream_of(s.id, include_datastores=True),
                       "metrics": sorted(m.value for m in s.metrics), "health": health.get(s.id)}
                      for s in catalog.SERVICES.values()]}


@router.get("/services/dependencies", tags=["services"])
async def service_dependencies() -> dict[str, Any]:
    return catalog.graph_payload()


@router.get("/services/{service_id}", tags=["services"])
async def get_service(service_id: str, request: Request) -> dict[str, Any]:
    info = catalog.SERVICES.get(service_id)
    if info is None:
        raise not_found("service", service_id)
    health = await c(request).platform.service_health()
    return {"id": info.id, "display_name": info.display_name, "kind": info.kind, "description": info.description,
            "depends_on": catalog.downstream_of(info.id, include_datastores=True),
            "called_by": catalog.upstream_of(info.id), "metrics": sorted(m.value for m in info.metrics),
            "health": health.get(info.id)}


# ------------------------------------------------------------------ metrics
@router.get("/metrics/summary", tags=["metrics"])
async def metrics_summary(request: Request) -> dict[str, Any]:
    return await c(request).platform.metrics_summary()  # type: ignore[no-any-return]


@router.get("/metrics/services/{service_id}", tags=["metrics"])
async def service_metrics(service_id: str, request: Request,
                          minutes: int = Query(default=30, ge=5, le=360)) -> dict[str, Any]:
    return await c(request).platform.service_series(service_id, minutes)  # type: ignore[no-any-return]


# ------------------------------------------------------------------ incidents
async def _incident(request: Request, incident_id: uuid.UUID) -> m.Incident:
    async with c(request).db.sessions() as session:
        incident = await session.get(m.Incident, incident_id)
    if incident is None:
        raise not_found("incident", incident_id)
    return incident


@router.post("/incidents", status_code=201, response_model=IncidentOut, tags=["incidents"])
async def create_incident(body: IncidentCreate, request: Request) -> m.Incident:
    incident = m.Incident(title=body.title, description=body.description, affected_service=body.affected_service,
                          severity=body.severity, status="open", start_time=body.start_time, end_time=body.end_time)
    async with c(request).db.sessions() as session, session.begin():
        session.add(incident)
    return incident


@router.get("/incidents", response_model=Page[IncidentOut], tags=["incidents"])
async def list_incidents(request: Request, limit: int = Query(default=20, ge=1, le=100),
                         offset: int = Query(default=0, ge=0),
                         status: str | None = Query(default=None, pattern="^(open|investigating|completed|failed)$"),
                         ) -> dict[str, Any]:
    query = select(m.Incident)
    count = select(func.count()).select_from(m.Incident)
    if status:
        query, count = query.where(m.Incident.status == status), count.where(m.Incident.status == status)
    async with c(request).db.sessions() as session:
        total = (await session.execute(count)).scalar_one()
        items = (await session.execute(query.order_by(m.Incident.created_at.desc()).limit(limit).offset(offset))
                 ).scalars().all()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/incidents/{incident_id}", response_model=IncidentOut, tags=["incidents"])
async def get_incident(incident_id: uuid.UUID, request: Request) -> m.Incident:
    return await _incident(request, incident_id)


# ------------------------------------------------------------------ investigations
@router.post("/incidents/{incident_id}/investigate", status_code=202, response_model=InvestigationOut,
             tags=["investigations"])
async def investigate(incident_id: uuid.UUID, request: Request,
                      body: InvestigateRequest | None = None) -> m.Investigation:
    return await c(request).investigations.start(incident_id, body.mode if body else None)  # type: ignore[no-any-return]


async def _latest_investigation(request: Request, incident_id: uuid.UUID) -> m.Investigation:
    await _incident(request, incident_id)
    inv = await c(request).investigations.latest_for_incident(incident_id)
    if inv is None:
        raise APIError(404, "not_found", "no investigation exists for this incident")
    return inv  # type: ignore[no-any-return]


@router.get("/incidents/{incident_id}/investigation", response_model=InvestigationDetail, tags=["investigations"])
async def get_investigation(incident_id: uuid.UUID, request: Request) -> dict[str, Any]:
    inv = await _latest_investigation(request, incident_id)
    async with c(request).db.sessions() as session:
        hyps = (await session.execute(select(m.Hypothesis).where(m.Hypothesis.investigation_id == inv.id)
                                      .order_by(m.Hypothesis.verification, m.Hypothesis.category))).scalars().all()
    s = c(request).settings
    return {"investigation": InvestigationOut.model_validate(inv),
            "hypotheses": [HypothesisOut.model_validate(h) for h in hyps],
            "limits": {"max_rounds": s.agent_max_rounds, "max_tool_calls": s.agent_max_tool_calls,
                       "max_steps_per_round": s.agent_max_steps_per_round}}


@router.get("/investigations", response_model=Page[InvestigationOut], tags=["investigations"])
async def list_investigations(request: Request, limit: int = Query(default=10, ge=1, le=100),
                              offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
    async with c(request).db.sessions() as session:
        total = (await session.execute(select(func.count()).select_from(m.Investigation))).scalar_one()
        items = (await session.execute(select(m.Investigation).order_by(m.Investigation.created_at.desc())
                                       .limit(limit).offset(offset))).scalars().all()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/incidents/{incident_id}/events", response_model=Page[EventOut], tags=["investigations"])
async def list_events(incident_id: uuid.UUID, request: Request, after_seq: int = Query(default=0, ge=0),
                      limit: int = Query(default=200, ge=1, le=500)) -> dict[str, Any]:
    inv = await _latest_investigation(request, incident_id)
    async with c(request).db.sessions() as session:
        base = select(m.InvestigationEvent).where(m.InvestigationEvent.investigation_id == inv.id)
        total = (await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
        items = (await session.execute(base.where(m.InvestigationEvent.seq > after_seq)
                                       .order_by(m.InvestigationEvent.seq).limit(limit))).scalars().all()
    return {"items": items, "total": total, "limit": limit, "offset": after_seq}


@router.get("/incidents/{incident_id}/events/stream", tags=["investigations"])
async def stream_events(incident_id: uuid.UUID, request: Request,
                        after_seq: int = Query(default=0, ge=0)) -> StreamingResponse:
    """Server-Sent Events backed by the persisted event table (survives restarts, no fake progress)."""
    inv = await _latest_investigation(request, incident_id)
    sessions = c(request).db.sessions

    async def gen() -> AsyncIterator[str]:
        last, started, last_beat = after_seq, time.monotonic(), time.monotonic()
        while time.monotonic() - started < 1800:
            if await request.is_disconnected():
                return
            async with sessions() as session:
                rows = (await session.execute(
                    select(m.InvestigationEvent).where(m.InvestigationEvent.investigation_id == inv.id,
                                                       m.InvestigationEvent.seq > last)
                    .order_by(m.InvestigationEvent.seq).limit(200))).scalars().all()
                current = await session.get(m.Investigation, inv.id)
            for row in rows:
                last = row.seq
                payload = EventOut.model_validate(row).model_dump(mode="json")
                yield f"id: {row.seq}\nevent: investigation_event\ndata: {json.dumps(payload)}\n\n"
            status = current.status if current else "failed"
            if rows or time.monotonic() - last_beat > 10:
                last_beat = time.monotonic()
                state = InvestigationOut.model_validate(current).model_dump(mode="json") if current else {}
                yield f"event: investigation_state\ndata: {json.dumps(state)}\n\n"
            if status in ("completed", "failed") and not rows:
                yield "event: end\ndata: {}\n\n"
                return
            await asyncio.sleep(1.0)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/incidents/{incident_id}/evidence", response_model=Page[EvidenceOut], tags=["investigations"])
async def list_evidence(incident_id: uuid.UUID, request: Request, limit: int = Query(default=100, ge=1, le=200),
                        offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
    inv = await _latest_investigation(request, incident_id)
    async with c(request).db.sessions() as session:
        base = select(m.Evidence).where(m.Evidence.investigation_id == inv.id)
        total = (await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
        items = (await session.execute(base.order_by(m.Evidence.collected_at).limit(limit).offset(offset))
                 ).scalars().all()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/evidence/{evidence_id}", response_model=EvidenceOut, tags=["investigations"])
async def get_evidence(evidence_id: str, request: Request) -> m.Evidence:
    async with c(request).db.sessions() as session:
        ev = await session.get(m.Evidence, evidence_id[:16])
    if ev is None:
        raise not_found("evidence", evidence_id[:16])
    return ev


@router.get("/incidents/{incident_id}/report", tags=["reports"])
async def get_report(incident_id: uuid.UUID, request: Request) -> dict[str, Any]:
    await _incident(request, incident_id)
    async with c(request).db.sessions() as session:
        report = (await session.execute(select(m.Report).where(m.Report.incident_id == incident_id)
                                        .order_by(m.Report.created_at.desc()).limit(1))).scalar_one_or_none()
    if report is None:
        raise APIError(404, "not_found", "no report exists for this incident yet")
    return {"id": str(report.id), "investigation_id": str(report.investigation_id),
            "incident_id": str(report.incident_id), "created_at": report.created_at.isoformat(),
            "verification": report.verification, "narrative_source": report.narrative_source,
            "content": report.content}


# ------------------------------------------------------------------ scenarios
@router.get("/scenarios", tags=["scenarios"])
async def list_scenarios(request: Request) -> dict[str, Any]:
    return {"fault_injection_enabled": c(request).settings.faults_allowed,
            "items": [describe(s) for s in SCENARIOS.values()]}


@router.post("/scenarios/{scenario_id}/start", status_code=201, tags=["scenarios"])
async def start_scenario(scenario_id: str, request: Request,
                         body: ScenarioStartRequest | None = None) -> dict[str, Any]:
    run = await c(request).scenarios.start(scenario_id, body.duration_seconds if body else None)
    return run_dict(run)


@router.post("/scenarios/{scenario_id}/stop", tags=["scenarios"])
async def stop_scenario(scenario_id: str, request: Request) -> dict[str, Any]:
    return run_dict(await c(request).scenarios.stop(scenario_id))


@router.post("/scenarios/{scenario_id}/reset", tags=["scenarios"])
async def reset_scenario(scenario_id: str, request: Request) -> dict[str, Any]:
    c(request).scenarios.get(scenario_id)
    return await c(request).scenarios.reset(scenario_id)  # type: ignore[no-any-return]


@router.post("/scenarios/{scenario_id}/run", status_code=202, tags=["scenarios"])
async def run_scenario(scenario_id: str, request: Request, body: ScenarioRunRequest | None = None) -> dict[str, Any]:
    body = body or ScenarioRunRequest()
    run = await c(request).scenarios.run_demo(scenario_id, body.baseline_seconds, body.fault_seconds,
                                              body.recovery_seconds, body.mode)
    return run_dict(run)


@router.get("/scenarios/{scenario_id}/status", tags=["scenarios"])
async def scenario_status(scenario_id: str, request: Request) -> dict[str, Any]:
    return await c(request).scenarios.status(scenario_id)  # type: ignore[no-any-return]


# ------------------------------------------------------------------ LLM
@router.get("/llm/status", tags=["llm"])
async def llm_status(request: Request) -> dict[str, Any]:
    return await ollama_status(c(request).settings, c(request).http)


@router.post("/llm/health-check", tags=["llm"])
async def llm_health_check(request: Request) -> dict[str, Any]:
    """Runs real checks against the local model: inference, structured output, native tool
    calling, and tool selection through the actual planner schema + registry validation."""
    from pydantic import BaseModel

    from app.agents import prompts
    from app.schemas.agent import LLMPlan, PlannedToolCall

    container = c(request)
    status = await ollama_status(container.settings, container.http)
    if not status["reachable"] or not status["model_installed"]:
        return {"status": status, "checks": [], "overall": "unavailable"}
    llm = OllamaLLM(container.settings)

    class Probe(BaseModel):
        service: str
        severity: str

    async def timed(name: str, fn: Any) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            detail = await fn()
            return {"check": name, "passed": True, "detail": detail,
                    "duration_ms": int((time.perf_counter() - started) * 1000)}
        except (LLMError, Exception) as exc:
            return {"check": name, "passed": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                    "duration_ms": int((time.perf_counter() - started) * 1000)}

    async def basic() -> Any:
        text = await llm.plain("Reply with the single word: ready")
        if "ready" not in text.lower():
            raise LLMError(f"unexpected reply: {text[:80]}")
        return text.strip()[:80]

    async def structured() -> Any:
        parsed, info = await llm.generate(Probe, prompts.SYSTEM,
                                          'Extract JSON {"service","severity"} from: "payment-service is down, '
                                          'severity high".', "health-check structured output")
        return {**parsed.model_dump(), "attempts": info.attempts}

    async def tool_calling() -> Any:
        result = await llm.tool_call_probe()
        if not result["tool_calls"]:
            raise LLMError("model returned no tool calls")
        return result

    async def planning() -> Any:
        user = "\n".join([
            "TASK: choose up to 3 diagnostic tool calls for this incident.",
            'INCIDENT: {"title":"Checkout p95 latency spike","affected_service":"order-service"}',
            "SERVICES: " + json.dumps(list(catalog.SERVICES)),
            "TOOLS: " + json.dumps(container.registry.describe_for_llm(), separators=(",", ":")),
            'Return JSON: {"steps":[{"tool_name":"...","arguments":{...},"reason":"...","expected_value":"..."}]}'])
        plan, info = await llm.generate(LLMPlan, prompts.SYSTEM, user, "health-check planning")
        verdicts = []
        for step in plan.steps:
            v = container.registry.validate(PlannedToolCall(tool_name=step.tool_name, arguments=step.arguments))
            verdicts.append({"tool_name": step.tool_name, "valid": not isinstance(v, str),
                             "error": v if isinstance(v, str) else None})
        if not any(v["valid"] for v in verdicts):
            raise LLMError(f"no valid tool calls planned: {verdicts}")
        return {"steps": verdicts, "attempts": info.attempts}

    checks = []
    for name, fn in (("basic_inference", basic), ("structured_output", structured),
                     ("native_tool_calling", tool_calling), ("tool_selection_and_arguments", planning)):
        checks.append(await timed(name, fn))
    return {"status": status, "checks": checks,
            "overall": "pass" if all(ch["passed"] for ch in checks) else "partial"}
