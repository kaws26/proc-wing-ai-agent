"""Live evaluation script for Phase 3: runs all 41 sample_replies.md cases
through the Groq API and process_inbound_reply executor on a temp DB.

This network-dependent evaluation is skipped by the default test runner. Opt in
with `python test.py --e2e --network` when external API usage is acceptable.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
import unittest

from groq import RateLimitError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.db import db_session, get_invoice_by_no
from app.email_service import InboundEmail, send_playbook_email
from app.executor import process_inbound_reply
from app.seeder import load_playbook, load_sample_replies, seed_if_empty
from app.state_machine import start_chasing

# Expected intents grounded directly in README.md + sample_replies.md.
# Where a reply has a reasonable nuance (e.g. partial payment + promise, extension request),
# the tuple lists acceptable intents, with the preferred one first.
EXPECTED: dict[int, tuple[str, ...]] = {
    1: ("promise_to_pay",),
    2: ("promise_to_pay",),
    3: ("dispute",),
    4: ("paid",),
    5: ("paid",),
    6: ("other",),
    7: ("dispute",),
    8: ("promise_to_pay",),
    9: ("other",),
    10: ("other",),
    11: ("promise_to_pay",),
    12: ("paid",),
    13: ("dispute",),
    14: ("promise_to_pay",),
    15: ("other",),
    16: ("dispute",),
    17: ("promise_to_pay",),
    18: ("other",),
    19: ("paid",),
    20: ("promise_to_pay",),
    21: ("promise_to_pay", "paid"),
    22: ("other",),
    23: ("dispute",),
    24: ("paid",),
    25: ("promise_to_pay", "other"),
    26: ("promise_to_pay",),
    27: ("other",),
    28: ("paid",),
    29: ("other",),
    30: ("paid",),
    31: ("promise_to_pay",),
    32: ("promise_to_pay", "paid"),
    33: ("dispute",),
    34: ("other",),
    35: ("other",),
    36: ("promise_to_pay",),
    37: ("dispute",),
    38: ("promise_to_pay",),
    39: ("paid",),
    40: ("other",),
    41: ("promise_to_pay",),
}


def main() -> int:
    if not settings.is_groq_configured:
        print("ERROR: GROQ_API_KEY is not configured.")
        return 1

    print(f"Using Groq model: {settings.groq_model}")
    today = date(2026, 12, 22)
    steps = load_playbook()
    replies = load_sample_replies()
    assert len(replies) == 41, f"Expected 41 replies, found {len(replies)}"

    passed = 0
    mismatches: list[str] = []

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "eval.db"
        seed_if_empty(db_path)

        # Simulate outbound step 1 email on all 43 invoices so thread headers exist
        outbound_msg_ids: dict[str, str] = {}
        with db_session(db_path) as conn:
            rows = conn.execute("SELECT * FROM invoices ORDER BY invoice_no").fetchall()
            for r in rows:
                start_chasing(conn, r)
                fresh = get_invoice_by_no(conn, r["invoice_no"])
                out = send_playbook_email(conn, fresh, steps[0], send_real=False)
                outbound_msg_ids[r["invoice_no"]] = out.message_id

            # Test unmatched reply handling
            unmatched_res = process_inbound_reply(
                conn,
                InboundEmail(
                    message_id="<unmatched-test@example.com>",
                    in_reply_to="",
                    references=[],
                    from_email="stranger@unknown.example",
                    to_emails=["ar@test.local"],
                    subject="Random question",
                    body="Hi, what are your office hours?",
                    raw_body="Hi, what are your office hours?",
                    date_header="",
                ),
                today=today,
            )
            assert unmatched_res.unmatched is True

        print("OK: unmatched reply handled cleanly.")
        print("-" * 110)

        for item in replies:
            primary_inv = item.invoice_nos[0]
            with db_session(db_path) as conn:
                inv_row = get_invoice_by_no(conn, primary_inv)
                assert inv_row is not None
                sender = inv_row["contact_email"]
                thread_id = outbound_msg_ids[primary_inv]

            # Build realistic reply (do NOT inject invoice numbers into body if the sample doesn't have them!)
            subject = f"Re: Payment reminder: [{primary_inv}]"
            if len(item.invoice_nos) > 1:
                subject = f"Re: Payment reminders ({', '.join(item.invoice_nos)})"

            inbound = InboundEmail(
                message_id=f"<sample-reply-{item.id}@example.com>",
                in_reply_to=thread_id,
                references=[thread_id],
                from_email=sender,
                to_emails=["ar@test.local"],
                subject=subject,
                body=item.body,
                raw_body=item.body,
                date_header="",
            )

            # Retry cleanly if Groq returns 429 rate limit
            res = None
            for attempt in range(5):
                try:
                    with db_session(db_path) as conn:
                        res = process_inbound_reply(conn, inbound, today=today)
                    break
                except RateLimitError:
                    wait_s = 4 * (attempt + 1)
                    print(f"  [rate limit] waiting {wait_s}s before retrying #{item.id}...")
                    time.sleep(wait_s)

            if res is None or res.classification is None:
                mismatches.append(f"#{item.id}: failed to classify")
                continue

            c = res.classification
            exp_intents = EXPECTED[item.id]
            intent_ok = c.intent in exp_intents
            inv_ok = set(item.invoice_nos).issubset(set(res.matched_invoice_nos))
            ok = intent_ok and inv_ok

            extra = []
            if c.promised_date:
                extra.append(f"date={c.promised_date}")
            if c.promised_amount is not None:
                extra.append(f"amt={c.promised_amount:g}")
            if c.payment_reference:
                extra.append(f"ref={c.payment_reference}")
            if c.dispute_reason:
                extra.append(f"disp={c.dispute_reason}")
            extra_str = " | ".join(extra)

            status_tag = "PASS" if ok else "FAIL"
            print(
                f"#{item.id:02d} [{status_tag}] intent={c.intent:<14} "
                f"exp={exp_intents[0]:<14} invs={res.matched_invoice_nos} "
                f"{('-> ' + extra_str) if extra_str else ''}"
            )
            if ok:
                passed += 1
            else:
                mismatches.append(
                    f"#{item.id}: got intent={c.intent} (exp {exp_intents}), "
                    f"invs={res.matched_invoice_nos} (exp {item.invoice_nos}) | body={item.body!r} | reason={c.reason}"
                )

            # Verify duplicate protection on #1
            if item.id == 1:
                with db_session(db_path) as conn:
                    dup = process_inbound_reply(conn, inbound, today=today)
                    assert dup.skipped_duplicate is True

            # Small pause to stay gentle on Groq rate limits
            time.sleep(0.4)

    print("-" * 110)
    print(f"RESULT: {passed}/{len(replies)} passed.")
    if mismatches:
        print("MISMATCHES:")
        for m in mismatches:
            print("  -", m)
        return 1
    return 0


class LiveSampleReplyEvaluationTests(unittest.TestCase):
    def test_all_41_sample_replies(self) -> None:
        if os.environ.get("PROC_WING_TEST_FAST") == "1":
            self.skipTest("Live Groq evaluation is excluded by --fast.")
        if os.environ.get("PROC_WING_TEST_LIVE_GROQ") != "1":
            self.skipTest("Live Groq evaluation is opt-in; use --e2e --network.")
        self.assertEqual(main(), 0)


if __name__ == "__main__":
    raise SystemExit(main())
