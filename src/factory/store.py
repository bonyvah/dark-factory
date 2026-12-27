"""SQLite state: tickets, runs, events. One lock, short transactions."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .domain import RunState, Ticket, TicketState

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
  id TEXT PRIMARY KEY, source TEXT, key TEXT, title TEXT, body TEXT, url TEXT, target TEXT,
  labels TEXT, comments TEXT, meta TEXT, state TEXT, attempts INTEGER DEFAULT 0,
  pr_url TEXT, created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT, state TEXT, started REAL, finished REAL,
  branch TEXT, pr_url TEXT, cost_usd REAL DEFAULT 0, summary TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts REAL, kind TEXT, message TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
"""


def ticket_from_row(r: dict[str, Any]) -> Ticket:
    return Ticket(
        source=r["source"], key=r["key"], title=r["title"], body=r["body"], url=r["url"],
        target=r["target"], labels=json.loads(r["labels"]), comments=json.loads(r["comments"]),
        meta=json.loads(r["meta"]),
    )


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    def _q(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _x(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.db.execute(sql, args)

    # tickets
    def upsert_ticket(self, t: Ticket) -> str:
        """Returns 'new', 'requeued', 'updated'."""
        with self.lock:
            cur = self.get_ticket(t.id)
            now = time.time()
            if cur is None:
                self._x(
                    "INSERT INTO tickets(id,source,key,title,body,url,target,labels,comments,meta,state,created,updated)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (t.id, t.source, t.key, t.title, t.body, t.url, t.target, json.dumps(t.labels),
                     json.dumps(t.comments), json.dumps(t.meta), TicketState.QUEUED, now, now),
                )
                return "new"
            state = cur["state"]
            requeue = state == TicketState.NEEDS_INFO and len(t.comments) > len(json.loads(cur["comments"]))
            self._x(
                "UPDATE tickets SET title=?,body=?,labels=?,comments=?,meta=?,updated=?,state=? WHERE id=?",
                (t.title, t.body, json.dumps(t.labels), json.dumps(t.comments), json.dumps(t.meta), now,
                 TicketState.QUEUED if requeue else state, t.id),
            )
            return "requeued" if requeue else "updated"

    def get_ticket(self, tid: str) -> dict[str, Any] | None:
        rows = self._q("SELECT * FROM tickets WHERE id=?", (tid,))
        return rows[0] if rows else None

    def list_tickets(self) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM tickets ORDER BY updated DESC")

    def set_ticket_state(self, tid: str, state: TicketState, pr_url: str | None = None) -> None:
        self._x(
            "UPDATE tickets SET state=?, pr_url=COALESCE(?, pr_url), updated=? WHERE id=?",
            (state, pr_url, time.time(), tid),
        )

    def claim_next(self) -> dict[str, Any] | None:
        with self.lock:
            rows = self._q("SELECT * FROM tickets WHERE state=? ORDER BY created LIMIT 1", (TicketState.QUEUED,))
            if not rows:
                return None
            self._x("UPDATE tickets SET state=?, attempts=attempts+1, updated=? WHERE id=?",
                    (TicketState.RUNNING, time.time(), rows[0]["id"]))
            return rows[0]

    # runs
    def create_run(self, ticket_id: str) -> int:
        return self._x("INSERT INTO runs(ticket_id,state,started) VALUES(?,?,?)",
                       (ticket_id, RunState.RUNNING, time.time())).lastrowid

    def update_run(self, run_id: int, **fields: Any) -> None:
        cols = ",".join(f"{k}=?" for k in fields)
        self._x(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))

    def finish_run(self, run_id: int, state: RunState, **fields: Any) -> None:
        self.update_run(run_id, state=state, finished=time.time(), **fields)

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        rows = self._q("SELECT * FROM runs WHERE id=?", (run_id,))
        return rows[0] if rows else None

    def list_runs(self, ticket_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if ticket_id:
            return self._q("SELECT * FROM runs WHERE ticket_id=? ORDER BY id DESC LIMIT ?", (ticket_id, limit))
        return self._q("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))

    def add_cost(self, run_id: int, usd: float | None) -> None:
        if usd:
            self._x("UPDATE runs SET cost_usd=cost_usd+? WHERE id=?", (usd, run_id))

    # events
    def add_event(self, run_id: int, kind: str, message: str, data: dict | None = None) -> None:
        self._x("INSERT INTO events(run_id,ts,kind,message,data) VALUES(?,?,?,?,?)",
                (run_id, time.time(), kind, message[:4000], json.dumps(data or {})))

    def events(self, run_id: int, after: int = 0) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id", (run_id, after))

    def recover(self) -> int:
        """After a crash: running runs become failed, their tickets go back to the queue."""
        with self.lock:
            stuck = self._q("SELECT id, ticket_id FROM runs WHERE state=?", (RunState.RUNNING,))
            for r in stuck:
                self.finish_run(r["id"], RunState.FAILED, error="interrupted by restart")
                self.set_ticket_state(r["ticket_id"], TicketState.QUEUED)
            return len(stuck)
