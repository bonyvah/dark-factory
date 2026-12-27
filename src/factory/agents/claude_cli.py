"""Claude Code CLI in headless mode. Works with a Claude Pro/Max subscription (CLAUDE_CODE_OAUTH_TOKEN
from `claude setup-token`, or a mounted ~/.claude dir) or an ANTHROPIC_API_KEY."""

from __future__ import annotations

import json

from ..domain import AgentResult, AgentTask, EventSink
from ..sandbox import Sandbox
from .base import short


class ClaudeCliAgent:
    async def run(self, task: AgentTask, sandbox: Sandbox, sink: EventSink) -> AgentResult:
        argv = [
            "claude", "-p", "--output-format", "stream-json", "--verbose",
            "--model", task.model, "--max-turns", str(task.max_turns),
            "--dangerously-skip-permissions",  # the sandbox is the boundary
        ]
        if task.system:
            argv += ["--append-system-prompt", task.system]
        if task.read_only:
            argv += ["--disallowedTools", "Edit", "Write", "NotebookEdit"]
        if task.budget_usd:
            argv += ["--max-budget-usd", str(task.budget_usd)]
        final: dict = {}

        def on_line(line: str) -> None:
            try:
                ev = json.loads(line)
            except ValueError:
                return
            t = ev.get("type")
            if t == "assistant":
                for b in ev.get("message", {}).get("content", []):
                    if b.get("type") == "text" and b.get("text", "").strip():
                        sink("agent", short(b["text"]))
                    elif b.get("type") == "tool_use":
                        sink("tool", f"{b.get('name')}: {short(json.dumps(b.get('input', {})), 200)}")
            elif t == "result":
                final.update(ev)

        res = await sandbox.exec(argv, stdin=task.prompt, timeout=task.timeout, on_line=on_line)
        if not final:
            return AgentResult(False, error=f"claude exited {res.exit_code}: {short(res.output, 600)}")
        usage = final.get("usage", {})
        return AgentResult(
            ok=not final.get("is_error", False) and final.get("subtype") == "success",
            final_message=final.get("result", "") or "",
            cost_usd=final.get("total_cost_usd"),
            input_tokens=usage.get("input_tokens", 0), output_tokens=usage.get("output_tokens", 0),
            turns=final.get("num_turns", 0),
            error=None if final.get("subtype") == "success" else f"claude: {final.get('subtype')}",
        )
