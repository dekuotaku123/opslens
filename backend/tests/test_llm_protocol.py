"""OllamaLLM through the real langchain-ollama + ollama client code, against a
protocol-level FAKE Ollama server (httpx MockTransport). This verifies request
shape, NDJSON parsing, schema validation and bounded retries - NOT model quality."""

from __future__ import annotations

import json

import httpx
import pytest

from app.agents.llm import LLMOutputError, LLMUnavailableError, OllamaLLM, extract_json, inline_refs
from app.schemas.agent import LLMPlan
from tests.fakes import FakeOllama, settings

VALID_PLAN = json.dumps({"steps": [{"tool_name": "query_metrics",
                                    "arguments": {"service": "payment-service", "metrics": ["latency_p95"]},
                                    "reason": "r", "expected_value": "e"}]})


def llm_with(fake: FakeOllama, retries: int = 2) -> OllamaLLM:
    return OllamaLLM(settings(llm_retries=retries, ollama_timeout_seconds=10),
                     transport=httpx.MockTransport(fake.handler))


async def test_structured_output_parses_and_sends_schema_and_options() -> None:
    fake = FakeOllama([f"```json\n{VALID_PLAN}\n```"])
    plan, info = await llm_with(fake).generate(LLMPlan, "sys", "user", "test")
    assert plan.steps[0].tool_name == "query_metrics" and info.attempts == 1
    req = fake.requests[0]
    assert req["model"] == "qwen3.5:4b"
    assert req["format"]["type"] == "object" and "$defs" not in json.dumps(req["format"])
    assert req["options"]["num_ctx"] == 8192 and req["options"]["temperature"] == 0
    assert req["think"] is False


async def test_malformed_output_is_retried_with_feedback() -> None:
    fake = FakeOllama(["not json at all", '{"steps": "wrong type"}', VALID_PLAN])
    plan, info = await llm_with(fake, retries=2).generate(LLMPlan, "sys", "user", "test")
    assert info.attempts == 3 and plan.steps
    assert "invalid" in fake.requests[1]["messages"][-1]["content"].lower()


async def test_retries_are_bounded() -> None:
    fake = FakeOllama(["nope", "still nope", "never"])
    with pytest.raises(LLMOutputError):
        await llm_with(fake, retries=1).generate(LLMPlan, "sys", "user", "test")
    assert len(fake.requests) == 2


async def test_native_tool_call_probe_parses_tool_calls() -> None:
    fake = FakeOllama([{"tool_calls": [{"function": {"name": "query_service_latency",
                                                     "arguments": {"service": "payment-service",
                                                                   "window_minutes": 15}}}]}])
    result = await llm_with(fake).tool_call_probe()
    assert result["tool_calls"][0]["name"] == "query_service_latency"
    assert fake.requests[0]["tools"][0]["function"]["name"] == "query_service_latency"


async def test_connection_failure_raises_unavailable() -> None:
    llm = OllamaLLM(settings(ollama_base_url="http://127.0.0.1:9", ollama_timeout_seconds=5, llm_retries=0))
    with pytest.raises(LLMUnavailableError):
        await llm.generate(LLMPlan, "sys", "user", "test")


def test_extract_json_and_inline_refs() -> None:
    assert json.loads(extract_json('<think>hmm</think> text {"a": {"b": 1}} trailing')) == {"a": {"b": 1}}
    with pytest.raises(ValueError):
        extract_json("no json")
    schema = inline_refs(LLMPlan.model_json_schema())
    assert "$ref" not in json.dumps(schema) and schema["properties"]["steps"]["items"]["type"] == "object"
