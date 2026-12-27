from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.agent import run_tick
from app.config import settings
from app.db import db_session, init_db, set_setting
from app.email_service import InboundEmail


class RunTickTests(unittest.TestCase):
    def test_incoming_promise_stops_due_followup_in_same_tick(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tick.db"
            init_db(db_path)
            now = datetime.now(timezone.utc)
            now_iso = now.isoformat(timespec="microseconds")

            with db_session(db_path) as conn:
                set_setting(conn, "send_real_emails", False)
                set_setting(conn, "email_mode", "real")
                conn.execute(
                    """
                    INSERT INTO invoices (
                        customer, contact_name, contact_email, invoice_no,
                        invoice_date, due_date, amount_inr, status, current_step,
                        next_send_at, updated_at
                    ) VALUES (
                        'Test Customer', 'Test Contact', 'contact@example.test',
                        'INV-107', '2026-01-01', '2026-01-31', 1000, 'chasing',
                        1, ?, ?
                    )
                    """,
                    (now_iso, now_iso),
                )

            cfg = replace(
                settings,
                imap_host="imap.example.test",
                imap_user="agent@example.test",
                imap_pass="test-password",
            )
            inbound = InboundEmail(
                message_id="<reply@example.test>",
                in_reply_to="",
                references=[],
                from_email="contact@example.test",
                to_emails=["agent@example.test"],
                subject="Re: INV-107",
                body="We promise to pay tomorrow.",
                raw_body="We promise to pay tomorrow.",
                date_header="",
                imap_uid=b"1",
            )

            def apply_promise(conn, _inbound, **_kwargs):
                conn.execute(
                    "UPDATE invoices SET status = 'promised', next_send_at = NULL "
                    "WHERE invoice_no = 'INV-107'"
                )
                return SimpleNamespace(skipped_duplicate=False)

            with (
                patch("app.agent.fetch_unread_imap_replies", return_value=[inbound]),
                patch("app.agent.process_inbound_reply", side_effect=apply_promise),
                patch("app.agent.mark_imap_messages_seen"),
                patch("app.agent.send_playbook_email") as send_email,
            ):
                result = run_tick(db_path=db_path, cfg=cfg, now=now)

            self.assertEqual(result["replies_processed"], 1)
            self.assertEqual(result["emails_sent"], 0)
            send_email.assert_not_called()
            with db_session(db_path) as conn:
                status = conn.execute(
                    "SELECT status FROM invoices WHERE invoice_no = 'INV-107'"
                ).fetchone()["status"]
            self.assertEqual(status, "promised")


if __name__ == "__main__":
    unittest.main()
