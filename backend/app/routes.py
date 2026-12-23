from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from datetime import date
from typing import Any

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
from .models import HumanAction, NEEDS_ATTENTION_STATUSES
from .seeder import load_playbook, load_sample_replies, reset_demo_data
from .state_machine import ALLOWED_HUMAN_ACTIONS, apply_human_action, start_chasing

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


class SettingsPatchRequest(BaseModel):
    seconds_per_day: int | None = Field(default=None, ge=1, le=86400)
    silence_grace_days: int | None = Field(default=None, ge=0, le=30)
    poll_interval_seconds: int | None = Field(default=None, ge=1, le=3600)
    agent_running: bool | None = None
    send_real_emails: bool | None = None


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

        if not updates:
            return _row_to_invoice_dict(row)

        now_iso = to_iso(utc_now())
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
