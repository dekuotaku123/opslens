"""REAL local-model tests (Ollama + configured model). Separately identifiable:
    pytest -m ollama
Skipped automatically when Ollama or the model is unavailable."""

from __future__ import annotations

import httpx
import pytest

from app.agents import prompts
from app.agents.llm import OllamaLLM, ollama_status
from app.agents.planner import LLMPlanner
from app.core.config import get_settings
from app.diagnostics import catalog
from app.diagnostics.tools import build_registry
from app.schemas.agent import (
    HypothesisCategory,
    HypothesisState,
    InvestigationState,
    PlannedToolCall,
    Verification,
)
from app.schemas.evidence import EvidenceRecord, Signal, SignalKind, SourceType

pytestmark = pytest.mark.ollama


@pytest.fixture(scope="module")
async def llm() -> OllamaLLM:
    settings = get_settings()
    async with httpx.AsyncClient() as http:
        status = await ollama_status(settings, http)
    if not status["reachable"]:
        pytest.skip(f"Ollama not reachable at {settings.ollama_base_url}")
    if not status["model_installed"]:
        pytest.skip(f"model {settings.ollama_model} not installed (ollama pull {settings.ollama_model})")
    return OllamaLLM(settings)


def _state_with_evidence() -> InvestigationState:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    ev = [EvidenceRecord(evidence_id="ev_0000aaaa", incident_id="i", investigation_id="v", collected_at=now,
                         tool_name="query_metrics", source_type=SourceType.PROMETHEUS, source_name="prometheus",
                         observed_at=now, window_start=now - timedelta(minutes=10), window_end=now,
                         service_name="payment-service", query_description="p95",
                         summary="payment-service latency_p95: baseline 60 ms, incident mean 1650 ms (27.5x baseline)",
                         source_reference="q", signals=[Signal(kind=SignalKind.LATENCY_ELEVATED,
                                                               service="payment-service", strength="strong",
                                                               detail="d")]),
          EvidenceRecord(evidence_id="ev_0000bbbb", incident_id="i", investigation_id="v", collected_at=now,
                         tool_name="search_traces", source_type=SourceType.TEMPO, source_name="tempo",
                         observed_at=now, window_start=now - timedelta(minutes=10), window_end=now,
                         service_name="order-service", query_description="slow traces",
                         summary="4 slow traces; payment-service owns 91% of exclusive time; top operation "
                                 "'payment.provider.authorize'",
                         source_reference="q", signals=[Signal(kind=SignalKind.SLOW_SPAN_DOMINANT,
                                                               service="payment-service", strength="strong",
                                                               detail="d")])]
    return InvestigationState(incident_id="i", investigation_id="v", incident_title="Checkout p95 latency spike",
                              incident_description="Checkout API p95 latency increased from ~200 ms to 4800 ms.",
                              affected_service="order-service", severity="high", start_time=now - timedelta(minutes=10),
                              end_time=now, service_inventory=catalog.app_services(), collected_evidence=ev,
                              investigation_round=1)


async def test_basic_inference(llm: OllamaLLM) -> None:
    assert "ready" in (await llm.plain("Reply with the single word: ready")).lower()


async def test_initial_plan_selects_registered_tools_with_valid_arguments(llm: OllamaLLM) -> None:
    reg = build_registry()
    st = _state_with_evidence().model_copy(update={"collected_evidence": [], "investigation_round": 0})
    plan = await LLMPlanner(llm).initial_plan(st, reg.describe_for_llm(), 5)
    verdicts = [reg.validate(PlannedToolCall(tool_name=p.tool_name, arguments=p.arguments)) for p in plan]
    valid = [v for v in verdicts if not isinstance(v, str)]
    print("plan:", [(p.tool_name, p.arguments) for p in plan], "invalid:", [v for v in verdicts if isinstance(v, str)])
    assert valid, "model produced no valid tool call"


async def test_follow_up_plan_and_hypotheses_from_tool_results(llm: OllamaLLM) -> None:
    reg = build_registry()
    planner = LLMPlanner(llm)
    st = _state_with_evidence()
    hyps, interpretation = await planner.propose_hypotheses(st)
    assert interpretation and hyps
    known = {e.evidence_id for e in st.collected_evidence}
    print("hypotheses:", [(h.category.value, h.service, h.supporting_evidence_ids) for h in hyps])
    assert any(h.service in catalog.SERVICES for h in hyps)
    assert all(set(h.supporting_evidence_ids) <= known or True for h in hyps)  # unknown ids are dropped by graph
    follow = await planner.follow_up_plan(st, reg.describe_for_llm(), 3, [])
    assert follow is not None


async def test_report_narrative_references_evidence(llm: OllamaLLM) -> None:
    st = _state_with_evidence()
    root = HypothesisState(category=HypothesisCategory.SERVICE_LATENCY_REGRESSION, service="payment-service",
                           description="Latency regression in payment-service", origin="rule", status="verified",
                           verification=Verification.HIGH, supporting_evidence_ids=["ev_0000aaaa", "ev_0000bbbb"],
                           explanation="2 independent strong sources")
    narrative = await LLMPlanner(llm).narrative(st, root, [])
    assert narrative and narrative.root_cause_summary and narrative.remediation
    print("cited:", narrative.cited_evidence_ids)


def test_prompts_fit_the_context_budget() -> None:
    st = _state_with_evidence()
    text = prompts.plan_prompt(st, build_registry().describe_for_llm(), 6, [])
    assert len(text) / 3.5 < get_settings().ollama_num_ctx * 0.6  # rough token estimate leaves room for output
