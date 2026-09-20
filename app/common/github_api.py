from __future__ import annotations
import os, re, httpx

GITHUB_API='https://api.github.com'

# Un nombre de usuario/organizacion de GitHub son 1-39 caracteres alfanumericos
# o guiones; un repositorio admite ademas punto y guion bajo, hasta 100.
_OWNER_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$')
_REPO_RE = re.compile(r'^[A-Za-z0-9._-]{1,100}$')


class InvalidRepositoryRef(ValueError):
    """El owner o el repo no son un identificador valido de GitHub."""


def _check(owner: str, repo: str) -> tuple[str, str]:
    """Valida owner/repo ANTES de interpolarlos en la ruta de la API.

    Estas funciones construian la URL con un f-string, de modo que cualquier
    barra o signo de interrogacion en los argumentos reescribia la ruta. Como
    las peticiones llevan `Authorization: Bearer $GITHUB_TOKEN`, un owner '..'
    con repo 'user' apuntaba a https://api.github.com/user -el perfil privado
    del dueno del token- y '../../user/repos' listaba sus repositorios
    privados. Son argumentos de una herramienta MCP, asi que los elige quien
    redacte el prompt: el servidor prestaba sus credenciales a una ruta que no
    habia elegido.

    Validar es suficiente y es mejor que escapar: los caracteres legales de
    GitHub no incluyen ninguno con significado en una URL.
    """
    if not _OWNER_RE.match(owner or ''):
        raise InvalidRepositoryRef(f'owner no valido: {owner!r}')
    if not _REPO_RE.match(repo or '') or repo in {'.', '..'}:
        raise InvalidRepositoryRef(f'repo no valido: {repo!r}')
    return owner, repo

def _headers():
    h={'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','User-Agent':'mcp-demo'}
    token=os.getenv('GITHUB_TOKEN')
    if token: h['Authorization']=f'Bearer {token}'
    return h

async def repo_summary(owner: str, repo: str) -> dict:
    owner, repo = _check(owner, repo)
    async with httpx.AsyncClient(timeout=20, headers=_headers()) as client:
        r=await client.get(f'{GITHUB_API}/repos/{owner}/{repo}')
        r.raise_for_status()
        d=r.json()
        return {'full_name':d.get('full_name'), 'description':d.get('description'), 'stars':d.get('stargazers_count'), 'forks':d.get('forks_count'), 'open_issues':d.get('open_issues_count'), 'language':d.get('language'), 'license':(d.get('license') or {}).get('spdx_id'), 'updated_at':d.get('updated_at'), 'html_url':d.get('html_url')}

async def repo_latest_commits(owner: str, repo: str, limit: int = 5) -> list[dict]:
    owner, repo = _check(owner, repo)
    async with httpx.AsyncClient(timeout=20, headers=_headers()) as client:
        r=await client.get(f'{GITHUB_API}/repos/{owner}/{repo}/commits', params={'per_page': min(max(limit,1),20)})
        r.raise_for_status()
        return [{'sha':x.get('sha','')[:12], 'message':x.get('commit',{}).get('message','').split('\n')[0], 'author':x.get('commit',{}).get('author',{}).get('name'), 'date':x.get('commit',{}).get('author',{}).get('date'), 'url':x.get('html_url')} for x in r.json()]

async def search_repositories(query: str, limit: int = 5) -> list[dict]:
    async with httpx.AsyncClient(timeout=20, headers=_headers()) as client:
        r=await client.get(f'{GITHUB_API}/search/repositories', params={'q': query, 'sort':'stars', 'order':'desc', 'per_page': min(max(limit,1),20)})
        r.raise_for_status()
        return [{'full_name':x.get('full_name'), 'description':x.get('description'), 'stars':x.get('stargazers_count'), 'language':x.get('language'), 'url':x.get('html_url')} for x in r.json().get('items', [])]
