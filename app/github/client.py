"""Cliente asíncrono de la API REST de GitHub.

- Reutiliza una conexión httpx por cliente (no una por llamada).
- Peticiones condicionales con ETag (las 304 no consumen cuota).
- Reintentos con backoff ante 5xx, errores de red y rate limit secundario.
- Paginación por cabecera ``Link`` restringida al mismo host (no filtra el token).
- Todo identificador que va en la ruta se valida antes (ver ``validation``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from app.github.cache import ETagCache
from app.github.validation import check_ref, check_repo, quote_ref

_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
_API_VERSION = "2022-11-28"
# GitHub responde 301/302/307 (y puede responder 308) a las rutas de un repositorio renombrado o
# transferido y pide repetir la petición tal cual contra la URL de Location.
_REDIRECT_STATUSES = frozenset({301, 302, 307, 308})
_MAX_REDIRECTS = 5

JSON = Any


class GitHubError(Exception):
    def __init__(self, status: int, message: str, *, url: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.url = url


class GitHubNotFound(GitHubError):
    pass


class GitHubAuthError(GitHubError):
    pass


class GitHubRateLimited(GitHubError):
    def __init__(
        self, message: str, *, reset_at: datetime | None = None, retry_after: float | None = None
    ) -> None:
        super().__init__(429, message)
        self.reset_at = reset_at
        self.retry_after = retry_after


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class GitHubClient:
    def __init__(
        self,
        *,
        base_url: str = "https://api.github.com",
        token: str | None = None,
        timeout: float = 20.0,
        max_retries: int = 3,
        cache: ETagCache | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        user_agent: str = "repopulse",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._scheme = urlsplit(self.base_url).scheme
        self._host = urlsplit(self.base_url).netloc
        self._cache = cache
        self._max_retries = max_retries
        self._sleep = sleep
        self._token_tag = hashlib.sha256((token or "anon").encode()).hexdigest()[:10]
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": _API_VERSION,
            "User-Agent": user_agent,
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._http = httpx.AsyncClient(
            base_url=self.base_url, headers=headers, timeout=timeout, transport=transport
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ core
    def _check_same_host(self, url: str) -> None:
        # También el esquema: un Link 'http://api.github.com/...' mandaría el token en claro.
        if url.startswith(("http://", "https://")) and (
            urlsplit(url).netloc != self._host or urlsplit(url).scheme != self._scheme
        ):
            raise GitHubError(0, f"URL fuera del host de la API: {url}")

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        content: bytes | None = None,
        allow_other_host: bool = False,
    ) -> httpx.Response:
        if not allow_other_host:
            self._check_same_host(url)
        attempt = 0
        redirects = 0
        while True:
            try:
                resp = await self._http.request(
                    method, url, params=params, headers=headers, json=json_body, content=content
                )
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise GitHubError(0, f"Error de red con GitHub: {exc}") from exc
                await self._sleep(self._backoff(attempt))
                attempt += 1
                continue

            if resp.status_code in _REDIRECT_STATUSES and resp.headers.get("location"):
                # httpx no sigue redirecciones (follow_redirects=False) y antes una 301 se daba por
                # buena: el cuerpo {"message": "Moved Permanently", ...} pasaba por los datos del
                # repositorio (sin "private") y las listas iteraban sus claves.
                if redirects >= _MAX_REDIRECTS:
                    raise GitHubError(resp.status_code, "Demasiadas redirecciones de GitHub", url=url)
                url = self._redirect_target(resp)
                params = None  # Location ya trae la query completa
                redirects += 1
                continue
            if resp.status_code < 300 or resp.status_code == 304:
                return resp

            rate_limited = self._rate_limit_error(resp)
            if rate_limited is not None:
                wait = rate_limited.retry_after
                if wait is not None and wait <= 30 and attempt < self._max_retries:
                    await self._sleep(wait)
                    attempt += 1
                    continue
                raise rate_limited
            if resp.status_code >= 500 and attempt < self._max_retries:
                await self._sleep(self._backoff(attempt))
                attempt += 1
                continue
            raise self._error_for(resp)

    @staticmethod
    def _redirect_target(resp: httpx.Response) -> str:
        """URL absoluta de Location, solo si sigue en el mismo esquema y host que la petición.

        El cliente manda el token en cada petición: seguir una redirección a otro origen se lo
        entregaría (o haría peticiones a hosts internos con el servidor como intermediario).
        """
        source = resp.request.url
        target = source.join(resp.headers["location"])
        if (target.scheme, target.host, target.port) != (source.scheme, source.host, source.port):
            raise GitHubError(
                resp.status_code, f"Redirección fuera del host de la API: {target}", url=str(source)
            )
        return str(target)

    @staticmethod
    def _backoff(attempt: int) -> float:
        return float(min(0.5 * (2.0**attempt), 8.0))

    @staticmethod
    def _message(resp: httpx.Response) -> str:
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError):
            return resp.text[:200] or resp.reason_phrase
        if isinstance(data, dict):
            return str(data.get("message") or resp.reason_phrase)
        return resp.reason_phrase

    def _rate_limit_error(self, resp: httpx.Response) -> GitHubRateLimited | None:
        if resp.status_code not in (403, 429):
            return None
        retry_after = resp.headers.get("retry-after")
        remaining = resp.headers.get("x-ratelimit-remaining")
        reset = resp.headers.get("x-ratelimit-reset")
        message = self._message(resp)
        is_secondary = "secondary rate limit" in message.lower()
        if resp.status_code == 429 or retry_after or remaining == "0" or is_secondary:
            reset_at = datetime.fromtimestamp(int(reset), tz=UTC) if reset and reset.isdigit() else None
            wait = float(retry_after) if retry_after and retry_after.isdigit() else None
            if wait is None and is_secondary:
                wait = 5.0
            return GitHubRateLimited(
                f"Rate limit de GitHub alcanzado: {message}", reset_at=reset_at, retry_after=wait
            )
        return None

    def _error_for(self, resp: httpx.Response) -> GitHubError:
        message = self._message(resp)
        url = str(resp.request.url) if resp.request else None
        if resp.status_code == 404:
            return GitHubNotFound(404, f"No encontrado en GitHub: {message}", url=url)
        if resp.status_code in (401, 403):
            return GitHubAuthError(resp.status_code, f"GitHub denegó el acceso: {message}", url=url)
        return GitHubError(resp.status_code, f"Error de GitHub ({resp.status_code}): {message}", url=url)

    def _cache_key(self, url: str, params: dict[str, Any] | None) -> str:
        query = urlencode(sorted((params or {}).items()), doseq=True)
        raw = f"{self._token_tag}|{url}?{query}"
        return hashlib.sha256(raw.encode()).hexdigest()

    async def get_json(self, url: str, params: dict[str, Any] | None = None) -> JSON:
        body, _ = await self._get_with_headers(url, params)
        return body

    async def _get_with_headers(
        self, url: str, params: dict[str, Any] | None = None
    ) -> tuple[JSON, httpx.Headers]:
        key = self._cache_key(url, params)
        cached = await self._cache.get(key) if self._cache else None
        headers = {"If-None-Match": cached[0]} if cached else None
        resp = await self._request("GET", url, params=params, headers=headers)
        if resp.status_code == 304 and cached:
            return cached[1]["body"], httpx.Headers(cached[1]["headers"])
        body = resp.json() if resp.content else None
        etag = resp.headers.get("etag")
        if self._cache and etag:
            link = resp.headers.get("link")
            await self._cache.set(key, etag, {"body": body, "headers": {"link": link} if link else {}})
        return body, resp.headers

    async def paginate(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        max_items: int = 100,
        item_key: str | None = None,
        stop: Callable[[dict[str, Any]], bool] | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_url: str | None = url
        next_params: dict[str, Any] | None = {**(params or {}), "per_page": min(max_items, 100)}
        while next_url and len(items) < max_items:
            body, headers = await self._get_with_headers(next_url, next_params)
            page = (body or {}).get(item_key, []) if item_key else (body or [])
            for item in page:
                if stop is not None and stop(item):
                    return items
                items.append(item)
                if len(items) >= max_items:
                    return items
            match = _LINK_NEXT_RE.search(headers.get("link") or "")
            next_url = match.group(1) if match else None
            next_params = None  # la URL de "next" ya incluye la query
        return items

    # --------------------------------------------------------------- dominio
    @staticmethod
    def _repo_path(owner: str, repo: str) -> str:
        owner, repo = check_repo(owner, repo)
        return f"/repos/{owner}/{repo}"

    async def get_repo(self, owner: str, repo: str) -> dict[str, Any]:
        data: dict[str, Any] = await self.get_json(self._repo_path(owner, repo))
        return data

    async def list_commits(
        self,
        owner: str,
        repo: str,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        sha: str | None = None,
        max_items: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if since:
            params["since"] = iso(since)
        if until:
            params["until"] = iso(until)
        if sha:
            params["sha"] = check_ref(sha)
        try:
            return await self.paginate(f"{self._repo_path(owner, repo)}/commits", params, max_items=max_items)
        except GitHubError as exc:
            if exc.status == 409:  # repositorio vacío
                return []
            raise

    async def compare(
        self, owner: str, repo: str, base: str, head: str, *, max_commits: int = 250
    ) -> dict[str, Any]:
        path = f"{self._repo_path(owner, repo)}/compare/{quote_ref(base)}...{quote_ref(head)}"
        first: dict[str, Any] = await self.get_json(path, {"per_page": 100, "page": 1})
        commits: list[dict[str, Any]] = list(first.get("commits") or [])
        total = int(first.get("total_commits") or len(commits))
        page = 1
        while len(commits) < min(total, max_commits):
            page += 1
            nxt = await self.get_json(path, {"per_page": 100, "page": page})
            batch = nxt.get("commits") or []
            if not batch:
                break
            commits.extend(batch)
        first["commits"] = commits[:max_commits]
        return first

    async def list_releases(self, owner: str, repo: str, *, max_items: int = 30) -> list[dict[str, Any]]:
        return await self.paginate(f"{self._repo_path(owner, repo)}/releases", max_items=max_items)

    async def get_release_by_tag(self, owner: str, repo: str, tag: str) -> dict[str, Any]:
        data: dict[str, Any] = await self.get_json(
            f"{self._repo_path(owner, repo)}/releases/tags/{quote_ref(tag)}"
        )
        return data

    async def list_pulls(
        self,
        owner: str,
        repo: str,
        *,
        state: str = "all",
        sort: str = "updated",
        direction: str = "desc",
        updated_since: datetime | None = None,
        max_items: int = 100,
    ) -> list[dict[str, Any]]:
        stop = None
        if updated_since is not None and sort == "updated" and direction == "desc":
            limit = updated_since

            def stop(item: dict[str, Any]) -> bool:
                updated = parse_dt(item.get("updated_at"))
                return updated is not None and updated < limit

        return await self.paginate(
            f"{self._repo_path(owner, repo)}/pulls",
            {"state": state, "sort": sort, "direction": direction},
            max_items=max_items,
            stop=stop,
        )

    async def list_issues(
        self,
        owner: str,
        repo: str,
        *,
        state: str = "all",
        since: datetime | None = None,
        max_items: int = 200,
    ) -> list[dict[str, Any]]:
        """Issues (sin PRs) actualizadas desde ``since``."""
        params: dict[str, Any] = {"state": state, "sort": "updated", "direction": "desc"}
        if since:
            params["since"] = iso(since)
        items = await self.paginate(f"{self._repo_path(owner, repo)}/issues", params, max_items=max_items)
        return [i for i in items if "pull_request" not in i]

    async def community_profile(self, owner: str, repo: str) -> dict[str, Any] | None:
        try:
            data: dict[str, Any] = await self.get_json(f"{self._repo_path(owner, repo)}/community/profile")
        except GitHubNotFound:
            return None
        return data

    async def latest_workflow_runs(
        self, owner: str, repo: str, *, branch: str, max_items: int = 5
    ) -> list[dict[str, Any]]:
        try:
            body = await self.get_json(
                f"{self._repo_path(owner, repo)}/actions/runs",
                {"branch": check_ref(branch), "per_page": max_items, "exclude_pull_requests": "true"},
            )
        except (GitHubNotFound, GitHubAuthError):
            return []
        runs: list[dict[str, Any]] = (body or {}).get("workflow_runs", [])
        return runs[:max_items]

    async def search_repositories(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        limit = min(max(limit, 1), 20)
        body = await self.get_json(
            "/search/repositories", {"q": query, "sort": "stars", "order": "desc", "per_page": limit}
        )
        items: list[dict[str, Any]] = (body or {}).get("items", [])
        return items[:limit]

    async def create_issue_comment(self, owner: str, repo: str, number: int, body: str) -> dict[str, Any]:
        resp = await self._request(
            "POST", f"{self._repo_path(owner, repo)}/issues/{int(number)}/comments", json_body={"body": body}
        )
        data: dict[str, Any] = resp.json()
        return data

    async def upload_release_asset(
        self, owner: str, repo: str, tag: str, name: str, content: bytes, content_type: str
    ) -> dict[str, Any]:
        release = await self.get_release_by_tag(owner, repo, tag)
        upload_url = str(release.get("upload_url", "")).split("{", 1)[0]
        parts = urlsplit(upload_url)
        allowed_hosts = {self._host, "uploads.github.com", self._host.replace("api.", "uploads.", 1)}
        if not upload_url or parts.netloc not in allowed_hosts or parts.scheme != self._scheme:
            raise GitHubError(0, f"upload_url inesperada: {upload_url!r}")
        resp = await self._request(
            "POST",
            upload_url,
            params={"name": name},
            headers={"Content-Type": content_type},
            content=content,
            allow_other_host=True,
        )
        data: dict[str, Any] = resp.json()
        return data

    async def rate_limit(self) -> dict[str, Any]:
        resp = await self._request("GET", "/rate_limit")
        data: dict[str, Any] = resp.json()
        return data
