from __future__ import annotations

import httpx

from ..domain import Ticket
from .base import Source


def adf_text(node) -> str:
    """Flatten Atlassian Document Format to plain text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_text(n) for n in node)
    t = node.get("type")
    if t == "text":
        return node.get("text", "")
    if t == "hardBreak":
        return "\n"
    inner = adf_text(node.get("content"))
    if t in ("paragraph", "heading", "codeBlock", "listItem"):
        return inner + "\n"
    return inner


def adf_doc(text: str) -> dict:
    return {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": p}]} for p in text.split("\n") if p.strip()]}


class Jira(Source):
    def __init__(self, cfg, email: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg, self.name = cfg, cfg.name
        self.http = httpx.AsyncClient(base_url=cfg.base_url.rstrip("/"), auth=(email, token), timeout=30,
                                      headers={"Accept": "application/json"}, transport=transport)

    async def fetch(self) -> list[Ticket]:
        r = await self.http.post("/rest/api/3/search/jql", json={
            "jql": self.cfg.jql, "maxResults": 50,
            "fields": ["summary", "description", "labels", "comment"]})
        r.raise_for_status()
        out = []
        for i in r.json().get("issues", []):
            f = i["fields"]
            comments = [f"{c['author']['displayName']}: {adf_text(c['body']).strip()}"
                        for c in (f.get("comment") or {}).get("comments", [])]
            out.append(Ticket(
                source=self.name, key=i["key"], title=f["summary"], body=adf_text(f.get("description")).strip(),
                url=f"{self.cfg.base_url.rstrip('/')}/browse/{i['key']}", target=self.cfg.target,
                labels=f.get("labels", []), comments=comments))
        return out

    async def _comment(self, t: Ticket, text: str) -> None:
        try:
            r = await self.http.post(f"/rest/api/3/issue/{t.key}/comment", json={"body": adf_doc(text)})
            r.raise_for_status()
        except httpx.HTTPError:
            pass

    async def _transition(self, t: Ticket, event: str) -> None:
        want = self.cfg.transitions.get(event)
        if not want:
            return
        try:
            r = await self.http.get(f"/rest/api/3/issue/{t.key}/transitions")
            r.raise_for_status()
            for tr in r.json()["transitions"]:
                if tr["name"].lower() == want.lower():
                    (await self.http.post(f"/rest/api/3/issue/{t.key}/transitions", json={"transition": {"id": tr["id"]}})).raise_for_status()
                    return
        except httpx.HTTPError:
            pass

    async def on_started(self, t: Ticket) -> None:
        await self._comment(t, "dark-factory picked this up and is working on it.")
        await self._transition(t, "started")

    async def on_pr_open(self, t: Ticket, pr_url: str) -> None:
        await self._comment(t, f"Opened {pr_url} for review.")
        await self._transition(t, "pr_open")

    async def on_needs_info(self, t: Ticket, question: str) -> None:
        await self._comment(t, f"I need more information before I can implement this:\n{question}\nReply here and I will retry.")

    async def on_failed(self, t: Ticket, reason: str) -> None:
        await self._comment(t, f"dark-factory could not complete this: {reason}")
