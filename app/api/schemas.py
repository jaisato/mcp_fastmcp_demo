from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.reports.models import (
    OutputFormat,
    ReleaseNotesParams,
    RepoHealthParams,
    ReportKind,
    WeeklyActivityParams,
)

DEFAULT_FORMATS: list[OutputFormat] = ["pdf", "markdown"]


def _pdf_only() -> list[OutputFormat]:
    return ["pdf"]


class _WithFormats(BaseModel):
    formats: list[OutputFormat] = Field(default_factory=lambda: list(DEFAULT_FORMATS), min_length=1)


class ReleaseNotesRequest(ReleaseNotesParams, _WithFormats):
    pass


class WeeklyActivityRequest(WeeklyActivityParams, _WithFormats):
    pass


class RepoHealthRequest(RepoHealthParams, _WithFormats):
    pass


class ArtifactOut(BaseModel):
    format: str
    bytes: int
    mime: str
    sha256: str
    download_path: str


class DeliveryOut(BaseModel):
    channel: str
    target: str
    status: str
    attempts: int
    error: str | None = None


class RunOut(BaseModel):
    id: str
    kind: str
    status: str
    params: dict[str, Any]
    formats: list[str]
    title: str | None = None
    summary: str | None = None
    summary_source: str | None = None
    llm_model: str | None = None
    error: str | None = None
    requested_by: str
    schedule_id: str | None = None
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    artifacts: list[ArtifactOut] = []
    deliveries: list[DeliveryOut] = []


class RunList(BaseModel):
    items: list[RunOut]
    total: int
    limit: int
    offset: int


class RepositoryIn(BaseModel):
    full_name: str = Field(examples=["modelcontextprotocol/python-sdk"])
    llm_allowed: bool = True


class RepositoryPatch(BaseModel):
    llm_allowed: bool


class RepositoryOut(BaseModel):
    id: str
    full_name: str
    default_branch: str | None
    llm_allowed: bool
    created_at: datetime


class ScheduleIn(BaseModel):
    name: str = Field(max_length=120)
    kind: ReportKind
    params: dict[str, Any]
    cron: str = Field(examples=["0 8 * * 1"], description="Cron de 5 campos evaluado en `timezone`")
    timezone: str = "UTC"
    formats: list[OutputFormat] = Field(default_factory=_pdf_only, min_length=1)
    channels: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Canales: webhook{url,secret}, slack{webhook_url}, email{to,attach}, "
        "github_issue{repository,issue_number}, github_release{repository,tag,formats}",
    )
    enabled: bool = True


class SchedulePatch(BaseModel):
    name: str | None = None
    params: dict[str, Any] | None = None
    cron: str | None = None
    timezone: str | None = None
    formats: list[OutputFormat] | None = None
    channels: list[dict[str, Any]] | None = None
    enabled: bool | None = None


class ScheduleOut(BaseModel):
    id: str
    name: str
    kind: str
    params: dict[str, Any]
    cron: str
    timezone: str
    formats: list[str]
    channels: list[dict[str, Any]]
    enabled: bool
    next_run_at: str | None
    last_run_at: str | None
    last_run_id: str | None


class CronPreview(BaseModel):
    cron: str
    timezone: str
    next_runs: list[datetime]


class ApiKeyIn(BaseModel):
    name: str = Field(max_length=100)
    scopes: list[str] = Field(default_factory=lambda: ["read"], min_length=1)
    user_email: str | None = Field(default=None, description="Por defecto, el usuario que llama")
    expires_in_days: int | None = Field(default=None, ge=1, le=730)


class ApiKeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    user_email: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    token: str = Field(description="Se muestra una única vez")


class MeOut(BaseModel):
    email: str
    role: str
    scopes: list[str]
    via: str
