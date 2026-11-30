"""Configuración centralizada (12-factor): todo se lee de variables de entorno."""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["dev", "test", "staging", "prod"]
LLMProviderName = Literal["none", "fake", "openai", "azure_openai", "anthropic"]

_INSECURE_DEFAULT_SECRET = "change-me-dev-secret-at-least-32-chars-long"  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # --- Aplicación ---
    app_env: Environment = "dev"
    app_version: str = "dev"
    log_level: str = "INFO"
    log_json: bool = False
    secret_key: SecretStr = SecretStr(_INSECURE_DEFAULT_SECRET)
    fernet_key: SecretStr | None = None
    public_base_url: str = "http://localhost:8080"
    legacy_public: bool = False
    legacy_endpoints_enabled: bool = True

    # --- Persistencia ---
    database_url: str = "postgresql+asyncpg://repopulse:repopulse@postgres:5432/repopulse"
    database_echo: bool = False
    redis_url: str | None = "redis://redis:6379/0"
    jobs_backend: Literal["redis", "inmemory"] = "redis"

    # --- Object storage ---
    storage_backend: Literal["s3", "local"] = "s3"
    data_dir: str = "/data"
    s3_endpoint_url: str | None = None
    s3_public_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_bucket: str = "repopulse-reports"
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_create_bucket: bool = False
    artifact_url_ttl_seconds: int = Field(default=3600, ge=60, le=7 * 24 * 3600)

    # --- GitHub ---
    github_api_url: str = "https://api.github.com"
    github_token: SecretStr | None = None
    github_timeout_seconds: float = 20.0
    github_max_retries: int = 3
    github_cache_ttl_seconds: int = 24 * 3600

    # --- LLM ---
    llm_provider: LLMProviderName = "none"
    llm_model: str | None = None
    llm_max_input_chars: int = 24_000
    llm_max_output_tokens: int = 700
    llm_timeout_seconds: float = 60.0
    llm_daily_token_budget: int = 200_000
    llm_cache_ttl_seconds: int = 7 * 24 * 3600
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: SecretStr | None = None
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_deployment: str | None = None
    anthropic_api_key: SecretStr | None = None

    # --- Informes ---
    report_max_repos: int = 10
    report_max_days: int = 92
    report_max_commits: int = 500
    stale_pr_days: int = 14
    max_wait_seconds: int = 60

    # --- Conversor legacy ---
    max_convert_input_bytes: int = 1_000_000
    # Plazo de cada conversión (proceso aparte): 1 MB de Markdown corriente a PDF tarda unos 23 s.
    convert_timeout_seconds: float = 60.0
    legacy_output_retention_hours: int = 72

    # --- Entrega ---
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str = "RepoPulse <repopulse@localhost>"
    smtp_starttls: bool = True
    smtp_ssl: bool = False
    webhook_allow_private: bool = False
    delivery_max_attempts: int = 3

    # --- Seguridad / API ---
    rate_limit_per_minute: int = 120
    session_max_age_seconds: int = 8 * 3600

    # --- Scheduler ---
    scheduler_interval_seconds: float = 30.0
    scheduler_heartbeat_url: str | None = None

    # --- Observabilidad ---
    sentry_dsn: str | None = None
    metrics_token: SecretStr | None = None

    # --- Seed (solo dev) ---
    seed_admin_email: str = "admin@example.com"
    seed_admin_password: SecretStr = SecretStr("admin12345")

    @field_validator("redis_url", "s3_endpoint_url", "s3_public_endpoint_url", "smtp_host", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        return None if value == "" else value

    @property
    def is_production(self) -> bool:
        return self.app_env in {"staging", "prod"}

    @property
    def legacy_output_dir(self) -> str:
        return f"{self.data_dir.rstrip('/')}/out"

    def fernet_key_bytes(self) -> bytes:
        """Clave Fernet: la explícita o derivada de SECRET_KEY."""
        if self.fernet_key and self.fernet_key.get_secret_value():
            return self.fernet_key.get_secret_value().encode()
        digest = hashlib.sha256(b"repopulse-fernet:" + self.secret_key.get_secret_value().encode()).digest()
        return base64.urlsafe_b64encode(digest)

    def validate_for_runtime(self) -> None:
        """Falla rápido si producción arranca con configuración insegura."""
        if not self.is_production:
            return
        problems = []
        if (
            self.secret_key.get_secret_value() == _INSECURE_DEFAULT_SECRET
            or len(self.secret_key.get_secret_value()) < 32
        ):
            problems.append("SECRET_KEY debe ser aleatoria y de al menos 32 caracteres")
        if self.legacy_public:
            problems.append("LEGACY_PUBLIC no puede estar activo en staging/prod")
        if self.webhook_allow_private:
            problems.append("WEBHOOK_ALLOW_PRIVATE no puede estar activo en staging/prod")
        if problems:
            raise RuntimeError("Configuración insegura: " + "; ".join(problems))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
