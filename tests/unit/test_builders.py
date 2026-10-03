"""Builders puros y colectores de informes."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.reports.builders import (
    Limits,
    build_release_notes,
    build_repo_activity,
    build_repo_health,
    build_weekly_report,
    collect_release_notes,
    collect_repo_health,
    collect_weekly_activity,
    resolve_release_range,
)
from app.reports.models import (
    ReleaseNotesParams,
    RepoHealthParams,
    ReportInputError,
    WeeklyActivityParams,
    day_bounds,
    report_from_dict,
)
from tests import support
from tests.support import FULL, make_github


def test_resolve_release_range(now):
    releases = support.releases_data(now)
    p = ReleaseNotesParams
    assert resolve_release_range(p(repository=FULL), "main", releases) == ("v1.1.0", "main")
    assert resolve_release_range(p(repository=FULL, head="v1.1.0"), "main", releases) == ("v1.0.0", "v1.1.0")
    assert resolve_release_range(p(repository=FULL, base="abc", head="def"), "main", releases) == (
        "abc",
        "def",
    )
    with pytest.raises(ReportInputError):
        resolve_release_range(p(repository=FULL, head="v1.0.0"), "main", releases)
    with pytest.raises(ReportInputError):
        resolve_release_range(p(repository=FULL), "main", [])


def test_build_release_notes_agrupa_y_detecta_breaking(now):
    report = build_release_notes(support.repo_data(now), support.compare_data(now), "v1.0.0", "v1.1.0", now)
    sections = {s.key: s for s in report.sections}
    assert set(sections) == {"feat", "fix", "docs", "chore"}
    assert sections["feat"].entries[0].pr_number == 12
    assert sections["feat"].entries[0].scope == "api"
    assert [e.breaking_note for e in report.breaking_changes] == ["cambia el formato de cursor"]
    assert report.files_changed == 2
    assert (report.additions, report.deletions) == (15, 3)
    assert {c.name for c in report.contributors} == {"alice", "bob", "Dependabot"}
    assert report.title == "Release notes octo/demo: v1.0.0 → v1.1.0"
    assert not report.truncated


def test_build_repo_activity(now):
    since, until = (now - timedelta(days=6)).date(), now.date()
    start, end = day_bounds(since, until)
    activity = build_repo_activity(
        support.repo_data(now),
        support.commits_data(now),
        support.pulls_data(now),
        [p for p in support.pulls_data(now) if p["state"] == "open"],
        support.issues_data(now),
        support.releases_data(now),
        start=start,
        end=end,
        now=now,
        stale_days=14,
        max_commits=500,
    )
    assert activity.commits == 6
    assert activity.prs_opened == 4
    assert activity.prs_merged == 2
    assert activity.prs_closed_unmerged == 1
    assert [p.number for p in activity.merged_prs] == [12, 11]
    assert [p.number for p in activity.stale_prs] == [3]  # el borrador se ignora
    assert activity.issues_opened == 2
    assert activity.issues_closed == 1
    assert [r.tag for r in activity.releases] == ["v1.1.0"]
    assert activity.median_hours_to_merge == 48.0

    report = build_weekly_report([activity], since, until, now, 14)
    assert report.totals["prs_merged"] == 2
    assert report.totals["stale_prs"] == 1
    assert report.totals["releases"] == 1
    assert "octo/demo" in report.title
    assert report_from_dict(report.model_dump(mode="json")) == report


def test_titulo_semanal_con_muchos_repos(now):
    from app.reports.models import RepoActivity

    acts = [RepoActivity(repository=f"o/r{i}") for i in range(5)]
    report = build_weekly_report(acts, date(2026, 1, 1), date(2026, 1, 7), now, 14)
    assert report.title.endswith("y 2 más")


def test_build_repo_health(now):
    report = build_repo_health(
        support.repo_data(now),
        support.releases_data(now),
        support.pulls_data(now),
        support.issues_data(now),
        support.commits_data(now),
        support.community_data(),
        support.runs_data()["workflow_runs"],
        now=now,
    )
    by_key = {c.key: c.score for c in report.components}
    assert by_key["activity"] == 25
    assert by_key["releases"] == 15
    assert by_key["ci"] == 10
    assert by_key["community"] == 7.1
    assert 0 <= report.score <= 100
    assert report.grade in "ABCDF"
    assert report.facts["license"] == "MIT"
    assert report.facts["community_files"] == ["license", "readme"]


def test_build_repo_health_archivado_sin_datos(now):
    report = build_repo_health(support.repo_data(now, archived=True), [], [], [], [], None, [], now=now)
    assert report.score < 40
    assert report.recommendations


def test_parametros_semanales():
    params = WeeklyActivityParams(repositories=["Octo/Demo", "octo/demo", "a/b"])
    assert params.repositories == ["Octo/Demo", "a/b"]
    assert params.window(date(2026, 9, 27)) == (date(2026, 9, 21), date(2026, 9, 27))
    with pytest.raises(ValueError, match="posterior"):
        WeeklyActivityParams(repositories=["a/b"], since=date(2026, 2, 1), until=date(2026, 1, 1))


async def test_colectores_contra_github_simulado(fake_github, now):
    limits = Limits(max_repos=2, max_days=30)
    async with make_github() as gh:
        notes = await collect_release_notes(gh, ReleaseNotesParams(repository=FULL, head="v1.1.0"), now=now)
        weekly = await collect_weekly_activity(
            gh, WeeklyActivityParams(repositories=[FULL]), now=now, limits=limits
        )
        health = await collect_repo_health(gh, RepoHealthParams(repository=FULL), now=now, limits=limits)
        with pytest.raises(ReportInputError, match="Máximo"):
            await collect_weekly_activity(
                gh, WeeklyActivityParams(repositories=["a/b", "c/d", "e/f"]), now=now, limits=limits
            )
        with pytest.raises(ReportInputError, match="ventana"):
            await collect_weekly_activity(
                gh,
                WeeklyActivityParams(repositories=[FULL], since=date(2026, 1, 1), until=date(2026, 6, 1)),
                now=now,
                limits=limits,
            )
    assert notes.base == "v1.0.0"
    assert weekly.repositories[0].prs_merged == 2
    assert health.repository == FULL
