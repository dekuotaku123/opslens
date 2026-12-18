"""The bounded, tool-using LangGraph investigation state machine.

validate_incident -> collect_initial_context -> plan_investigation -> validate_planned_tools
 -> execute_diagnostic_tools -> collect_evidence -> analyze_evidence -> generate_hypotheses
 -> verify_hypotheses -(more evidence needed?)-> generate_next_plan -> validate_planned_tools ...
                      \\-> generate_report -> validate_report_evidence -> complete

Limits (rounds, tool calls, per-round steps, per-tool timeout, result size) are
enforced in code; any node failure ends the graph with execution_status=failed.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from langgraph.graph import END, START, StateGraph
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import verification as verif
from app.agents.planner import Planner
from app.agents.recorder import Recorder
from app.agents.report_generator import build_report, validate_report
from app.core.config import Settings
from app.diagnostics import catalog
from app.diagnostics.registry import ToolContext, ToolRegistry
from app.diagnostics.tools import correlate
from app.schemas.agent import (
    InvestigationState,
    PlannedToolCall,
    StagedEvidence,
    ToolExecution,
)

NodeFn = Callable[[InvestigationState], Awaitable[dict[str, Any]]]
MAX_WINDOW = timedelta(hours=24)

NODE_LABELS = {
    "validate_incident": "Validating incident",
    "collect_initial_context": "Collecting dependency graph and service health",
    "plan_investigation": "Planning investigation",
    "validate_planned_tools": "Validating planned tool calls against the allowlist",
    "execute_diagnostic_tools": "Executing diagnostic tools",
    "collect_evidence": "Persisting evidence",
    "analyze_evidence": "Analysing evidence",
    "generate_hypotheses": "Generating hypotheses",
    "verify_hypotheses": "Verifying hypotheses against evidence",
    "generate_next_plan": "Planning follow-up investigation",
    "generate_report": "Generating incident report",
    "validate_report_evidence": "Validating report evidence references",
    "complete": "Investigation complete",
}


@dataclass
class AgentDeps:
    settings: Settings
    registry: ToolRegistry
    planner: Planner
    recorder: Recorder
    http: httpx.AsyncClient
    readonly_sessions: async_sessionmaker[AsyncSession] | None
    started_at: datetime
    detection_time: datetime


def build_graph(deps: AgentDeps) -> Any:
    s, reg, rec = deps.settings, deps.registry, deps.recorder

    def ctx_for(state: InvestigationState) -> ToolContext:
        return ToolContext(settings=s, http=deps.http, readonly_sessions=deps.readonly_sessions,
                           incident_start=state.start_time, incident_end=state.end_time,
                           affected_service=state.affected_service, evidence=list(state.collected_evidence))

    def budget_left(state: InvestigationState) -> int:
        return s.agent_max_tool_calls - state.tool_calls_used

    async def run_calls(state: InvestigationState, calls: list[PlannedToolCall], node: str,
                        evidence: list[Any] | None = None) -> tuple[list[ToolExecution], list[list[Any]], int]:
        """Execute validated calls (bounded concurrency). Returns executions, drafts per execution, budget used."""
        sem = asyncio.Semaphore(s.agent_tool_concurrency)
        ctx = ctx_for(state)
        if evidence is not None:
            ctx.evidence = list(evidence)

        async def one(call: PlannedToolCall) -> tuple[ToolExecution, list[Any]]:
            validated = reg.validate(call)
            if isinstance(validated, str):  # defensive: calls are validated before execution
                return ToolExecution(tool_name=call.tool_name, arguments=call.arguments, status="skipped",
                                     round=state.investigation_round, error=validated), []
            await rec.event(node, "tool_execution", "running", call.reason or f"Running {call.tool_name}",
                            tool_name=call.tool_name, arguments=call.arguments, round=state.investigation_round)
            async with sem:
                outcome = await reg.execute(validated, ctx)
            ex = ToolExecution(tool_name=call.tool_name, arguments=call.arguments,
                               status="completed" if outcome.status == "completed" else "failed",
                               round=state.investigation_round, reason=call.reason,
                               duration_ms=outcome.duration_ms, summary=outcome.summary, error=outcome.error)
            return ex, list(outcome.evidence)

        results = await asyncio.gather(*(one(c) for c in calls))
        executions = [r[0] for r in results]
        drafts = [r[1] for r in results]
        used = sum(1 for e in executions if e.status in ("completed", "failed"))
        return executions, drafts, used

    async def persist_and_record(node: str, executions: list[ToolExecution], drafts: list[list[Any]],
                                 round_no: int) -> list[Any]:
        """Persist evidence, attach evidence ids to their execution and write the audit event."""
        records: list[Any] = []
        for ex, items in zip(executions, drafts, strict=True):
            stored = await rec.persist_evidence(items, ex.tool_name, round_no) if items else []
            ex.evidence_ids = [r.evidence_id for r in stored]
            records.extend(stored)
            await rec.event(node, "tool_execution", ex.status, (ex.summary or ex.error or ex.tool_name)[:500],
                            tool_name=ex.tool_name, arguments=ex.arguments, duration_ms=ex.duration_ms,
                            evidence_ids=ex.evidence_ids, error=ex.error, round=round_no)
        return records

    # ------------------------------------------------------------------ nodes
    async def validate_incident(state: InvestigationState) -> dict[str, Any]:
        problems = []
        if state.affected_service not in catalog.SERVICES:
            problems.append(f"unknown affected service '{state.affected_service}'")
        if state.end_time <= state.start_time:
            problems.append("end_time must be after start_time")
        if state.end_time - state.start_time > MAX_WINDOW:
            problems.append("incident window longer than 24h")
        if state.start_time > datetime.now(UTC) + timedelta(minutes=5):
            problems.append("start_time is in the future")
        if problems:
            raise ValueError("; ".join(problems))
        return {"_summary": f"{state.affected_service} {state.severity} window "
                            f"{state.start_time:%H:%M:%S}-{state.end_time:%H:%M:%S} UTC"}

    async def collect_initial_context(state: InvestigationState) -> dict[str, Any]:
        calls = [
            PlannedToolCall(tool_name="inspect_service_dependencies", arguments={"service": state.affected_service},
                            reason=f"Map what {state.affected_service} depends on"),
            PlannedToolCall(tool_name="check_service_health", arguments={},
                            reason="Current health of all services"),
        ]
        executions, drafts, used = await run_calls(state, calls, "collect_initial_context")
        records = await persist_and_record("collect_initial_context", executions, drafts, 0)
        return {"executed_tools": [*state.executed_tools, *executions],
                "collected_evidence": [*state.collected_evidence, *records],
                "tool_calls_used": state.tool_calls_used + used,
                "_summary": "; ".join(e.summary or e.error or "" for e in executions)[:400]}

    async def plan_investigation(state: InvestigationState) -> dict[str, Any]:
        cap = min(s.agent_max_steps_per_round, budget_left(state))
        plan = await deps.planner.initial_plan(state, reg.describe_for_llm(), cap)
        return {"investigation_plan": plan, "investigation_round": 1,
                "_summary": f"{deps.planner.mode} planner proposed {len(plan)} step(s): "
                            + ", ".join(p.tool_name for p in plan)}

    async def validate_planned_tools(state: InvestigationState) -> dict[str, Any]:
        cap = min(s.agent_max_steps_per_round, budget_left(state))
        done = verif.executed_atoms(state.executed_tools)
        accepted: list[PlannedToolCall] = []
        deferred: list[PlannedToolCall] = []
        batch_atoms: set[tuple[str, ...]] = set()
        rejected = 0
        for call in state.investigation_plan:
            validated = reg.validate(call)
            reason = None
            if isinstance(validated, str):
                reason = validated
            else:
                normalized = validated.args.model_dump(mode="json", exclude_none=True)
                atoms = verif.call_atoms(call.tool_name, normalized)
                if call.tool_name != "correlate_evidence" and atoms <= (done | batch_atoms):
                    reason = "duplicate of an already executed call"
                elif len(accepted) + len(deferred) >= cap:
                    reason = "tool-call budget or per-round step limit reached"
            if reason:
                rejected += 1
                await rec.event("validate_planned_tools", "tool_rejected", "skipped", reason[:300],
                                tool_name=call.tool_name[:64], arguments=call.arguments, error=reason,
                                round=state.investigation_round)
                continue
            assert not isinstance(validated, str)
            clean = call.model_copy(update={"arguments": normalized})
            batch_atoms |= atoms
            (deferred if call.tool_name == "correlate_evidence" else accepted).append(clean)
        return {"pending_plan": accepted, "deferred_calls": deferred,
                "investigation_plan": [*accepted, *deferred],
                "_summary": f"accepted {len(accepted) + len(deferred)}, rejected {rejected}; "
                            f"budget left {budget_left(state) - len(accepted) - len(deferred)}"}

    async def execute_diagnostic_tools(state: InvestigationState) -> dict[str, Any]:
        await rec.progress("execute_diagnostic_tools", f"Executing {len(state.pending_plan)} tool call(s)",
                           tool_calls=state.tool_calls_used)
        executions, drafts, used = await run_calls(state, state.pending_plan, "execute_diagnostic_tools")
        base = len(state.executed_tools)
        staged = [StagedEvidence(tool_name=ex.tool_name, execution_index=base + i, draft=d)
                  for i, (ex, items) in enumerate(zip(executions, drafts, strict=True)) for d in items]
        return {"executed_tools": [*state.executed_tools, *executions], "staged_evidence": staged,
                "unrecorded_executions": [base + i for i in range(len(executions))],
                "tool_calls_used": state.tool_calls_used + used, "pending_plan": [],
                "_summary": f"{sum(e.status == 'completed' for e in executions)} completed, "
                            f"{sum(e.status == 'failed' for e in executions)} failed"}

    async def collect_evidence(state: InvestigationState) -> dict[str, Any]:
        executed = [e.model_copy() for e in state.executed_tools]
        round_no = state.investigation_round
        new_execs = [executed[i] for i in state.unrecorded_executions]
        drafts_by_exec: list[list[Any]] = [
            [st.draft for st in state.staged_evidence if st.execution_index == i]
            for i in state.unrecorded_executions]
        records = await persist_and_record("collect_evidence", new_execs, drafts_by_exec, round_no)
        evidence = [*state.collected_evidence, *records]
        used = state.tool_calls_used
        if state.deferred_calls:  # correlation runs after this round's evidence exists
            corr_exec, corr_drafts, corr_used = await run_calls(state, state.deferred_calls, "collect_evidence",
                                                                evidence=evidence)
            corr_records = await persist_and_record("collect_evidence", corr_exec, corr_drafts, round_no)
            evidence += corr_records
            records += corr_records
            executed += corr_exec
            used += corr_used
        return {"collected_evidence": evidence, "staged_evidence": [], "deferred_calls": [],
                "unrecorded_executions": [], "executed_tools": executed, "tool_calls_used": used,
                "_summary": f"{len(records)} evidence item(s) stored (total {len(evidence)})"}

    async def analyze_evidence(state: InvestigationState) -> dict[str, Any]:
        findings, _, _ = correlate(state.collected_evidence, state.affected_service)
        signal_count = sum(len(e.signals) for e in state.collected_evidence)
        text = "; ".join(findings) or "no cross-source correlation yet"
        return {"evidence_interpretation": f"[deterministic] {text}",
                "_summary": f"{signal_count} signal(s) across {len(state.collected_evidence)} evidence item(s); "
                            f"{len(findings)} correlation finding(s)"}

    async def generate_hypotheses(state: InvestigationState) -> dict[str, Any]:
        known_ids = {e.evidence_id for e in state.collected_evidence}
        existing = {h.key: h for h in state.all_hypotheses()}
        rule_hyps = verif.generate_rule_hypotheses(state.collected_evidence, state.affected_service)
        llm_hyps, interpretation = await deps.planner.propose_hypotheses(state)
        dropped_refs, dropped_hyps = 0, 0
        for h in llm_hyps:
            if h.service not in catalog.SERVICES:
                dropped_hyps += 1
                await rec.event("generate_hypotheses", "llm_output_rejected", "skipped",
                                f"hypothesis for unknown service '{h.service[:40]}' discarded",
                                round=state.investigation_round)
                continue
            valid = [i for i in h.supporting_evidence_ids if i in known_ids]
            dropped_refs += len(h.supporting_evidence_ids) - len(valid)
            key = h.key
            prior = existing.get(key)
            existing[key] = (prior or h).model_copy(update={
                "origin": "llm", "description": h.description,
                "supporting_evidence_ids": valid, "round": state.investigation_round})
        for h in rule_hyps:
            existing.setdefault(h.key, h.model_copy(update={"round": state.investigation_round}))
        if dropped_refs:
            await rec.event("generate_hypotheses", "llm_output_rejected", "skipped",
                            f"{dropped_refs} model-cited evidence id(s) do not exist and were discarded",
                            round=state.investigation_round)
        update: dict[str, Any] = {"candidate_hypotheses": list(existing.values()), "verified_hypotheses": [],
                                  "rejected_hypotheses": [],
                                  "_summary": f"{len(existing)} hypotheses ({len(rule_hyps)} rule-derived, "
                                              f"{len(llm_hyps) - dropped_hyps} model-proposed)"}
        if interpretation and deps.planner.mode == "live":
            update["evidence_interpretation"] = f"[model] {interpretation}"
        return update

    async def verify_hypotheses(state: InvestigationState) -> dict[str, Any]:
        executed = verif.executed_atoms(state.executed_tools)
        hyps = [verif.verify(h, state.collected_evidence, state.start_time, state.end_time, executed, final=False)
                for h in state.all_hypotheses()]
        more, hints = verif.needs_more_evidence(hyps, state.collected_evidence, executed,
                                                state.investigation_round, s.agent_max_rounds,
                                                budget_left(state), state.affected_service)
        if not more:
            hyps = [verif.verify(h, state.collected_evidence, state.start_time, state.end_time, executed,
                                 final=True) for h in hyps]
        await rec.save_hypotheses(hyps)
        await rec.progress("verify_hypotheses", "Verification complete", rounds=state.investigation_round,
                           tool_calls=state.tool_calls_used)
        verified = [h for h in hyps if h.status == "verified"]
        rejected = [h for h in hyps if h.status == "rejected"]
        candidates = [h for h in hyps if h.status in ("candidate", "unverified")]
        best = verif.select_root_cause(hyps, state.collected_evidence)
        summary = (f"verified {len(verified)}, candidates {len(candidates)}, rejected {len(rejected)}; leading: "
                   + (f"{best.category.value}@{best.service} ({best.verification.value})" if best else "none")
                   + ("; more evidence required" if more else "; concluding"))
        return {"verified_hypotheses": verified, "rejected_hypotheses": rejected,
                "candidate_hypotheses": candidates, "needs_more_evidence": more,
                "pending_plan": [], "investigation_plan": hints, "_hints": hints, "_summary": summary}

    async def generate_next_plan(state: InvestigationState) -> dict[str, Any]:
        cap = min(s.agent_max_steps_per_round, budget_left(state))
        hints = list(state.investigation_plan)
        plan = await deps.planner.follow_up_plan(state, reg.describe_for_llm(), cap, hints)
        return {"investigation_plan": plan, "investigation_round": state.investigation_round + 1,
                "_summary": f"round {state.investigation_round + 1}: {len(plan)} step(s): "
                            + ", ".join(p.tool_name for p in plan)}

    async def generate_report(state: InvestigationState) -> dict[str, Any]:
        root = verif.select_root_cause(state.all_hypotheses(), state.collected_evidence)
        alternatives = [h for h in state.all_hypotheses() if root is None or h.key != root.key]
        narrative = await deps.planner.narrative(state, root, alternatives)
        timeline = await rec.timeline()
        report = build_report(state, root, timeline, narrative, deps.planner.mode, deps.planner.model_name,
                              deps.started_at, deps.detection_time)
        return {"final_report": report,
                "_summary": (f"root cause: {root.category.value}@{root.service} ({root.verification.value})"
                             if root else "insufficient evidence to determine the root cause")
                            + f"; narrative by {report['narrative_source']}"}

    async def validate_report_evidence(state: InvestigationState) -> dict[str, Any]:
        assert state.final_report is not None
        report, rejected = validate_report(dict(state.final_report), state.collected_evidence)
        if rejected:
            await rec.event("validate_report_evidence", "llm_output_rejected", "skipped",
                            f"removed {len(rejected)} unknown evidence reference(s): {', '.join(rejected[:5])}")
        return {"final_report": report,
                "_summary": f"{len(report['evidence_references'])} reference(s) valid, {len(rejected)} rejected"}

    async def complete(state: InvestigationState) -> dict[str, Any]:
        return {"execution_status": "completed", "_summary": "investigation completed"}

    nodes: dict[str, NodeFn] = {
        "validate_incident": validate_incident,
        "collect_initial_context": collect_initial_context,
        "plan_investigation": plan_investigation,
        "validate_planned_tools": validate_planned_tools,
        "execute_diagnostic_tools": execute_diagnostic_tools,
        "collect_evidence": collect_evidence,
        "analyze_evidence": analyze_evidence,
        "generate_hypotheses": generate_hypotheses,
        "verify_hypotheses": verify_hypotheses,
        "generate_next_plan": generate_next_plan,
        "generate_report": generate_report,
        "validate_report_evidence": validate_report_evidence,
        "complete": complete,
    }

    def wrap(name: str, fn: NodeFn) -> NodeFn:
        async def node(state: InvestigationState) -> dict[str, Any]:
            if state.execution_status == "failed":
                return {}
            await rec.progress(name, NODE_LABELS[name], tool_calls=state.tool_calls_used)
            await rec.event(name, "node", "running", NODE_LABELS[name], round=state.investigation_round)
            started = time.perf_counter()
            try:
                update = await fn(state)
            except Exception as exc:
                message = f"{type(exc).__name__}: {str(exc)[:400]}"
                await rec.event(name, "node", "failed", f"{NODE_LABELS[name]} failed", error=message,
                                duration_ms=int((time.perf_counter() - started) * 1000),
                                round=state.investigation_round)
                return {"execution_status": "failed", "error": f"{name}: {message}"}
            summary = str(update.pop("_summary", NODE_LABELS[name]))
            update.pop("_hints", None)
            await rec.event(name, "node", "completed", summary, round=update.get(
                "investigation_round", state.investigation_round),
                duration_ms=int((time.perf_counter() - started) * 1000))
            return update

        return node

    graph = StateGraph(InvestigationState)
    for name, fn in nodes.items():
        graph.add_node(name, cast(Any, wrap(name, fn)))

    def ok(next_node: str) -> Callable[[InvestigationState], str]:
        return lambda st: END if st.execution_status == "failed" else next_node

    graph.add_edge(START, "validate_incident")
    graph.add_conditional_edges("validate_incident", ok("collect_initial_context"))
    graph.add_conditional_edges("collect_initial_context", ok("plan_investigation"))
    graph.add_conditional_edges("plan_investigation", ok("validate_planned_tools"))
    graph.add_conditional_edges("validate_planned_tools", ok("execute_diagnostic_tools"))
    graph.add_conditional_edges("execute_diagnostic_tools", ok("collect_evidence"))
    graph.add_conditional_edges("collect_evidence", ok("analyze_evidence"))
    graph.add_conditional_edges("analyze_evidence", ok("generate_hypotheses"))
    graph.add_conditional_edges("generate_hypotheses", ok("verify_hypotheses"))
    graph.add_conditional_edges(
        "verify_hypotheses",
        lambda st: END if st.execution_status == "failed"
        else ("generate_next_plan" if st.needs_more_evidence else "generate_report"))
    graph.add_conditional_edges("generate_next_plan", ok("validate_planned_tools"))
    graph.add_conditional_edges("generate_report", ok("validate_report_evidence"))
    graph.add_conditional_edges("validate_report_evidence", ok("complete"))
    graph.add_edge("complete", END)
    return graph.compile()
