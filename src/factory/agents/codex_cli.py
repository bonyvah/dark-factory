"""OpenAI Codex CLI (`codex exec`). Works with a ChatGPT login (mount an auth dir) or OPENAI_API_KEY."""

from __future__ import annotations

import json
import shlex

from ..domain import AgentResult, AgentTask, EventSink
from ..sandbox import Sandbox
from .base import short


class CodexCliAgent:
    async def run(self, task: AgentTask, sandbox: Sandbox, sink: EventSink) -> AgentResult:
        last = "/tmp/codex-last.txt"
        prompt = f"{task.system}\n\n{task.prompt}" if task.system else task.prompt
        if task.read_only:
            prompt = "You are in READ-ONLY mode: do not modify any file.\n\n" + prompt
        argv = [
            "codex", "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-m", task.model,
            "-C", sandbox.workdir, "-o", last,
            "-s" if task.read_only else "--dangerously-bypass-approvals-and-sandbox",
        ]
        if task.read_only:
            argv.append("read-only")
        argv.append("-")
        tokens = {"in": 0, "out": 0}

        def on_line(line: str) -> None:
            try:
                ev = json.loads(line)
            except ValueError:
                return
            item = ev.get("item") or {}
            kind = item.get("type") or ev.get("type", "")
            if kind == "agent_message" and item.get("text"):
                sink("agent", short(item["text"]))
            elif kind == "command_execution":
                sink("tool", f"bash: {short(item.get('command', ''), 200)}")
            usage = ev.get("usage")
            if isinstance(usage, dict):
                tokens["in"] += usage.get("input_tokens", 0)
                tokens["out"] += usage.get("output_tokens", 0)

        res = await sandbox.exec(argv, stdin=prompt, timeout=task.timeout, on_line=on_line)
        msg = await sandbox.sh(f"cat {shlex.quote(last)} 2>/dev/null")
        if not res.ok:
            return AgentResult(False, final_message=msg.output, error=f"codex exited {res.exit_code}: {short(res.output[-600:], 600)}")
        return AgentResult(True, final_message=msg.output.strip(), input_tokens=tokens["in"], output_tokens=tokens["out"])
