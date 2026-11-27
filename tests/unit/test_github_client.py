"""Cliente GitHub: caché ETag, paginación, reintentos, rate limit y errores."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from app.github.client import (
    GitHubAuthError,
    GitHubClient,
    GitHubError,
    GitHubNotFound,
    GitHubRateLimited,
    parse_dt,
)
from tests.support import API, FULL, make_github


async def test_get_repo_envia_token_y_version(fake_github):
    async with make_github() as gh:
        repo = await gh.get_repo("octo", "demo")
    assert repo["full_name"] == FULL
    request = fake_github.calls[-1]
    assert request.headers["authorization"] == "Bearer test-token"
    assert request.headers["x-github-api-version"] == "2022-11-28"


async def test_etag_304_devuelve_la_cache(fake_github):
    async with make_github() as gh:
        first = await gh.get_repo("octo", "demo")
        second = await gh.get_repo("octo", "demo")
    assert first == second
    assert "if-none-match" in fake_github.calls[-1].headers


async def test_paginacion_por_link_y_limite():
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo/commits", params={"page": "2"}).respond(json=[{"sha": "c"}])
        router.get("/repos/octo/demo/commits").respond(
            json=[{"sha": "a"}, {"sha": "b"}],
            headers={"link": f'<{API}/repos/octo/demo/commits?page=2>; rel="next"'},
        )
        async with make_github() as gh:
            assert [c["sha"] for c in await gh.list_commits("octo", "demo", max_items=10)] == ["a", "b", "c"]
            assert len(await gh.list_commits("octo", "demo", max_items=1)) == 1


@pytest.mark.parametrize(
    "link",
    ["https://evil.example/steal", API.replace("https://", "http://") + "/repos/octo/demo/releases?p=2"],
)
async def test_link_a_otro_host_se_rechaza(link):
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo/releases").respond(
            json=[{"tag_name": "v1"}], headers={"link": f'<{link}>; rel="next"'}
        )
        async with make_github() as gh:
            with pytest.raises(GitHubError, match="fuera del host"):
                await gh.list_releases("octo", "demo", max_items=5)


async def test_rate_limit_agotado():
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo").respond(
            403, json={"message": "API rate limit exceeded"},
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1893456000"},
        )  # fmt: skip
        async with make_github() as gh:
            with pytest.raises(GitHubRateLimited) as info:
                await gh.get_repo("octo", "demo")
    assert info.value.reset_at == datetime(2030, 1, 1, tzinfo=UTC)


async def test_rate_limit_secundario_reintenta():
    with respx.mock(base_url=API) as router:
        route = router.get("/repos/octo/demo")
        route.side_effect = [
            httpx.Response(429, headers={"retry-after": "1"}, json={"message": "slow down"}),
            httpx.Response(200, json={"full_name": FULL}),
        ]
        async with make_github() as gh:
            assert (await gh.get_repo("octo", "demo"))["full_name"] == FULL
        assert route.call_count == 2


async def test_5xx_y_errores_de_red_reintentan():
    with respx.mock(base_url=API) as router:
        route = router.get("/repos/octo/demo")
        route.side_effect = [
            httpx.ConnectError("boom"),
            httpx.Response(502, text="bad gateway"),
            httpx.Response(200, json={"full_name": FULL}),
        ]
        async with make_github() as gh:
            assert (await gh.get_repo("octo", "demo"))["full_name"] == FULL


async def test_5xx_persistente_falla():
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo").respond(500, json={"message": "oops"})
        async with make_github(max_retries=1) as gh:
            with pytest.raises(GitHubError) as info:
                await gh.get_repo("octo", "demo")
    assert info.value.status == 500


async def test_error_de_red_persistente():
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo").mock(side_effect=httpx.ConnectError("down"))
        async with make_github(max_retries=0) as gh:
            with pytest.raises(GitHubError, match="red"):
                await gh.get_repo("octo", "demo")


@pytest.mark.parametrize(
    ("status", "exc"),
    [(404, GitHubNotFound), (401, GitHubAuthError), (403, GitHubAuthError), (422, GitHubError)],
)
async def test_mapeo_de_errores(status, exc):
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo").respond(status, json={"message": "nope"})
        async with make_github() as gh:
            with pytest.raises(exc):
                await gh.get_repo("octo", "demo")


async def test_repositorio_vacio_devuelve_lista_vacia():
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo/commits").respond(409, json={"message": "Git Repository is empty."})
        async with make_github() as gh:
            assert await gh.list_commits("octo", "demo", since=datetime(2026, 1, 1, tzinfo=UTC)) == []


async def test_compare_pagina_commits():
    with respx.mock(base_url=API) as router:
        route = router.get("/repos/octo/demo/compare/v1.0.0...feature/x")
        route.side_effect = [
            httpx.Response(200, json={"total_commits": 3, "commits": [{"sha": "1"}, {"sha": "2"}]}),
            httpx.Response(200, json={"commits": [{"sha": "3"}]}),
        ]
        async with make_github() as gh:
            data = await gh.compare("octo", "demo", "v1.0.0", "feature/x")
    assert [c["sha"] for c in data["commits"]] == ["1", "2", "3"]


async def test_community_y_runs_toleran_404(fake_github):
    fake_github.community = None
    fake_github.fail_with["/actions/runs"] = 404
    async with make_github() as gh:
        assert await gh.community_profile("octo", "demo") is None
        assert await gh.latest_workflow_runs("octo", "demo", branch="main") == []


async def test_list_pulls_se_detiene_en_updated_since(fake_github):
    async with make_github() as gh:
        since = fake_github.now - timedelta(days=10)
        pulls = await gh.list_pulls("octo", "demo", updated_since=since)
    assert {p["number"] for p in pulls} == {9, 10, 11, 12}


async def test_list_issues_excluye_prs(fake_github):
    async with make_github() as gh:
        issues = await gh.list_issues("octo", "demo", since=fake_github.now)
    assert all("pull_request" not in i for i in issues)
    assert fake_github.calls[-1].url.params["since"].endswith("Z")


async def test_busqueda_y_rate_limit_endpoint():
    with respx.mock(base_url=API) as router:
        router.get("/search/repositories").respond(json={"items": [{"full_name": "a/b"}] * 30})
        router.get("/rate_limit").respond(json={"rate": {"remaining": 10}})
        async with make_github() as gh:
            assert len(await gh.search_repositories("mcp", limit=50)) == 20
            assert (await gh.rate_limit())["rate"]["remaining"] == 10


async def test_comentario_y_subida_de_asset(fake_github):
    async with make_github() as gh:
        comment = await gh.create_issue_comment("octo", "demo", 1, "hola")
        asset = await gh.upload_release_asset("octo", "demo", "v1.1.0", "r.pdf", b"%PDF", "application/pdf")
    assert comment["body"] == "hola"
    assert asset["name"] == "r.pdf"
    assert fake_github.uploads == [("r.pdf", b"%PDF")]


@pytest.mark.parametrize("upload_url", ["https://evil.example/up{?name}", "http://uploads.github.com/up"])
async def test_upload_url_inesperada_se_rechaza(upload_url):
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/demo/releases/tags/v1").respond(json={"upload_url": upload_url})
        async with GitHubClient(base_url=API) as gh:
            with pytest.raises(GitHubError, match="upload_url"):
                await gh.upload_release_asset("octo", "demo", "v1", "x", b"", "text/plain")


_MOVED = {"message": "Moved Permanently", "documentation_url": "https://docs.github.com/rest"}


async def test_repo_renombrado_sigue_la_redireccion():
    """GitHub responde 301 a las rutas de un repo renombrado; antes el cuerpo de la 301 pasaba por el repo."""
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/viejo").respond(
            301,
            json={**_MOVED, "url": f"{API}/repositories/42"},
            headers={"location": f"{API}/repositories/42"},
        )
        moved = router.get("/repositories/42").respond(json={"full_name": "octo/nuevo", "private": True})
        router.get("/repos/octo/viejo/commits").respond(
            301, json=_MOVED, headers={"location": f"{API}/repositories/42/commits?per_page=10"}
        )
        commits = router.get("/repositories/42/commits").respond(json=[{"sha": "a"}])
        async with make_github() as gh:
            repo = await gh.get_repo("octo", "viejo")
            listed = await gh.list_commits("octo", "viejo", max_items=10)
    assert repo == {"full_name": "octo/nuevo", "private": True}
    assert listed == [{"sha": "a"}]
    # Mismo host: el token se sigue enviando; la query sale de Location, no se duplica.
    assert moved.calls.last.request.headers["authorization"] == "Bearer test-token"
    assert str(commits.calls.last.request.url) == f"{API}/repositories/42/commits?per_page=10"


async def test_redireccion_temporal_repite_el_post_tal_cual():
    with respx.mock(base_url=API) as router:
        router.post("/repos/octo/viejo/issues/1/comments").respond(
            307, headers={"location": "/repositories/42/issues/1/comments"}
        )
        target = router.post("/repositories/42/issues/1/comments").respond(201, json={"id": 7})
        async with make_github() as gh:
            assert await gh.create_issue_comment("octo", "viejo", 1, "hola") == {"id": 7}
    assert target.calls.last.request.content == b'{"body":"hola"}'


@pytest.mark.parametrize(
    "location", ["https://evil.example/repos/x", API.replace("https://", "http://") + "/repositories/42"]
)
async def test_redireccion_a_otro_origen_se_rechaza(location):
    with respx.mock(base_url=API, assert_all_mocked=True) as router:
        router.get("/repos/octo/demo").respond(301, json=_MOVED, headers={"location": location})
        async with make_github() as gh:
            with pytest.raises(GitHubError, match="fuera del host"):
                await gh.get_repo("octo", "demo")


async def test_bucle_de_redirecciones_y_3xx_sin_location():
    with respx.mock(base_url=API) as router:
        router.get("/repos/octo/bucle").respond(301, json=_MOVED, headers={"location": "/repos/octo/bucle"})
        router.get("/repos/octo/rara").respond(300, json={"message": "Multiple Choices"})
        async with make_github() as gh:
            with pytest.raises(GitHubError, match="Demasiadas redirecciones"):
                await gh.get_repo("octo", "bucle")
            with pytest.raises(GitHubError) as info:
                await gh.get_repo("octo", "rara")
    assert info.value.status == 300


def test_parse_dt():
    assert parse_dt(None) is None
    assert parse_dt("2026-01-01T00:00:00Z") == datetime(2026, 1, 1, tzinfo=UTC)
