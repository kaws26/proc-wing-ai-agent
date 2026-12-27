from __future__ import annotations

import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .clock import is_promise_expired, local_today, to_iso, utc_now
from .config import Settings, settings as default_settings
from .db import db_session, get_runtime_config, log_activity
from .email_service import (
    fetch_unread_imap_replies,
    mark_imap_messages_seen,
    send_playbook_email,
)
from .executor import process_inbound_reply
from .seeder import load_playbook
from .state_machine import mark_promise_expired, mark_silence, record_step_sent

_tick_lock = threading.Lock()


def run_tick(
    *,
    db_path: Path | None = None,
    cfg: Settings = default_settings,
    poll_imap: bool = True,
    now: datetime | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Poll replies, send due emails, flag silence, and expire promises."""
    if not _tick_lock.acquire(blocking=False):
        return {
            "skipped": True,
            "reason": "Another tick is already in progress.",
            "ran_at": to_iso(now or utc_now()),
            "emails_sent": 0,
            "silence_escalated": 0,
            "promises_expired": 0,
            "replies_processed": 0,
            "errors": [],
        }

    ts = now or utc_now()
    now_iso = to_iso(ts)
    ref_today = today if today is not None else local_today()
    playbook_steps = load_playbook(cfg.playbook_json_path)
    total_steps = len(playbook_steps)
    step_by_no = {s.step: s for s in playbook_steps}

    emails_sent = 0
    silence_escalated = 0
    promises_expired = 0
    replies_processed = 0
    errors: list[str] = []

    try:
        # Process replies before selecting due emails so a promise or payment reply
        # received in this cycle can stop the playbook from sending another step.
        if poll_imap and cfg.is_imap_configured:
            try:
                with db_session(db_path) as conn:
                    unread = fetch_unread_imap_replies(conn, cfg=cfg)
                seen_uids: list[bytes] = []
                for inbound in unread:
                    try:
                        with db_session(db_path) as conn:
                            res = process_inbound_reply(
                                conn, inbound, cfg=cfg, today=ref_today, now=ts
                            )
                        if inbound.imap_uid is not None:
                            seen_uids.append(inbound.imap_uid)
                        if not res.skipped_duplicate:
                            replies_processed += 1
                    except Exception as exc:
                        # Leave message UNSEEN so transient Groq/429 errors retry next tick
                        errors.append(
                            f"Reply processing failed for {inbound.message_id}: {exc}"
                        )
                        with db_session(db_path) as conn:
                            log_activity(
                                conn,
                                invoice_id=None,
                                invoice_no=None,
                                actor="system",
                                event_type="error",
                                summary=f"Failed to process reply from {inbound.from_email}.",
                                reason=f"{exc} (left unread in IMAP for retry)",
                                created_at=now_iso,
                            )
                if seen_uids:
                    mark_imap_messages_seen(seen_uids, cfg=cfg)
            except Exception as exc:
                errors.append(f"IMAP poll failed: {exc}")

        with db_session(db_path) as conn:
            runtime = get_runtime_config(conn)
            due_ids = [
                r["id"]
                for r in conn.execute(
                    """
                    SELECT id FROM invoices
                    WHERE status = 'chasing'
                      AND current_step < ?
                      AND next_send_at IS NOT NULL
                      AND next_send_at <= ?
                    ORDER BY next_send_at ASC, id ASC
                    """,
                    (total_steps, now_iso),
                ).fetchall()
            ]
            silence_ids = [
                r["id"]
                for r in conn.execute(
                    """
                    SELECT id FROM invoices
                    WHERE status = 'chasing'
                      AND current_step >= ?
                      AND next_send_at IS NOT NULL
                      AND next_send_at <= ?
                    ORDER BY next_send_at ASC, id ASC
                    """,
                    (total_steps, now_iso),
                ).fetchall()
            ]
            promised_rows = conn.execute(
                """
                SELECT id, promised_date FROM invoices
                WHERE status = 'promised'
                  AND promised_date IS NOT NULL
                """
            ).fetchall()

        # 1. Send due playbook emails (one transaction per invoice)
        for inv_id in due_ids:
            try:
                with db_session(db_path) as conn:
                    inv = conn.execute(
                        "SELECT * FROM invoices WHERE id = ?", (inv_id,)
                    ).fetchone()
                    if inv is None or inv["status"] != "chasing":
                        continue
                    next_step = step_by_no.get(inv["current_step"] + 1)
                    if next_step is None:
                        continue
                    out = send_playbook_email(
                        conn,
                        inv,
                        next_step,
                        send_real=runtime["send_real_emails"],
                        cfg=cfg,
                    )
                    record_step_sent(
                        conn,
                        inv,
                        next_step,
                        playbook_steps,
                        seconds_per_day=runtime["seconds_per_day"],
                        silence_grace_days=runtime["silence_grace_days"],
                        recipient=out.recipient,
                        subject=out.subject,
                        dry_run=out.dry_run,
                        now=ts,
                    )
                    emails_sent += 1
            except Exception as exc:
                err_msg = f"Send failed for invoice id={inv_id}: {exc}"
                errors.append(err_msg)
                with db_session(db_path) as conn:
                    inv = conn.execute(
                        "SELECT id, invoice_no FROM invoices WHERE id = ?", (inv_id,)
                    ).fetchone()
                    log_activity(
                        conn,
                        invoice_id=inv["id"] if inv else None,
                        invoice_no=inv["invoice_no"] if inv else None,
                        actor="system",
                        event_type="error",
                        summary=f"Failed to send follow-up for {inv['invoice_no'] if inv else inv_id}.",
                        reason=str(exc),
                        created_at=now_iso,
                    )

        # 2. Flag silence after playbook exhaustion + grace period
        for inv_id in silence_ids:
            try:
                with db_session(db_path) as conn:
                    inv = conn.execute(
                        "SELECT * FROM invoices WHERE id = ?", (inv_id,)
                    ).fetchone()
                    if inv is None or inv["status"] != "chasing":
                        continue
                    mark_silence(conn, inv, total_steps=total_steps, now=ts)
                    silence_escalated += 1
            except Exception as exc:
                err_msg = f"Silence check failed for invoice id={inv_id}: {exc}"
                errors.append(err_msg)
                with db_session(db_path) as conn:
                    inv = conn.execute(
                        "SELECT id, invoice_no FROM invoices WHERE id = ?", (inv_id,)
                    ).fetchone()
                    log_activity(
                        conn,
                        invoice_id=inv["id"] if inv else None,
                        invoice_no=inv["invoice_no"] if inv else None,
                        actor="system",
                        event_type="error",
                        summary=f"Failed to flag silence for {inv['invoice_no'] if inv else inv_id}.",
                        reason=str(exc),
                        created_at=now_iso,
                    )

        # 3. Flag expired promised dates
        for row in promised_rows:
            if not is_promise_expired(row["promised_date"], today=ref_today):
                continue
            try:
                with db_session(db_path) as conn:
                    inv = conn.execute(
                        "SELECT * FROM invoices WHERE id = ?", (row["id"],)
                    ).fetchone()
                    if inv is None or inv["status"] != "promised":
                        continue
                    mark_promise_expired(conn, inv, today=ref_today, now=ts)
                    promises_expired += 1
            except Exception as exc:
                err_msg = f"Promise expiry failed for invoice id={row['id']}: {exc}"
                errors.append(err_msg)
                with db_session(db_path) as conn:
                    inv = conn.execute(
                        "SELECT id, invoice_no FROM invoices WHERE id = ?", (row["id"],)
                    ).fetchone()
                    log_activity(
                        conn,
                        invoice_id=inv["id"] if inv else None,
                        invoice_no=inv["invoice_no"] if inv else None,
                        actor="system",
                        event_type="error",
                        summary=f"Failed to expire promise for {inv['invoice_no'] if inv else row['id']}.",
                        reason=str(exc),
                        created_at=now_iso,
                    )

        # 4. Poll IMAP for unread replies (only marks \Seen after successful processing)
        if poll_imap and runtime["email_mode"] == "real" and cfg.is_imap_configured:
            try:
                with db_session(db_path) as conn:
                    unread = fetch_unread_imap_replies(conn, cfg=cfg)
                seen_uids: list[bytes] = []
                for inbound in unread:
                    try:
                        with db_session(db_path) as conn:
                            res = process_inbound_reply(
                                conn, inbound, cfg=cfg, today=ref_today, now=ts
                            )
                        if inbound.imap_uid is not None:
                            seen_uids.append(inbound.imap_uid)
                        if not res.skipped_duplicate:
                            replies_processed += 1
                    except Exception as exc:
                        # Leave message UNSEEN so transient Groq/429 errors retry next tick
                        errors.append(
                            f"Reply processing failed for {inbound.message_id}: {exc}"
                        )
                        with db_session(db_path) as conn:
                            log_activity(
                                conn,
                                invoice_id=None,
                                invoice_no=None,
                                actor="system",
                                event_type="error",
                                summary=f"Failed to process reply from {inbound.from_email}.",
                                reason=f"{exc} (left unread in IMAP for retry)",
                                created_at=now_iso,
                            )
                if seen_uids:
                    mark_imap_messages_seen(seen_uids, cfg=cfg)
            except Exception as exc:
                errors.append(f"IMAP poll failed: {exc}")

        return {
            "skipped": False,
            "ran_at": now_iso,
            "emails_sent": emails_sent,
            "silence_escalated": silence_escalated,
            "promises_expired": promises_expired,
            "replies_processed": replies_processed,
            "errors": errors,
        }
    finally:
        _tick_lock.release()
