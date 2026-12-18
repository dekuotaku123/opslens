"""Investigation planners.

* LLMPlanner (AGENT_MODE=live): the local Qwen model plans tool calls, proposes
  hypotheses and writes the report narrative. Every output is schema-validated.
* DeterministicPlanner (AGENT_MODE=deterministic_demo): fixed, documented rules.
  Clearly labelled; it never claims LLM participation.

Both planners only emit PlannedToolCall objects; validation and execution happen
in the graph through the allowlisted registry.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.agents import prompts
from app.agents.llm import LLMCallInfo, StructuredLLM
from app.diagnostics import catalog
from app.schemas.agent import (
    HypothesisState,
    InvestigationState,
    LLMHypothesisSet,
    LLMPlan,
    LLMReportNarrative,
    PlannedToolCall,
)

LLMObserver = Callable[[LLMCallInfo], Awaitable[None]]


class Planner(Protocol):
    mode: str
    model_name: str | None

    async def initial_plan(self, state: InvestigationState, tools: list[dict[str, Any]],
                           max_steps: int) -> list[PlannedToolCall]: ...

    async def follow_up_plan(self, state: InvestigationState, tools: list[dict[str, Any]], max_steps: int,
                             hints: list[PlannedToolCall]) -> list[PlannedToolCall]: ...

    async def propose_hypotheses(self, state: InvestigationState) -> tuple[list[HypothesisState], str]: ...

    async def narrative(self, state: InvestigationState, root: HypothesisState | None,
                        alternatives: list[HypothesisState]) -> LLMReportNarrative | None: ...


def _metrics_for(service: str, primary: bool) -> list[str]:
    if catalog.SERVICES[service].kind == "worker":
        base = ["queue_backlog", "queue_oldest_age", "worker_processing_p95"]
        return base + (["memory_rss"] if primary else [])
    return ["latency_p95", "error_rate", "request_rate", "memory_rss"] if primary else ["latency_p95", "error_rate"]


def _call(tool: str, args: dict[str, Any], reason: str, expected: str, hyp: str | None = None) -> PlannedToolCall:
    return PlannedToolCall(tool_name=tool, arguments=args, reason=reason, expected_value=expected,
                           related_hypothesis=hyp)


class DeterministicPlanner:
    mode = "deterministic_demo"
    model_name: str | None = None

    async def initial_plan(self, state: InvestigationState, tools: list[dict[str, Any]],
                           max_steps: int) -> list[PlannedToolCall]:
        a = state.affected_service
        steps = [_call("query_metrics", {"service": a, "metrics": _metrics_for(a, True)},
                       f"Establish whether {a} deviates from its baseline during the incident window",
                       "baseline vs incident latency/errors/traffic/memory")]
        for down in catalog.downstream_of(a):
            steps.append(_call("query_metrics", {"service": down, "metrics": _metrics_for(down, False)},
                               f"{a} depends on {down}; check whether {down} contributes",
                               f"elevated {down} metrics would localise the fault downstream"))
        if catalog.SERVICES[a].kind == "http":
            steps.append(_call("search_traces", {"service": a, "mode": "slow"},
                               f"Find which service/operation dominates slow {a} requests",
                               "per-service exclusive time in slow traces"))
        steps.append(_call("get_deployment_history", {},
                           "Check for deployments shortly before the incident",
                           "temporal correlation with a release (not proof of causation)"))
        steps.append(_call("search_logs", {"service": a},
                           f"Look for known failure events in {a} logs", "timeouts/errors/state changes"))
        return steps[:max_steps]

    async def follow_up_plan(self, state: InvestigationState, tools: list[dict[str, Any]], max_steps: int,
                             hints: list[PlannedToolCall]) -> list[PlannedToolCall]:
        steps = list(hints[: max(max_steps - 1, 1)])
        if len(steps) < max_steps:
            steps.append(_call("correlate_evidence", {},
                               "Correlate evidence across sources before concluding",
                               "cross-source findings and remaining gaps"))
        return steps

    async def propose_hypotheses(self, state: InvestigationState) -> tuple[list[HypothesisState], str]:
        return [], "Deterministic demo mode: hypotheses are generated from evidence signals by fixed rules."

    async def narrative(self, state: InvestigationState, root: HypothesisState | None,
                        alternatives: list[HypothesisState]) -> LLMReportNarrative | None:
        return None


class LLMPlanner:
    mode = "live"

    def __init__(self, llm: StructuredLLM, observer: LLMObserver | None = None) -> None:
        self.llm = llm
        self.model_name: str | None = llm.model_name
        self._observer = observer

    async def _observe(self, info: LLMCallInfo) -> None:
        if self._observer:
            await self._observer(info)

    async def _plan(self, state: InvestigationState, tools: list[dict[str, Any]], max_steps: int,
                    hints: list[PlannedToolCall], purpose: str) -> list[PlannedToolCall]:
        plan, info = await self.llm.generate(LLMPlan, prompts.SYSTEM,
                                             prompts.plan_prompt(state, tools, max_steps, hints), purpose)
        await self._observe(info)
        return [PlannedToolCall(tool_name=s.tool_name, arguments=s.arguments, reason=s.reason,
                                expected_value=s.expected_value, related_hypothesis=s.related_hypothesis)
                for s in plan.steps]

    async def initial_plan(self, state: InvestigationState, tools: list[dict[str, Any]],
                           max_steps: int) -> list[PlannedToolCall]:
        return await self._plan(state, tools, max_steps, [], "initial investigation plan")

    async def follow_up_plan(self, state: InvestigationState, tools: list[dict[str, Any]], max_steps: int,
                             hints: list[PlannedToolCall]) -> list[PlannedToolCall]:
        return await self._plan(state, tools, max_steps, hints, "follow-up investigation plan")

    async def propose_hypotheses(self, state: InvestigationState) -> tuple[list[HypothesisState], str]:
        result, info = await self.llm.generate(LLMHypothesisSet, prompts.SYSTEM,
                                               prompts.hypothesis_prompt(state), "hypothesis generation")
        await self._observe(info)
        hyps = [HypothesisState(category=h.category, service=h.service, description=h.description,
                                origin="llm", supporting_evidence_ids=h.supporting_evidence_ids)
                for h in result.hypotheses]
        return hyps, result.interpretation

    async def narrative(self, state: InvestigationState, root: HypothesisState | None,
                        alternatives: list[HypothesisState]) -> LLMReportNarrative | None:
        ids = set(root.supporting_evidence_ids + root.contradicting_evidence_ids) if root else set()
        relevant = [e for e in state.collected_evidence if e.evidence_id in ids] or state.collected_evidence
        result, info = await self.llm.generate(LLMReportNarrative, prompts.SYSTEM,
                                               prompts.report_prompt(state, root, alternatives, relevant),
                                               "report narrative")
        await self._observe(info)
        return result
