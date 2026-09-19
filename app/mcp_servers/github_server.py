from __future__ import annotations
from fastmcp import FastMCP
from app.common.github_api import repo_summary as _repo_summary, repo_latest_commits as _repo_latest_commits, search_repositories as _search_repositories

mcp = FastMCP('github-api-fastmcp')

@mcp.tool
async def repo_summary(owner: str, repo: str) -> dict:
    """Return public GitHub repository metadata."""
    return await _repo_summary(owner, repo)

@mcp.tool
async def repo_latest_commits(owner: str, repo: str, limit: int = 5) -> list[dict]:
    """Return latest commits for a public GitHub repository."""
    return await _repo_latest_commits(owner, repo, limit)

@mcp.tool
async def search_repositories(query: str, limit: int = 5) -> list[dict]:
    """Search public GitHub repositories ordered by stars."""
    return await _search_repositories(query, limit)

if __name__ == '__main__':
    mcp.run(transport='stdio')
