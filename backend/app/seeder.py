from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path

from .clock import to_iso, utc_now
from .config import settings
from .db import db_session, init_db, log_activity, set_setting
from .models import PlaybookStep, SampleReply

_SAMPLE_HEADER_RE = re.compile(r"^(\d+)\.\s+\*\*(.+?)\*\*\s*$")
_INV_RE = re.compile(r"INV-\d+", re.IGNORECASE)


def load_playbook(path: Path | None = None) -> list[PlaybookStep]:
    target = path if path is not None else settings.playbook_json_path
    data = json.loads(target.read_text(encoding="utf-8"))
    steps = [PlaybookStep.model_validate(item) for item in data.get("steps", [])]
    steps.sort(key=lambda s: s.step)
    return steps


def load_sample_replies(path: Path | None = None) -> list[SampleReply]:
    target = path if path is not None else settings.sample_replies_path
    lines = target.read_text(encoding="utf-8").splitlines()

    replies: list[SampleReply] = []
    current_id: int | None = None
    current_customer = ""
    current_invs: list[str] = []
    body_lines: list[str] = []

    def _flush() -> None:
        nonlocal current_id, current_customer, current_invs, body_lines
        if current_id is not None and body_lines:
            replies.append(
                SampleReply(
                    id=current_id,
                    customer=current_customer,
                    invoice_nos=current_invs,
                    body="\n".join(body_lines).strip(),
                )
            )
        current_id = None
        current_customer = ""
        current_invs = []
        body_lines = []

    for line in lines:
        header_match = _SAMPLE_HEADER_RE.match(line.strip())
        if header_match:
            _flush()
            current_id = int(header_match.group(1))
            header_text = header_match.group(2).strip()
            current_invs = [m.upper() for m in _INV_RE.findall(header_text)]
            current_customer = header_text.split(",")[0].strip()
            continue

        stripped = line.strip()
        if current_id is not None and stripped.startswith(">"):
            body_lines.append(stripped[1:].strip())

    _flush()
    return replies


def seed_default_settings(conn: sqlite3.Connection) -> None:
    defaults = {
        "seconds_per_day": str(settings.seconds_per_day),
        "silence_grace_days": str(settings.silence_grace_days),
        "poll_interval_seconds": str(settings.poll_interval_seconds),
        "agent_running": "false",
        "send_real_emails": "true" if settings.send_real_emails else "false",
    }
    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )


def seed_invoices_from_csv(
    conn: sqlite3.Connection, csv_path: Path | None = None
) -> int:
    target = csv_path if csv_path is not None else settings.invoices_csv_path
    now_iso = to_iso(utc_now())
    inserted = 0

    with target.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO invoices
                    (customer, contact_name, contact_email, invoice_no,
                     invoice_date, due_date, amount_inr, status, current_step, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?)
                """,
                (
                    row["customer"].strip(),
                    row["contact_name"].strip(),
                    row["contact_email"].strip(),
                    row["invoice_no"].strip(),
                    row["invoice_date"].strip(),
                    row["due_date"].strip(),
                    int(float(row["amount_inr"].strip())),
                    now_iso,
                ),
            )
            inserted += cur.rowcount

    return inserted


def seed_if_empty(db_path: Path | None = None) -> int:
    init_db(db_path)
    with db_session(db_path) as conn:
        seed_default_settings(conn)
        count = conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
        if count == 0:
            inserted = seed_invoices_from_csv(conn)
            log_activity(
                conn,
                invoice_id=None,
                invoice_no=None,
                actor="system",
                event_type="seeded",
                summary=f"Loaded {inserted} overdue invoices from invoices.csv.",
                reason="Initial database setup.",
            )
            return inserted
    return 0


def reset_demo_data(db_path: Path | None = None) -> int:
    init_db(db_path)
    with db_session(db_path) as conn:
        conn.execute("DELETE FROM activities")
        conn.execute("DELETE FROM emails")
        conn.execute("DELETE FROM invoices")
        inserted = seed_invoices_from_csv(conn)
        set_setting(conn, "agent_running", False)
        set_setting(conn, "seconds_per_day", settings.seconds_per_day)
        set_setting(conn, "silence_grace_days", settings.silence_grace_days)
        set_setting(conn, "poll_interval_seconds", settings.poll_interval_seconds)
        log_activity(
            conn,
            invoice_id=None,
            invoice_no=None,
            actor="system",
            event_type="reset",
            summary=f"Reset workspace and reloaded {inserted} invoices from invoices.csv.",
            reason="Demo data reset requested.",
        )
        return inserted
