"""事件 sqlite 存储：(kind, session_id, dedupe_key) 主键幂等（FR-D1）。"""
import json
import sqlite3
from pathlib import Path
from typing import List, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    kind TEXT NOT NULL,
    session_id TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    ts TEXT,
    payload TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (project, kind, session_id, dedupe_key)
)
"""


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(_SCHEMA)
        if "project" not in {r[1] for r in conn.execute("PRAGMA table_info(events)")}:
            conn.execute("ALTER TABLE events RENAME TO events_legacy")
            conn.execute(_SCHEMA)
            conn.execute("INSERT INTO events(kind,session_id,dedupe_key,ts,payload) "
                         "SELECT kind,session_id,dedupe_key,ts,payload FROM events_legacy")
            conn.execute("DROP TABLE events_legacy")
    conn.commit()
    return conn


def insert_events(conn: sqlite3.Connection, events: List[dict], *, project: str = "") -> int:
    rows = [(e["kind"], e["session_id"], e["dedupe_key"], e.get("ts"),
             json.dumps(e.get("payload", {}), ensure_ascii=False), project) for e in events]
    cur = conn.executemany(
        "INSERT OR IGNORE INTO events (kind, session_id, dedupe_key, ts, payload, project) "
        "VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    return cur.rowcount


def load_events(conn: sqlite3.Connection, kinds: Optional[List[str]] = None,
                session_id: Optional[str] = None) -> List[dict]:
    sql, params = "SELECT kind, session_id, dedupe_key, ts, payload FROM events", []
    conds = []
    if kinds:
        conds.append(f"kind IN ({','.join('?' * len(kinds))})")
        params.extend(kinds)
    if session_id:
        conds.append("session_id = ?")
        params.append(session_id)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY kind, session_id, dedupe_key"
    out = []
    for kind, sid, key, ts, payload in conn.execute(sql, params):
        out.append({"kind": kind, "session_id": sid, "dedupe_key": key,
                    "ts": ts, "payload": json.loads(payload)})
    return out
