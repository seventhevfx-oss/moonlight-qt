"""SQLite storage: users, workstations, assignments, pairings and the audit log."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    email        TEXT PRIMARY KEY,
    name         TEXT NOT NULL DEFAULT '',
    is_admin     INTEGER NOT NULL DEFAULT 0,
    disabled     INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    last_login   REAL
);

CREATE TABLE IF NOT EXISTS workstations (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL UNIQUE,
    api_url          TEXT NOT NULL,          -- Sunshine web UI, e.g. https://10.0.0.21:47990
    stream_address   TEXT NOT NULL,          -- what artists type into the client, e.g. 10.0.0.21
    api_username     TEXT NOT NULL,
    api_password_enc TEXT NOT NULL,          -- encrypted with SecretBox
    cert_pem         TEXT NOT NULL DEFAULT '',  -- Sunshine's certificate, pinned for TLS
    -- Dual monitor: IP of the workstation's second Sunshine (monitor 2), '' = single monitor.
    -- Same web port, admin login and certificate as screen 1 (set up by Setup-DualMonitor.ps1).
    screen2_address  TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '',
    created_at       REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS assignments (
    email          TEXT NOT NULL REFERENCES users(email) ON DELETE CASCADE,
    workstation_id INTEGER NOT NULL REFERENCES workstations(id) ON DELETE CASCADE,
    assigned_by    TEXT NOT NULL,
    created_at     REAL NOT NULL,
    PRIMARY KEY (email, workstation_id)
);

CREATE TABLE IF NOT EXISTS pairings (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    email          TEXT NOT NULL,
    workstation_id INTEGER NOT NULL REFERENCES workstations(id) ON DELETE CASCADE,
    client_uuid    TEXT NOT NULL,
    client_name    TEXT NOT NULL,
    device_label   TEXT NOT NULL,
    created_at     REAL NOT NULL,
    -- 1 when access was removed but the host could not be reached to unpair; retried later
    revoke_pending INTEGER NOT NULL DEFAULT 0,
    -- Daily check-in: the device may connect until this time (0 = shift not started)
    access_until   REAL NOT NULL DEFAULT 0,
    -- What the broker last set on the host (1 = enabled), and the last error doing so
    host_enabled   INTEGER NOT NULL DEFAULT 1,
    sync_error     TEXT NOT NULL DEFAULT '',
    -- Dual monitor: the same device's id on the workstation's screen-2 Sunshine ('' = not paired there)
    screen2_uuid   TEXT NOT NULL DEFAULT '',
    UNIQUE (workstation_id, client_uuid)
);

CREATE TABLE IF NOT EXISTS audit (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    target  TEXT NOT NULL DEFAULT '',
    detail  TEXT NOT NULL DEFAULT '',
    ip      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Adds columns introduced after build 0.1 to existing databases."""
        added = {
            "pairings": (
                ("access_until", "REAL NOT NULL DEFAULT 0"),
                ("host_enabled", "INTEGER NOT NULL DEFAULT 1"),
                ("sync_error", "TEXT NOT NULL DEFAULT ''"),
                ("screen2_uuid", "TEXT NOT NULL DEFAULT ''"),
            ),
            "workstations": (
                ("screen2_address", "TEXT NOT NULL DEFAULT ''"),
            ),
        }
        for table, wanted in added.items():
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, ddl in wanted:
                if name not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- generic helpers -------------------------------------------------

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(sql, params).fetchone()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            return cur.lastrowid or cur.rowcount

    # ---- audit ------------------------------------------------------------

    def audit(self, actor: str, action: str, target: str = "", detail: str = "", ip: str = "") -> None:
        self.execute(
            "INSERT INTO audit (ts, actor, action, target, detail, ip) VALUES (?, ?, ?, ?, ?, ?)",
            (time.time(), actor, action, target, detail, ip),
        )

    # ---- users ------------------------------------------------------------

    def upsert_user_on_login(self, email: str, name: str, is_admin: bool) -> sqlite3.Row:
        now = time.time()
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO users (email, name, is_admin, created_at, last_login)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(email) DO UPDATE SET name = excluded.name,
                       is_admin = excluded.is_admin, last_login = excluded.last_login""",
                (email, name, int(is_admin), now, now),
            )
            return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

    def ensure_user(self, email: str) -> None:
        """Creates a placeholder so an admin can assign a workstation before first sign-in."""
        self.execute(
            "INSERT OR IGNORE INTO users (email, name, created_at) VALUES (?, '', ?)",
            (email, time.time()),
        )
