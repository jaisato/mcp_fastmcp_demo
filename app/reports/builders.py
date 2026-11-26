"""Construcción de informes: recogida de datos (IO) + builders puros.

Los ``build_*`` son funciones puras (datos crudos de GitHub -> modelo) para
poder testearlas con fixtures; los ``collect_*`` solo orquestan llamadas.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from app.github.client import GitHubClient, parse_dt
from app.github.validation import parse_full_name
from app.reports import metrics
from app.reports.conventional import SECTION_TITLES, parse_commit_message, section_for_type
from app.reports.models import (
    CommitEntry,
    PullSummary,
    ReleaseNotesParams,
    ReleaseNotesReport,
    ReleaseSummary,
    RepoActivity,
    RepoHealthParams,
    RepoHealthReport,
    ReportInputError,
    Section,
    WeeklyActivityParams,
    WeeklyActivityReport,
    day_bounds,
)

RawItem = dict[str, Any]
_NON_SIGNAL_CONCLUSIONS = {"skipped", "neutral", "cancelled", "action_required", "stale", None}


@dataclass(frozen=True)
class Limits:
    max_repos: int = 10
    max_days: int = 92
    max_commits: int = 500
    stale_pr_days: int = 14


# ------------------------------------------------------------ utilidades
def _author_name(commit: RawItem) -> str | None:
    login = (commit.get("author") or {}).get("login")
    if login:
        return str(login)
    name = ((commit.get("commit") or {}).get("author") or {}).get("name")
    return str(name) if name else None


def _commit_entry(commit: RawItem) -> tuple[CommitEntry, bool]:
    raw = commit.get("commit") or {}
    parsed = parse_commit_message(str(raw.get("message") or ""))
    entry = CommitEntry(
        sha=str(commit.get("sha") or ""),
        title=parsed.description if parsed.type else parsed.title,
        author=_author_name(commit),
        date=parse_dt((raw.get("author") or {}).get("date")),
        url=commit.get("html_url"),
        type=parsed.type,
        scope=parsed.scope,
        breaking=parsed.breaking,
        breaking_note=parsed.breaking_note,
        pr_number=parsed.pr_number,
    )
    return entry, parsed.is_merge_noise


def _section_of(entry: CommitEntry) -> str:
    return section_for_type(entry.type)


def _pull_summary(pr: RawItem, now: datetime) -> PullSummary:
    created = parse_dt(pr.get("created_at"))
    merged = parse_dt(pr.get("merged_at"))
    updated = parse_dt(pr.get("updated_at"))
    return PullSummary(
        number=int(pr.get("number") or 0),
        title=str(pr.get("title") or ""),
        author=(pr.get("user") or {}).get("login"),
        url=pr.get("html_url"),
        created_at=created,
        updated_at=updated,
        merged_at=merged,
        closed_at=parse_dt(pr.get("closed_at")),
        draft=bool(pr.get("draft")),
        hours_to_merge=metrics.hours_between(created, merged),
        days_idle=int((now - updated).total_seconds() // 86400) if updated else None,
    )


def _in_window(dt: datetime | None, start: datetime, end: datetime) -> bool:
    return dt is not None and start <= dt < end


# ---------------------------------------------------------- release notes
def resolve_release_range(
    params: ReleaseNotesParams, default_branch: str, releases: Sequence[RawItem]
) -> tuple[str, str]:
    head = params.head or default_branch
    if params.base:
        return params.base, head
    tags = [str(r.get("tag_name")) for r in releases if not r.get("draft") and r.get("tag_name")]
    if head in tags:
        idx = tags.index(head)
        if idx + 1 < len(tags):
            return tags[idx + 1], head
    elif tags and tags[0] != head:
        return tags[0], head
    raise ReportInputError(
        "No hay una release anterior con la que comparar: indica 'base' (tag, rama o sha)."
    )


def build_release_notes(
    repo: RawItem, comparison: RawItem, base: str, head: str, now: datetime, *, max_commits: int = 250
) -> ReleaseNotesReport:
    commits = list(comparison.get("commits") or [])
    grouped: dict[str, list[CommitEntry]] = {key: [] for key in SECTION_TITLES}
    breaking: list[CommitEntry] = []
    authors: list[str | None] = []
    for commit in commits:
        entry, noise = _commit_entry(commit)
        if noise:
            continue
        authors.append(entry.author)
        grouped[_section_of(entry)].append(entry)
        if entry.breaking:
            breaking.append(entry)
    sections = [
        Section(key=key, title=SECTION_TITLES[key], entries=entries)
        for key, entries in grouped.items()
        if entries
    ]
    files = list(comparison.get("files") or [])
    total = int(comparison.get("total_commits") or len(commits))
    return ReleaseNotesReport(
        generated_at=now,
        repository=str(repo.get("full_name")),
        repository_url=repo.get("html_url"),
        base=base,
        head=head,
        compare_url=comparison.get("html_url"),
        total_commits=total,
        sections=sections,
        breaking_changes=breaking,
        contributors=metrics.top_contributors(authors, limit=20),
        files_changed=len(files),
        additions=sum(int(f.get("additions") or 0) for f in files),
        deletions=sum(int(f.get("deletions") or 0) for f in files),
        truncated=total > len(commits) or total > max_commits,
    )


async def collect_release_notes(
    gh: GitHubClient, params: ReleaseNotesParams, *, now: datetime, max_commits: int = 250
) -> ReleaseNotesReport:
    owner, name = parse_full_name(params.repository)
    repo = await gh.get_repo(owner, name)
    releases: list[RawItem] = []
    if not params.base:
        releases = await gh.list_releases(owner, name, max_items=50)
    base, head = resolve_release_range(params, str(repo.get("default_branch") or "main"), releases)
    comparison = await gh.compare(owner, name, base, head, max_commits=max_commits)
    return build_release_notes(repo, comparison, base, head, now, max_commits=max_commits)


# -------------------------------------------------------- actividad semanal
def build_repo_activity(
    repo: RawItem,
    commits: Sequence[RawItem],
    pulls: Sequence[RawItem],
    open_pulls_oldest: Sequence[RawItem],
    issues: Sequence[RawItem],
    releases: Sequence[RawItem],
    *,
    start: datetime,
    end: datetime,
    now: datetime,
    stale_days: int,
    max_commits: int,
) -> RepoActivity:
    authors = [_author_name(c) for c in commits]
    opened = [p for p in pulls if _in_window(parse_dt(p.get("created_at")), start, end)]
    merged = [p for p in pulls if _in_window(parse_dt(p.get("merged_at")), start, end)]
    closed_unmerged = [
        p for p in pulls if not p.get("merged_at") and _in_window(parse_dt(p.get("closed_at")), start, end)
    ]
    merged_summaries = sorted(
        (_pull_summary(p, now) for p in merged),
        key=lambda s: s.merged_at or now,
        reverse=True,
    )
    stale_limit = now - timedelta(days=stale_days)
    stale = [
        _pull_summary(p, now)
        for p in open_pulls_oldest
        if (parse_dt(p.get("updated_at")) or now) < stale_limit and not p.get("draft")
    ]
    window_releases = [
        ReleaseSummary(
            tag=str(r.get("tag_name")),
            name=r.get("name"),
            url=r.get("html_url"),
            published_at=parse_dt(r.get("published_at")),
            prerelease=bool(r.get("prerelease")),
        )
        for r in releases
        if not r.get("draft") and _in_window(parse_dt(r.get("published_at")), start, end)
    ]
    return RepoActivity(
        repository=str(repo.get("full_name")),
        url=repo.get("html_url"),
        default_branch=repo.get("default_branch"),
        commits=len(commits),
        authors=len({a for a in authors if a}),
        top_contributors=metrics.top_contributors(authors),
        prs_opened=len(opened),
        prs_merged=len(merged),
        prs_closed_unmerged=len(closed_unmerged),
        median_hours_to_merge=metrics.median(
            s.hours_to_merge for s in merged_summaries if s.hours_to_merge is not None
        ),
        merged_prs=merged_summaries[:15],
        stale_prs=sorted(stale, key=lambda s: s.days_idle or 0, reverse=True)[:10],
        issues_opened=sum(1 for i in issues if _in_window(parse_dt(i.get("created_at")), start, end)),
        issues_closed=sum(1 for i in issues if _in_window(parse_dt(i.get("closed_at")), start, end)),
        releases=window_releases,
        truncated=len(commits) >= max_commits,
    )


def build_weekly_report(
    activities: Sequence[RepoActivity], since: date, until: date, now: datetime, stale_days: int
) -> WeeklyActivityReport:
    keys = ("commits", "prs_opened", "prs_merged", "issues_opened", "issues_closed")
    totals = {k: sum(int(getattr(a, k)) for a in activities) for k in keys}
    totals["releases"] = sum(len(a.releases) for a in activities)
    totals["stale_prs"] = sum(len(a.stale_prs) for a in activities)
    return WeeklyActivityReport(
        generated_at=now,
        since=since,
        until=until,
        repositories=list(activities),
        totals=totals,
        stale_pr_days=stale_days,
    )


async def _collect_repo_activity(
    gh: GitHubClient, full_name: str, start: datetime, end: datetime, now: datetime, limits: Limits
) -> RepoActivity:
    owner, name = parse_full_name(full_name)
    repo = await gh.get_repo(owner, name)
    commits, pulls, oldest_open, issues, releases = await asyncio.gather(
        gh.list_commits(owner, name, since=start, until=end, max_items=limits.max_commits),
        gh.list_pulls(owner, name, updated_since=start, max_items=300),
        gh.list_pulls(owner, name, state="open", sort="updated", direction="asc", max_items=30),
        gh.list_issues(owner, name, since=start, max_items=300),
        gh.list_releases(owner, name, max_items=20),
    )
    return build_repo_activity(
        repo,
        commits,
        pulls,
        oldest_open,
        issues,
        releases,
        start=start,
        end=end,
        now=now,
        stale_days=limits.stale_pr_days,
        max_commits=limits.max_commits,
    )


def check_weekly_limits(params: WeeklyActivityParams, today: date, limits: Limits) -> tuple[date, date]:
    """Cotas del informe semanal que se comprueban sin llamar a GitHub; devuelve la ventana."""
    if len(params.repositories) > limits.max_repos:
        raise ReportInputError(f"Máximo {limits.max_repos} repositorios por informe.")
    since, until = params.window(today)
    if (until - since).days + 1 > limits.max_days:
        raise ReportInputError(f"La ventana máxima es de {limits.max_days} días.")
    return since, until


async def collect_weekly_activity(
    gh: GitHubClient, params: WeeklyActivityParams, *, now: datetime, limits: Limits
) -> WeeklyActivityReport:
    since, until = check_weekly_limits(params, now.date(), limits)
    start, end = day_bounds(since, until)
    semaphore = asyncio.Semaphore(3)

    async def one(full_name: str) -> RepoActivity:
        async with semaphore:
            return await _collect_repo_activity(gh, full_name, start, end, now, limits)

    activities = await asyncio.gather(*(one(r) for r in params.repositories))
    return build_weekly_report(activities, since, until, now, limits.stale_pr_days)


# ------------------------------------------------------------------- salud
def build_repo_health(
    repo: RawItem,
    releases: Sequence[RawItem],
    closed_pulls: Sequence[RawItem],
    issues: Sequence[RawItem],
    commits: Sequence[RawItem],
    community: RawItem | None,
    runs: Sequence[RawItem],
    *,
    now: datetime,
) -> RepoHealthReport:
    window_start = now - timedelta(days=90)
    pushed = parse_dt(repo.get("pushed_at"))
    published = [
        d for d in (parse_dt(r.get("published_at")) for r in releases if not r.get("draft")) if d is not None
    ]
    last_release = max(published) if published else None
    merged = [p for p in closed_pulls if _in_window(parse_dt(p.get("merged_at")), window_start, now)]
    merge_hours = [
        h
        for h in (
            metrics.hours_between(parse_dt(p.get("created_at")), parse_dt(p.get("merged_at"))) for p in merged
        )
        if h is not None
    ]
    opened_issues = sum(1 for i in issues if _in_window(parse_dt(i.get("created_at")), window_start, now))
    closed_issues = sum(1 for i in issues if _in_window(parse_dt(i.get("closed_at")), window_start, now))
    # Las ejecuciones omitidas/canceladas no dicen nada de la salud de la rama.
    completed = [
        r
        for r in runs
        if r.get("status") == "completed" and r.get("conclusion") not in _NON_SIGNAL_CONCLUSIONS
    ]
    bus = metrics.bus_factor(_author_name(c) for c in commits)
    components = [
        metrics.score_activity(
            (now - pushed).total_seconds() / 86400 if pushed else None, bool(repo.get("archived"))
        ),
        metrics.score_releases(
            (now - last_release).total_seconds() / 86400 if last_release else None, len(published)
        ),
        metrics.score_issues(opened_issues, closed_issues),
        metrics.score_pr_flow(metrics.median(merge_hours), len(merged)),
        metrics.score_bus_factor(bus),
        metrics.score_community((community or {}).get("health_percentage") if community else None),
        metrics.score_ci(completed[0].get("conclusion") if completed else None, len(runs)),
    ]
    score = round(sum(c.score for c in components))
    files = (community or {}).get("files") or {}
    facts: dict[str, Any] = {
        "stars": repo.get("stargazers_count"),
        "forks": repo.get("forks_count"),
        "open_issues_and_prs": repo.get("open_issues_count"),
        "language": repo.get("language"),
        "license": (repo.get("license") or {}).get("spdx_id"),
        "default_branch": repo.get("default_branch"),
        "archived": bool(repo.get("archived")),
        "pushed_at": pushed.isoformat() if pushed else None,
        "last_release_at": last_release.isoformat() if last_release else None,
        "release_cadence_days": metrics.release_cadence_days(published),
        "commits_90d": len(commits),
        "bus_factor": bus,
        "community_files": sorted(k for k, v in files.items() if v),
    }
    return RepoHealthReport(
        generated_at=now,
        repository=str(repo.get("full_name")),
        url=repo.get("html_url"),
        description=repo.get("description"),
        score=score,
        grade=metrics.grade_for(score),
        components=components,
        facts=facts,
        recommendations=metrics.recommendations_for(components),
    )


async def collect_repo_health(
    gh: GitHubClient, params: RepoHealthParams, *, now: datetime, limits: Limits
) -> RepoHealthReport:
    owner, name = parse_full_name(params.repository)
    repo = await gh.get_repo(owner, name)
    since = now - timedelta(days=90)
    releases, closed_pulls, issues, commits, community, runs = await asyncio.gather(
        gh.list_releases(owner, name, max_items=30),
        gh.list_pulls(owner, name, state="closed", updated_since=since, max_items=100),
        gh.list_issues(owner, name, since=since, max_items=300),
        gh.list_commits(owner, name, since=since, max_items=limits.max_commits),
        gh.community_profile(owner, name),
        gh.latest_workflow_runs(owner, name, branch=str(repo.get("default_branch") or "main"), max_items=20),
    )
    return build_repo_health(repo, releases, closed_pulls, issues, commits, community, runs, now=now)
