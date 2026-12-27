from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from groq import RateLimitError
from pydantic import BaseModel, Field

from .agent import run_tick
from .clock import to_iso, utc_now
from .config import settings
from .db import (
    db_session,
    get_invoice_by_no,
    get_runtime_config,
    log_activity,
    set_setting,
)
from .email_service import InboundEmail
from .executor import process_inbound_reply
from .models import (
    HumanAction,
    InvoiceStatus,
    NEEDS_ATTENTION_STATUSES,
)
from .seeder import load_playbook, load_sample_replies, reset_demo_data
from .state_machine import (
    ALLOWED_HUMAN_ACTIONS,
    apply_human_action,
    set_manual_status,
    start_chasing,
)

router = APIRouter(prefix="/api")


class StartChasingRequest(BaseModel):
    invoice_nos: list[str] = Field(default_factory=list)
    auto_start_agent: bool = False


class HumanActionRequest(BaseModel):
    action: HumanAction
    note: str | None = None


class InvoicePatchRequest(BaseModel):
    contact_email: str | None = None
    promised_date: str | None = None
    status: InvoiceStatus | None = None


class SettingsPatchRequest(BaseModel):
    seconds_per_day: int | None = Field(default=None, ge=1, le=86400)
    silence_grace_days: int | None = Field(default=None, ge=0, le=30)
    poll_interval_seconds: int | None = Field(default=None, ge=1, le=3600)
    agent_running: bool | None = None
    send_real_emails: bool | None = None
    email_mode: Literal["real", "dummy"] | None = None


class MailSendRequest(BaseModel):
    to_email: str = Field(min_length=3, max_length=320)
    subject: str = Field(min_length=1, max_length=998)
    body: str = Field(min_length=1, max_length=20000)
    invoice_no: str | None = None
    reply_to_id: int | None = Field(default=None, ge=1)
    profile: str = "admin"


class SimulateReplyRequest(BaseModel):
    sample_id: int | None = None
    invoice_no: str | None = None
    from_email: str | None = None
    subject: str | None = None
    body: str | None = None
    use_thread_header: bool = True


def _row_to_invoice_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["needs_attention"] = data["status"] in NEEDS_ATTENTION_STATUSES
    data["allowed_actions"] = sorted(ALLOWED_HUMAN_ACTIONS.get(data["status"], set()))
    return data


def _row_to_activity_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    raw = data.pop("details_json", None)
    try:
        data["details"] = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        data["details"] = None
    return data


def _resolve_mail_profile(conn: sqlite3.Connection, profile: str) -> str:
    key = profile.strip()
    if key.lower() == "admin":
        return "admin"
    row = conn.execute(
        """
        SELECT LOWER(contact_email) AS email FROM invoices
        WHERE LOWER(contact_email) = LOWER(?)
        LIMIT 1
        """,
        (key,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Mail profile not found.")
    return row["email"]


def _mail_message_select(profile_key: str) -> tuple[str, list[Any]]:
    if profile_key == "admin":
        state_join = "LEFT JOIN mailbox_state ms ON ms.email_id = e.id"
        unread_direction = "inbound"
        state_params: list[Any] = []
    else:
        state_join = (
            "LEFT JOIN mailbox_profile_state ms "
            "ON ms.email_id = e.id AND ms.profile_key = ?"
        )
        unread_direction = "outbound"
        state_params = [profile_key]

    sql = f"""
        SELECT e.*, i.invoice_no, i.customer, i.status AS invoice_status,
               COALESCE(ms.is_read,
                   CASE WHEN e.direction = '{unread_direction}' THEN 0 ELSE 1 END
               ) AS is_read
        FROM emails e
        LEFT JOIN invoices i ON i.id = e.invoice_id
        {state_join}
    """
    return sql, state_params


def _mail_profile_filter(profile_key: str) -> tuple[str, list[Any]]:
    if profile_key == "admin":
        return "", []
    return (
        """
        (LOWER(e.from_email) = ?
         OR instr(',' || LOWER(REPLACE(e.to_email, ' ', '')) || ',', ',' || ? || ',') > 0
         OR LOWER(i.contact_email) = ?)
        """,
        [profile_key, profile_key, profile_key],
    )


def _mail_row_to_dict(row: sqlite3.Row, profile_key: str) -> dict[str, Any]:
    data = dict(row)
    inbox_direction = "inbound" if profile_key == "admin" else "outbound"
    data["mailbox_folder"] = "inbox" if data["direction"] == inbox_direction else "sent"
    return data


@router.get("/health")
def health() -> dict[str, Any]:
    db_ok = True
    invoice_count = 0
    try:
        with db_session() as conn:
            runtime = get_runtime_config(conn)
            invoice_count = conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
    except Exception:
        db_ok = False
        runtime = {
            "send_real_emails": settings.send_real_emails,
            "email_mode": "real" if settings.send_real_emails else "dummy",
            "seconds_per_day": settings.seconds_per_day,
            "poll_interval_seconds": settings.poll_interval_seconds,
            "silence_grace_days": settings.silence_grace_days,
            "agent_running": False,
        }

    return {
        "status": "ok" if db_ok else "degraded",
        "db_ok": db_ok,
        "db_configured": True,
        "groq_configured": settings.is_groq_configured,
        "groq_model": settings.groq_model,
        "smtp_configured": settings.is_smtp_configured,
        "imap_configured": settings.is_imap_configured,
        "email_mode": runtime["email_mode"],
        "send_real_emails": runtime["send_real_emails"],
        "test_email_override_set": bool(settings.test_email_override),
        "seconds_per_day": runtime["seconds_per_day"],
        "poll_interval_seconds": runtime["poll_interval_seconds"],
        "silence_grace_days": runtime["silence_grace_days"],
        "agent_running": runtime["agent_running"],
        "invoice_count": invoice_count,
        "files_present": {
            "invoices_csv": settings.invoices_csv_path.exists(),
            "playbook_json": settings.playbook_json_path.exists(),
            "sample_replies_md": settings.sample_replies_path.exists(),
        },
    }


@router.get("/summary")
def get_summary() -> dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT status, COUNT(*) AS cnt, COALESCE(SUM(amount_inr), 0) AS total_inr
            FROM invoices
            GROUP BY status
            """
        ).fetchall()
        runtime = get_runtime_config(conn)

    counts: dict[str, int] = {}
    amounts: dict[str, int] = {}
    total_invoices = 0
    total_inr = 0
    for r in rows:
        counts[r["status"]] = int(r["cnt"])
        amounts[r["status"]] = int(r["total_inr"])
        total_invoices += int(r["cnt"])
        total_inr += int(r["total_inr"])

    needs_attention_count = sum(counts.get(s, 0) for s in NEEDS_ATTENTION_STATUSES)
    needs_attention_inr = sum(amounts.get(s, 0) for s in NEEDS_ATTENTION_STATUSES)
    overdue_statuses = (
        "pending",
        "chasing",
        "waiting_confirmation",
        "disputed",
        "promise_expired",
        "no_reply",
    )
    overdue_count = sum(counts.get(s, 0) for s in overdue_statuses)
    overdue_inr = sum(amounts.get(s, 0) for s in overdue_statuses)
    promised_inr = amounts.get("promised", 0)
    paid_inr = amounts.get("paid", 0)

    return {
        "total_invoices": total_invoices,
        "total_inr": total_inr,
        "overdue_count": overdue_count,
        "overdue_inr": overdue_inr,
        "promised_inr": promised_inr,
        "paid_inr": paid_inr,
        "needs_attention_count": needs_attention_count,
        "needs_attention_inr": needs_attention_inr,
        "counts_by_status": counts,
        "amounts_by_status": amounts,
        "agent_running": runtime["agent_running"],
        "seconds_per_day": runtime["seconds_per_day"],
        "silence_grace_days": runtime["silence_grace_days"],
        "send_real_emails": runtime["send_real_emails"],
        "email_mode": runtime["email_mode"],
        "playbook_steps": len(load_playbook()),
    }


@router.get("/invoices")
def list_invoices(
    status: str | None = Query(default=None),
    needs_attention: bool | None = Query(default=None),
    search: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if status:
        clauses.append("status = ?")
        params.append(status.strip())
    if needs_attention is True:
        placeholders = ",".join("?" for _ in NEEDS_ATTENTION_STATUSES)
        clauses.append(f"status IN ({placeholders})")
        params.extend(NEEDS_ATTENTION_STATUSES)
    elif needs_attention is False:
        placeholders = ",".join("?" for _ in NEEDS_ATTENTION_STATUSES)
        clauses.append(f"status NOT IN ({placeholders})")
        params.extend(NEEDS_ATTENTION_STATUSES)

    if search and search.strip():
        like = f"%{search.strip()}%"
        clauses.append(
            "(customer LIKE ? OR contact_name LIKE ? OR contact_email LIKE ? OR invoice_no LIKE ?)"
        )
        params.extend([like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM invoices {where_sql} ORDER BY id ASC"

    with db_session() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_invoice_dict(r) for r in rows]


@router.get("/invoices/{invoice_no}")
def get_invoice_detail(invoice_no: str) -> dict[str, Any]:
    with db_session() as conn:
        row = get_invoice_by_no(conn, invoice_no)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Invoice {invoice_no} not found.")
        emails = conn.execute(
            "SELECT * FROM emails WHERE invoice_id = ? ORDER BY id ASC",
            (row["id"],),
        ).fetchall()
        activities = conn.execute(
            "SELECT * FROM activities WHERE invoice_id = ? ORDER BY id DESC",
            (row["id"],),
        ).fetchall()

    return {
        "invoice": _row_to_invoice_dict(row),
        "emails": [dict(e) for e in emails],
        "activities": [_row_to_activity_dict(a) for a in activities],
    }


@router.get("/mail/profiles")
def list_mail_profiles() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT customer, contact_email FROM invoices ORDER BY customer, contact_email"
        ).fetchall()

    customer_profiles: dict[str, set[str]] = {}
    for row in rows:
        email = row["contact_email"].strip().lower()
        customer_profiles.setdefault(email, set()).add(row["customer"])

    return [
        {
            "id": "admin",
            "label": "Accounts receivable",
            "email": settings.from_email or "accounts@procwing.local",
        },
        *[
            {
                "id": email,
                "label": ", ".join(sorted(customers)),
                "email": email,
            }
            for email, customers in sorted(customer_profiles.items())
        ],
    ]


@router.get("/mail/messages")
def list_mail_messages(
    folder: Literal["inbox", "sent", "all"] = Query(default="inbox"),
    profile: str = Query(default="admin"),
    search: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    with db_session() as conn:
        profile_key = _resolve_mail_profile(conn, profile)
        select_sql, state_params = _mail_message_select(profile_key)
        profile_sql, profile_params = _mail_profile_filter(profile_key)
        if profile_sql:
            clauses.append(profile_sql)
            params.extend(profile_params)

        inbox_direction = "inbound" if profile_key == "admin" else "outbound"
        sent_direction = "outbound" if profile_key == "admin" else "inbound"
        folder_direction = {"inbox": inbox_direction, "sent": sent_direction}.get(folder)
        if folder_direction:
            clauses.append("e.direction = ?")
            params.append(folder_direction)
        if search and search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(e.from_email LIKE ? OR e.to_email LIKE ? OR e.subject LIKE ? "
                "OR e.body LIKE ? OR i.invoice_no LIKE ? OR i.customer LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"{select_sql} {where_sql} ORDER BY e.id DESC LIMIT ?",
            [*state_params, *params, limit],
        ).fetchall()

        joins_sql = select_sql.split("FROM emails e", 1)[1]
        count_where_sql = f"WHERE {profile_sql}" if profile_sql else ""
        counts = conn.execute(
            f"""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN e.direction = ? THEN 1 ELSE 0 END) AS inbox_count,
                   SUM(CASE WHEN e.direction = ? THEN 1 ELSE 0 END) AS sent_count,
                   SUM(CASE WHEN e.direction = ?
                             AND COALESCE(ms.is_read,
                                 CASE WHEN e.direction = '{inbox_direction}' THEN 0 ELSE 1 END
                             ) = 0 THEN 1 ELSE 0 END) AS unread_count
            FROM emails e{joins_sql}
            {count_where_sql}
            """,
            [
                inbox_direction,
                sent_direction,
                inbox_direction,
                *state_params,
                *profile_params,
            ],
        ).fetchone()

    return {
        "items": [_mail_row_to_dict(row, profile_key) for row in rows],
        "total": int(counts["total"] or 0),
        "inbox_count": int(counts["inbox_count"] or 0),
        "sent_count": int(counts["sent_count"] or 0),
        "unread_count": int(counts["unread_count"] or 0),
    }


@router.get("/mail/messages/{email_id}")
def get_mail_message(
    email_id: int, profile: str = Query(default="admin")
) -> dict[str, Any]:
    with db_session() as conn:
        profile_key = _resolve_mail_profile(conn, profile)
        select_sql, state_params = _mail_message_select(profile_key)
        profile_sql, profile_params = _mail_profile_filter(profile_key)
        visibility_sql = f" AND {profile_sql}" if profile_sql else ""
        message = conn.execute(
            f"{select_sql} WHERE e.id = ?{visibility_sql}",
            [*state_params, email_id, *profile_params],
        ).fetchone()
        if message is None:
            raise HTTPException(status_code=404, detail="Email not found.")

        if message["invoice_id"] is not None:
            thread = conn.execute(
                f"{select_sql} WHERE e.invoice_id = ?{visibility_sql} ORDER BY e.id ASC",
                [*state_params, message["invoice_id"], *profile_params],
            ).fetchall()
        else:
            related_ids = {message["id"]}
            message_ids = {
                value
                for value in (message["message_id"], message["in_reply_to"])
                if value
            }
            searched_ids: set[str] = set()
            for _ in range(50):
                frontier = message_ids - searched_ids
                if not frontier:
                    break
                searched_ids.update(frontier)
                placeholders = ",".join("?" for _ in frontier)
                related = conn.execute(
                    f"""
                    SELECT e.id, e.message_id, e.in_reply_to FROM emails e
                    LEFT JOIN invoices i ON i.id = e.invoice_id
                    WHERE (e.message_id IN ({placeholders})
                       OR e.in_reply_to IN ({placeholders})){visibility_sql}
                    """,
                    [*frontier, *frontier, *profile_params],
                ).fetchall()
                before = len(related_ids)
                for item in related:
                    related_ids.add(item["id"])
                    if item["message_id"]:
                        message_ids.add(item["message_id"])
                    if item["in_reply_to"]:
                        message_ids.add(item["in_reply_to"])
                if len(related_ids) == before and not (message_ids - searched_ids):
                    break
            ids = sorted(related_ids)
            placeholders = ",".join("?" for _ in ids)
            thread = conn.execute(
                f"{select_sql} WHERE e.id IN ({placeholders}){visibility_sql} ORDER BY e.id ASC",
                [*state_params, *ids, *profile_params],
            ).fetchall()

    return {
        "message": _mail_row_to_dict(message, profile_key),
        "thread": [_mail_row_to_dict(row, profile_key) for row in thread],
    }


@router.post("/mail/messages/{email_id}/read")
def mark_mail_message_read(
    email_id: int, profile: str = Query(default="admin")
) -> dict[str, Any]:
    with db_session() as conn:
        profile_key = _resolve_mail_profile(conn, profile)
        profile_sql, profile_params = _mail_profile_filter(profile_key)
        visibility_sql = f" AND {profile_sql}" if profile_sql else ""
        exists = conn.execute(
            f"""
            SELECT e.id FROM emails e
            LEFT JOIN invoices i ON i.id = e.invoice_id
            WHERE e.id = ?{visibility_sql}
            """,
            [email_id, *profile_params],
        ).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="Email not found.")
        if profile_key == "admin":
            conn.execute(
                """
                INSERT INTO mailbox_state (email_id, is_read) VALUES (?, 1)
                ON CONFLICT(email_id) DO UPDATE SET is_read = 1
                """,
                (email_id,),
            )
        else:
            conn.execute(
                """
                INSERT INTO mailbox_profile_state (profile_key, email_id, is_read)
                VALUES (?, ?, 1)
                ON CONFLICT(profile_key, email_id) DO UPDATE SET is_read = 1
                """,
                (profile_key, email_id),
            )
    return {"email_id": email_id, "profile": profile_key, "is_read": True}


@router.post("/mail/messages")
def send_mail_message(body: MailSendRequest) -> dict[str, Any]:
    recipient = body.to_email.strip()
    subject = body.subject.strip()
    message_body = body.body.strip()
    if not recipient or "@" not in recipient or any(ch.isspace() for ch in recipient):
        raise HTTPException(status_code=400, detail="Enter a valid recipient email address.")
    if not subject or not message_body:
        raise HTTPException(status_code=400, detail="Subject and message body are required.")

    with db_session() as conn:
        profile_key = _resolve_mail_profile(conn, body.profile)
        is_customer = profile_key != "admin"
        invoice = get_invoice_by_no(conn, body.invoice_no) if body.invoice_no else None
        if body.invoice_no and invoice is None:
            raise HTTPException(status_code=404, detail=f"Invoice {body.invoice_no} not found.")
        if is_customer and invoice is not None and invoice["contact_email"].lower() != profile_key:
            raise HTTPException(status_code=400, detail="Invoice does not belong to this customer profile.")

        parent = None
        if body.reply_to_id is not None:
            parent = conn.execute(
                "SELECT * FROM emails WHERE id = ?",
                (body.reply_to_id,),
            ).fetchone()
            if parent is None:
                raise HTTPException(status_code=404, detail="Reply target email not found.")
            if is_customer:
                profile_sql, profile_params = _mail_profile_filter(profile_key)
                visible_parent = conn.execute(
                    f"""
                    SELECT e.id FROM emails e
                    LEFT JOIN invoices i ON i.id = e.invoice_id
                    WHERE e.id = ? AND {profile_sql}
                    """,
                    [parent["id"], *profile_params],
                ).fetchone()
                if visible_parent is None:
                    raise HTTPException(status_code=404, detail="Reply target email not found.")
            if parent["invoice_id"] is not None:
                if invoice is not None and invoice["id"] != parent["invoice_id"]:
                    raise HTTPException(status_code=400, detail="Reply target belongs to another invoice.")
                invoice = conn.execute(
                    "SELECT * FROM invoices WHERE id = ?",
                    (parent["invoice_id"],),
                ).fetchone()

        if is_customer:
            if invoice is None and parent is not None and parent["invoice_id"] is not None:
                invoice = conn.execute(
                    "SELECT * FROM invoices WHERE id = ?",
                    (parent["invoice_id"],),
                ).fetchone()
            if invoice is not None and invoice["contact_email"].lower() != profile_key:
                raise HTTPException(status_code=400, detail="Invoice does not belong to this customer profile.")

            references = [parent["message_id"]] if parent and parent["message_id"] else []
            if not references and invoice is not None:
                latest_outbound = conn.execute(
                    """
                    SELECT message_id FROM emails
                    WHERE invoice_id = ? AND direction = 'outbound'
                      AND message_id IS NOT NULL
                    ORDER BY id DESC LIMIT 1
                    """,
                    (invoice["id"],),
                ).fetchone()
                if latest_outbound:
                    references.append(latest_outbound["message_id"])
            message_id = f"<local-{uuid.uuid4().hex}@procwing.local>"
            inbound = InboundEmail(
                message_id=message_id,
                in_reply_to=references[-1] if references else "",
                references=references,
                from_email=profile_key,
                to_emails=[recipient],
                subject=subject,
                body=message_body,
                raw_body=message_body,
                date_header=to_iso(utc_now()),
            )
            try:
                result = process_inbound_reply(conn, inbound)
            except RateLimitError as exc:
                raise HTTPException(
                    status_code=429,
                    detail=f"AI rate limit reached; try again shortly. ({exc})",
                ) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc

            select_sql, state_params = _mail_message_select(profile_key)
            saved_message = conn.execute(
                f"{select_sql} WHERE e.message_id = ?",
                [*state_params, message_id],
            ).fetchone()
            return {
                "message": (
                    _mail_row_to_dict(saved_message, profile_key)
                    if saved_message is not None
                    else None
                ),
                "delivery": "local",
                "match_source": result.match_source,
                "matched_invoice_nos": result.matched_invoice_nos,
                "unmatched": result.unmatched,
                "classification": (
                    result.classification.model_dump()
                    if result.classification
                    else None
                ),
                "outcomes": result.outcomes,
            }

        if parent is not None and parent["invoice_id"] is not None:
            parent_invoice = conn.execute(
                "SELECT * FROM invoices WHERE id = ?",
                (parent["invoice_id"],),
            ).fetchone()
            if parent_invoice is not None:
                invoice = parent_invoice

        sender = settings.from_email or "accounts@procwing.local"
        message_id = f"<local-{uuid.uuid4().hex}@procwing.local>"
        inserted_id = conn.execute(
            """
            INSERT INTO emails
                (invoice_id, direction, message_id, in_reply_to, from_email,
                 to_email, subject, body, created_at)
            VALUES (?, 'outbound', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                invoice["id"] if invoice is not None else None,
                message_id,
                parent["message_id"] if parent is not None else None,
                sender,
                recipient,
                subject,
                message_body,
                to_iso(utc_now()),
            ),
        ).lastrowid
        if invoice is not None:
            log_activity(
                conn,
                invoice_id=invoice["id"],
                invoice_no=invoice["invoice_no"],
                actor="human",
                event_type="email_sent",
                summary=f"Sent local email to {recipient} about {invoice['invoice_no']}.",
                reason="Sent from the built-in local mailbox; no external email service was used.",
                details={"subject": subject, "to": recipient, "local_only": True},
            )
        select_sql, state_params = _mail_message_select(profile_key)
        saved_message = conn.execute(
            f"{select_sql} WHERE e.id = ?",
            [*state_params, inserted_id],
        ).fetchone()

    return {
        "message": _mail_row_to_dict(saved_message, profile_key),
        "delivery": "local",
        "outcomes": [],
    }


@router.patch("/invoices/{invoice_no}")
def patch_invoice(invoice_no: str, body: InvoicePatchRequest) -> dict[str, Any]:
    with db_session() as conn:
        row = get_invoice_by_no(conn, invoice_no)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Invoice {invoice_no} not found.")

        updates: list[str] = []
        params: list[Any] = []
        changes: dict[str, Any] = {}

        if body.contact_email is not None:
            new_email = body.contact_email.strip()
            if not new_email or "@" not in new_email:
                raise HTTPException(status_code=400, detail="Invalid contact email.")
            updates.append("contact_email = ?")
            params.append(new_email)
            changes["contact_email"] = {"from": row["contact_email"], "to": new_email}

        if body.promised_date is not None:
            new_date = body.promised_date.strip() or None
            if new_date is not None:
                try:
                    date.fromisoformat(new_date)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=400, detail="promised_date must be YYYY-MM-DD."
                    ) from exc
            updates.append("promised_date = ?")
            params.append(new_date)
            changes["promised_date"] = {"from": row["promised_date"], "to": new_date}

        status_changed = body.status is not None and body.status != row["status"]
        if not updates and not status_changed:
            return _row_to_invoice_dict(row)

        now = utc_now()
        now_iso = to_iso(now)
        if updates:
            updates.append("updated_at = ?")
            params.append(now_iso)
            params.append(row["id"])
            conn.execute(
                f"UPDATE invoices SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            log_activity(
                conn,
                invoice_id=row["id"],
                invoice_no=row["invoice_no"],
                actor="human",
                event_type="invoice_updated",
                summary=f"Updated {', '.join(changes.keys())} on {row['invoice_no']}.",
                reason="Manual edit from workspace.",
                details=changes,
                created_at=now_iso,
            )
        if status_changed:
            set_manual_status(conn, row, body.status, now=now)
        fresh = get_invoice_by_no(conn, invoice_no)
        return _row_to_invoice_dict(fresh)


@router.post("/invoices/start-chasing")
def start_chasing_endpoint(body: StartChasingRequest) -> dict[str, Any]:
    started: list[str] = []
    skipped: list[dict[str, str]] = []

    with db_session() as conn:
        if body.invoice_nos:
            targets = []
            for inv_no in body.invoice_nos:
                row = get_invoice_by_no(conn, inv_no)
                if row is None:
                    skipped.append({"invoice_no": inv_no, "reason": "not found"})
                else:
                    targets.append(row)
        else:
            targets = conn.execute(
                "SELECT * FROM invoices WHERE status = 'pending' ORDER BY id ASC"
            ).fetchall()

        for row in targets:
            try:
                start_chasing(conn, row)
                started.append(row["invoice_no"])
            except ValueError as exc:
                skipped.append({"invoice_no": row["invoice_no"], "reason": str(exc)})

        if body.auto_start_agent and started:
            set_setting(conn, "agent_running", True)

    return {"started": started, "started_count": len(started), "skipped": skipped}


@router.post("/invoices/{invoice_no}/action")
def invoice_action_endpoint(
    invoice_no: str, body: HumanActionRequest
) -> dict[str, Any]:
    total_steps = len(load_playbook())
    with db_session() as conn:
        row = get_invoice_by_no(conn, invoice_no)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Invoice {invoice_no} not found.")
        try:
            new_status = apply_human_action(
                conn,
                row,
                body.action,
                note=body.note,
                total_steps=total_steps,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        fresh = get_invoice_by_no(conn, invoice_no)
    return {"invoice": _row_to_invoice_dict(fresh), "new_status": new_status}


@router.get("/activity")
def list_activity(
    actor: str | None = Query(default=None),
    event_type: str | None = Query(default=None),
    invoice_no: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []

    if actor:
        clauses.append("actor = ?")
        params.append(actor.strip())
    if event_type:
        clauses.append("event_type = ?")
        params.append(event_type.strip())
    if invoice_no:
        clauses.append("UPPER(invoice_no) LIKE UPPER(?)")
        params.append(f"%{invoice_no.strip()}%")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with db_session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM activities {where_sql}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM activities {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()

    return {
        "total": int(total),
        "items": [_row_to_activity_dict(r) for r in rows],
    }


@router.get("/settings")
def get_settings_endpoint() -> dict[str, Any]:
    with db_session() as conn:
        runtime = get_runtime_config(conn)
    return {
        **runtime,
        "smtp_configured": settings.is_smtp_configured,
        "imap_configured": settings.is_imap_configured,
        "groq_configured": settings.is_groq_configured,
        "groq_model": settings.groq_model,
        "test_email_override": settings.test_email_override,
    }


@router.patch("/settings")
def patch_settings_endpoint(body: SettingsPatchRequest) -> dict[str, Any]:
    updates = body.model_dump(exclude_none=True)
    if "email_mode" in updates:
        updates["send_real_emails"] = updates["email_mode"] == "real"
    elif "send_real_emails" in updates:
        updates["email_mode"] = "real" if updates["send_real_emails"] else "dummy"

    with db_session() as conn:
        for key, value in updates.items():
            set_setting(conn, key, value)
        if updates:
            log_activity(
                conn,
                invoice_id=None,
                invoice_no=None,
                actor="human",
                event_type="settings_updated",
                summary=f"Updated settings: {', '.join(f'{k}={v}' for k, v in updates.items())}.",
                reason="Changed from workspace controls.",
                details=updates,
            )
        runtime = get_runtime_config(conn)
    return {
        **runtime,
        "smtp_configured": settings.is_smtp_configured,
        "imap_configured": settings.is_imap_configured,
        "groq_configured": settings.is_groq_configured,
        "groq_model": settings.groq_model,
        "test_email_override": settings.test_email_override,
    }


@router.post("/agent/tick")
async def manual_tick_endpoint() -> dict[str, Any]:
    return await asyncio.to_thread(run_tick)


@router.post("/demo/reset")
def reset_demo_endpoint() -> dict[str, Any]:
    inserted = reset_demo_data()
    return {"reset": True, "invoice_count": inserted}


@router.get("/demo/sample-replies")
def list_sample_replies() -> list[dict[str, Any]]:
    samples = load_sample_replies()
    with db_session() as conn:
        inv_map = {
            r["invoice_no"]: {"contact_email": r["contact_email"], "status": r["status"]}
            for r in conn.execute(
                "SELECT invoice_no, contact_email, status FROM invoices"
            ).fetchall()
        }

    result: list[dict[str, Any]] = []
    for s in samples:
        primary = s.invoice_nos[0] if s.invoice_nos else ""
        meta = inv_map.get(primary, {})
        result.append(
            {
                **s.model_dump(),
                "contact_email": meta.get("contact_email", ""),
                "primary_status": meta.get("status", ""),
            }
        )
    return result


@router.post("/demo/simulate-reply")
async def simulate_reply_endpoint(body: SimulateReplyRequest) -> dict[str, Any]:
    sample_item = None
    if body.sample_id is not None:
        samples = load_sample_replies()
        sample_item = next((s for s in samples if s.id == body.sample_id), None)
        if sample_item is None:
            raise HTTPException(
                status_code=404, detail=f"Sample reply #{body.sample_id} not found."
            )

    reply_body = (
        body.body.strip()
        if body.body and body.body.strip()
        else (sample_item.body if sample_item else "")
    )
    if not reply_body:
        raise HTTPException(status_code=400, detail="Reply body is required.")

    target_inv_no = (
        body.invoice_no.strip().upper()
        if body.invoice_no and body.invoice_no.strip()
        else (sample_item.invoice_nos[0] if sample_item and sample_item.invoice_nos else None)
    )

    with db_session() as conn:
        in_reply_to = ""
        references: list[str] = []
        from_email = (body.from_email or "").strip().lower()
        subject = (body.subject or "").strip()

        if target_inv_no:
            inv_row = get_invoice_by_no(conn, target_inv_no)
            if inv_row is not None:
                if not from_email:
                    from_email = inv_row["contact_email"].lower()
                if not subject:
                    if sample_item and len(sample_item.invoice_nos) > 1:
                        subject = f"Re: Payment reminders ({', '.join(sample_item.invoice_nos)})"
                    else:
                        subject = f"Re: Payment reminder: [{target_inv_no}]"
                if body.use_thread_header:
                    last_out = conn.execute(
                        """
                        SELECT message_id FROM emails
                        WHERE invoice_id = ? AND direction = 'outbound' AND message_id IS NOT NULL
                        ORDER BY id DESC LIMIT 1
                        """,
                        (inv_row["id"],),
                    ).fetchone()
                    if last_out:
                        in_reply_to = last_out["message_id"]
                        references = [in_reply_to]

        if not from_email:
            raise HTTPException(
                status_code=400,
                detail="Provide either sample_id, a valid invoice_no, or from_email.",
            )
        if not subject:
            subject = "Re: Invoice follow-up"

        inbound = InboundEmail(
            message_id=f"<sim-{uuid.uuid4().hex}@simulator.local>",
            in_reply_to=in_reply_to,
            references=references,
            from_email=from_email,
            to_emails=[settings.from_email or "ar@followup.local"],
            subject=subject,
            body=reply_body,
            raw_body=reply_body,
            date_header=to_iso(utc_now()),
        )

    def _run() -> dict[str, Any]:
        with db_session() as conn:
            res = process_inbound_reply(conn, inbound)
        return {
            "message_id": res.message_id,
            "match_source": res.match_source,
            "matched_invoice_nos": res.matched_invoice_nos,
            "unmatched": res.unmatched,
            "classification": (
                res.classification.model_dump() if res.classification else None
            ),
            "outcomes": res.outcomes,
        }

    try:
        return await asyncio.to_thread(_run)
    except RateLimitError as exc:
        raise HTTPException(
            status_code=429, detail=f"Groq rate limit reached; try again shortly. ({exc})"
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
