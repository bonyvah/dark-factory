"""Ticket sources. Add one by subclassing Source and registering it in make_source."""

from __future__ import annotations

import os

from ..config import GithubSource, JiraSource
from .base import Source
from .github import GithubIssues
from .jira import Jira


def make_source(cfg: GithubSource | JiraSource) -> Source:
    if isinstance(cfg, GithubSource):
        return GithubIssues(cfg, os.environ.get(cfg.token_env, ""))
    return Jira(cfg, os.environ.get(cfg.email_env, ""), os.environ.get(cfg.token_env, ""))
