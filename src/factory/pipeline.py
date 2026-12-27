"""One ticket, start to PR: clone, code, verify, review, push, open PR."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agents.base import AgentRunner
from .config import Config, Role, Target
from .domain import AgentResult, AgentTask, Ticket
from .prompts import SYSTEM_CODER, SYSTEM_REVIEWER, coder_prompt, fix_prompt, parse_verdict, reviewer_prompt
from .sandbox import Sandbox, run_proc
from .sources.base import Source
from .store import Store


class NeedsInfo(Exception):
    pass


class PipelineError(Exception):
    pass


@dataclass
class Deps:
    cfg: Config
    store: Store
    source: Source
    forge: Any  # has open_pr(repo, head, base, title, body, draft) -> url
    agents: dict[str, tuple[AgentRunner, Role]]  # role -> (runner, role cfg)
    make_sandbox: Callable[[Path, Target], Sandbox]
    token: str = ""  # target git token, kept on the host only


def slug(s: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:n].strip("-") or "ticket"


class Git:
    def __init__(self, cwd: Path, token: str, cfg: Config):
        self.cwd, self.token, self.cfg = cwd, token, cfg

    async def __call__(self, *args: str, auth: bool = False, check: bool = True) -> str:
        import base64
        import os

        pre = ["-c", f"user.name={self.cfg.git.name}", "-c", f"user.email={self.cfg.git.email}"]
        if auth and self.token:
            b = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            pre += ["-c", f"http.extraheader=Authorization: Basic {b}"]  # never written to .git/config
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        r = await run_proc(["git", *pre, *args], cwd=str(self.cwd), env=env, timeout=600)
        if check and not r.ok:
            raise PipelineError(f"git {args[0]} failed: {r.output.strip()[-500:]}")
        return r.output


async def run_pipeline(d: Deps, ticket: Ticket, run_id: int) -> str:
    """Returns the PR url. Raises NeedsInfo or PipelineError."""
    cfg, store = d.cfg, d.store
    target = cfg.targets[ticket.target]
    cost = 0.0

    def sink(kind: str, message: str, data: dict | None = None) -> None:
        store.add_event(run_id, kind, message, data)

    def step(msg: str) -> None:
        sink("step", msg)

    root = cfg.data_dir / "work" / f"run-{run_id}"
    repo = root / "repo"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    git = Git(repo, d.token, cfg)
    branch = f"{cfg.git.branch_prefix}{slug(ticket.id.replace(':', '-'))}-{slug(ticket.title, 30)}"
    try:
        step(f"cloning {target.repo}")
        url = target.clone_url or f"https://github.com/{target.repo}.git"
        r = await run_proc(["git", "-c", *_auth(d.token), "clone", "--quiet", url, str(repo)]
                           if d.token and url.startswith("http") else ["git", "clone", "--quiet", url, str(repo)],
                           timeout=900)
        if not r.ok:
            raise PipelineError(f"clone failed: {r.output.strip()[-400:]}")
        await git("checkout", "-q", "-B", branch, f"origin/{target.base_branch}")
        (repo / ".git" / "info" / "exclude").open("a").write("\n.factory/\n")
        base_ref = f"origin/{target.base_branch}"

        async def run_agent(role: str, task_prompt: str, sb: Sandbox, read_only: bool = False) -> AgentResult:
            nonlocal cost
            runner, rc = d.agents[role]
            task = AgentTask(prompt=task_prompt, model=rc.model, system=SYSTEM_REVIEWER if read_only else SYSTEM_CODER,
                             max_turns=cfg.max_turns, timeout=cfg.agent_timeout, read_only=read_only)
            step(f"{role} ({rc.provider}/{rc.model}) working")
            res = await runner.run(task, sb, sink)
            cost += res.cost_usd or 0
            store.add_cost(run_id, res.cost_usd)
            sink("agent_done", res.final_message[:2000], {"tokens_in": res.input_tokens, "tokens_out": res.output_tokens})
            if not res.ok:
                raise PipelineError(f"{role} failed: {res.error or res.final_message[:300]}")
            return res

        async def commit_wip() -> bool:
            await git("add", "-A")
            if (await git("status", "--porcelain")).strip():
                await git("commit", "-q", "-m", "wip")
            return (await git("rev-list", "--count", f"{base_ref}..HEAD")).strip() != "0"

        unresolved = ""
        async with d.make_sandbox(repo, target) as sb:
            for cmd in target.setup:
                step(f"setup: {cmd}")
                r = await sb.sh(cmd, timeout=1800)
                if not r.ok:
                    raise PipelineError(f"setup `{cmd}` failed:\n{r.output[-1500:]}")

            prompt = coder_prompt(ticket, target)
            fixes = reviews = 0
            summary = ""
            while True:
                res = await run_agent("coder", prompt, sb)
                summary = res.final_message or summary
                ni = repo / ".factory" / "NEEDS_INFO"
                if ni.exists():
                    raise NeedsInfo(ni.read_text().strip() or "The agent did not say what it needs.")
                if not await commit_wip():
                    raise PipelineError(f"agent made no changes. Said: {res.final_message[:300]}")

                failure = ""
                for cmd in target.verify:
                    step(f"verify: {cmd}")
                    r = await sb.sh(cmd, timeout=1800)
                    if not r.ok:
                        failure = f"`{cmd}` exited {r.exit_code}:\n{r.output[-3000:]}"
                        break
                if failure:
                    fixes += 1
                    if fixes > cfg.max_fix_rounds:
                        raise PipelineError(f"verification still failing after {cfg.max_fix_rounds} fixes: {failure[:600]}")
                    sink("verify_failed", failure[:1500])
                    prompt = fix_prompt("Verification failed.", failure)
                    continue

                if "reviewer" not in d.agents:
                    break
                rv = await run_agent("reviewer", reviewer_prompt(ticket, target.base_branch), sb, read_only=True)
                await git("reset", "-q", "--hard")  # reviewer must not leave edits
                await git("clean", "-fdq")
                verdict = parse_verdict(rv.final_message)
                if verdict is None:
                    sink("review", "reviewer gave no parsable verdict; continuing", {})
                    unresolved = "Reviewer returned no verdict."
                    break
                approved, comments = verdict
                sink("review", ("approved: " if approved else "changes requested: ") + comments)
                if approved:
                    unresolved = ""
                    break
                reviews += 1
                if reviews > cfg.max_review_rounds:
                    unresolved = f"Reviewer still requested changes after {cfg.max_review_rounds} rounds:\n{comments}"
                    break
                prompt = fix_prompt("A reviewer requested changes.", comments)

        step("committing and pushing")
        await git("reset", "-q", "--soft", base_ref)
        await git("add", "-A")
        if not (await git("diff", "--cached", "--name-only")).strip():
            raise PipelineError("final diff is empty")
        await git("commit", "-q", "-m", f"{ticket.title}\n\nTicket: {ticket.url}")
        await git("push", "--force", "origin", f"HEAD:refs/heads/{branch}", auth=True)
        store.update_run(run_id, branch=branch)

        closes = f"Closes {ticket.url}\n\n" if ticket.url.startswith(f"https://github.com/{target.repo}/issues/") else ""
        body = (f"{closes}Ticket: {ticket.url}\n\n## Summary\n{summary or '(no summary)'}\n\n"
                + (f"## Needs human attention\n{unresolved}\n\n" if unresolved else "")
                + f"---\nGenerated by dark-factory. Cost: ${cost:.2f}.")
        pr = await d.forge.open_pr(target.repo, branch, target.base_branch, ticket.title, body, draft=bool(unresolved))
        step(f"PR opened: {pr}")
        return pr
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _auth(token: str) -> list[str]:
    import base64

    b = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return [f"http.extraheader=Authorization: Basic {b}"]
