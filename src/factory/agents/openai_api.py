"""Native tool-calling loop over any OpenAI-compatible /chat/completions endpoint
(OpenAI, Azure, OpenRouter, Ollama, vLLM, LM Studio...). Tools run in the sandbox."""

from __future__ import annotations

import json
import os
import shlex

import httpx

from ..domain import AgentResult, AgentTask, EventSink
from ..sandbox import Sandbox
from .base import short

TOOLS = [
    {"type": "function", "function": {
        "name": "bash", "description": "Run a shell command in the repo root. Returns output and exit code.",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "read_file", "description": "Read a text file (path relative to repo root).",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file", "description": "Create or overwrite a file with the full given content.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                       "required": ["path", "content"]}}},
]
CAP = 20_000


class OpenAIAgent:
    def __init__(self, base_url: str, api_key_env: str | None):
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env

    async def _tool(self, name: str, args: dict, sb: Sandbox, timeout: int, read_only: bool) -> str:
        try:
            if name == "bash":
                r = await sb.sh(args["command"], timeout=min(timeout, 900))
                return f"{r.output[-CAP:]}\n[exit {r.exit_code}]"
            if name == "read_file":
                r = await sb.sh(f"cat -- {shlex.quote(args['path'])}")
                return r.output[:CAP] if r.ok else f"error: {r.output}"
            if name == "write_file":
                if read_only:
                    return "error: read-only mode"
                p = shlex.quote(args["path"])
                r = await sb.exec(["bash", "-c", f'mkdir -p "$(dirname {p})" && cat > {p}'], stdin=args["content"])
                return "ok" if r.ok else f"error: {r.output}"
        except (KeyError, TypeError) as e:
            return f"error: bad arguments ({e})"
        return f"error: unknown tool {name}"

    async def run(self, task: AgentTask, sandbox: Sandbox, sink: EventSink) -> AgentResult:
        key = os.environ.get(self.api_key_env or "", "") if self.api_key_env else ""
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        tools = [t for t in TOOLS if not (task.read_only and t["function"]["name"] == "write_file")]
        msgs: list[dict] = []
        if task.system:
            msgs.append({"role": "system", "content": task.system})
        msgs.append({"role": "user", "content": task.prompt})
        tin = tout = 0
        async with httpx.AsyncClient(timeout=300) as http:
            for turn in range(1, task.max_turns + 1):
                try:
                    r = await http.post(f"{self.base_url}/chat/completions", headers=headers,
                                        json={"model": task.model, "messages": msgs, "tools": tools})
                    r.raise_for_status()
                except httpx.HTTPError as e:
                    return AgentResult(False, input_tokens=tin, output_tokens=tout, turns=turn, error=f"api: {e}")
                body = r.json()
                u = body.get("usage") or {}
                tin += u.get("prompt_tokens", 0)
                tout += u.get("completion_tokens", 0)
                msg = body["choices"][0]["message"]
                msgs.append({k: v for k, v in msg.items() if v is not None})
                if msg.get("content"):
                    sink("agent", short(msg["content"]))
                calls = msg.get("tool_calls") or []
                if not calls:
                    return AgentResult(True, msg.get("content") or "", None, tin, tout, turn)
                for c in calls:
                    fn = c["function"]
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    sink("tool", f"{fn['name']}: {short(json.dumps(args), 200)}")
                    out = await self._tool(fn["name"], args, sandbox, task.timeout, task.read_only)
                    msgs.append({"role": "tool", "tool_call_id": c["id"], "content": out})
        return AgentResult(False, input_tokens=tin, output_tokens=tout, turns=task.max_turns, error="max turns reached")
