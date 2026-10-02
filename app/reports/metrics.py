"""Métricas puras sobre datos de GitHub y cálculo del score de salud."""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime
from itertools import pairwise

from app.reports.models import Contributor, HealthComponent


def median(values: Iterable[float]) -> float | None:
    data = [v for v in values if v is not None]
    return round(float(statistics.median(data)), 1) if data else None


def hours_between(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds() / 3600, 1)


def top_contributors(names: Iterable[str | None], limit: int = 5) -> list[Contributor]:
    counts = Counter(n for n in names if n)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    return [Contributor(name=name, commits=count) for name, count in ranked[:limit]]


def bus_factor(names: Iterable[str | None], threshold: float = 0.5) -> int:
    """Mínimo número de personas que acumulan >= threshold de los commits."""
    counts = sorted(Counter(n for n in names if n).values(), reverse=True)
    total = sum(counts)
    if total == 0:
        return 0
    acc = 0
    for i, value in enumerate(counts, start=1):
        acc += value
        if acc >= threshold * total:
            return i
    return len(counts)  # pragma: no cover - inalcanzable con threshold <= 1


def release_cadence_days(published: Sequence[datetime]) -> float | None:
    dates = sorted(published)
    if len(dates) < 2:
        return None
    gaps = [(b - a).total_seconds() / 86400 for a, b in pairwise(dates)]
    return median(gaps)


def tier(value: float, tiers: Sequence[tuple[float, float]], default: float) -> float:
    """Primer ``score`` cuyo ``limit`` es >= value (tiers ordenados de menor a mayor)."""
    for limit, score in tiers:
        if value <= limit:
            return score
    return default


def grade_for(score: int) -> str:
    for threshold, grade in ((85, "A"), (70, "B"), (55, "C"), (40, "D")):
        if score >= threshold:
            return grade
    return "F"


# --------------------------------------------------------- componentes salud
def score_activity(days_since_push: float | None, archived: bool) -> HealthComponent:
    max_score = 25.0
    if archived:
        return HealthComponent(
            key="activity", label="Actividad", score=0, max_score=max_score, detail="Repositorio archivado."
        )
    if days_since_push is None:
        return HealthComponent(
            key="activity", label="Actividad", score=0, max_score=max_score, detail="Sin pushes registrados."
        )
    score = tier(days_since_push, ((7, 25.0), (30, 18.0), (90, 10.0), (365, 4.0)), 0.0)
    return HealthComponent(
        key="activity",
        label="Actividad",
        score=score,
        max_score=max_score,
        detail=f"Último push hace {int(days_since_push)} días.",
    )


def score_releases(days_since_release: float | None, total_releases: int) -> HealthComponent:
    max_score = 15.0
    if total_releases == 0 or days_since_release is None:
        return HealthComponent(
            key="releases",
            label="Releases",
            score=0,
            max_score=max_score,
            detail="No hay releases publicadas.",
        )
    score = 15.0 if days_since_release <= 180 else 7.0
    return HealthComponent(
        key="releases",
        label="Releases",
        score=score,
        max_score=max_score,
        detail=f"{total_releases} releases; la última hace {int(days_since_release)} días.",
    )


def score_issues(opened: int, closed: int) -> HealthComponent:
    max_score = 15.0
    if opened == 0:
        return HealthComponent(
            key="issues",
            label="Gestión de issues",
            score=max_score,
            max_score=max_score,
            detail=f"Sin issues nuevas en 90 días ({closed} cerradas).",
        )
    ratio = min(closed / opened, 1.0)
    return HealthComponent(
        key="issues",
        label="Gestión de issues",
        score=round(max_score * ratio, 1),
        max_score=max_score,
        detail=f"{opened} abiertas y {closed} cerradas en 90 días (ratio de cierre {ratio:.0%}).",
    )


def score_pr_flow(median_hours: float | None, merged: int) -> HealthComponent:
    max_score = 15.0
    if merged == 0 or median_hours is None:
        return HealthComponent(
            key="pr_flow",
            label="Flujo de PRs",
            score=9.0,  # neutral: sin datos no se penaliza ni se recomienda nada
            max_score=max_score,
            detail="Sin PRs mergeados en 90 días.",
        )
    score = tier(median_hours, ((24, 15.0), (72, 12.0), (168, 8.0), (720, 4.0)), 1.0)
    return HealthComponent(
        key="pr_flow",
        label="Flujo de PRs",
        score=score,
        max_score=max_score,
        detail=f"{merged} PRs mergeados; mediana de {median_hours} h hasta merge.",
    )


def score_bus_factor(value: int) -> HealthComponent:
    max_score = 10.0
    score = {0: 0.0, 1: 3.0, 2: 6.0}.get(value, 10.0)
    return HealthComponent(
        key="bus_factor",
        label="Bus factor",
        score=score,
        max_score=max_score,
        detail=f"{value} persona(s) concentran la mitad de los commits de 90 días.",
    )


def score_community(health_percentage: int | None) -> HealthComponent:
    max_score = 10.0
    if health_percentage is None:
        return HealthComponent(
            key="community",
            label="Perfil de comunidad",
            score=0,
            max_score=max_score,
            detail="Perfil de comunidad no disponible.",
        )
    return HealthComponent(
        key="community",
        label="Perfil de comunidad",
        score=round(max_score * max(0, min(health_percentage, 100)) / 100, 1),
        max_score=max_score,
        detail=f"Health percentage de GitHub: {health_percentage}%.",
    )


def score_ci(latest_conclusion: str | None, runs_found: int) -> HealthComponent:
    max_score = 10.0
    if runs_found == 0:
        return HealthComponent(
            key="ci",
            label="CI",
            score=2.0,
            max_score=max_score,
            detail="No se han encontrado ejecuciones de GitHub Actions en la rama principal.",
        )
    if latest_conclusion is None:
        return HealthComponent(
            key="ci",
            label="CI",
            score=6.0,
            max_score=max_score,
            detail="Hay ejecuciones recientes, pero ninguna concluyente (omitidas, canceladas o en curso).",
        )
    score = 10.0 if latest_conclusion == "success" else 0.0
    return HealthComponent(
        key="ci",
        label="CI",
        score=score,
        max_score=max_score,
        detail=f"Última ejecución en la rama principal: {latest_conclusion or 'desconocida'}.",
    )


RECOMMENDATIONS: dict[str, str] = {
    "activity": "Retoma la actividad o documenta el estado del proyecto (mantenimiento, archivado).",
    "releases": "Publica releases versionadas con notas para que los consumidores actualicen con confianza.",
    "issues": "Revisa el backlog: cierra issues resueltas o duplicadas y etiqueta las pendientes.",
    "pr_flow": "Reduce el tiempo de revisión: PRs más pequeños, CODEOWNERS y revisores asignados.",
    "bus_factor": "Reparte el conocimiento: pairing, revisiones cruzadas y documentación de lo crítico.",
    "community": "Añade README, CONTRIBUTING, CODE_OF_CONDUCT, LICENSE y plantillas de issues/PR.",
    "ci": "Configura o arregla GitHub Actions en la rama principal (tests, lint y build).",
}


def recommendations_for(components: Sequence[HealthComponent], threshold: float = 0.6) -> list[str]:
    return [RECOMMENDATIONS[c.key] for c in components if c.ratio < threshold and c.key in RECOMMENDATIONS]
