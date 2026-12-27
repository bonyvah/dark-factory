"""Orchestrator: polls sources, claims queued tickets, runs pipelines with bounded concurrency."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from .agents import make_agent
from .config import Config, Target
from .domain import RunState, Ticket, TicketState
from .forge import GithubForge
from .pipeline import Deps, NeedsInfo, PipelineError, run_pipeline
from .sandbox import DockerSandbox, LocalSandbox, Sandbox
from .sources import make_source
from .sources.base import Source
from .store import Store, ticket_from_row

log = logging.getLogger("factory")


class Factory:
    def __init__(self, cfg: Config, store: Store, sources: dict[str, Source] | None = None, forge=None,
                 agents=None, make_sandbox=None):
        self.cfg, self.store = cfg, store
        self.sources = sources if sources is not None else {s.name: make_source(s) for s in cfg.sources}
        self._forge = forge
        self.agents = agents if agents is not None else {
            role: (make_agent(cfg.providers[r.provider]), r) for role, r in cfg.roles.items()}
        self._make_sandbox = make_sandbox or self._default_sandbox
        self.tasks: dict[int, asyncio.Task] = {}
        self.wake = asyncio.Event()
        self.last_poll_error: str | None = None

    def _default_sandbox(self, repo: Path, target: Target) -> Sandbox:
        used = {r.provider for r in self.cfg.roles.values()}
        env: dict[str, str] = {}
        mounts: list[str] = []
        for name in used:
            p = self.cfg.providers[name]
            for e in p.env + ([p.api_key_env] if p.api_key_env else []):
                if e in os.environ:
                    env[e] = os.environ[e]
            mounts += [os.path.expanduser(m) for m in p.mounts]
        sb = self.cfg.sandbox
        if sb.mode == "local":
            return LocalSandbox(repo, env)
        return DockerSandbox(repo, image=target.image or sb.image, env=env, mounts=mounts,
                             memory=sb.memory, cpus=sb.cpus, network=sb.network)

    def forge(self, target: Target):
        return self._forge or GithubForge(os.environ.get(target.token_env, ""))

    async def poll_once(self) -> int:
        new = 0
        errors = []
        for name, src in self.sources.items():
            try:
                for t in await src.fetch():
                    if self.store.upsert_ticket(t) in ("new", "requeued"):
                        new += 1
            except Exception as e:  # one broken source must not stop the others
                errors.append(f"{name}: {e}")
                log.warning("poll %s failed: %s", name, e)
        self.last_poll_error = "; ".join(errors) or None
        if new:
            self.wake.set()
        return new

    async def run_one(self, row: dict) -> None:
        ticket = ticket_from_row(row)
        src = self.sources.get(ticket.source)
        target = self.cfg.targets[ticket.target]
        run_id = self.store.create_run(ticket.id)
        self.store.add_event(run_id, "step", f"run {run_id} started for {ticket.id}: {ticket.title}")
        if src:
            await src.on_started(ticket)
        d = Deps(self.cfg, self.store, src or Source(), self.forge(target), self.agents, self._make_sandbox,
                 os.environ.get(target.token_env, ""))
        try:
            task = asyncio.current_task()
            assert task
            self.tasks[run_id] = task
            pr = await run_pipeline(d, ticket, run_id)
            self.store.finish_run(run_id, RunState.SUCCEEDED, pr_url=pr)
            self.store.set_ticket_state(ticket.id, TicketState.PR_OPEN, pr)
            if src:
                await src.on_pr_open(ticket, pr)
        except NeedsInfo as e:
            self.store.finish_run(run_id, RunState.NEEDS_INFO, summary=str(e))
            self.store.set_ticket_state(ticket.id, TicketState.NEEDS_INFO)
            if src:
                await src.on_needs_info(ticket, str(e))
        except asyncio.CancelledError:
            self.store.finish_run(run_id, RunState.CANCELLED, error="cancelled")
            self.store.set_ticket_state(ticket.id, TicketState.FAILED)
        except PipelineError as e:
            await self._fail(run_id, ticket, src, str(e))
        except Exception as e:
            log.exception("run %s crashed", run_id)
            await self._fail(run_id, ticket, src, f"{type(e).__name__}: {e}")
        finally:
            self.tasks.pop(run_id, None)

    async def _fail(self, run_id: int, ticket: Ticket, src: Source | None, reason: str) -> None:
        self.store.add_event(run_id, "error", reason)
        self.store.finish_run(run_id, RunState.FAILED, error=reason[:2000])
        self.store.set_ticket_state(ticket.id, TicketState.FAILED)
        if src:
            await src.on_failed(ticket, reason[:500])

    def cancel(self, run_id: int) -> bool:
        t = self.tasks.get(run_id)
        if t:
            t.cancel()
        return t is not None

    def retry(self, ticket_id: str) -> None:
        self.store.set_ticket_state(ticket_id, TicketState.QUEUED)
        self.wake.set()

    async def drain(self) -> None:
        """Run every queued ticket (used by `factory once` and tests)."""
        while row := self.store.claim_next():
            await self.run_one(row)

    async def poller(self) -> None:
        while True:
            await self.poll_once()
            await asyncio.sleep(self.cfg.poll_interval)

    async def worker(self) -> None:
        while True:
            row = self.store.claim_next()
            if row is None:
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=5)
                except TimeoutError:
                    pass
                continue
            await self.run_one(row)

    async def serve(self) -> None:
        n = self.store.recover()
        if n:
            log.warning("recovered %d interrupted runs", n)
        await asyncio.gather(self.poller(), *(self.worker() for _ in range(self.cfg.concurrency)))
