from __future__ import annotations
import os, httpx

GITHUB_API='https://api.github.com'

def _headers():
    h={'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','User-Agent':'mcp-demo'}
    token=os.getenv('GITHUB_TOKEN')
    if token: h['Authorization']=f'Bearer {token}'
    return h

async def repo_summary(owner: str, repo: str) -> dict:
    async with httpx.AsyncClient(timeout=20, headers=_headers()) as client:
        r=await client.get(f'{GITHUB_API}/repos/{owner}/{repo}')
        r.raise_for_status()
        d=r.json()
        return {'full_name':d.get('full_name'), 'description':d.get('description'), 'stars':d.get('stargazers_count'), 'forks':d.get('forks_count'), 'open_issues':d.get('open_issues_count'), 'language':d.get('language'), 'license':(d.get('license') or {}).get('spdx_id'), 'updated_at':d.get('updated_at'), 'html_url':d.get('html_url')}

async def repo_latest_commits(owner: str, repo: str, limit: int = 5) -> list[dict]:
    async with httpx.AsyncClient(timeout=20, headers=_headers()) as client:
        r=await client.get(f'{GITHUB_API}/repos/{owner}/{repo}/commits', params={'per_page': min(max(limit,1),20)})
        r.raise_for_status()
        return [{'sha':x.get('sha','')[:12], 'message':x.get('commit',{}).get('message','').split('\n')[0], 'author':x.get('commit',{}).get('author',{}).get('name'), 'date':x.get('commit',{}).get('author',{}).get('date'), 'url':x.get('html_url')} for x in r.json()]

async def search_repositories(query: str, limit: int = 5) -> list[dict]:
    async with httpx.AsyncClient(timeout=20, headers=_headers()) as client:
        r=await client.get(f'{GITHUB_API}/search/repositories', params={'q': query, 'sort':'stars', 'order':'desc', 'per_page': min(max(limit,1),20)})
        r.raise_for_status()
        return [{'full_name':x.get('full_name'), 'description':x.get('description'), 'stars':x.get('stargazers_count'), 'language':x.get('language'), 'url':x.get('html_url')} for x in r.json().get('items', [])]
