"""Dashboard data (real Prometheus values) and dependency health checks."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import redis.asyncio as aioredis
from sqlalchemy import text

from app.agents.llm import ollama_status
from app.core.config import Settings
from app.core.errors import APIError
from app.database.session import Database
from app.diagnostics import catalog
from app.diagnostics.clients import PrometheusClient, TelemetryBackendError
from app.diagnostics.metric_templates import TEMPLATES, MetricName, render

log = logging.getLogger("opslens.platform")


def _num(result: list[dict[str, Any]]) -> float | None:
    if not result:
        return None
    value = float(result[0]["value"][1])
    return value if math.isfinite(value) else None


class PlatformService:
    def __init__(self, settings: Settings, db: Database, http: httpx.AsyncClient, cache: aioredis.Redis) -> None:
        self.settings, self.db, self.http, self.cache = settings, db, http, cache
        self.prom = PrometheusClient(http, settings.prometheus_url)

    async def _cached(self, key: str, producer: Any) -> Any:
        ttl = self.settings.metrics_cache_ttl_seconds
        if ttl > 0:
            try:
                hit = await self.cache.get(key)
                if hit:
                    return json.loads(hit)
            except Exception as exc:  # cache is an optimisation only
                log.debug("metrics cache read failed: %s", type(exc).__name__)
        value = await producer()
        if ttl > 0:
            try:
                await self.cache.set(key, json.dumps(value, default=str), ex=ttl)
            except Exception as exc:
                log.debug("metrics cache write failed: %s", type(exc).__name__)
        return value

    async def metrics_summary(self) -> dict[str, Any]:
        async def produce() -> dict[str, Any]:
            services: dict[str, Any] = {}

            async def one(service: str) -> None:
                info = catalog.SERVICES[service]
                wanted = [m for m in (MetricName.REQUEST_RATE, MetricName.ERROR_RATE, MetricName.LATENCY_P95,
                                      MetricName.MEMORY_RSS, MetricName.DB_POOL_UTILIZATION,
                                      MetricName.QUEUE_BACKLOG, MetricName.QUEUE_OLDEST_AGE) if m in info.metrics]
                values = await asyncio.gather(*(self.prom.query(render(m, service)) for m in wanted))
                up = await self.prom.query(f'up{{job="{service}"}}')
                services[service] = {"up": _num(up) == 1.0 if up else None,
                                     **{m.value: _num(v) for m, v in zip(wanted, values, strict=True)}}

            try:
                await asyncio.gather(*(one(s) for s in catalog.SERVICES))
            except TelemetryBackendError as exc:
                raise APIError(503, "prometheus_unavailable", f"Prometheus unavailable: {exc}") from None
            return {"generated_at": datetime.now(UTC).isoformat(), "services": services,
                    "units": {m.value: TEMPLATES[m].unit for m in TEMPLATES}}

        return await self._cached("opslens:metrics:summary", produce)  # type: ignore[no-any-return]

    async def service_series(self, service: str, minutes: int) -> dict[str, Any]:
        if service not in catalog.SERVICES:
            raise APIError(404, "not_found", f"service '{service}' not found")
        end = datetime.now(UTC)
        start = end - timedelta(minutes=minutes)
        step = max(5, int(minutes * 60 / 120))
        metrics = sorted(catalog.SERVICES[service].metrics, key=lambda m: m.value)

        async def produce() -> dict[str, Any]:
            try:
                series = await asyncio.gather(*(self.prom.query_range(render(m, service), start, end, step)
                                                for m in metrics))
            except TelemetryBackendError as exc:
                raise APIError(503, "prometheus_unavailable", f"Prometheus unavailable: {exc}") from None
            return {"service": service, "start": start.isoformat(), "end": end.isoformat(), "step_seconds": step,
                    "series": {m.value: {"unit": TEMPLATES[m].unit,
                                         "points": [[ts, v] for ts, v in pts if math.isfinite(v)]}
                               for m, pts in zip(metrics, series, strict=True)}}

        return await self._cached(f"opslens:metrics:{service}:{minutes}", produce)  # type: ignore[no-any-return]

    async def service_health(self) -> dict[str, Any]:
        urls = self.settings.service_urls()

        async def one(service: str) -> tuple[str, dict[str, Any]]:
            started = time.perf_counter()
            try:
                resp = await self.http.get(f"{urls[service]}/health", timeout=3)
                body = resp.json()
                body["response_ms"] = round((time.perf_counter() - started) * 1000, 1)
                return service, body
            except Exception as exc:
                return service, {"service": service, "status": "unreachable", "error": type(exc).__name__}

        return dict(await asyncio.gather(*(one(s) for s in catalog.SERVICES)))

    async def dependencies(self) -> dict[str, Any]:
        async def http_check(name: str, url: str) -> tuple[str, dict[str, Any]]:
            started = time.perf_counter()
            try:
                resp = await self.http.get(url, timeout=3)
                ok = resp.status_code < 400
                return name, {"status": "ok" if ok else "down", "http_status": resp.status_code,
                              "latency_ms": round((time.perf_counter() - started) * 1000, 1), "url": url}
            except Exception as exc:
                return name, {"status": "down", "error": type(exc).__name__, "url": url}

        async def postgres() -> tuple[str, dict[str, Any]]:
            try:
                async with self.db.engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                return "postgres", {"status": "ok"}
            except Exception as exc:
                return "postgres", {"status": "down", "error": type(exc).__name__}

        async def redis_check() -> tuple[str, dict[str, Any]]:
            try:
                await self.cache.ping()
                return "redis", {"status": "ok"}
            except Exception as exc:
                return "redis", {"status": "down", "error": type(exc).__name__}

        async def llm() -> tuple[str, dict[str, Any]]:
            st = await ollama_status(self.settings, self.http)
            ok = st["reachable"] and st["model_installed"]
            return "ollama", {"status": "ok" if ok else ("degraded" if st["reachable"] else "down"),
                              "model": st["configured_model"], "model_installed": st["model_installed"],
                              "version": st["version"], "error": st["error"]}

        s = self.settings
        checks = await asyncio.gather(
            postgres(), redis_check(), llm(),
            http_check("prometheus", f"{s.prometheus_url}/-/ready"),
            http_check("loki", f"{s.loki_url}/ready"),
            http_check("tempo", f"{s.tempo_url}/ready"),
            http_check("otel_collector", f"{s.otel_collector_health_url}/"),
            http_check("grafana", f"{s.grafana_url}/api/health"),
        )
        return {"checked_at": datetime.now(UTC).isoformat(), "dependencies": dict(checks)}
