from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.reports import metrics


def test_median_y_horas():
    assert metrics.median([]) is None
    assert metrics.median([1, 3, 2]) == 2.0
    start = datetime(2026, 1, 1, tzinfo=UTC)
    assert metrics.hours_between(start, start + timedelta(hours=5, minutes=30)) == 5.5
    assert metrics.hours_between(None, start) is None


def test_top_contributors_y_bus_factor():
    names = ["ana", "ana", "ana", "bob", "carl", None]
    assert [c.name for c in metrics.top_contributors(names, limit=2)] == ["ana", "bob"]
    assert metrics.bus_factor(names) == 1
    assert metrics.bus_factor(["a", "b", "c", "d"]) == 2
    assert metrics.bus_factor([]) == 0


def test_release_cadence():
    base = datetime(2026, 1, 1, tzinfo=UTC)
    assert metrics.release_cadence_days([base]) is None
    assert metrics.release_cadence_days([base, base + timedelta(days=10), base + timedelta(days=30)]) == 15.0


@pytest.mark.parametrize(
    ("score", "grade"), [(90, "A"), (85, "A"), (70, "B"), (60, "C"), (45, "D"), (10, "F")]
)
def test_grade(score, grade):
    assert metrics.grade_for(score) == grade


def test_tier():
    tiers = ((7, 25.0), (30, 18.0))
    assert metrics.tier(3, tiers, 0.0) == 25.0
    assert metrics.tier(20, tiers, 0.0) == 18.0
    assert metrics.tier(999, tiers, 0.0) == 0.0


def test_componentes_de_salud():
    assert metrics.score_activity(None, archived=True).score == 0
    assert metrics.score_activity(None, archived=False).score == 0
    assert metrics.score_activity(3, archived=False).score == 25
    assert metrics.score_activity(400, archived=False).score == 0
    assert metrics.score_releases(None, 0).score == 0
    assert metrics.score_releases(10, 3).score == 15
    assert metrics.score_releases(400, 3).score == 7
    assert metrics.score_issues(0, 2).score == 15
    assert metrics.score_issues(10, 5).score == 7.5
    assert metrics.score_pr_flow(None, 0).score == 9
    assert metrics.score_pr_flow(10, 3).score == 15
    assert metrics.score_pr_flow(2000, 3).score == 1
    assert metrics.score_bus_factor(1).score == 3
    assert metrics.score_bus_factor(5).score == 10
    assert metrics.score_community(None).score == 0
    assert metrics.score_community(150).score == 10
    assert metrics.score_ci(None, 0).score == 2
    assert metrics.score_ci("success", 2).score == 10
    assert metrics.score_ci("failure", 2).score == 0
    assert metrics.score_ci(None, 5).score == 6


def test_recomendaciones_para_componentes_debiles():
    comps = [metrics.score_ci("failure", 1), metrics.score_bus_factor(5)]
    recs = metrics.recommendations_for(comps)
    assert len(recs) == 1
    assert "GitHub Actions" in recs[0]
