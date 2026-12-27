from __future__ import annotations

import sqlite3
from datetime import date, datetime

from .clock import add_playbook_days, format_inr, to_iso, utc_now
from .db import log_activity
from .models import (
    ATTENTION_REASON_MAP,
    ClassificationResult,
    HumanAction,
    InvoiceStatus,
    PlaybookStep,
    TERMINAL_STATUSES,
)

ALLOWED_HUMAN_ACTIONS: dict[str, set[str]] = {
    "waiting_confirmation": {"confirm_paid", "not_received"},
    "disputed": {"resolve_dispute", "close"},
    "promise_expired": {"resume_chasing", "close"},
    "no_reply": {"resume_chasing", "close"},
}


def set_manual_status(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    status: InvoiceStatus,
    *,
    now: datetime | None = None,
) -> None:
    """Set an invoice status manually and record the change in its activity history."""
    previous_status = invoice["status"]
    if previous_status == status:
        return

    ts = now or utc_now()
    now_iso = to_iso(ts)
    if status == "chasing":
        conn.execute(
            """
            UPDATE invoices
            SET status = ?,
                current_step = 0,
                chasing_started_at = ?,
                next_send_at = ?,
                attention_reason = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (status, now_iso, now_iso, now_iso, invoice["id"]),
        )
    else:
        conn.execute(
            """
            UPDATE invoices
            SET status = ?,
                next_send_at = NULL,
                attention_reason = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (status, ATTENTION_REASON_MAP.get(status), now_iso, invoice["id"]),
        )

    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor="human",
        event_type="status_changed",
        summary=f"Manually changed {invoice['invoice_no']} from {previous_status} to {status}.",
        reason="Status changed manually from the invoice page.",
        details={"from": previous_status, "to": status, "manual": True},
        created_at=now_iso,
    )


def start_chasing(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    *,
    now: datetime | None = None,
    actor: str = "human",
    reason: str | None = None,
) -> None:
    if invoice["status"] != "pending":
        raise ValueError(
            f"Cannot start chasing {invoice['invoice_no']} from status '{invoice['status']}'."
        )

    ts = now or utc_now()
    now_iso = to_iso(ts)
    prev_status = invoice["status"]

    conn.execute(
        """
        UPDATE invoices
        SET status = 'chasing',
            current_step = 0,
            chasing_started_at = ?,
            next_send_at = ?,
            attention_reason = NULL,
            updated_at = ?
        WHERE id = ?
        """,
        (now_iso, now_iso, now_iso, invoice["id"]),
    )
    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor=actor,
        event_type="status_changed",
        summary=f"Started chasing {invoice['invoice_no']} ({invoice['customer']}).",
        reason=reason or "Chasing initiated; step 1 (Reminder) scheduled immediately.",
        details={"from": prev_status, "to": "chasing"},
        created_at=now_iso,
    )


def record_step_sent(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    step: PlaybookStep,
    playbook_steps: list[PlaybookStep],
    *,
    seconds_per_day: int,
    silence_grace_days: int,
    recipient: str,
    subject: str,
    dry_run: bool = False,
    now: datetime | None = None,
) -> str | None:
    """Advance playbook step after sending an email and return next_send_at ISO."""
    ts = now or utc_now()
    now_iso = to_iso(ts)

    next_step = next((s for s in playbook_steps if s.step > step.step), None)
    if next_step is not None:
        delay_days = max(0, next_step.day - step.day)
        next_send_at = to_iso(add_playbook_days(ts, delay_days, seconds_per_day))
        schedule_note = f"Next step ({next_step.name}) scheduled after {delay_days} simulated day(s)."
    else:
        next_send_at = to_iso(
            add_playbook_days(ts, silence_grace_days, seconds_per_day)
        )
        schedule_note = (
            f"Final playbook step sent; will flag as no reply after "
            f"{silence_grace_days} simulated day(s) of silence."
        )

    conn.execute(
        """
        UPDATE invoices
        SET current_step = ?,
            last_sent_at = ?,
            next_send_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (step.step, now_iso, next_send_at, now_iso, invoice["id"]),
    )

    mode_prefix = "[Dry run] " if dry_run else ""
    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor="agent",
        event_type="email_sent",
        summary=f"{mode_prefix}Sent step {step.step} ({step.name}) to {recipient}.",
        reason=f"Playbook step {step.step} (day {step.day}) was due. {schedule_note}",
        details={
            "step": step.step,
            "step_name": step.name,
            "subject": subject,
            "to": recipient,
            "next_send_at": next_send_at,
            "dry_run": dry_run,
        },
        created_at=now_iso,
    )
    return next_send_at


def mark_silence(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    *,
    total_steps: int = 3,
    now: datetime | None = None,
) -> None:
    if invoice["status"] != "chasing":
        raise ValueError(
            f"Cannot mark silence on {invoice['invoice_no']} with status '{invoice['status']}'."
        )

    ts = now or utc_now()
    now_iso = to_iso(ts)
    prev_status = invoice["status"]

    conn.execute(
        """
        UPDATE invoices
        SET status = 'no_reply',
            attention_reason = 'no_reply',
            next_send_at = NULL,
            updated_at = ?
        WHERE id = ?
        """,
        (now_iso, invoice["id"]),
    )
    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor="agent",
        event_type="status_changed",
        summary=f"Escalated {invoice['invoice_no']} to Needs Attention (no reply).",
        reason=(
            f"Completed all {total_steps} playbook follow-up steps and grace period "
            f"with no qualifying reply from {invoice['customer']}."
        ),
        details={"from": prev_status, "to": "no_reply"},
        created_at=now_iso,
    )


def mark_promise_expired(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    *,
    today: date | None = None,
    now: datetime | None = None,
) -> None:
    if invoice["status"] != "promised":
        raise ValueError(
            f"Cannot expire promise on {invoice['invoice_no']} with status '{invoice['status']}'."
        )

    ts = now or utc_now()
    now_iso = to_iso(ts)
    prev_status = invoice["status"]
    promised_date = invoice["promised_date"] or "unknown date"
    today_str = today.isoformat() if today else "today"

    conn.execute(
        """
        UPDATE invoices
        SET status = 'promise_expired',
            attention_reason = 'promise_date_passed',
            next_send_at = NULL,
            updated_at = ?
        WHERE id = ?
        """,
        (now_iso, invoice["id"]),
    )
    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor="agent",
        event_type="status_changed",
        summary=f"Escalated {invoice['invoice_no']} to Needs Attention (promise date passed).",
        reason=f"Promised payment date ({promised_date}) passed as of {today_str} without confirmed payment.",
        details={
            "from": prev_status,
            "to": "promise_expired",
            "promised_date": promised_date,
        },
        created_at=now_iso,
    )


def apply_classification(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    result: ClassificationResult,
    raw_reply: str,
    *,
    now: datetime | None = None,
) -> str:
    """Apply a classified customer reply to one invoice and return the resulting status."""
    ts = now or utc_now()
    now_iso = to_iso(ts)
    prev_status = invoice["status"]

    details = {
        "intent": result.intent,
        "confidence": result.confidence,
        "promised_date": result.promised_date,
        "promised_amount": result.promised_amount,
        "dispute_reason": result.dispute_reason,
        "payment_reference": result.payment_reference,
    }

    if prev_status in TERMINAL_STATUSES:
        log_activity(
            conn,
            invoice_id=invoice["id"],
            invoice_no=invoice["invoice_no"],
            actor="agent",
            event_type="reply_read",
            summary=f"Received reply on already-{prev_status} invoice {invoice['invoice_no']}: {result.summary}",
            reason=f"Invoice is already '{prev_status}', so status was not changed automatically. LLM note: {result.reason}",
            details=details,
            created_at=now_iso,
        )
        return prev_status

    if result.intent == "other":
        conn.execute(
            """
            UPDATE invoices
            SET last_reply_summary = ?,
                last_reply_raw = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (result.summary, raw_reply, now_iso, invoice["id"]),
        )
        log_activity(
            conn,
            invoice_id=invoice["id"],
            invoice_no=invoice["invoice_no"],
            actor="agent",
            event_type="reply_read",
            summary=f"Logged reply on {invoice['invoice_no']}: {result.summary}",
            reason=f"Classified as 'other'; continuing playbook unchanged. {result.reason}",
            details=details,
            created_at=now_iso,
        )
        return prev_status

    if result.intent == "promise_to_pay":
        new_status = "promised"
        promised_date = (
            result.promised_date
            if result.promised_date is not None
            else (invoice["promised_date"] if prev_status == "promised" else None)
        )
        promised_amount = (
            result.promised_amount
            if result.promised_amount is not None
            else (
                invoice["promised_amount"]
                if prev_status == "promised" and invoice["promised_amount"] is not None
                else float(invoice["amount_inr"])
            )
        )
        payment_reference = (
            result.payment_reference
            if result.payment_reference is not None
            else (invoice["payment_reference"] if prev_status == "promised" else None)
        )
        conn.execute(
            """
            UPDATE invoices
            SET status = ?,
                attention_reason = NULL,
                next_send_at = NULL,
                promised_date = ?,
                promised_amount = ?,
                payment_reference = ?,
                dispute_reason = NULL,
                last_reply_summary = ?,
                last_reply_raw = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                new_status,
                promised_date,
                promised_amount,
                payment_reference,
                result.summary,
                raw_reply,
                now_iso,
                invoice["id"],
            ),
        )
        log_activity(
            conn,
            invoice_id=invoice["id"],
            invoice_no=invoice["invoice_no"],
            actor="agent",
            event_type="reply_read",
            summary=f"Customer promised to pay {invoice['invoice_no']} (Rs {format_inr(promised_amount)}"
            + (f" by {promised_date}" if promised_date else "")
            + ").",
            reason=f"Classified as 'promise_to_pay'; stopped chasing. {result.reason}",
            details={**details, "from": prev_status, "to": new_status},
            created_at=now_iso,
        )
        return new_status

    if result.intent == "dispute":
        new_status = "disputed"
        dispute_reason = result.dispute_reason or result.summary
        conn.execute(
            """
            UPDATE invoices
            SET status = ?,
                attention_reason = 'dispute',
                next_send_at = NULL,
                dispute_reason = ?,
                last_reply_summary = ?,
                last_reply_raw = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                new_status,
                dispute_reason,
                result.summary,
                raw_reply,
                now_iso,
                invoice["id"],
            ),
        )
        log_activity(
            conn,
            invoice_id=invoice["id"],
            invoice_no=invoice["invoice_no"],
            actor="agent",
            event_type="reply_read",
            summary=f"Customer disputed {invoice['invoice_no']}: {dispute_reason}",
            reason=f"Classified as 'dispute'; stopped chasing and sent to Needs Attention. {result.reason}",
            details={**details, "from": prev_status, "to": new_status},
            created_at=now_iso,
        )
        return new_status

    # result.intent == "paid"
    new_status = "waiting_confirmation"
    conn.execute(
        """
        UPDATE invoices
        SET status = ?,
            attention_reason = 'says_paid',
            next_send_at = NULL,
            payment_reference = ?,
            last_reply_summary = ?,
            last_reply_raw = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            new_status,
            result.payment_reference,
            result.summary,
            raw_reply,
            now_iso,
            invoice["id"],
        ),
    )
    ref_suffix = f" ({result.payment_reference})" if result.payment_reference else ""
    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor="agent",
        event_type="reply_read",
        summary=f"Customer claims {invoice['invoice_no']} is paid{ref_suffix}.",
        reason=f"Classified as 'paid'; stopped chasing and sent to Needs Attention for confirmation. {result.reason}",
        details={**details, "from": prev_status, "to": new_status},
        created_at=now_iso,
    )
    return new_status


def _resume_chasing(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    *,
    now_iso: str,
    total_steps: int,
    clear_dispute: bool = False,
    clear_promise: bool = False,
    note: str | None = None,
    action_label: str,
    reason: str,
) -> str:
    restarted_cycle = invoice["current_step"] >= total_steps
    new_step = 0 if restarted_cycle else invoice["current_step"]
    chasing_started_at = now_iso if restarted_cycle else (invoice["chasing_started_at"] or now_iso)
    dispute_reason = None if clear_dispute else invoice["dispute_reason"]
    promised_date = None if clear_promise else invoice["promised_date"]
    promised_amount = None if clear_promise else invoice["promised_amount"]

    conn.execute(
        """
        UPDATE invoices
        SET status = 'chasing',
            current_step = ?,
            chasing_started_at = ?,
            next_send_at = ?,
            attention_reason = NULL,
            dispute_reason = ?,
            promised_date = ?,
            promised_amount = ?,
            resolution_note = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            new_step,
            chasing_started_at,
            now_iso,
            dispute_reason,
            promised_date,
            promised_amount,
            note,
            now_iso,
            invoice["id"],
        ),
    )
    cycle_note = (
        " All previous steps were sent, so a fresh playbook cycle will start."
        if restarted_cycle
        else f" Next follow-up (step {new_step + 1}) scheduled immediately."
    )
    note_suffix = f" Note: {note}" if note else ""
    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor="human",
        event_type="status_changed",
        summary=f"{action_label} on {invoice['invoice_no']}; resumed chasing.",
        reason=f"{reason}{cycle_note}{note_suffix}",
        details={
            "from": invoice["status"],
            "to": "chasing",
            "restarted_cycle": restarted_cycle,
            "note": note,
        },
        created_at=now_iso,
    )
    return "chasing"


def apply_human_action(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    action: HumanAction,
    *,
    note: str | None = None,
    total_steps: int = 3,
    now: datetime | None = None,
) -> str:
    status = invoice["status"]
    allowed = ALLOWED_HUMAN_ACTIONS.get(status, set())
    if action not in allowed:
        raise ValueError(
            f"Action '{action}' is not allowed for invoice {invoice['invoice_no']} in status '{status}'."
        )

    ts = now or utc_now()
    now_iso = to_iso(ts)
    clean_note = note.strip() if note and note.strip() else None

    if action == "confirm_paid":
        conn.execute(
            """
            UPDATE invoices
            SET status = 'paid',
                attention_reason = NULL,
                next_send_at = NULL,
                resolution_note = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (clean_note, now_iso, invoice["id"]),
        )
        log_activity(
            conn,
            invoice_id=invoice["id"],
            invoice_no=invoice["invoice_no"],
            actor="human",
            event_type="status_changed",
            summary=f"Confirmed payment received for {invoice['invoice_no']}.",
            reason=clean_note or "Human verified payment receipt in bank/ledger.",
            details={"from": status, "to": "paid", "note": clean_note},
            created_at=now_iso,
        )
        return "paid"

    if action == "not_received":
        return _resume_chasing(
            conn,
            invoice,
            now_iso=now_iso,
            total_steps=total_steps,
            note=clean_note,
            action_label="Marked payment not received",
            reason="Payment could not be confirmed by reviewer.",
        )

    if action == "resolve_dispute":
        return _resume_chasing(
            conn,
            invoice,
            now_iso=now_iso,
            total_steps=total_steps,
            clear_dispute=True,
            note=clean_note,
            action_label="Marked dispute resolved",
            reason="Reviewer resolved the customer dispute.",
        )

    if action == "resume_chasing":
        return _resume_chasing(
            conn,
            invoice,
            now_iso=now_iso,
            total_steps=total_steps,
            clear_promise=(status == "promise_expired"),
            note=clean_note,
            action_label="Resumed chasing",
            reason=f"Reviewer chose to resume chasing from '{status}'.",
        )

    # action == "close"
    conn.execute(
        """
        UPDATE invoices
        SET status = 'closed',
            attention_reason = NULL,
            next_send_at = NULL,
            resolution_note = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (clean_note, now_iso, invoice["id"]),
    )
    log_activity(
        conn,
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        actor="human",
        event_type="status_changed",
        summary=f"Closed invoice {invoice['invoice_no']}.",
        reason=clean_note or f"Closed by reviewer from '{status}'.",
        details={"from": status, "to": "closed", "note": clean_note},
        created_at=now_iso,
    )
    return "closed"
