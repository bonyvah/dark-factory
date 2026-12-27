from __future__ import annotations

import httpx

from ..domain import Ticket
from .base import Source

BOT = "<!-- dark-factory -->"


class GithubIssues(Source):
    def __init__(self, cfg, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg, self.name = cfg, cfg.name
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        self.http = httpx.AsyncClient(base_url=cfg.api_url, headers=h, timeout=30, transport=transport)

    async def fetch(self) -> list[Ticket]:
        r = await self.http.get(f"/repos/{self.cfg.repo}/issues",
                                params={"labels": self.cfg.label, "state": "open", "per_page": 50})
        r.raise_for_status()
        out = []
        for i in r.json():
            if "pull_request" in i:
                continue
            comments: list[str] = []
            if i.get("comments"):
                cr = await self.http.get(i["comments_url"], params={"per_page": 50})
                cr.raise_for_status()
                comments = [f"{c['user']['login']}: {c['body']}" for c in cr.json()]
            out.append(Ticket(
                source=self.name, key=str(i["number"]), title=i["title"], body=i.get("body") or "",
                url=i["html_url"], target=self.cfg.target, labels=[lb["name"] for lb in i["labels"]],
                comments=comments,
            ))
        return out

    async def _comment(self, t: Ticket, text: str) -> None:
        try:
            r = await self.http.post(f"/repos/{self.cfg.repo}/issues/{t.key}/comments", json={"body": f"{text}\n\n{BOT}"})
            r.raise_for_status()
        except httpx.HTTPError:
            pass

    async def on_started(self, t: Ticket) -> None:
        await self._comment(t, "dark-factory picked this up and is working on it.")

    async def on_pr_open(self, t: Ticket, pr_url: str) -> None:
        await self._comment(t, f"Opened {pr_url} for review.")

    async def on_needs_info(self, t: Ticket, question: str) -> None:
        await self._comment(t, f"I need more information before I can implement this:\n\n{question}\n\nReply here and I will retry.")

    async def on_failed(self, t: Ticket, reason: str) -> None:
        await self._comment(t, f"dark-factory could not complete this: {reason}")
