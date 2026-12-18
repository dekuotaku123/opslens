"""OpsLens backend settings (environment variables / .env)."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]


class AgentMode(StrEnum):
    LIVE = "live"
    DETERMINISTIC_DEMO = "deterministic_demo"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(REPO_ROOT / ".env", ".env"), extra="ignore")

    environment: str = "development"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    database_url: str = "postgresql+asyncpg://opslens_app:opslens@127.0.0.1:5432/opslens"
    diagnostics_database_url: str = "postgresql+asyncpg://opslens_readonly:readonly@127.0.0.1:5432/opslens"
    redis_url: str = "redis://127.0.0.1:6379/1"

    prometheus_url: str = "http://127.0.0.1:9090"
    loki_url: str = "http://127.0.0.1:3100"
    tempo_url: str = "http://127.0.0.1:3200"
    otel_collector_health_url: str = "http://127.0.0.1:13133"
    grafana_url: str = "http://127.0.0.1:3000"
    # Structured-metadata key Loki assigns to OTLP severity text.
    loki_severity_label: str = "severity_text"

    user_service_url: str = "http://127.0.0.1:8101"
    order_service_url: str = "http://127.0.0.1:8102"
    payment_service_url: str = "http://127.0.0.1:8103"
    payment_worker_url: str = "http://127.0.0.1:8104"

    fault_injection_enabled: bool = False
    fault_admin_token: SecretStr = SecretStr("")

    llm_provider: str = "ollama"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_num_ctx: int = Field(default=8192, ge=2048, le=131072)
    ollama_temperature: float = Field(default=0.0, ge=0, le=2)
    ollama_timeout_seconds: float = Field(default=120, gt=0, le=900)
    ollama_think: bool = False
    ollama_keep_alive: str = "10m"
    llm_retries: int = Field(default=2, ge=0, le=5)
    agent_mode: AgentMode = AgentMode.LIVE

    agent_max_rounds: int = Field(default=3, ge=1, le=6)
    agent_max_tool_calls: int = Field(default=12, ge=2, le=40)
    agent_max_steps_per_round: int = Field(default=6, ge=1, le=12)
    agent_tool_timeout_seconds: float = Field(default=20, gt=0, le=120)
    agent_max_concurrent_investigations: int = Field(default=1, ge=1, le=4)
    agent_tool_concurrency: int = Field(default=3, ge=1, le=6)

    metrics_cache_ttl_seconds: int = Field(default=5, ge=0, le=300)

    @field_validator("llm_provider")
    @classmethod
    def only_local_provider(cls, value: str) -> str:
        if value != "ollama":
            raise ValueError("only the local 'ollama' provider is supported (no paid/external inference)")
        return value

    @property
    def faults_allowed(self) -> bool:
        return (
            self.fault_injection_enabled
            and self.environment == "development"
            and len(self.fault_admin_token.get_secret_value()) >= 8
        )

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def service_urls(self) -> dict[str, str]:
        return {
            "user-service": self.user_service_url,
            "order-service": self.order_service_url,
            "payment-service": self.payment_service_url,
            "payment-worker": self.payment_worker_url,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
