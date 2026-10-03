"""Modelos de dominio de RepoPulse (puros, sin IO)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.github.validation import check_ref, parse_full_name

OutputFormat = Literal["markdown", "html", "pdf", "docx"]
ALL_FORMATS: tuple[OutputFormat, ...] = ("markdown", "html", "pdf", "docx")
SummarySource = Literal["llm", "deterministic"]


class ReportKind(StrEnum):
    RELEASE_NOTES = "release_notes"
    WEEKLY_ACTIVITY = "weekly_activity"
    REPO_HEALTH = "repo_health"


class ReportInputError(ValueError):
    """Parámetros de informe inválidos o insuficientes."""


def _validate_full_name(value: str) -> str:
    owner, repo = parse_full_name(value)
    return f"{owner}/{repo}"


# ---------------------------------------------------------------- parámetros
class ReleaseNotesParams(BaseModel):
    repository: str = Field(description="Repositorio 'owner/repo'", examples=["octocat/hello-world"])
    base: str | None = Field(default=None, description="Ref inicial (por defecto, la release anterior)")
    head: str | None = Field(default=None, description="Ref final (por defecto, la rama principal)")

    @field_validator("repository")
    @classmethod
    def _v_repo(cls, value: str) -> str:
        return _validate_full_name(value)

    @field_validator("base", "head")
    @classmethod
    def _v_ref(cls, value: str | None) -> str | None:
        return check_ref(value) if value else None


class WeeklyActivityParams(BaseModel):
    repositories: list[str] = Field(min_length=1, description="Lista de 'owner/repo'")
    since: date | None = Field(default=None, description="Inicio (incluido). Por defecto, until - 6 días")
    until: date | None = Field(default=None, description="Fin (incluido). Por defecto, hoy (UTC)")

    @field_validator("repositories")
    @classmethod
    def _v_repos(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for item in value:
            name = _validate_full_name(item)
            if name.lower() not in {s.lower() for s in seen}:
                seen.append(name)
        return seen

    @model_validator(mode="after")
    def _v_window(self) -> WeeklyActivityParams:
        if self.since and self.until and self.since > self.until:
            raise ValueError("since no puede ser posterior a until")
        return self

    def window(self, today: date) -> tuple[date, date]:
        until = self.until or today
        since = self.since or (until - timedelta(days=6))
        return since, until


class RepoHealthParams(BaseModel):
    repository: str = Field(description="Repositorio 'owner/repo'")

    @field_validator("repository")
    @classmethod
    def _v_repo(cls, value: str) -> str:
        return _validate_full_name(value)


PARAMS_BY_KIND: dict[ReportKind, type[BaseModel]] = {
    ReportKind.RELEASE_NOTES: ReleaseNotesParams,
    ReportKind.WEEKLY_ACTIVITY: WeeklyActivityParams,
    ReportKind.REPO_HEALTH: RepoHealthParams,
}


def day_bounds(since: date, until: date) -> tuple[datetime, datetime]:
    """[since 00:00, until+1 00:00) en UTC."""
    return (
        datetime.combine(since, time.min, tzinfo=UTC),
        datetime.combine(until + timedelta(days=1), time.min, tzinfo=UTC),
    )


# ------------------------------------------------------------------- piezas
class Contributor(BaseModel):
    name: str
    commits: int


class CommitEntry(BaseModel):
    sha: str
    title: str
    author: str | None = None
    date: datetime | None = None
    url: str | None = None
    type: str | None = None
    scope: str | None = None
    breaking: bool = False
    breaking_note: str | None = None
    pr_number: int | None = None

    @property
    def short_sha(self) -> str:
        return self.sha[:7]


class Section(BaseModel):
    key: str
    title: str
    entries: list[CommitEntry]


class PullSummary(BaseModel):
    number: int
    title: str
    author: str | None = None
    url: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    merged_at: datetime | None = None
    closed_at: datetime | None = None
    draft: bool = False
    hours_to_merge: float | None = None
    days_idle: int | None = None


class ReleaseSummary(BaseModel):
    tag: str
    name: str | None = None
    url: str | None = None
    published_at: datetime | None = None
    prerelease: bool = False


class HealthComponent(BaseModel):
    key: str
    label: str
    score: float
    max_score: float
    detail: str

    @property
    def ratio(self) -> float:
        return self.score / self.max_score if self.max_score else 0.0


# ------------------------------------------------------------------ informes
class _ReportBase(BaseModel):
    generated_at: datetime
    summary: str = ""
    summary_source: SummarySource = "deterministic"

    @property
    def title(self) -> str:  # pragma: no cover - sobrescrito
        raise NotImplementedError


class ReleaseNotesReport(_ReportBase):
    kind: Literal["release_notes"] = "release_notes"
    repository: str
    repository_url: str | None = None
    base: str
    head: str
    compare_url: str | None = None
    total_commits: int
    sections: list[Section]
    breaking_changes: list[CommitEntry]
    contributors: list[Contributor]
    files_changed: int = 0
    additions: int = 0
    deletions: int = 0
    truncated: bool = False

    @property
    def title(self) -> str:
        return f"Release notes {self.repository}: {self.base} → {self.head}"


class RepoActivity(BaseModel):
    repository: str
    url: str | None = None
    default_branch: str | None = None
    commits: int = 0
    authors: int = 0
    top_contributors: list[Contributor] = []
    prs_opened: int = 0
    prs_merged: int = 0
    prs_closed_unmerged: int = 0
    median_hours_to_merge: float | None = None
    merged_prs: list[PullSummary] = []
    stale_prs: list[PullSummary] = []
    issues_opened: int = 0
    issues_closed: int = 0
    releases: list[ReleaseSummary] = []
    truncated: bool = False


class WeeklyActivityReport(_ReportBase):
    kind: Literal["weekly_activity"] = "weekly_activity"
    since: date
    until: date
    repositories: list[RepoActivity]
    totals: dict[str, int]
    stale_pr_days: int = 14

    @property
    def title(self) -> str:
        names = ", ".join(r.repository for r in self.repositories[:3])
        if len(self.repositories) > 3:
            names += f" y {len(self.repositories) - 3} más"
        return f"Actividad semanal {self.since.isoformat()} – {self.until.isoformat()}: {names}"


class RepoHealthReport(_ReportBase):
    kind: Literal["repo_health"] = "repo_health"
    repository: str
    url: str | None = None
    description: str | None = None
    score: int
    grade: str
    components: list[HealthComponent]
    facts: dict[str, Any]
    recommendations: list[str]

    @property
    def title(self) -> str:
        return f"Salud del repositorio {self.repository}: {self.score}/100 ({self.grade})"


Report = Annotated[ReleaseNotesReport | WeeklyActivityReport | RepoHealthReport, Field(discriminator="kind")]


class _ReportEnvelope(BaseModel):
    report: Report


def report_from_dict(data: dict[str, Any]) -> ReleaseNotesReport | WeeklyActivityReport | RepoHealthReport:
    return _ReportEnvelope.model_validate({"report": data}).report
