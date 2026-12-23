from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .classifier import classify_reply
from .clock import to_iso, utc_now
from .config import Settings, settings as default_settings
from .db import get_invoice_by_no, insert_email, log_activity
from .email_service import InboundEmail, match_invoices
from .models import ClassificationResult
from .state_machine import apply_classification


@dataclass
class ProcessedReplyResult:
    message_id: str
    match_source: str
    matched_invoice_nos: list[str] = field(default_factory=list)
    classification: ClassificationResult | None = None
    outcomes: list[dict[str, Any]] = field(default_factory=list)
    skipped_duplicate: bool = False
    unmatched: bool = False


def process_inbound_reply(
    conn: sqlite3.Connection,
    inbound: InboundEmail,
    *,
    cfg: Settings = default_settings,
    today: date | None = None,
    now: datetime | None = None,
    classifier_fn: Any = None,
) -> ProcessedReplyResult:
    """Match, classify with Groq, persist inbound email, and execute state transitions."""
    ts = now or utc_now()
    now_iso = to_iso(ts)

    # 1. Deduplicate by Message-ID
    existing = conn.execute(
        "SELECT 1 FROM emails WHERE message_id = ?",
        (inbound.message_id,),
    ).fetchone()
    if existing is not None:
        return ProcessedReplyResult(
            message_id=inbound.message_id,
            match_source="duplicate",
            skipped_duplicate=True,
        )

    # 2. Match candidate invoice(s) deterministically
    match = match_invoices(conn, inbound)
    if not match.candidate_invoices:
        insert_email(
            conn,
            invoice_id=None,
            direction="inbound",
            message_id=inbound.message_id,
            in_reply_to=inbound.in_reply_to or None,
            from_email=inbound.from_email,
            to_email=", ".join(inbound.to_emails),
            subject=inbound.subject,
            body=inbound.body,
            created_at=now_iso,
        )
        log_activity(
            conn,
            invoice_id=None,
            invoice_no=None,
            actor="agent",
            event_type="reply_unmatched",
            summary=f"Could not match reply from {inbound.from_email} ({inbound.subject or 'no subject'}).",
            reason="No matching email thread header, invoice number, plus-address tag, or sender email found.",
            details={"from_email": inbound.from_email, "body_preview": inbound.body[:200]},
            created_at=now_iso,
        )
        return ProcessedReplyResult(
            message_id=inbound.message_id,
            match_source="unmatched",
            unmatched=True,
        )

    # 3. Classify using Groq LLM
    run_classifier = classifier_fn or classify_reply
    classification: ClassificationResult = run_classifier(
        inbound, match, today=today, cfg=cfg
    )

    # 4. Resolve final target invoice rows from DB
    target_nos = classification.invoice_numbers or [
        inv["invoice_no"] for inv in match.candidate_invoices
    ]
    target_rows: list[sqlite3.Row] = []
    seen_ids: set[int] = set()
    for inv_no in target_nos:
        row = get_invoice_by_no(conn, inv_no)
        if row is not None and row["id"] not in seen_ids:
            target_rows.append(row)
            seen_ids.add(row["id"])

    if not target_rows:
        for inv in match.candidate_invoices:
            row = get_invoice_by_no(conn, inv["invoice_no"])
            if row is not None and row["id"] not in seen_ids:
                target_rows.append(row)
                seen_ids.add(row["id"])

    # 5. Persist inbound email for each target invoice and apply state machine
    outcomes: list[dict[str, Any]] = []
    for idx, inv_row in enumerate(target_rows):
        row_message_id = (
            inbound.message_id
            if idx == 0
            else f"{inbound.message_id}::{inv_row['invoice_no']}"
        )
        insert_email(
            conn,
            invoice_id=inv_row["id"],
            direction="inbound",
            message_id=row_message_id,
            in_reply_to=inbound.in_reply_to or None,
            from_email=inbound.from_email,
            to_email=", ".join(inbound.to_emails),
            subject=inbound.subject,
            body=inbound.body,
            created_at=now_iso,
        )
        prev_status = inv_row["status"]
        new_status = apply_classification(
            conn, inv_row, classification, inbound.body, now=ts
        )
        outcomes.append(
            {
                "invoice_no": inv_row["invoice_no"],
                "customer": inv_row["customer"],
                "previous_status": prev_status,
                "new_status": new_status,
            }
        )

    return ProcessedReplyResult(
        message_id=inbound.message_id,
        match_source=match.match_source,
        matched_invoice_nos=[r["invoice_no"] for r in target_rows],
        classification=classification,
        outcomes=outcomes,
    )
