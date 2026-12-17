"""SQLite storage for chats, memories, tasks and the audit log."""

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, title TEXT, created TEXT, updated TEXT, state TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS memories(id INTEGER PRIMARY KEY, fact TEXT UNIQUE, created TEXT);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, title TEXT, due_date TEXT, priority TEXT, done INTEGER DEFAULT 0, created TEXT);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, at TEXT, session_id TEXT, tool TEXT, args TEXT, decision TEXT, ok INTEGER,
  ms INTEGER, summary TEXT);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        if path != ":memory:":
            Path(path).chmod(0o600)

    def q(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def run(self, sql: str, *args) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, args)

    # chats
    def create_session(self, title: str) -> str:
        sid = uuid.uuid4().hex[:12]
        self.run("INSERT INTO sessions VALUES(?,?,?,?,'{}')", sid, title[:80], now(), now())
        return sid

    def sessions(self) -> list[dict]:
        return self.q("SELECT id, title, updated FROM sessions ORDER BY updated DESC LIMIT 100")

    def session_state(self, sid: str) -> dict | None:
        rows = self.q("SELECT state FROM sessions WHERE id=?", sid)
        return json.loads(rows[0]["state"]) if rows else None

    def save_state(self, sid: str, state: dict) -> None:
        self.run("UPDATE sessions SET state=?, updated=? WHERE id=?", json.dumps(state), now(), sid)

    def messages(self, sid: str) -> list[dict]:
        return [json.loads(r["body"]) for r in
                self.q("SELECT body FROM messages WHERE session_id=? ORDER BY id", sid)]

    def add_message(self, sid: str, msg: dict) -> None:
        self.run("INSERT INTO messages(session_id, body) VALUES(?,?)", sid, json.dumps(msg, ensure_ascii=False))

    def delete_session(self, sid: str) -> None:
        self.run("DELETE FROM sessions WHERE id=?", sid)

    # audit
    def log_call(self, sid, tool, args, decision, ok, ms, summary) -> None:
        self.run("INSERT INTO audit(at,session_id,tool,args,decision,ok,ms,summary) VALUES(?,?,?,?,?,?,?,?)",
                 now(), sid, tool, json.dumps(args, ensure_ascii=False, default=str)[:4000], decision, int(ok), ms,
                 summary[:500])
