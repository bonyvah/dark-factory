"""Agent runners. Each wraps one model backend and works inside a Sandbox."""

from __future__ import annotations

from ..config import Provider
from .base import AgentRunner
from .claude_cli import ClaudeCliAgent
from .codex_cli import CodexCliAgent
from .openai_api import OpenAIAgent


def make_agent(p: Provider) -> AgentRunner:
    match p.type:
        case "claude-cli":
            return ClaudeCliAgent()
        case "codex-cli":
            return CodexCliAgent()
        case "openai":
            return OpenAIAgent(p.base_url, p.api_key_env)
    raise ValueError(p.type)
