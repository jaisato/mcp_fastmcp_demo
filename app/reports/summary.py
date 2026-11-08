"""Resumen ejecutivo: LLM con guardrails y fallback determinista."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from app.llm.base import LLMProvider
from app.llm.budget import KeyValueStore, TokenBudget
from app.llm.guardrails import SYSTEM_PROMPT, build_user_prompt, sanitize_output
from app.logging_setup import get_logger
from app.reports.models import (
    ReleaseNotesReport,
    RepoHealthReport,
    SummarySource,
    WeeklyActivityReport,
)

AnyReport = ReleaseNotesReport | WeeklyActivityReport | RepoHealthReport
log = get_logger(__name__)


@dataclass(frozen=True)
class SummaryOutcome:
    text: str
    source: SummarySource
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None


def _fmt_hours(hours: float | None) -> str:
    if hours is None:
        return "n/d"
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} días"


def deterministic_summary(report: AnyReport) -> str:
    if isinstance(report, ReleaseNotesReport):
        counts = {s.key: len(s.entries) for s in report.sections}
        lines = [
            f"- {report.total_commits} commits entre `{report.base}` y `{report.head}` "
            f"de {len(report.contributors)} personas.",
            f"- {counts.get('feat', 0)} funcionalidades nuevas y {counts.get('fix', 0)} correcciones.",
        ]
        if report.breaking_changes:
            lines.append(f"- Atención: {len(report.breaking_changes)} cambio(s) incompatible(s).")
        if report.files_changed:
            lines.append(
                f"- {report.files_changed} ficheros modificados (+{report.additions} / -{report.deletions})."
            )
        return "\n".join(lines)
    if isinstance(report, WeeklyActivityReport):
        t = report.totals
        merged_hours = [
            r.median_hours_to_merge for r in report.repositories if r.median_hours_to_merge is not None
        ]
        median = sorted(merged_hours)[len(merged_hours) // 2] if merged_hours else None
        lines = [
            f"- {t.get('commits', 0)} commits en {len(report.repositories)} repositorio(s) "
            f"entre {report.since.isoformat()} y {report.until.isoformat()}.",
            f"- {t.get('prs_merged', 0)} PRs mergeados y {t.get('prs_opened', 0)} abiertos "
            f"(mediana hasta merge: {_fmt_hours(median)}).",
            f"- {t.get('issues_opened', 0)} issues abiertas y {t.get('issues_closed', 0)} cerradas.",
        ]
        if t.get("releases"):
            lines.append(f"- {t['releases']} release(s) publicadas en el periodo.")
        if t.get("stale_prs"):
            lines.append(
                f"- Riesgo: {t['stale_prs']} PR(s) sin actividad desde hace más de "
                f"{report.stale_pr_days} días."
            )
        return "\n".join(lines)
    weakest = sorted(report.components, key=lambda c: c.ratio)[:2]
    lines = [f"- Puntuación global {report.score}/100 (nota {report.grade})."]
    lines += [f"- A mejorar: {c.label.lower()} ({c.score:g}/{c.max_score:g}). {c.detail}" for c in weakest]
    if report.facts.get("archived"):
        lines.append("- El repositorio está archivado.")
    return "\n".join(lines)


def facts_for(report: AnyReport) -> dict[str, Any]:
    """Hechos compactos (y acotados) que se envían al LLM."""
    base: dict[str, Any] = {"title": report.title, "kind": report.kind}
    if isinstance(report, ReleaseNotesReport):
        base |= {
            "total_commits": report.total_commits,
            "sections": {s.title: [e.title for e in s.entries[:25]] for s in report.sections},
            "breaking_changes": [e.breaking_note or e.title for e in report.breaking_changes[:10]],
            "contributors": [c.name for c in report.contributors[:10]],
            "diff": {
                "files": report.files_changed,
                "additions": report.additions,
                "deletions": report.deletions,
            },
        }
    elif isinstance(report, WeeklyActivityReport):
        base |= {
            "window": [report.since.isoformat(), report.until.isoformat()],
            "totals": report.totals,
            "repositories": [
                {
                    "name": r.repository,
                    "commits": r.commits,
                    "authors": r.authors,
                    "prs_merged": r.prs_merged,
                    "prs_opened": r.prs_opened,
                    "median_hours_to_merge": r.median_hours_to_merge,
                    "issues_opened": r.issues_opened,
                    "issues_closed": r.issues_closed,
                    "releases": [x.tag for x in r.releases],
                    "merged_titles": [p.title for p in r.merged_prs[:10]],
                    "stale_prs": [{"title": p.title, "days_idle": p.days_idle} for p in r.stale_prs[:5]],
                }
                for r in report.repositories
            ],
        }
    else:
        base |= {
            "score": report.score,
            "grade": report.grade,
            "components": [
                {"label": c.label, "score": c.score, "max": c.max_score, "detail": c.detail}
                for c in report.components
            ],
            "facts": report.facts,
            "recommendations": report.recommendations,
        }
    return base


async def summarize(
    report: AnyReport,
    *,
    provider: LLMProvider | None,
    allow_llm: bool,
    store: KeyValueStore | None = None,
    budget: TokenBudget | None = None,
    max_input_chars: int = 24_000,
    max_output_tokens: int = 700,
    cache_ttl_seconds: int = 7 * 24 * 3600,
) -> SummaryOutcome:
    fallback = deterministic_summary(report)
    if provider is None or not allow_llm:
        return SummaryOutcome(text=fallback, source="deterministic")

    user = build_user_prompt(facts_for(report), max_input_chars)
    fingerprint = hashlib.sha256(
        f"{provider.name}|{provider.model}|{SYSTEM_PROMPT}|{user}".encode()
    ).hexdigest()
    cache_key = f"llm:summary:{fingerprint}"
    if store is not None:
        cached = await store.get(cache_key)
        if cached:
            return SummaryOutcome(text=cached, source="llm", model=provider.model)
    if budget is not None and await budget.remaining() <= 0:
        return SummaryOutcome(
            text=fallback, source="deterministic", error="Presupuesto diario de tokens agotado"
        )

    try:
        result = await provider.complete(system=SYSTEM_PROMPT, user=user, max_tokens=max_output_tokens)
    except Exception as exc:
        log.warning("llm_summary_failed", provider=provider.name, error=str(exc))
        return SummaryOutcome(text=fallback, source="deterministic", error=str(exc)[:300])

    text = sanitize_output(result.text)
    if budget is not None:
        await budget.consume(result.input_tokens + result.output_tokens)
    if result.incomplete:
        # La llamada se facturó (por eso se descuenta arriba), pero el texto no
        # vale como resumen: ni se publica ni se guarda en caché.
        log.warning("llm_summary_incomplete", provider=provider.name, reason=result.incomplete)
        return SummaryOutcome(
            text=fallback, source="deterministic", error=f"Respuesta del LLM {result.incomplete}"
        )
    if not text:
        return SummaryOutcome(text=fallback, source="deterministic", error="Respuesta vacía del LLM")
    if store is not None:
        await store.set(cache_key, text, cache_ttl_seconds)
    return SummaryOutcome(
        text=text,
        source="llm",
        model=result.model,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
    )
