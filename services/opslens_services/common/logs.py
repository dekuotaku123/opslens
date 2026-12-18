"""Structured JSON logging that is mirrored to OpenTelemetry (-> Collector -> Loki).

Every record carries service, version, event, request_id and the active
trace_id/span_id so logs can be joined with traces.
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.logs import Logger as OtelLogger
from opentelemetry.logs import SeverityNumber

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

_SENSITIVE = re.compile(r"pass(word)?|secret|token|authorization|api[_-]?key|cookie|credential", re.I)
_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
_SEVERITY = {
    "DEBUG": SeverityNumber.DEBUG,
    "INFO": SeverityNumber.INFO,
    "WARN": SeverityNumber.WARN,
    "ERROR": SeverityNumber.ERROR,
}
_MAX_STR = 500


def _clean(fields: dict[str, Any]) -> dict[str, str | int | float | bool]:
    out: dict[str, str | int | float | bool] = {}
    for key, value in fields.items():
        if value is None or _SENSITIVE.search(key):
            continue
        if isinstance(value, bool | int | float):
            out[key] = value
        else:
            out[key] = str(value)[:_MAX_STR]
    return out


class EventLogger:
    def __init__(
        self,
        service: str,
        version_getter: Callable[[], str],
        otel_logger: OtelLogger | None = None,
        level: str = "INFO",
    ) -> None:
        self.service = service
        self._version = version_getter
        self._otel = otel_logger
        self._min = _LEVELS.get(level.upper().replace("WARNING", "WARN"), 20)

    def _emit(self, level: str, event: str, message: str, *, export: bool = True, **fields: Any) -> None:
        if _LEVELS[level] < self._min:
            return
        clean = _clean(fields)
        span_ctx = trace.get_current_span().get_span_context()
        now_ns = time.time_ns()
        record: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(now_ns / 1e9, tz=UTC).isoformat(timespec="milliseconds"),
            "level": level,
            "service": self.service,
            "version": self._version(),
            "event": event,
            "message": message[:_MAX_STR],
            "request_id": request_id_var.get(),
        }
        if span_ctx.is_valid:
            record["trace_id"] = format(span_ctx.trace_id, "032x")
            record["span_id"] = format(span_ctx.span_id, "016x")
        record.update(clean)
        sys.stdout.write(json.dumps(record, default=str) + "\n")
        sys.stdout.flush()
        if export and self._otel is not None:
            attributes: dict[str, Any] = {"event": event, "version": self._version(), **clean}
            if record["request_id"]:
                attributes["request_id"] = record["request_id"]
            self._otel.emit(
                timestamp=now_ns,
                context=otel_context.get_current(),
                severity_number=_SEVERITY[level],
                severity_text=level,
                body=message[:_MAX_STR],
                attributes=attributes,
            )

    def debug(self, event: str, message: str, **fields: Any) -> None:
        self._emit("DEBUG", event, message, **fields)

    def info(self, event: str, message: str, **fields: Any) -> None:
        self._emit("INFO", event, message, **fields)

    def warning(self, event: str, message: str, **fields: Any) -> None:
        self._emit("WARN", event, message, **fields)

    def error(self, event: str, message: str, **fields: Any) -> None:
        self._emit("ERROR", event, message, **fields)

    def local(self, event: str, message: str, **fields: Any) -> None:
        """stdout-only record (never exported to Loki). Used for fault-control audit
        entries so scenario ground truth never reaches the agent's telemetry."""
        self._emit("INFO", event, message, export=False, **fields)
