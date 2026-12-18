"""Service configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_VERSIONS = {
    "user-service": "1.8.0",
    "order-service": "3.2.0",
    "payment-service": "2.4.1",
    "payment-worker": "2.4.1",
}


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    service_name: str = "user-service"
    service_version: str | None = None
    environment: str = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://shop_app:shop@127.0.0.1:5432/shop"
    redis_url: str = "redis://127.0.0.1:6379/0"
    user_service_url: str = "http://127.0.0.1:8101"
    payment_service_url: str = "http://127.0.0.1:8103"

    otel_enabled: bool = True
    otel_exporter_otlp_endpoint: str = "http://127.0.0.1:4318"

    db_pool_size: int = Field(default=10, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    http_timeout_seconds: float = Field(default=8.0, gt=0, le=60)

    fault_injection_enabled: bool = False
    fault_admin_token: SecretStr = SecretStr("")
    fault_max_duration_seconds: int = Field(default=900, ge=10, le=3600)
    memory_pressure_max_mb: int = Field(default=384, ge=16, le=1024)
    memory_warn_threshold_mb: int = Field(default=300, ge=50, le=4096)

    settlement_stream: str = "payments:settlement"
    settlement_group: str = "settlement-workers"
    settlement_stream_maxlen: int = Field(default=10_000, ge=100, le=1_000_000)

    @property
    def version(self) -> str:
        return self.service_version or DEFAULT_VERSIONS.get(self.service_name, "0.0.0")

    @property
    def faults_allowed(self) -> bool:
        """Fault injection requires explicit opt-in, development mode and an admin token."""
        return (
            self.fault_injection_enabled
            and self.environment == "development"
            and len(self.fault_admin_token.get_secret_value()) >= 8
        )


@lru_cache
def get_settings() -> ServiceSettings:
    return ServiceSettings()
