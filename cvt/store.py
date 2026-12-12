"""SQLite store for scouted jobs (data/scout.db). One connection guarded by a lock; WAL for safe reads."""
import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY,
  key TEXT UNIQUE,              -- canonical id, e.g. linkedin:4012345678
  source TEXT, url TEXT, title TEXT, company TEXT, location TEXT, work_mode TEXT,
  posted_days REAL,             -- age in days when first seen
  posted_label TEXT, applicants INTEGER, easy_apply INTEGER,
  text TEXT, text_hash TEXT, tc_key TEXT, dup_of INTEGER,
  state TEXT,                   -- needs_page|queued|processing|filtered|duplicate|low_fit|shortlisted|tailored|skipped|error
  reason TEXT, stage INTEGER DEFAULT 0,
  fit INTEGER, verdict TEXT, priority REAL, screen TEXT, engine TEXT, profile_version TEXT,
  run_id TEXT, folder TEXT, error TEXT, attempts INTEGER DEFAULT 0, force INTEGER DEFAULT 0,
  via TEXT, first_seen TEXT, seen_at REAL, updated TEXT
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
CREATE INDEX IF NOT EXISTS jobs_tc ON jobs(tc_key);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, job_id INTEGER, type TEXT, at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""
COLS = None


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.cols = {r["name"] for r in self.db.execute("PRAGMA table_info(jobs)")}

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        r = self.q(sql, args)
        return r[0] if r else None

    def x(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount

    # ---- jobs
    def get(self, jid):
        return self.one("SELECT * FROM jobs WHERE id=?", (jid,))

    def by_key(self, key):
        return self.one("SELECT * FROM jobs WHERE key=?", (key,))

    def insert(self, **f):
        f = {k: v for k, v in f.items() if k in self.cols}
        f.setdefault("first_seen", now()); f.setdefault("updated", now()); f.setdefault("seen_at", time.time())
        keys = ",".join(f)
        return self.x(f"INSERT INTO jobs({keys}) VALUES({','.join('?' * len(f))})", tuple(f.values()))

    def update(self, jid, **f):
        f = {k: v for k, v in f.items() if k in self.cols and k != "id"}
        if not f:
            return
        f["updated"] = now()
        self.x(f"UPDATE jobs SET {','.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), jid))

    def claim(self, states=("queued",)):
        """Atomically take the next job to work on."""
        with self.lock:
            r = self.db.execute(f"SELECT id FROM jobs WHERE state IN ({','.join('?' * len(states))}) "
                                "ORDER BY force DESC, id LIMIT 1", states).fetchone()
            if not r:
                return None
            self.db.execute("UPDATE jobs SET state='processing', updated=? WHERE id=?", (now(), r["id"]))
            return self.get(r["id"])

    def event(self, jid, type_, note=""):
        self.x("INSERT INTO events(job_id,type,at,note) VALUES(?,?,?,?)", (jid, type_, now(), note))

    def counts(self) -> dict:
        return {r["state"]: r["n"] for r in self.q("SELECT state, COUNT(*) n FROM jobs GROUP BY state")}

    # ---- small key/value (adapter health, last scan ...)
    def kv_get(self, k, default=None):
        r = self.one("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r["v"]) if r else default

    def kv_set(self, k, v):
        self.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))
