# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Nathan Gentil
"""Storage, shared by the server and the phone app."""
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, cmd TEXT NOT NULL, tags TEXT DEFAULT '',
    created REAL NOT NULL, deadline REAL NOT NULL,
    timeout_s INTEGER NOT NULL, est_cpu_s INTEGER NOT NULL,
    tier TEXT NOT NULL, price REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',          -- queued|leased|done|failed|cancelled
    worker TEXT, lease_until REAL,
    attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3,
    started REAL, finished REAL, runtime_s REAL, net_bytes INTEGER,
    exit_code INTEGER, stdout TEXT, stderr TEXT, error TEXT,
    late INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, deadline);
CREATE TABLE IF NOT EXISTS workers (
    id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
    created REAL NOT NULL, last_seen REAL, info TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1
);
"""


class DB:
    """SQLite in WAL mode behind one lock. Plenty for hundreds of sticks;
    swap for Postgres when it isn't."""

    def __init__(self, path: str):
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def x(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).rowcount

    def tx(self, fn):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                out = fn(self.conn)
                self.conn.execute("COMMIT")
                return out
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
