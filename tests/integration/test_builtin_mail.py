"""Offline smoke test for the built-in mailbox and email mode."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from app import agent, routes
from app.config import settings
from app.db import db_session, set_setting
from app.models import ClassificationResult
from app.seeder import seed_if_empty
from app.state_machine import start_chasing


def main() -> int:
    with tempfile.TemporaryDirectory() as temporary_directory:
        db_path = Path(temporary_directory) / "mail.db"
        seed_if_empty(db_path)
        original_db_session = routes.db_session
        routes.db_session = lambda: db_session(db_path)
        try:
            legacy_mode = routes.patch_settings_endpoint(
                routes.SettingsPatchRequest(send_real_emails=True)
            )
            assert legacy_mode["email_mode"] == "real"

            mode = routes.patch_settings_endpoint(
                routes.SettingsPatchRequest(email_mode="dummy")
            )
            assert mode["email_mode"] == "dummy"
            assert mode["send_real_emails"] is False

            with db_session(db_path) as conn:
                invoice = conn.execute(
                    "SELECT contact_email FROM invoices WHERE invoice_no = 'INV-101'"
                ).fetchone()
                assert invoice is not None
                customer_email = invoice["contact_email"]
            profiles = routes.list_mail_profiles()
            admin_email = profiles[0]["email"]

            sent = routes.send_mail_message(
                routes.MailSendRequest(
                    to_email=customer_email,
                    subject="Payment check",
                    body="Please confirm the payment status.",
                    invoice_no="INV-101",
                )
            )
            sent_message = sent["message"]
            assert sent["delivery"] == "local"
            assert sent_message["direction"] == "outbound"

            local_classification = ClassificationResult(
                intent="paid",
                invoice_numbers=["INV-101"],
                summary="We have already paid.",
                reason="Test classifier",
                confidence=1.0,
            )
            with patch(
                "app.executor.classify_reply",
                return_value=local_classification,
            ) as classifier:
                reply = routes.send_mail_message(
                    routes.MailSendRequest(
                        to_email=admin_email,
                        subject="Re: Payment check",
                        body="We have already paid.",
                        invoice_no="INV-101",
                        reply_to_id=sent_message["id"],
                        profile=customer_email,
                    )
                )
            classifier.assert_called_once()
            assert reply["outcomes"][0]["new_status"] == "waiting_confirmation"
            received = reply["message"]
            assert received["direction"] == "inbound"

            thread = routes.get_mail_message(received["id"], profile="admin")
            assert len(thread["thread"]) == 2
            customer_sent = routes.list_mail_messages(
                "sent", customer_email, None, 200
            )
            assert customer_sent["items"][0]["id"] == received["id"]
            assert customer_sent["items"][0]["mailbox_folder"] == "sent"
            admin_inbox = routes.list_mail_messages(
                "inbox", "admin", None, 200
            )
            assert admin_inbox["unread_count"] == 1
            routes.mark_mail_message_read(received["id"], profile="admin")
            assert routes.list_mail_messages(
                "inbox", "admin", None, 200
            )["unread_count"] == 0

            sent_reply = routes.send_mail_message(
                routes.MailSendRequest(
                    to_email=customer_email,
                    subject="Re: Payment check",
                    body="Thank you for confirming.",
                    reply_to_id=received["id"],
                    profile="admin",
                )
            )
            assert sent_reply["message"]["in_reply_to"] == received["message_id"]
            customer_inbox = routes.list_mail_messages(
                "inbox", customer_email, None, 200
            )
            assert customer_inbox["items"][0]["id"] == sent_reply["message"]["id"]

            with db_session(db_path) as conn:
                set_setting(conn, "email_mode", "dummy")
                set_setting(conn, "send_real_emails", False)
                invoice = conn.execute(
                    "SELECT * FROM invoices WHERE invoice_no = 'INV-102'"
                ).fetchone()
                assert invoice is not None
                start_chasing(conn, invoice)

            imap_cfg = replace(
                settings,
                imap_host="imap.example.test",
                imap_user="local-test",
                imap_pass="local-test-password",
            )
            with patch.object(agent, "fetch_unread_imap_replies") as fetch_replies:
                tick = agent.run_tick(db_path=db_path, cfg=imap_cfg, poll_imap=True)
            assert tick["emails_sent"] == 1
            fetch_replies.assert_not_called()
        finally:
            routes.db_session = original_db_session

    print("Built-in mailbox local flow: PASS")
    return 0


class BuiltinMailboxTests(unittest.TestCase):
    def test_local_mail_flow(self) -> None:
        self.assertEqual(main(), 0)


if __name__ == "__main__":
    raise SystemExit(main())
