"""Thin, bounded HTTP clients for the documented Prometheus, Loki and Tempo APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx


class TelemetryBackendError(RuntimeError):
    """A telemetry backend was unreachable or returned an error."""


async def _get_json(http: httpx.AsyncClient, url: str, params: dict[str, Any], timeout: float,
                    headers: dict[str, str] | None = None) -> Any:
    try:
        resp = await http.get(url, params=params, timeout=timeout, headers=headers)
    except httpx.HTTPError as exc:
        raise TelemetryBackendError(f"{type(exc).__name__} contacting {url.split('?')[0]}") from exc
    if resp.status_code >= 400:
        raise TelemetryBackendError(f"HTTP {resp.status_code} from {url.split('?')[0]}: {resp.text[:200]}")
    try:
        return resp.json()
    except ValueError as exc:
        raise TelemetryBackendError(f"non-JSON response from {url}") from exc


class PrometheusClient:
    """GET /api/v1/query and /api/v1/query_range."""

    def __init__(self, http: httpx.AsyncClient, base_url: str, timeout: float = 10.0) -> None:
        self.http, self.base, self.timeout = http, base_url.rstrip("/"), timeout

    async def query_range(self, promql: str, start: datetime, end: datetime, step_s: int) -> list[tuple[float, float]]:
        data = await _get_json(self.http, f"{self.base}/api/v1/query_range",
                               {"query": promql, "start": start.timestamp(), "end": end.timestamp(),
                                "step": max(step_s, 1)}, self.timeout)
        if data.get("status") != "success":
            raise TelemetryBackendError(f"prometheus error: {data.get('error', 'unknown')}")
        result = data["data"]["result"]
        if not result:
            return []
        # Templates aggregate to one series; take the first defensively.
        return [(float(ts), float(v)) for ts, v in result[0]["values"]]

    async def query(self, promql: str, at: datetime | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": promql}
        if at is not None:
            params["time"] = at.timestamp()
        data = await _get_json(self.http, f"{self.base}/api/v1/query", params, self.timeout)
        if data.get("status") != "success":
            raise TelemetryBackendError(f"prometheus error: {data.get('error', 'unknown')}")
        return data["data"]["result"]


class LokiClient:
    """GET /loki/api/v1/query_range (log queries)."""

    def __init__(self, http: httpx.AsyncClient, base_url: str, timeout: float = 10.0) -> None:
        self.http, self.base, self.timeout = http, base_url.rstrip("/"), timeout

    async def query_range(self, logql: str, start: datetime, end: datetime, limit: int) -> list[dict[str, Any]]:
        data = await _get_json(
            self.http, f"{self.base}/loki/api/v1/query_range",
            {"query": logql, "start": int(start.timestamp() * 1e9), "end": int(end.timestamp() * 1e9),
             "limit": limit, "direction": "backward"},
            self.timeout,
            headers={"X-Loki-Response-Encoding-Flags": "categorize-labels"},
        )
        if data.get("status") != "success":
            raise TelemetryBackendError(f"loki error: {data.get('error', 'unknown')}")
        entries: list[dict[str, Any]] = []
        for stream in data["data"].get("result", []):
            labels = dict(stream.get("stream", {}))
            for value in stream.get("values", []):
                meta: dict[str, Any] = dict(labels)
                if len(value) > 2 and isinstance(value[2], dict):
                    meta.update(value[2].get("structuredMetadata", {}) or {})
                    meta.update(value[2].get("parsed", {}) or {})
                entries.append({"ts_ns": int(value[0]), "line": value[1], "labels": meta})
        entries.sort(key=lambda e: e["ts_ns"], reverse=True)
        return entries[:limit]


class TempoClient:
    """GET /api/search (TraceQL) and /api/v2/traces/{id} (fallback /api/traces/{id})."""

    def __init__(self, http: httpx.AsyncClient, base_url: str, timeout: float = 10.0) -> None:
        self.http, self.base, self.timeout = http, base_url.rstrip("/"), timeout

    async def search(self, traceql: str, start: datetime, end: datetime, limit: int) -> list[dict[str, Any]]:
        data = await _get_json(self.http, f"{self.base}/api/search",
                               {"q": traceql, "start": int(start.timestamp()), "end": int(end.timestamp()) + 1,
                                "limit": limit}, self.timeout)
        return list(data.get("traces") or [])

    async def get_trace(self, trace_id: str) -> dict[str, Any]:
        try:
            return await _get_json(self.http, f"{self.base}/api/v2/traces/{trace_id}", {}, self.timeout)
        except TelemetryBackendError as exc:
            if "HTTP 404" in str(exc) and "/api/v2/" in str(exc):
                return await _get_json(self.http, f"{self.base}/api/traces/{trace_id}", {}, self.timeout)
            raise
