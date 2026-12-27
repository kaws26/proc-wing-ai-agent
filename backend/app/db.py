from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .clock import to_iso, utc_now
from .config import settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer TEXT NOT NULL,
    contact_name TEXT NOT NULL,
    contact_email TEXT NOT NULL,
    invoice_no TEXT NOT NULL UNIQUE,
    invoice_date TEXT NOT NULL,
    due_date TEXT NOT NULL,
    amount_inr INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    current_step INTEGER NOT NULL DEFAULT 0,
    chasing_started_at TEXT,
    last_sent_at TEXT,
    next_send_at TEXT,
    promised_date TEXT,
    promised_amount REAL,
    payment_reference TEXT,
    dispute_reason TEXT,
    attention_reason TEXT,
    last_reply_summary TEXT,
    last_reply_raw TEXT,
    resolution_note TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_invoices_status ON invoices(status);
CREATE INDEX IF NOT EXISTS idx_invoices_contact_email ON invoices(contact_email);
CREATE INDEX IF NOT EXISTS idx_invoices_next_send_at ON invoices(next_send_at);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER REFERENCES invoices(id) ON DELETE CASCADE,
    direction TEXT NOT NULL CHECK(direction IN ('outbound', 'inbound')),
    message_id TEXT UNIQUE,
    in_reply_to TEXT,
    from_email TEXT NOT NULL,
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_emails_invoice_id ON emails(invoice_id);
CREATE INDEX IF NOT EXISTS idx_emails_message_id ON emails(message_id);

CREATE TABLE IF NOT EXISTS mailbox_state (
    email_id INTEGER PRIMARY KEY REFERENCES emails(id) ON DELETE CASCADE,
    is_read INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS mailbox_profile_state (
    profile_key TEXT NOT NULL,
    email_id INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
    is_read INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_key, email_id)
);

CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    invoice_no TEXT,
    actor TEXT NOT NULL CHECK(actor IN ('agent', 'human', 'system')),
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    reason TEXT NOT NULL,
    details_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_activities_invoice_no ON activities(invoice_no);
CREATE INDEX IF NOT EXISTS idx_activities_created_at ON activities(created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _resolve_db_path(db_path: Path | None = None) -> Path:
    return db_path if db_path is not None else settings.db_path


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = _resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)


def get_settings_map(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {row["key"]: row["value"] for row in rows}


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    if isinstance(value, bool):
        stored = "true" if value else "false"
    else:
        stored = str(value)
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, stored),
    )


def get_runtime_config(conn: sqlite3.Connection) -> dict[str, Any]:
    raw = get_settings_map(conn)

    def _as_int(key: str, fallback: int) -> int:
        try:
            return int(raw.get(key, fallback))
        except (TypeError, ValueError):
            return fallback

    def _as_bool(key: str, fallback: bool) -> bool:
        if key not in raw:
            return fallback
        return raw[key].strip().lower() in {"1", "true", "yes", "on"}

    email_mode = raw.get("email_mode")
    if email_mode not in {"real", "dummy"}:
        email_mode = "real" if _as_bool("send_real_emails", settings.send_real_emails) else "dummy"

    return {
        "seconds_per_day": max(1, _as_int("seconds_per_day", settings.seconds_per_day)),
        "silence_grace_days": max(
            0, _as_int("silence_grace_days", settings.silence_grace_days)
        ),
        "poll_interval_seconds": max(
            1, _as_int("poll_interval_seconds", settings.poll_interval_seconds)
        ),
        "agent_running": _as_bool("agent_running", False),
        "email_mode": email_mode,
        "send_real_emails": email_mode == "real",
    }


def log_activity(
    conn: sqlite3.Connection,
    *,
    invoice_id: int | None,
    invoice_no: str | None,
    actor: str,
    event_type: str,
    summary: str,
    reason: str,
    details: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> int:
    ts = created_at or to_iso(utc_now())
    details_json = json.dumps(details) if details is not None else None
    cur = conn.execute(
        """
        INSERT INTO activities
            (invoice_id, invoice_no, actor, event_type, summary, reason, details_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (invoice_id, invoice_no, actor, event_type, summary, reason, details_json, ts),
    )
    return int(cur.lastrowid)


def insert_email(
    conn: sqlite3.Connection,
    *,
    invoice_id: int | None,
    direction: str,
    message_id: str | None,
    in_reply_to: str | None,
    from_email: str,
    to_email: str,
    subject: str,
    body: str,
    created_at: str | None = None,
) -> int | None:
    ts = created_at or to_iso(utc_now())
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO emails
            (invoice_id, direction, message_id, in_reply_to, from_email, to_email, subject, body, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            invoice_id,
            direction,
            message_id,
            in_reply_to,
            from_email,
            to_email,
            subject,
            body,
            ts,
        ),
    )
    if cur.rowcount == 0:
        return None
    return int(cur.lastrowid)


def get_invoice_by_no(conn: sqlite3.Connection, invoice_no: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM invoices WHERE UPPER(invoice_no) = UPPER(?)",
        (invoice_no.strip(),),
    ).fetchone()


def get_invoice_by_id(conn: sqlite3.Connection, invoice_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
