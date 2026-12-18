"""Local LLM access through LangChain's ChatOllama.

Structured output: the Pydantic JSON schema is sent as Ollama's `format` *and*
every reply is parsed + validated with Pydantic. Validation failures are retried
(bounded by LLM_RETRIES) with the validation error fed back. Note: with Qwen 3.5
and thinking disabled, some Ollama versions ignore `format` (ollama issue
#14645), so local validation - not the server - is the source of truth.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from app.core.config import Settings

T = TypeVar("T", bound=BaseModel)
_LLM_LOCK = asyncio.Semaphore(1)  # one local model call at a time (6 GB VRAM target)


class LLMError(RuntimeError):
    pass


class LLMUnavailableError(LLMError):
    """Ollama is unreachable or the configured model is missing."""


class LLMOutputError(LLMError):
    """The model did not produce schema-valid output within the retry budget."""


@dataclass
class LLMCallInfo:
    purpose: str
    model: str
    attempts: int
    duration_ms: int


class StructuredLLM(Protocol):
    model_name: str

    async def generate(self, schema: type[T], system: str, user: str, purpose: str) -> tuple[T, LLMCallInfo]: ...


def extract_json(text: str) -> str:
    """Strip code fences / stray text around the first JSON object."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if fenced:
        return fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in model output")
    return text[start : end + 1]


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline $defs/$ref so the schema is self-contained for Ollama's grammar conversion."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def _short_errors(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:6])
    return str(exc)[:300]


class OllamaLLM:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """`transport` exists for protocol-level tests (fake Ollama HTTP server); production passes None."""
        from langchain_ollama import ChatOllama

        self.settings = settings
        self.model_name = settings.ollama_model
        self._chat = ChatOllama(
            model=settings.ollama_model,
            base_url=settings.ollama_base_url,
            temperature=settings.ollama_temperature,
            num_ctx=settings.ollama_num_ctx,
            reasoning=settings.ollama_think,
            keep_alive=settings.ollama_keep_alive,
            client_kwargs={"timeout": settings.ollama_timeout_seconds},
            async_client_kwargs={"transport": transport} if transport is not None else {},
        )

    async def _invoke(self, messages: list[BaseMessage], schema: dict[str, Any] | None) -> AIMessage:
        model = self._chat.model_copy(update={"format": schema}) if schema else self._chat
        async with _LLM_LOCK:
            try:
                result = await asyncio.wait_for(model.ainvoke(messages),
                                                timeout=self.settings.ollama_timeout_seconds)
            except TimeoutError as exc:
                raise LLMError(f"Ollama call exceeded {self.settings.ollama_timeout_seconds:.0f}s") from exc
            except (httpx.ConnectError, ConnectionError) as exc:
                raise LLMUnavailableError(f"cannot reach Ollama at {self.settings.ollama_base_url}") from exc
            except Exception as exc:
                text = str(exc)
                if "not found" in text.lower() and "model" in text.lower():
                    raise LLMUnavailableError(
                        f"model '{self.model_name}' is not installed; run: ollama pull {self.model_name}") from exc
                if "connect" in text.lower():
                    raise LLMUnavailableError(f"cannot reach Ollama: {text[:200]}") from exc
                raise LLMError(f"Ollama error: {type(exc).__name__}: {text[:300]}") from exc
        assert isinstance(result, AIMessage)
        return result

    async def generate(self, schema: type[T], system: str, user: str, purpose: str) -> tuple[T, LLMCallInfo]:
        started = time.perf_counter()
        messages: list[BaseMessage] = [SystemMessage(system), HumanMessage(user)]
        json_schema = inline_refs(schema.model_json_schema())
        last_error = ""
        for attempt in range(1, self.settings.llm_retries + 2):
            reply = await self._invoke(messages, json_schema)
            content = reply.content if isinstance(reply.content, str) else json.dumps(reply.content)
            try:
                parsed = schema.model_validate_json(extract_json(content))
            except (ValidationError, ValueError) as exc:
                last_error = _short_errors(exc)
                messages = [*messages, AIMessage(content[:1500]), HumanMessage(
                    f"Your reply was invalid: {last_error}. Reply again with ONLY one JSON object that "
                    "matches the schema.")]
                continue
            info = LLMCallInfo(purpose, self.model_name, attempt, int((time.perf_counter() - started) * 1000))
            return parsed, info
        raise LLMOutputError(f"{purpose}: no schema-valid output after {self.settings.llm_retries + 1} "
                             f"attempts ({last_error})")

    async def plain(self, prompt: str) -> str:
        reply = await self._invoke([HumanMessage(prompt)], None)
        return reply.content if isinstance(reply.content, str) else json.dumps(reply.content)

    async def tool_call_probe(self) -> dict[str, Any]:
        """Checks native tool calling (bind_tools) end to end with a harmless schema."""
        from langchain_core.tools import tool

        @tool
        def query_service_latency(service: str, window_minutes: int) -> str:
            """Return p95 latency for a service over the last N minutes."""
            return "probe"

        model = self._chat.bind_tools([query_service_latency])
        async with _LLM_LOCK:
            reply = await asyncio.wait_for(model.ainvoke(
                [HumanMessage("Check the p95 latency of payment-service over the last 15 minutes. Use the tool.")]),
                timeout=self.settings.ollama_timeout_seconds)
        calls = getattr(reply, "tool_calls", []) or []
        return {"tool_calls": [{"name": c["name"], "args": c["args"]} for c in calls]}


async def ollama_status(settings: Settings, http: httpx.AsyncClient) -> dict[str, Any]:
    """Reachability, version and model installation via Ollama's REST API."""
    base = settings.ollama_base_url.rstrip("/")
    status: dict[str, Any] = {"provider": "ollama", "base_url": base, "configured_model": settings.ollama_model,
                              "mode": settings.agent_mode.value, "reachable": False, "version": None,
                              "model_installed": False, "installed_models": [], "error": None}
    try:
        version = await http.get(f"{base}/api/version", timeout=3)
        tags = await http.get(f"{base}/api/tags", timeout=3)
        status["reachable"] = version.status_code == 200
        status["version"] = version.json().get("version")
        models = [m.get("name") for m in tags.json().get("models", [])]
        status["installed_models"] = models[:30]
        wanted = settings.ollama_model
        status["model_installed"] = wanted in models or f"{wanted}:latest" in models
    except Exception as exc:
        status["error"] = f"{type(exc).__name__}: cannot reach Ollama at {base}"
    return status
