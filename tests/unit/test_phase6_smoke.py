"""Offline Phase 6 state-cycle smoke test."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import settings
from app.db import db_session, get_invoice_by_no, set_setting
from app.email_service import send_playbook_email
from app.seeder import load_playbook, seed_if_empty
from app.state_machine import (
    apply_human_action,
    mark_silence,
    record_step_sent,
    set_manual_status,
    start_chasing,
)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "phase6.db"
        seed_if_empty(db_path)
        steps = load_playbook()
        ts = datetime.now(timezone.utc)

        with db_session(db_path) as conn:
            set_setting(conn, "send_real_emails", False)
            set_setting(conn, "seconds_per_day", 10)

            invoice = get_invoice_by_no(conn, "INV-101")
            assert invoice is not None
            start_chasing(conn, invoice, now=ts)

            fresh = get_invoice_by_no(conn, "INV-101")
            assert fresh is not None
            smtp_cfg = replace(
                settings,
                smtp_host="smtp.example.test",
                smtp_port=587,
                smtp_user="test@example.test",
                smtp_pass="test-password",
                from_email="test@example.test",
                test_email_override="",
                send_real_emails=True,
            )
            try:
                send_playbook_email(conn, fresh, steps[0], cfg=smtp_cfg)
            except RuntimeError as exc:
                assert "Refusing to send" in str(exc)
            else:
                raise AssertionError("Placeholder recipient should never be sent")

            outbound = send_playbook_email(
                conn,
                fresh,
                steps[0],
                send_real=False,
            )
            record_step_sent(
                conn,
                fresh,
                steps[0],
                steps,
                seconds_per_day=10,
                silence_grace_days=3,
                recipient=outbound.recipient,
                subject=outbound.subject,
                dry_run=True,
                now=ts,
            )

            fresh = get_invoice_by_no(conn, "INV-101")
            assert fresh is not None
            mark_silence(
                conn,
                fresh,
                total_steps=len(steps),
                now=ts + timedelta(seconds=100),
            )

            escalated = get_invoice_by_no(conn, "INV-101")
            assert escalated is not None
            assert escalated["status"] == "no_reply"

            apply_human_action(
                conn,
                escalated,
                "close",
                note="Phase 6 offline smoke test",
                total_steps=len(steps),
                now=ts + timedelta(seconds=101),
            )

            closed = get_invoice_by_no(conn, "INV-101")
            assert closed is not None
            assert closed["status"] == "closed"

            set_manual_status(
                conn,
                closed,
                "chasing",
                now=ts + timedelta(seconds=102),
            )
            chasing = get_invoice_by_no(conn, "INV-101")
            assert chasing is not None
            assert chasing["status"] == "chasing"
            assert chasing["current_step"] == 0
            assert chasing["next_send_at"] is not None

            set_manual_status(
                conn,
                chasing,
                "disputed",
                now=ts + timedelta(seconds=103),
            )
            disputed = get_invoice_by_no(conn, "INV-101")
            assert disputed is not None
            assert disputed["status"] == "disputed"
            assert disputed["next_send_at"] is None
            assert disputed["attention_reason"] == "dispute"
            status_activity = conn.execute(
                """
                SELECT actor, event_type, details_json FROM activities
                WHERE invoice_id = ? AND event_type = 'status_changed'
                ORDER BY id DESC LIMIT 1
                """,
                (disputed["id"],),
            ).fetchone()
            assert status_activity is not None
            assert status_activity["actor"] == "human"
            assert '"manual": true' in status_activity["details_json"]

    print("Phase 6 local state cycle: PASS")
    return 0


class Phase6SmokeTests(unittest.TestCase):
    def test_local_state_cycle(self) -> None:
        self.assertEqual(main(), 0)


if __name__ == "__main__":
    raise SystemExit(main())
