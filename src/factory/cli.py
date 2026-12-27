from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

import typer

from . import config as config_mod
from .store import Store
from .worker import Factory

app = typer.Typer(no_args_is_help=True, help="dark-factory: tickets in, pull requests out.")
CFG = typer.Option("factory.yaml", "--config", "-c", envvar="FACTORY_CONFIG", help="Path to factory.yaml")


def _build(path: str) -> Factory:
    cfg = config_mod.load(path)
    return Factory(cfg, Store(cfg.data_dir / "factory.db"))


@app.command()
def run(config: str = CFG, no_web: bool = typer.Option(False, help="Headless: skip the dashboard")):
    """Poll sources, work tickets, serve the dashboard. This is the daemon."""
    import uvicorn

    from .web.app import create_app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    f = _build(config)

    async def main() -> None:
        tasks = [f.serve()]
        if not no_web:
            w = f.cfg.web
            server = uvicorn.Server(uvicorn.Config(create_app(f), host=w.host, port=w.port, log_level="warning"))
            tasks.append(server.serve())
        await asyncio.gather(*tasks)

    asyncio.run(main())


@app.command()
def once(config: str = CFG):
    """Poll once, work every queued ticket, exit."""
    logging.basicConfig(level=logging.INFO)
    f = _build(config)

    async def main() -> None:
        f.store.recover()
        print(f"{await f.poll_once()} new tickets")
        await f.drain()

    asyncio.run(main())


@app.command()
def tickets(config: str = CFG):
    """List known tickets and their state."""
    for t in _build(config).store.list_tickets():
        print(f"{t['state']:<10} {t['id']:<28} {t['title'][:60]} {t['pr_url'] or ''}")


@app.command()
def retry(ticket_id: str, config: str = CFG):
    """Put a ticket back in the queue."""
    _build(config).store.set_ticket_state(ticket_id, "queued")  # type: ignore[arg-type]


@app.command()
def doctor(config: str = CFG):
    """Check the host can actually run jobs."""
    import os

    cfg = config_mod.load(config)
    bad = 0

    def check(label: str, ok: bool, hint: str = "") -> None:
        nonlocal bad
        print(f"{'ok  ' if ok else 'FAIL'} {label}{'' if ok else '  -> ' + hint}")
        bad += not ok

    check("git", bool(shutil.which("git")), "install git")
    if cfg.sandbox.mode == "docker":
        check("docker", bool(shutil.which("docker")), "install docker")
        import subprocess

        img = subprocess.run(["docker", "image", "inspect", cfg.sandbox.image], capture_output=True)
        check(f"sandbox image {cfg.sandbox.image}", img.returncode == 0, "make sandbox-image")
    for name, t in cfg.targets.items():
        check(f"target {name}: ${t.token_env}", bool(os.environ.get(t.token_env)), f"export {t.token_env}")
    for s in cfg.sources:
        if s.type == "jira":
            check(f"source {s.name}: ${s.email_env}/${s.token_env}",
                  bool(os.environ.get(s.email_env) and os.environ.get(s.token_env)), "export both")
    for name, p in cfg.providers.items():
        if p.type == "openai" and p.api_key_env:
            check(f"provider {name}: ${p.api_key_env}", bool(os.environ.get(p.api_key_env)), f"export {p.api_key_env}")
        if p.type == "claude-cli":
            check(f"provider {name}: CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY or mount",
                  bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY") or p.mounts),
                  "run `claude setup-token` and export CLAUDE_CODE_OAUTH_TOKEN")
    raise typer.Exit(1 if bad else 0)


@app.command()
def init(path: str = "factory.yaml"):
    """Write a starter config."""
    src = Path(__file__).parent / "factory.example.yaml"
    if Path(path).exists():
        raise typer.BadParameter(f"{path} exists")
    shutil.copy(src, path)
    print(f"wrote {path}")
