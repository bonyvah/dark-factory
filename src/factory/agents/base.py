from __future__ import annotations

from typing import Protocol

from ..domain import AgentResult, AgentTask, EventSink
from ..sandbox import Sandbox


class AgentRunner(Protocol):
    async def run(self, task: AgentTask, sandbox: Sandbox, sink: EventSink) -> AgentResult: ...


def short(s: str, n: int = 300) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"
