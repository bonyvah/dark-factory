import subprocess
from pathlib import Path

import pytest

from factory.config import Config
from factory.domain import AgentResult, Ticket
from factory.sandbox import LocalSandbox
from factory.sources.base import Source
from factory.store import Store
from factory.worker import Factory


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    bare, seed = tmp_path / "origin.git", tmp_path / "seed"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(bare))
    sh(tmp_path, "git", "clone", "-q", str(bare), str(seed))
    (seed / "app.py").write_text("print('hi')\n")
    sh(seed, "git", "add", "-A")
    sh(seed, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    sh(seed, "git", "push", "-q", "origin", "HEAD:main")
    return bare


def make_cfg(tmp_path: Path, origin: Path, verify=None, reviewer=True) -> Config:
    roles = {"coder": {"provider": "p", "model": "m"}}
    if reviewer:
        roles["reviewer"] = {"provider": "p", "model": "m"}
    return Config.model_validate({
        "data_dir": str(tmp_path / "data"),
        "providers": {"p": {"type": "openai"}}, "roles": roles,
        "targets": {"t": {"repo": "o/r", "clone_url": str(origin), "verify": verify or []}},
        "sources": [{"type": "github", "name": "s", "target": "t", "repo": "o/r"}],
        "sandbox": {"mode": "local"},
    })


class FakeSource(Source):
    name = "s"

    def __init__(self, tickets):
        self.tickets, self.log = tickets, []

    async def fetch(self):
        return self.tickets

    async def on_started(self, t): self.log.append(("started", t.key))
    async def on_pr_open(self, t, url): self.log.append(("pr", url))
    async def on_needs_info(self, t, q): self.log.append(("info", q))
    async def on_failed(self, t, r): self.log.append(("failed", r))


class FakeForge:
    def __init__(self): self.prs = []

    async def open_pr(self, repo, head, base, title, body, draft):
        self.prs.append(dict(repo=repo, head=head, base=base, title=title, body=body, draft=draft))
        return f"https://example.test/{repo}/pull/{len(self.prs)}"


class ScriptedAgent:
    """Calls fn(task, sandbox) -> AgentResult for each run."""

    def __init__(self, fn): self.fn, self.calls = fn, []

    async def run(self, task, sandbox, sink):
        self.calls.append(task)
        sink("agent", "scripted")
        return await self.fn(task, sandbox)


@pytest.fixture
def ticket():
    return Ticket(source="s", key="1", title="Add greeting", body="print a greeting", url="https://github.com/o/r/issues/1", target="t")


def build(tmp_path, origin, coder, reviewer=None, tickets=None, verify=None):
    cfg = make_cfg(tmp_path, origin, verify, reviewer=reviewer is not None)
    src, forge = FakeSource(tickets or []), FakeForge()
    agents = {"coder": (coder, cfg.roles["coder"])}
    if reviewer:
        agents["reviewer"] = (reviewer, cfg.roles["reviewer"])
    f = Factory(cfg, Store(cfg.data_dir / "f.db"), sources={"s": src}, forge=forge, agents=agents,
                make_sandbox=lambda repo, target: LocalSandbox(repo))
    return f, src, forge


OK = AgentResult(True, "done")
