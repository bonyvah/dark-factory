"""YAML config, validated with pydantic. Secrets are never stored here: only env var names."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class Provider(BaseModel):
    type: Literal["claude-cli", "codex-cli", "openai"]
    api_key_env: str | None = None  # openai: env var holding the key
    base_url: str = "https://api.openai.com/v1"  # any OpenAI-compatible endpoint (Ollama, vLLM, OpenRouter...)
    env: list[str] = []  # host env var names passed into the sandbox (e.g. CLAUDE_CODE_OAUTH_TOKEN)
    mounts: list[str] = []  # "host:container[:ro]" extra mounts (e.g. a codex auth dir)


class Role(BaseModel):
    provider: str
    model: str


class Target(BaseModel):
    repo: str  # owner/name on GitHub, where the PR is opened
    base_branch: str = "main"
    clone_url: str | None = None  # default https://github.com/<repo>.git
    token_env: str = "GITHUB_TOKEN"  # needs contents + pull-requests write
    setup: list[str] = []  # run once in the sandbox before the coder starts
    verify: list[str] = []  # must all pass before review; output is fed back to the coder
    image: str | None = None  # override sandbox image
    instructions: str = ""  # extra repo-specific rules for the agents


class GithubSource(BaseModel):
    type: Literal["github"]
    name: str
    target: str
    repo: str
    label: str = "factory"
    token_env: str = "GITHUB_TOKEN"
    api_url: str = "https://api.github.com"


class JiraSource(BaseModel):
    type: Literal["jira"]
    name: str
    target: str
    base_url: str
    jql: str  # e.g. project = KUZ AND labels = factory AND statusCategory != Done
    email_env: str = "JIRA_EMAIL"
    token_env: str = "JIRA_API_TOKEN"
    transitions: dict[str, str] = {}  # {"started": "In Progress", "pr_open": "In Review"}


Source = Annotated[GithubSource | JiraSource, Field(discriminator="type")]


class SandboxCfg(BaseModel):
    mode: Literal["docker", "local"] = "docker"
    image: str = "dark-factory-sandbox:latest"
    memory: str = "4g"
    cpus: float = 2.0
    network: str = "bridge"


class GitCfg(BaseModel):
    name: str = "dark-factory"
    email: str = "dark-factory@users.noreply.github.com"
    branch_prefix: str = "factory/"


class WebCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8787
    password_env: str | None = "FACTORY_DASHBOARD_PASSWORD"


class Config(BaseModel):
    data_dir: Path = Path("~/.dark-factory")
    poll_interval: int = 60
    concurrency: int = 1
    max_turns: int = 80
    agent_timeout: int = 3600
    max_fix_rounds: int = 2  # verify failures fed back to the coder
    max_review_rounds: int = 2
    providers: dict[str, Provider]
    roles: dict[Literal["coder", "reviewer"], Role]
    targets: dict[str, Target]
    sources: list[Source]
    sandbox: SandboxCfg = SandboxCfg()
    git: GitCfg = GitCfg()
    web: WebCfg = WebCfg()

    @model_validator(mode="after")
    def _check(self) -> Config:
        self.data_dir = Path(os.path.expanduser(str(self.data_dir)))
        for role, r in self.roles.items():
            if r.provider not in self.providers:
                raise ValueError(f"role {role}: unknown provider {r.provider!r}")
        if "coder" not in self.roles:
            raise ValueError("roles.coder is required")
        names = [s.name for s in self.sources]
        if len(set(names)) != len(names):
            raise ValueError("source names must be unique")
        for s in self.sources:
            if s.target not in self.targets:
                raise ValueError(f"source {s.name}: unknown target {s.target!r}")
        return self


def load(path: str | Path) -> Config:
    return Config.model_validate(yaml.safe_load(Path(path).expanduser().read_text()))
