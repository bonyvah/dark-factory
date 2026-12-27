"""Opens pull requests. GitHub only for now."""

from __future__ import annotations

import httpx


class GithubForge:
    def __init__(self, token: str, api_url: str = "https://api.github.com",
                 transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(
            base_url=api_url, timeout=30, transport=transport,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})

    async def open_pr(self, repo: str, head: str, base: str, title: str, body: str, draft: bool) -> str:
        r = await self.http.post(f"/repos/{repo}/pulls", json={
            "title": title, "head": head, "base": base, "body": body, "draft": draft})
        if r.status_code == 422:  # PR for this branch already exists: reuse it
            ex = await self.http.get(f"/repos/{repo}/pulls", params={"head": f"{repo.split('/')[0]}:{head}", "state": "open"})
            if ex.status_code == 200 and ex.json():
                return ex.json()[0]["html_url"]
        r.raise_for_status()
        return r.json()["html_url"]
