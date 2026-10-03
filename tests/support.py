"""Datos de GitHub sintéticos y un GitHub falso (respx) para los tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

API = "https://api.github.test"
OWNER, REPO = "octo", "demo"
FULL = f"{OWNER}/{REPO}"


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def repo_data(
    now: datetime, *, full_name: str = FULL, private: bool = False, archived: bool = False
) -> dict[str, Any]:
    return {
        "full_name": full_name,
        "description": "Repositorio de demostración",
        "html_url": f"https://github.com/{full_name}",
        "default_branch": "main",
        "stargazers_count": 120,
        "forks_count": 8,
        "open_issues_count": 5,
        "language": "Python",
        "license": {"spdx_id": "MIT"},
        "private": private,
        "archived": archived,
        "pushed_at": iso(now - timedelta(days=2)),
        "updated_at": iso(now - timedelta(days=2)),
    }


def commit(
    sha: str, message: str, when: datetime, login: str | None = "alice", name: str = "Alice"
) -> dict[str, Any]:
    return {
        "sha": sha.ljust(40, "0"),
        "html_url": f"https://github.com/{FULL}/commit/{sha}",
        "author": {"login": login} if login else None,
        "commit": {"message": message, "author": {"name": name, "date": iso(when)}},
    }


def commits_data(now: datetime) -> list[dict[str, Any]]:
    return [
        commit("a1", "feat(api): endpoint de informes (#12)", now - timedelta(days=1)),
        commit(
            "b2",
            "fix: corrige paginación\n\nBREAKING CHANGE: cambia el formato de cursor",
            now - timedelta(days=2),
            "bob",
            "Bob",
        ),
        commit("c3", "docs: README", now - timedelta(days=3)),
        commit("d4", "Merge branch 'main' into feature", now - timedelta(days=3)),
        commit("e5", "chore(deps): bump httpx", now - timedelta(days=4), None, "Dependabot"),
        commit("f6", "Añade <script>alert(1)</script> al título", now - timedelta(days=5), "carol", "Carol"),
    ]


def pulls_data(now: datetime) -> list[dict[str, Any]]:
    def pr(n: int, title: str, created: int, updated: int, merged: int | None = None, closed: int | None = None,
           state: str = "closed", draft: bool = False, login: str = "alice") -> dict[str, Any]:  # fmt: skip
        return {
            "number": n,
            "title": title,
            "state": state,
            "draft": draft,
            "html_url": f"https://github.com/{FULL}/pull/{n}",
            "user": {"login": login},
            "created_at": iso(now - timedelta(days=created)),
            "updated_at": iso(now - timedelta(days=updated)),
            "merged_at": iso(now - timedelta(days=merged)) if merged is not None else None,
            "closed_at": iso(now - timedelta(days=closed)) if closed is not None else None,
        }

    return [
        pr(12, "Endpoint de informes", created=3, updated=1, merged=1, closed=1),
        pr(11, "Corrige paginación", created=4, updated=2, merged=2, closed=2, login="bob"),
        pr(10, "Idea descartada", created=5, updated=3, closed=3),
        pr(9, "Trabajo en curso", created=2, updated=1, state="open"),
        pr(3, "PR olvidado", created=60, updated=40, state="open", login="dave"),
        pr(2, "Borrador viejo", created=70, updated=50, state="open", draft=True),
        pr(1, "Antiguo", created=200, updated=150, merged=150, closed=150),
    ]


def issues_data(now: datetime) -> list[dict[str, Any]]:
    return [
        {"number": 20, "title": "Bug", "created_at": iso(now - timedelta(days=2)), "closed_at": None},
        {"number": 19, "title": "Otro", "created_at": iso(now - timedelta(days=10)), "closed_at": iso(now - timedelta(days=1))},
        {"number": 18, "title": "PR como issue", "created_at": iso(now - timedelta(days=1)), "closed_at": None, "pull_request": {}},
    ]  # fmt: skip


def releases_data(now: datetime) -> list[dict[str, Any]]:
    return [
        {"tag_name": "v1.1.0", "name": "1.1.0", "html_url": f"https://github.com/{FULL}/releases/tag/v1.1.0",
         "published_at": iso(now - timedelta(days=1)), "draft": False, "prerelease": False, "id": 2},
        {"tag_name": "v1.0.0", "name": "1.0.0", "html_url": f"https://github.com/{FULL}/releases/tag/v1.0.0",
         "published_at": iso(now - timedelta(days=40)), "draft": False, "prerelease": False, "id": 1},
        {"tag_name": "v2.0.0-draft", "name": "draft", "html_url": None, "published_at": None, "draft": True,
         "prerelease": False, "id": 3},
    ]  # fmt: skip


def compare_data(now: datetime) -> dict[str, Any]:
    return {
        "status": "ahead",
        "ahead_by": 5,
        "behind_by": 0,
        "total_commits": 5,
        "html_url": f"https://github.com/{FULL}/compare/v1.0.0...v1.1.0",
        "commits": commits_data(now)[:5],
        "files": [
            {"filename": "a.py", "additions": 10, "deletions": 2},
            {"filename": "b.py", "additions": 5, "deletions": 1},
        ],
    }


def community_data() -> dict[str, Any]:
    return {
        "health_percentage": 71,
        "files": {"readme": {"url": "x"}, "license": {"url": "y"}, "contributing": None},
    }


def runs_data() -> dict[str, Any]:
    return {
        "workflow_runs": [
            {"status": "in_progress", "conclusion": None},
            {"status": "completed", "conclusion": "skipped"},
            {"status": "completed", "conclusion": "success"},
        ]
    }


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def no_sleep(_: float) -> None:
    return None


def make_github(**kwargs: Any) -> Any:
    from app.github.cache import MemoryETagCache
    from app.github.client import GitHubClient

    kwargs.setdefault("cache", MemoryETagCache())
    kwargs.setdefault("sleep", no_sleep)
    return GitHubClient(base_url=API, token="test-token", **kwargs)


class FakeGitHub:
    """Simula la API REST de GitHub con respx, con soporte de ETag/304."""

    def __init__(self, now: datetime | None = None, base: str = API) -> None:
        self.now = now or datetime.now(UTC)
        self.base = base
        self.repos: dict[str, dict[str, Any]] = {FULL: repo_data(self.now)}
        self.commits = commits_data(self.now)
        self.pulls = pulls_data(self.now)
        self.issues = issues_data(self.now)
        self.releases = releases_data(self.now)
        self.compare = compare_data(self.now)
        self.community: dict[str, Any] | None = community_data()
        self.runs = runs_data()
        self.calls: list[httpx.Request] = []
        self.comments: list[dict[str, Any]] = []
        self.uploads: list[tuple[str, bytes]] = []
        self.fail_with: dict[str, int] = {}  # sufijo de ruta -> status forzado
        self.router: Any = None

    def _json(self, request: httpx.Request, body: Any, status: int = 200) -> httpx.Response:
        etag = f'"{abs(hash(json.dumps(body, sort_keys=True, default=str)))}"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        return httpx.Response(status, json=body, headers={"etag": etag})

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        for suffix, status in self.fail_with.items():
            if path.endswith(suffix):
                return httpx.Response(status, json={"message": f"forced {status}"})
        parts = path.strip("/").split("/")
        if path == "/search/repositories":
            return self._json(request, {"items": [{"full_name": FULL, "description": "d", "stargazers_count": 1,
                                                   "language": "Python", "html_url": "https://github.com/octo/demo"}]})  # fmt: skip
        if request.method == "POST" and path.endswith("/comments"):
            body = json.loads(request.content)
            self.comments.append(body)
            return httpx.Response(201, json={"html_url": f"https://github.com/{FULL}/issues/1#c1", **body})
        if request.url.host == "uploads.github.test":
            self.uploads.append((request.url.params["name"], request.content))
            return httpx.Response(201, json={"name": request.url.params["name"]})
        if len(parts) < 3 or parts[0] != "repos":
            return httpx.Response(404, json={"message": "Not Found"})
        full = f"{parts[1]}/{parts[2]}".lower()
        if full not in self.repos:
            return httpx.Response(404, json={"message": "Not Found"})
        rest = parts[3:]
        if not rest:
            return self._json(request, self.repos[full])
        head = rest[0]
        params = request.url.params
        if head == "commits":
            return self._json(request, self.commits)
        if head == "pulls":
            items = self.pulls
            state = params.get("state", "open")
            if state != "all":
                items = [p for p in items if p["state"] == state]
            reverse = params.get("direction", "desc") == "desc"
            items = sorted(items, key=lambda p: p["updated_at"], reverse=reverse)
            return self._json(request, items)
        if head == "issues" and len(rest) == 1:
            return self._json(request, self.issues)
        if head == "releases":
            if len(rest) >= 3 and rest[1] == "tags":
                tag = "/".join(rest[2:])
                rel = next((r for r in self.releases if r["tag_name"] == tag), None)
                if rel is None:
                    return httpx.Response(404, json={"message": "Not Found"})
                return self._json(
                    request,
                    {
                        **rel,
                        "upload_url": f"https://uploads.github.test/repos/{full}/releases/{rel['id']}/assets{{?name,label}}",
                    },
                )
            return self._json(request, self.releases)
        if head == "compare":
            return self._json(request, self.compare)
        if head == "community":
            if self.community is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return self._json(request, self.community)
        if head == "actions":
            return self._json(request, self.runs)
        return httpx.Response(404, json={"message": "Not Found"})
