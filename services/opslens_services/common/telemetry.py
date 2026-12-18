"""OpenTelemetry setup: traces and logs exported over OTLP/HTTP to the Collector."""

from __future__ import annotations

from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import Logger as OtelLogger
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from .config import ServiceSettings

EXCLUDED_URLS = "health,metrics,admin"


class Telemetry:
    def __init__(self, settings: ServiceSettings) -> None:
        self.settings = settings
        resource = Resource.create(
            {
                "service.name": settings.service_name,
                "service.version": settings.version,
                "deployment.environment.name": settings.environment,
            }
        )
        self.tracer_provider = TracerProvider(resource=resource)
        self.logger_provider = LoggerProvider(resource=resource)
        if settings.otel_enabled:
            base = settings.otel_exporter_otlp_endpoint.rstrip("/")
            self.tracer_provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces", timeout=5))
            )
            self.logger_provider.add_log_record_processor(
                BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{base}/v1/logs", timeout=5))
            )
        trace.set_tracer_provider(self.tracer_provider)
        set_logger_provider(self.logger_provider)
        self.tracer = trace.get_tracer(settings.service_name)
        self.otel_logger: OtelLogger | None = (
            self.logger_provider.get_logger(settings.service_name) if settings.otel_enabled else None
        )

    def instrument(self, app: Any, engine: Any | None = None, redis: bool = False, version_getter: Any = None) -> None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        def server_hook(span: trace.Span, scope: dict[str, Any]) -> None:
            if span.is_recording() and version_getter is not None:
                span.set_attribute("deployment.version", version_getter())

        FastAPIInstrumentor.instrument_app(
            app,
            excluded_urls=EXCLUDED_URLS,
            server_request_hook=server_hook,
            tracer_provider=self.tracer_provider,
        )
        HTTPXClientInstrumentor().instrument(tracer_provider=self.tracer_provider)
        if engine is not None:
            from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

            SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine, tracer_provider=self.tracer_provider)
        if redis:
            from opentelemetry.instrumentation.redis import RedisInstrumentor

            RedisInstrumentor().instrument(tracer_provider=self.tracer_provider)

    def shutdown(self) -> None:
        self.tracer_provider.shutdown()
        self.logger_provider.shutdown()
