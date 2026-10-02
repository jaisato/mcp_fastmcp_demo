"""Compatibilidad con la demo original: funciones sueltas sobre ``GitHubClient``.

La validación vive en ``app.github.validation``; se re-exporta aquí porque
los tests de seguridad originales la importan desde este módulo.
"""

from __future__ import annotations

import os
from typing import Any

from app.github.client import GitHubClient
from app.github.validation import InvalidRepositoryRef, check_repo

_check = check_repo

__all__ = ["InvalidRepositoryRef", "_check", "repo_latest_commits", "repo_summary", "search_repositories"]


def _client() -> GitHubClient:
    return GitHubClient(
        base_url=os.getenv("GITHUB_API_URL", "https://api.github.com"),
        token=os.getenv("GITHUB_TOKEN") or None,
    )


def summarize_repo(d: dict[str, Any]) -> dict[str, Any]:
    return {
        "full_name": d.get("full_name"),
        "description": d.get("description"),
        "stars": d.get("stargazers_count"),
        "forks": d.get("forks_count"),
        "open_issues": d.get("open_issues_count"),
        "language": d.get("language"),
        "license": (d.get("license") or {}).get("spdx_id"),
        "updated_at": d.get("updated_at"),
        "html_url": d.get("html_url"),
    }


def summarize_commit(x: dict[str, Any]) -> dict[str, Any]:
    commit = x.get("commit") or {}
    author = commit.get("author") or {}
    return {
        "sha": (x.get("sha") or "")[:12],
        "message": (commit.get("message") or "").split("\n")[0],
        "author": author.get("name"),
        "date": author.get("date"),
        "url": x.get("html_url"),
    }


def summarize_search_item(x: dict[str, Any]) -> dict[str, Any]:
    return {
        "full_name": x.get("full_name"),
        "description": x.get("description"),
        "stars": x.get("stargazers_count"),
        "language": x.get("language"),
        "url": x.get("html_url"),
    }


async def repo_summary(owner: str, repo: str, *, client: GitHubClient | None = None) -> dict[str, Any]:
    owner, repo = _check(owner, repo)
    gh = client or _client()
    try:
        return summarize_repo(await gh.get_repo(owner, repo))
    finally:
        if client is None:
            await gh.aclose()


async def repo_latest_commits(
    owner: str, repo: str, limit: int = 5, *, client: GitHubClient | None = None
) -> list[dict[str, Any]]:
    owner, repo = _check(owner, repo)
    gh = client or _client()
    try:
        commits = await gh.list_commits(owner, repo, max_items=min(max(limit, 1), 20))
        return [summarize_commit(c) for c in commits]
    finally:
        if client is None:
            await gh.aclose()


async def search_repositories(
    query: str, limit: int = 5, *, client: GitHubClient | None = None
) -> list[dict[str, Any]]:
    gh = client or _client()
    try:
        return [summarize_search_item(x) for x in await gh.search_repositories(query, limit=limit)]
    finally:
        if client is None:
            await gh.aclose()
