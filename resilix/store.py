"""Persistence: incidents in SQLite (schema migrations via PRAGMA user_version) and an append-only,
hash-chained audit log (JSON lines; each entry carries the SHA-256 of the previous one)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

MIGRATIONS = [
    # v1
    """CREATE TABLE IF NOT EXISTS incidents (
         id TEXT PRIMARY KEY, opened_at REAL NOT NULL, status TEXT NOT NULL, doc TEXT NOT NULL);
       CREATE INDEX IF NOT EXISTS ix_incidents_opened ON incidents(opened_at);""",
    # v2
    """CREATE TABLE IF NOT EXISTS action_log (
         ts REAL NOT NULL, incident TEXT, service TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL);
       CREATE INDEX IF NOT EXISTS ix_action_log_ts ON action_log(ts);""",
]


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.migrate()

    def migrate(self) -> int:
        with self.lock:
            v = self.db.execute("PRAGMA user_version").fetchone()[0]
            for i, sql in enumerate(MIGRATIONS[v:], start=v + 1):
                self.db.executescript(sql)
                self.db.execute(f"PRAGMA user_version = {i}")
            self.db.commit()
            return self.db.execute("PRAGMA user_version").fetchone()[0]

    def schema_version(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def save(self, inc: dict):
        with self.lock:
            self.db.execute(
                "INSERT INTO incidents(id, opened_at, status, doc) VALUES (?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, doc=excluded.doc",
                (inc["id"], inc["opened_at"], inc["status"], json.dumps(inc, default=str)),
            )
            self.db.commit()

    def get(self, iid: str) -> dict | None:
        r = self.db.execute("SELECT doc FROM incidents WHERE id=?", (iid,)).fetchone()
        return json.loads(r[0]) if r else None

    def list(self, limit: int = 50, status: str | None = None) -> list[dict]:
        q, a = "SELECT doc FROM incidents", []
        if status:
            q, a = q + " WHERE status=?", [status]
        rows = self.db.execute(q + " ORDER BY opened_at DESC LIMIT ?", (*a, limit)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def counts(self) -> dict:
        return dict(self.db.execute("SELECT status, COUNT(*) FROM incidents GROUP BY status").fetchall())

    def log_action(self, incident: str | None, service: str, action: str, outcome: str):
        with self.lock:
            self.db.execute(
                "INSERT INTO action_log VALUES (?,?,?,?,?)", (time.time(), incident, service, action, outcome)
            )
            self.db.commit()

    def actions_since(self, ts: float) -> int:
        return self.db.execute("SELECT COUNT(*) FROM action_log WHERE ts>=?", (ts,)).fetchone()[0]


class Audit:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.prev, self.seq = "0" * 64, 0
        if path.exists():
            lines = [x for x in path.read_text().splitlines() if x.strip()]
            if lines:
                last = json.loads(lines[-1])
                self.prev, self.seq = last["hash"], last["seq"]

    @staticmethod
    def _hash(prev: str, body: dict) -> str:
        return hashlib.sha256((prev + json.dumps(body, sort_keys=True, default=str)).encode()).hexdigest()

    def write(self, event: str, actor: str = "resilix", **data) -> dict:
        with self.lock:
            self.seq += 1
            body = {"seq": self.seq, "ts": round(time.time(), 3), "event": event, "actor": actor, "data": data}
            entry = {**body, "prev": self.prev, "hash": self._hash(self.prev, body)}
            with self.path.open("a") as f:
                f.write(json.dumps(entry, default=str) + "\n")
            self.prev = entry["hash"]
            return entry

    def tail(self, limit: int = 100) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text().splitlines()[-limit:]
        return [json.loads(x) for x in lines if x.strip()]

    def verify(self) -> dict:
        prev, n = "0" * 64, 0
        if not self.path.exists():
            return {"ok": True, "entries": 0}
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            e = json.loads(line)
            body = {k: e[k] for k in ("seq", "ts", "event", "actor", "data")}
            if e["prev"] != prev or e["hash"] != self._hash(prev, body):
                return {"ok": False, "entries": n, "broken_at_seq": e.get("seq")}
            prev, n = e["hash"], n + 1
        return {"ok": True, "entries": n, "head": prev}
