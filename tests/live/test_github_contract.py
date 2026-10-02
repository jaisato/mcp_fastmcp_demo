"""Contrato con la API real de GitHub (workflow nightly: ``pytest -m live``).

Detecta cambios de la API que los mocks no verían. Requiere red y, idealmente, GITHUB_TOKEN.
Ejecución local: ``RUN_LIVE_TESTS=1 pytest -m live``.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.github.client import GitHubClient, GitHubNotFound
from app.reports.builders import Limits, collect_release_notes, collect_repo_health
from app.reports.models import ReleaseNotesParams, RepoHealthParams
from tests._env import ORIGINAL

pytestmark = pytest.mark.live

REPO = ("modelcontextprotocol", "python-sdk")

if ORIGINAL.get("RUN_LIVE_TESTS") != "1" and not ORIGINAL.get("CI"):
    pytest.skip(
        "Tests live: define RUN_LIVE_TESTS=1 (en CI nightly se ejecutan siempre)", allow_module_level=True
    )


@pytest.fixture
async def gh():
    client = GitHubClient(token=ORIGINAL.get("GITHUB_TOKEN") or None, max_retries=2)
    yield client
    await client.aclose()


async def test_repo_y_campos_usados(gh):
    repo = await gh.get_repo(*REPO)
    for field in (
        "full_name",
        "html_url",
        "default_branch",
        "stargazers_count",
        "pushed_at",
        "private",
        "archived",
    ):
        assert field in repo, field


async def test_commits_pulls_issues_y_releases(gh):
    commits = await gh.list_commits(*REPO, max_items=5)
    assert commits
    assert {"sha", "commit", "html_url"} <= set(commits[0])
    pulls = await gh.list_pulls(*REPO, state="closed", max_items=5)
    assert pulls
    assert {"number", "merged_at", "created_at", "updated_at"} <= set(pulls[0])
    issues = await gh.list_issues(*REPO, max_items=10)
    assert all("pull_request" not in i for i in issues)
    releases = await gh.list_releases(*REPO, max_items=3)
    assert releases
    assert "tag_name" in releases[0]


async def test_informes_reales_se_construyen(gh):
    now = datetime.now(UTC)
    health = await collect_repo_health(
        gh, RepoHealthParams(repository="/".join(REPO)), now=now, limits=Limits()
    )
    assert 0 <= health.score <= 100
    notes = await collect_release_notes(gh, ReleaseNotesParams(repository="/".join(REPO)), now=now)
    assert notes.total_commits >= 0


async def test_repo_inexistente(gh):
    with pytest.raises(GitHubNotFound):
        await gh.get_repo("modelcontextprotocol", "no-existe-repopulse-xyz")
