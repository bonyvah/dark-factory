"""Core data types shared by sources, agents, the pipeline and the dashboard."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class TicketState(StrEnum):
    QUEUED = "queued"  # waiting for a worker
    RUNNING = "running"  # a run is in progress
    PR_OPEN = "pr_open"  # PR opened; a human decides from here
    NEEDS_INFO = "needs_info"  # agent asked a question on the ticket
    FAILED = "failed"  # last run failed; retry from the dashboard or CLI
    SKIPPED = "skipped"  # a human told the factory to ignore it


class RunState(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    NEEDS_INFO = "needs_info"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class Ticket:
    """A unit of work, normalised from any source."""

    source: str  # configured source name, e.g. "kuzot-issues"
    key: str  # source-local id: "42" for GitHub, "KUZ-17" for Jira
    title: str
    body: str
    url: str
    target: str  # configured repo name the work happens in
    labels: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.source}:{self.key}"


@dataclass
class ExecResult:
    exit_code: int
    output: str  # stdout and stderr interleaved
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass
class AgentTask:
    prompt: str
    model: str
    system: str = ""
    max_turns: int = 80
    timeout: int = 3600  # seconds
    read_only: bool = False  # reviewer runs: no file edits
    budget_usd: float | None = None


@dataclass
class AgentResult:
    ok: bool
    final_message: str = ""
    cost_usd: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    turns: int = 0
    error: str | None = None


class EventSink(Protocol):
    """Receives progress from agents and the pipeline. Stored per run, shown on the dashboard."""

    def __call__(self, kind: str, message: str, data: dict[str, Any] | None = None) -> None: ...


def null_sink(kind: str, message: str, data: dict[str, Any] | None = None) -> None:
    return None
