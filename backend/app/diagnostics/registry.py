"""Typed, allowlisted diagnostic tool registry.

The LLM can only *name* a registered tool and supply arguments; every call is
validated against a strict Pydantic input model (extra fields forbidden),
executed with a timeout, and its result is size-bounded before it is stored.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.schemas.agent import PlannedToolCall
from app.schemas.evidence import EvidenceDraft, EvidenceRecord


class ToolResult(BaseModel):
    """Common output schema for every tool."""

    summary: str
    evidence: list[EvidenceDraft]


@dataclass
class ToolContext:
    settings: Settings
    http: httpx.AsyncClient
    readonly_sessions: async_sessionmaker[AsyncSession] | None
    incident_start: datetime
    incident_end: datetime
    affected_service: str
    evidence: list[EvidenceRecord] = field(default_factory=list)

    def window(self, window_minutes: int | None) -> tuple[datetime, datetime]:
        if window_minutes:
            return self.incident_end - timedelta(minutes=window_minutes), self.incident_end
        return self.incident_start, self.incident_end

    def baseline(self, start: datetime, end: datetime) -> tuple[datetime, datetime]:
        length = min(max(end - start, timedelta(minutes=5)), timedelta(minutes=30))
        return start - length, start


Executor = Callable[[Any, ToolContext], Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    executor: Executor
    timeout_seconds: float
    max_response_bytes: int
    permissions: frozenset[str]
    output_model: type[BaseModel] = ToolResult

    def llm_schema(self) -> dict[str, Any]:
        """Compact argument description for prompts (keeps the 4B model's context small)."""
        schema = self.input_model.model_json_schema()
        defs = schema.get("$defs", {})

        def deref(node: dict[str, Any]) -> dict[str, Any]:
            ref = node.get("$ref", "")
            return defs.get(ref.rsplit("/", 1)[-1], node) if ref else node

        props = schema.get("properties", {})
        args: dict[str, Any] = {}
        for name, raw_prop in props.items():
            prop = deref(raw_prop)
            if prop.get("type") == "array":
                prop = {**prop, "items": deref(prop.get("items", {}))}
            if "anyOf" in prop:
                prop = {**prop, "anyOf": [deref(p) for p in prop["anyOf"]]}
            if "enum" in prop:
                args[name] = prop["enum"]
            elif prop.get("type") == "array" and "enum" in prop.get("items", {}):
                args[name] = [f"list of: {', '.join(prop['items']['enum'])}"]
            elif "anyOf" in prop:
                kinds = [p.get("enum", p.get("type")) for p in prop["anyOf"]]
                args[name] = f"optional {kinds}"
            else:
                args[name] = prop.get("type", "any")
        return {"name": self.name, "description": self.description, "arguments": args}


@dataclass
class ValidatedCall:
    spec: ToolSpec
    args: BaseModel
    call: PlannedToolCall

    @property
    def signature(self) -> str:
        return f"{self.spec.name}:{json.dumps(self.args.model_dump(mode='json'), sort_keys=True)}"


@dataclass
class ExecutionOutcome:
    status: str  # completed | failed
    duration_ms: int
    summary: str
    evidence: list[EvidenceDraft]
    error: str | None = None
    truncated: bool = False


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"duplicate tool {spec.name}")
        self._tools[spec.name] = spec

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def describe_for_llm(self) -> list[dict[str, Any]]:
        return [spec.llm_schema() for spec in self._tools.values()]

    def validate(self, call: PlannedToolCall) -> ValidatedCall | str:
        spec = self._tools.get(call.tool_name)
        if spec is None:
            return f"tool '{call.tool_name[:64]}' is not in the allowlist"
        try:
            args = spec.input_model.model_validate(call.arguments)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
                for e in exc.errors(include_url=False)
            )
            return f"invalid arguments for {spec.name}: {problems[:400]}"
        return ValidatedCall(spec=spec, args=args, call=call)

    async def execute(self, validated: ValidatedCall, ctx: ToolContext) -> ExecutionOutcome:
        spec = validated.spec
        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(spec.executor(validated.args, ctx), timeout=spec.timeout_seconds)
        except TimeoutError:
            return ExecutionOutcome("failed", _ms(started), "", [], f"timed out after {spec.timeout_seconds:.0f}s")
        except Exception as exc:  # tool failures are data, not crashes
            return ExecutionOutcome("failed", _ms(started), "", [], f"{type(exc).__name__}: {str(exc)[:300]}")
        evidence, truncated = _bound(result.evidence, spec.max_response_bytes)
        return ExecutionOutcome("completed", _ms(started), result.summary[:500], evidence, truncated=truncated)


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _size(items: list[EvidenceDraft]) -> int:
    return len(json.dumps([i.model_dump(mode="json") for i in items]))


def _bound(items: list[EvidenceDraft], limit: int) -> tuple[list[EvidenceDraft], bool]:
    """Shrink relevant_fields (longest lists first) until the payload fits the limit."""
    truncated = False
    for _ in range(40):
        if _size(items) <= limit:
            return items, truncated
        truncated = True
        candidates = [
            (len(json.dumps(v)), item, key)
            for item in items
            for key, v in item.relevant_fields.items()
            if isinstance(v, list | dict | str)
        ]
        if not candidates:
            break
        _, item, key = max(candidates, key=lambda c: c[0])
        value = item.relevant_fields[key]
        if isinstance(value, list) and len(value) > 1:
            item.relevant_fields[key] = value[: len(value) // 2]
        elif isinstance(value, str) and len(value) > 80:
            item.relevant_fields[key] = value[: len(value) // 2] + "...[truncated]"
        else:
            item.relevant_fields[key] = "[truncated]"
        item.relevant_fields["_truncated"] = True
    while len(items) > 1 and _size(items) > limit:
        items = items[:-1]
    return items, True
