from __future__ import annotations

from ..domain import Ticket


class Source:
    """Pull tickets in, push status back. Hooks must never raise on cosmetic failures."""

    name: str

    async def fetch(self) -> list[Ticket]:
        raise NotImplementedError

    async def on_started(self, t: Ticket) -> None: ...
    async def on_pr_open(self, t: Ticket, pr_url: str) -> None: ...
    async def on_needs_info(self, t: Ticket, question: str) -> None: ...
    async def on_failed(self, t: Ticket, reason: str) -> None: ...
