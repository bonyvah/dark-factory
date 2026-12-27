"""Dashboard: queue, runs, live event log, retry/skip/cancel."""

from __future__ import annotations

import json
import os
import secrets
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from ..domain import TicketState
from ..worker import Factory

HERE = Path(__file__).parent
basic = HTTPBasic(auto_error=False)


def create_app(factory: Factory) -> FastAPI:
    app = FastAPI(title="dark-factory")
    tpl = Jinja2Templates(directory=str(HERE / "templates"))
    tpl.env.filters["ts"] = lambda v: datetime.fromtimestamp(v).strftime("%m-%d %H:%M:%S") if v else ""
    password = os.environ.get(factory.cfg.web.password_env or "", "")

    def auth(c: HTTPBasicCredentials | None = Depends(basic)) -> None:
        if not password:
            return
        if c is None or not secrets.compare_digest(c.password.encode(), password.encode()):
            raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})

    dep = [Depends(auth)]
    s = factory.store

    @app.get("/", response_class=HTMLResponse, dependencies=dep)
    def index(request: Request):
        tickets = s.list_tickets()
        counts: dict[str, int] = {}
        for t in tickets:
            counts[t["state"]] = counts.get(t["state"], 0) + 1
        spent = sum(r["cost_usd"] or 0 for r in s.list_runs(limit=1000))
        return tpl.TemplateResponse(request, "index.html", {
            "tickets": tickets, "runs": s.list_runs(limit=30), "counts": counts, "spent": spent,
            "poll_error": factory.last_poll_error, "active": list(factory.tasks)})

    @app.get("/runs/{run_id}", response_class=HTMLResponse, dependencies=dep)
    def run_page(request: Request, run_id: int):
        run = s.get_run(run_id)
        if not run:
            raise HTTPException(404)
        return tpl.TemplateResponse(request, "run.html", {
            "run": run, "ticket": s.get_ticket(run["ticket_id"]), "events": s.events(run_id),
            "live": run_id in factory.tasks})

    @app.get("/api/runs/{run_id}/events", dependencies=dep)
    def events(run_id: int, after: int = 0):
        return JSONResponse({"events": s.events(run_id, after), "live": run_id in factory.tasks})

    @app.get("/api/tickets", dependencies=dep)
    def tickets():
        return [{**t, "labels": json.loads(t["labels"])} for t in s.list_tickets()]

    @app.post("/tickets/retry", dependencies=dep)
    async def retry(request: Request):
        tid = (await request.form())["id"]
        if not s.get_ticket(str(tid)):
            raise HTTPException(404)
        factory.retry(str(tid))
        return RedirectResponse("/", 303)

    @app.post("/tickets/skip", dependencies=dep)
    async def skip(request: Request):
        s.set_ticket_state(str((await request.form())["id"]), TicketState.SKIPPED)
        return RedirectResponse("/", 303)

    @app.post("/runs/{run_id}/cancel", dependencies=dep)
    def cancel(run_id: int):
        factory.cancel(run_id)
        return RedirectResponse(f"/runs/{run_id}", 303)

    @app.post("/poll", dependencies=dep)
    async def poll():
        await factory.poll_once()
        return RedirectResponse("/", 303)

    return app
