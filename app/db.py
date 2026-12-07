"""SQLite: trabajos, operaciones, conflictos y caché de puntuaciones."""
import json
import os
import sqlite3
import threading

from .config import settings

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    queued_at REAL,
    started_at REAL,
    finished_at REAL,
    status TEXT NOT NULL,
    src_section TEXT, src_title TEXT,
    dst_section TEXT, dst_title TEXT,
    dst_root TEXT,
    items_json TEXT,
    errors_json TEXT,
    stats_json TEXT,
    total_bytes INTEGER DEFAULT 0,
    done_bytes INTEGER DEFAULT 0,
    current_file TEXT,
    speed REAL DEFAULT 0,
    cancel_requested INTEGER DEFAULT 0,
    message TEXT
);
CREATE TABLE IF NOT EXISTS conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    item_key TEXT,
    item_label TEXT,
    detail_json TEXT,
    decision TEXT
);
CREATE TABLE IF NOT EXISTS ops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item_key TEXT,
    item_label TEXT,
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    final_dst TEXT,
    size INTEGER DEFAULT 0,
    same_device INTEGER DEFAULT 0,
    conflict_id INTEGER,
    dup_conflict_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT
);
CREATE INDEX IF NOT EXISTS ix_ops_job ON ops(job_id, seq);
CREATE INDEX IF NOT EXISTS ix_conf_job ON conflicts(job_id);
CREATE TABLE IF NOT EXISTS ratings_cache (
    key TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
"""


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        os.makedirs(settings.data_dir, exist_ok=True)
        c = sqlite3.connect(os.path.join(settings.data_dir, "plexmover.db"), timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        _local.conn = c
    return c


def init() -> None:
    c = conn()
    c.executescript(SCHEMA)
    c.commit()


def purge() -> None:
    """Borra trabajos terminados hace más de JOBS_KEEP_DAYS días y planes que nunca se llegaron a empezar (7 días)."""
    import time
    now = time.time()
    c = conn()
    old = [r[0] for r in c.execute(
        "SELECT id FROM jobs WHERE (status IN ('done','done_with_errors','cancelled','failed') AND finished_at < ?) "
        "OR (status IN ('blocked','needs_decision','ready') AND created_at < ?)",
        (now - settings.jobs_keep_days * 86400, now - 7 * 86400))]
    for jid in old:
        c.execute("DELETE FROM ops WHERE job_id=?", (jid,))
        c.execute("DELETE FROM conflicts WHERE job_id=?", (jid,))
        c.execute("DELETE FROM jobs WHERE id=?", (jid,))
    c.commit()


def row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in list(d):
        if k.endswith("_json"):
            d[k[:-5]] = json.loads(d.pop(k) or "null")
    return d
