"""Servidor MCP de GitHub (tools de solo lectura sobre la API pública)."""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from app.common.github_api import summarize_commit, summarize_repo, summarize_search_item
from app.config import get_settings
from app.context import get_context, has_context
from app.github.cache import MemoryETagCache
from app.github.client import GitHubClient, GitHubError, parse_dt
from app.github.validation import InvalidRepositoryRef, check_repo
from app.mcp_servers.auth import require_scope

mcp = FastMCP(
    "github-api-fastmcp",
    instructions=(
        "Consulta repositorios públicos de GitHub: metadatos, commits, releases, PRs y comparación de refs."
    ),
)
READ_ONLY = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": True}

_standalone: GitHubClient | None = None


def _github() -> GitHubClient:
    """Cliente del contexto de la app o, en modo standalone (stdio), uno propio."""
    global _standalone
    if has_context():
        return get_context().github
    if _standalone is None:
        s = get_settings()
        token = s.github_token.get_secret_value() if s.github_token else None
        _standalone = GitHubClient(base_url=s.github_api_url, token=token, cache=MemoryETagCache())
    return _standalone


async def _call(coro: Any) -> Any:
    # Por /mcp, el scope "mcp" solo abre el endpoint: leer de GitHub (con el token y
    # el cupo de la instancia) exige además "read", como en la API REST y como ya
    # hacían las tools de informes. En stdio el principal es el sistema.
    try:
        require_scope("read")
    except ToolError:
        coro.close()  # la petición a GitHub no llega a hacerse
        raise
    try:
        return await coro
    except (InvalidRepositoryRef, GitHubError) as exc:
        raise ToolError(str(exc)) from exc


Limit = Annotated[int, Field(ge=1, le=20, description="Número máximo de resultados (1-20)")]


@mcp.tool(annotations=READ_ONLY)
async def repo_summary(owner: str, repo: str) -> dict[str, Any]:
    """Return public GitHub repository metadata."""
    owner, repo = _check(owner, repo)
    return summarize_repo(await _call(_github().get_repo(owner, repo)))


@mcp.tool(annotations=READ_ONLY)
async def repo_latest_commits(owner: str, repo: str, limit: Limit = 5) -> list[dict[str, Any]]:
    """Return latest commits for a public GitHub repository."""
    owner, repo = _check(owner, repo)
    commits = await _call(_github().list_commits(owner, repo, max_items=limit))
    return [summarize_commit(c) for c in commits]


@mcp.tool(annotations=READ_ONLY)
async def search_repositories(query: str, limit: Limit = 5) -> list[dict[str, Any]]:
    """Search public GitHub repositories ordered by stars."""
    require_scope("read")
    items = await _call(_github().search_repositories(query, limit=limit))
    return [summarize_search_item(x) for x in items]


@mcp.tool(annotations=READ_ONLY)
async def list_releases(owner: str, repo: str, limit: Limit = 10) -> list[dict[str, Any]]:
    """List the latest releases (tag, name, date, URL) of a repository."""
    owner, repo = _check(owner, repo)
    releases = await _call(_github().list_releases(owner, repo, max_items=limit))
    return [
        {
            "tag": r.get("tag_name"),
            "name": r.get("name"),
            "published_at": r.get("published_at"),
            "prerelease": r.get("prerelease"),
            "draft": r.get("draft"),
            "url": r.get("html_url"),
        }
        for r in releases
    ]


@mcp.tool(annotations=READ_ONLY)
async def list_pull_requests(
    owner: str,
    repo: str,
    state: Annotated[str, Field(pattern="^(open|closed|all)$")] = "open",
    limit: Limit = 10,
) -> list[dict[str, Any]]:
    """List pull requests of a repository sorted by last update."""
    owner, repo = _check(owner, repo)
    pulls = await _call(_github().list_pulls(owner, repo, state=state, max_items=limit))
    return [
        {
            "number": p.get("number"),
            "title": p.get("title"),
            "author": (p.get("user") or {}).get("login"),
            "state": p.get("state"),
            "draft": p.get("draft"),
            "created_at": p.get("created_at"),
            "merged_at": p.get("merged_at"),
            "updated_at": p.get("updated_at"),
            "url": p.get("html_url"),
        }
        for p in pulls
    ]


@mcp.tool(annotations=READ_ONLY)
async def compare_refs(owner: str, repo: str, base: str, head: str) -> dict[str, Any]:
    """Compare two refs (tags, branches or SHAs): commit count and commit titles."""
    owner, repo = _check(owner, repo)
    data = await _call(_github().compare(owner, repo, base, head, max_commits=100))
    commits = data.get("commits") or []
    return {
        "status": data.get("status"),
        "ahead_by": data.get("ahead_by"),
        "behind_by": data.get("behind_by"),
        "total_commits": data.get("total_commits"),
        "url": data.get("html_url"),
        "commits": [
            {
                "sha": (c.get("sha") or "")[:12],
                "title": ((c.get("commit") or {}).get("message") or "").split("\n")[0],
                "date": str(parse_dt(((c.get("commit") or {}).get("author") or {}).get("date")) or ""),
            }
            for c in commits
        ],
    }


def _check(owner: str, repo: str) -> tuple[str, str]:
    # Todas las tools con owner/repo pasan por aquí: exige el scope 'read' (en HTTP; en stdio
    # la identidad es la del sistema). Sin esto bastaba una API key con solo 'mcp'.
    require_scope("read")
    try:
        return check_repo(owner, repo)
    except InvalidRepositoryRef as exc:
        raise ToolError(str(exc)) from exc


if __name__ == "__main__":  # pragma: no cover
    from app.logging_setup import configure_logging

    configure_logging()
    mcp.run(transport="stdio", show_banner=False)
