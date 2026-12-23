# Follow-Up Agent — Implementation Plan

A simple, reliable, end-to-end build of the **Follow-Up Agent** assignment using **Python FastAPI**, **React (Vite)**, **SQLite**, **SMTP/IMAP**, and the **Groq LLM API**.

> **Design Principle:** Keep the architecture minimal and predictable—one FastAPI process (API + lightweight `asyncio` scheduler), one SQLite file, real SMTP/IMAP email, and one React workspace. No Redis, Celery, Docker, or external databases required.

---

## Architecture Overview

```text
React Workspace (Vite)
  ├── Needs Attention (human actions)
  ├── All Invoices (KPIs, filters, thread drawer)
  ├── Activity (audit log with reasons)
  └── Controls (start/pause, seconds_per_day, test reply simulator)
          │  HTTP/JSON
          ▼
FastAPI Backend (single process)
  ├── REST API routers (invoices, attention, activity, agent, test)
  ├── Background Scheduler (asyncio loop inside lifespan)
  │     ├── Send due playbook emails (SMTP)
  │     ├── Poll unread replies (IMAP)
  │     ├── Flag silence (playbook complete, no qualifying reply)
  │     └── Flag expired promises (promised_date < effective_now)
  ├── Email Service (SMTP send + IMAP read + thread/header matching)
  ├── Groq Classifier (structured JSON + Pydantic validation)
  └── SQLite DB (invoices, emails, activities, settings)
```

### Target Directory Structure

```text
followup-agent-assignment/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, CORS, lifespan scheduler
│   │   ├── config.py            # Env settings (.env loader)
│   │   ├── db.py                # SQLite connection, schema init, helpers
│   │   ├── models.py            # Pydantic schemas (API + Groq output)
│   │   ├── seeder.py            # Load invoices.csv, playbook.json, sample_replies.md
│   │   ├── clock.py             # Adjustable timing (seconds_per_day + effective_now)
│   │   ├── state_machine.py     # Invoice statuses, transitions, resume logic
│   │   ├── email_service.py     # SMTP sender, IMAP poller, invoice matcher
│   │   ├── classifier.py        # Groq LLM reply classification
│   │   ├── agent.py             # Core tick logic (send, poll, classify, expire, silence)
│   │   └── routes.py            # All REST endpoints
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── api.js               # Simple fetch wrapper
│   │   ├── App.jsx              # Layout, header controls, tab switcher
│   │   ├── components/
│   │   │   ├── NeedsAttention.jsx
│   │   │   ├── AllInvoices.jsx
│   │   │   ├── ActivityFeed.jsx
│   │   │   ├── InvoiceDrawer.jsx
│   │   │   └── TestReplyModal.jsx
│   │   └── main.jsx
│   ├── index.html
│   └── package.json
├── invoices.csv                 # Given (43 invoices, 20 customers)
├── playbook.json                # Given (Day 0, Day 3, Day 7)
├── sample_replies.md            # Given (41 test replies)
├── plan.md
└── README.md                    # Submission docs (setup + brief walkthrough)
```

---

## Key Edge Cases from `sample_replies.md` (Designed Upfront)

Designing for these keeps the code simple while making the demo shine:

1. **Multi-invoice replies** — e.g. #11 (`INV-109, INV-110, INV-111`) and #32 (`INV-132, INV-133, INV-134`, where Rs 1,67,610 = `INV-133` + `INV-134`). The classifier returns `invoice_numbers: list[str]` and applies actions to every matched invoice.
2. **Replies with no invoice number in the body** — e.g. #2 ("Will clear this along with the other one"), #4 ("Already paid"), #18 ("Noted."), #27 ("Ok"), #39 ("Paid."). Solved by storing `Message-ID` on outbound emails, matching `In-Reply-To`/`References` headers, tagging `[INV-xxx]` in the subject, and giving Groq the customer's invoice list.
3. **Partial payments + balance promises** — e.g. #8, #21 (paid Rs 2,00,000, balance month end), #32, #41 (Rs 50,000 on 28th Dec, balance 10th Jan). Captured in `promised_date`, `promised_amount`, and `payment_reference`/`summary` while keeping the 4-intent enum intact.
4. **Hinglish, relative, and conditional dates** — e.g. #14 ("kal tak"), #8 ("this Friday", "mid-January"), #17 ("31st"), #20 ("next week"), #25 ("15 more days"), #26 ("once our buyer in Dubai pays us... Expecting that in January"). Pass `effective_today` into the Groq prompt so it resolves dates accurately.
5. **Indian B2B payment nuances** — e.g. #19 (2% TDS deducted on `INV-119`: Rs 41,500 − 2% = Rs 40,670 paid), #5/#28 (NEFT/ICICI UTR numbers), #30 (settled against October advance). Preserved verbatim in `payment_reference` / `summary` so the human reviewer sees them immediately in *Needs Attention*.
6. **Multiple replies on the same invoice** — e.g. #3 (dispute) followed by #4 (already paid) on `INV-103`, and #9 followed by #10 (OOO) on `INV-108`.
7. **Other / non-actionable replies** — e.g. #6 (resend copy), #10 (OOO), #15 (new AP email), #22 (stop emailing), #29 (new contact), #35 (auto-ticket), #40 (unsubscribe). Per spec: **log it and continue the playbook** (while recording the helpful note in Activity).

---

## Core Status Model & Transitions

Every invoice has a single `status`:

| Status | Needs Attention? | Meaning |
|---|---|---|
| `pending` | No | Loaded from CSV; chasing not started yet |
| `chasing` | No | Active in playbook (steps 1 → 2 → 3) |
| `promised` | No | Customer promised payment; chasing paused until `promised_date` |
| `waiting_confirmation` | **Yes** (*Says paid*) | Customer claims payment; waiting for human confirmation |
| `disputed` | **Yes** (*Dispute*) | Customer disputed invoice; chasing stopped |
| `promise_expired` | **Yes** (*Promise date passed*) | `promised_date` passed without payment |
| `no_reply` | **Yes** (*No reply*) | Playbook exhausted with no qualifying reply |
| `paid` | No | Human confirmed payment received |
| `closed` | No | Human closed the invoice with a note |

**Human Actions in Needs Attention:**
- `waiting_confirmation` → **Confirm Paid** (`paid`) | **Not Received** (`chasing`)
- `disputed` → **Mark Resolved** (`chasing`) | **Close Invoice** (`closed` + note)
- `promise_expired` / `no_reply` → **Resume Chasing** (`chasing`) | **Close Invoice** (`closed` + note)

> **Resume Chasing rule:** If the invoice still has remaining playbook steps, schedule the next step immediately. If all 3 steps were already sent (e.g., `no_reply`), reset to step 1 (starting a fresh cycle) or re-send the final notice on resume, so the agent actually follows up instead of immediately falling back to `no_reply`.

---

## Implementation Phases

### Phase 0: Project Setup & Configuration
**Goal:** Skeleton project, dependencies, and verified environment configuration.

- [x] Create `backend/` and `frontend/` directories.
- [x] Backend setup: Python venv, `backend/requirements.txt` (`fastapi`, `uvicorn[standard]`, `groq`, `pydantic`, `python-dotenv`). Use stdlib `sqlite3`, `csv`, `smtplib`, `imaplib`, `email`, and `asyncio` to keep dependencies tiny.
- [x] Create `backend/.env.example`:
  - `GROQ_API_KEY`, `GROQ_MODEL` (configurable, e.g. `llama-3.3-70b-versatile`)
  - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `FROM_EMAIL`, `FROM_NAME`
  - `IMAP_HOST`, `IMAP_PORT`, `IMAP_USER`, `IMAP_PASS`
  - `TEST_EMAIL_OVERRIDE` (optional: redirect all outgoing emails to a test inbox using plus-addressing like `you+inv101@gmail.com` without editing `invoices.csv`)
  - `SECONDS_PER_DAY` (default `86400`; demo preset e.g. `10` = 1 day, so Day 0 → 3 → 7 runs in ~70s)
  - `POLL_INTERVAL_SECONDS` (default `10`)
  - `SILENCE_GRACE_DAYS` (default `3`, measured with `SECONDS_PER_DAY` after step 3 is sent)
- [x] Frontend setup: Vite + React template (clean minimal CSS or Tailwind—keep it crisp and uncluttered).

**Done when:** FastAPI serves `GET /api/health` and Vite serves the blank shell page with proxy to `/api`.

---

### Phase 1: Database, Seeding & State Machine
**Goal:** Reliable local persistence, CSV/playbook loading, and adjustable time logic.

- [x] **`db.py`** — SQLite schema (`WAL` mode + `row_factory = sqlite3.Row`):
  - `invoices`: CSV fields (`id`, `customer`, `contact_name`, `contact_email`, `invoice_no`, `invoice_date`, `due_date`, `amount_inr`) + agent state (`status`, `current_step`, `chasing_started_at`, `last_sent_at`, `next_send_at`, `promised_date`, `promised_amount`, `payment_reference`, `dispute_reason`, `attention_reason`, `last_reply_summary`, `last_reply_raw`, `resolution_note`, `updated_at`).
  - `emails`: `id`, `invoice_id`, `direction` (`outbound`/`inbound`), `message_id`, `in_reply_to`, `from_email`, `to_email`, `subject`, `body`, `created_at`.
  - `activities`: `id`, `invoice_id`, `invoice_no`, `actor` (`agent`/`human`/`system`), `event_type`, `summary`, `reason`, `details_json`, `created_at`.
  - `settings`: key-value store (`seconds_per_day`, `silence_grace_days`, `agent_running`, `email_mode`).
- [x] **`seeder.py`** — Load `invoices.csv` (43 invoices), `playbook.json` (3 steps), and parse `sample_replies.md` (41 entries) for the optional test simulator. Provide an idempotent `seed_if_empty()` and a `reset_demo_data()` helper.
- [x] **`clock.py`** — `effective_delay_seconds(days)` = `days * seconds_per_day`; handles step scheduling and checking `promised_date` expiration (both real calendar dates and a demo shortcut to fast-forward/expire a promise).
- [x] **`state_machine.py`** — Single source of truth for allowed transitions, `apply_classification(...)`, `apply_human_action(...)`, `mark_silence(...)`, and `mark_promise_expired(...)`. Every transition writes a row to `activities` with a clear `reason`.

**Done when:** Running a quick Python script seeds all 43 invoices, steps one invoice through Day 0 → 3 → 7 → `no_reply`, and verifies all state transitions + activity logs.

---

### Phase 2: Email Service (SMTP Send + IMAP Poll + Reply Matching)
**Goal:** Real emails go out on schedule and real replies come back matched to the right invoice(s).

- [x] **Outbound (`send_playbook_email`)**:
  - Render `playbook.json` template variables: `{contact_name}`, `{invoice_no}`, `{amount_inr}` (INR-formatted), `{due_date}`.
  - Generate unique `Message-ID` header and ensure `[INV-XXX]` appears in the subject line.
  - Set `Reply-To` to the monitored inbox; apply `TEST_EMAIL_OVERRIDE` (with optional `+inv101` tag) when set.
  - Persist outbound row in `emails` and log `email_sent` in `activities` with reason (e.g., `"Playbook step 2 (Follow-up) due on day 3"`).
  - Support dry-run fallback flag (`SEND_REAL_EMAILS=false`) only if credentials aren't configured yet, while keeping real SMTP as the default.
- [x] **Inbound (`poll_imap_replies`)**:
  - Connect over `IMAP4_SSL`, search `UNSEEN` messages, fetch RFC822 payload.
  - Parse headers (`From`, `Subject`, `Message-ID`, `In-Reply-To`, `References`, `Date`) and extract clean plain-text body (strip HTML fallback and quoted reply lines starting with `>` or `On ... wrote:`).
  - Deduplicate using `message_id` so the same reply is never processed twice.
- [x] **Invoice Matcher (`match_invoices`)** — deterministic pre-filter before calling Groq:
  1. Match `In-Reply-To` / `References` against `emails.message_id`.
  2. Match regex `INV-\d+` in subject and body.
  3. Match sender email (including `+invXXX` plus-tag) to look up the customer and all of their invoices.
  - Pass matched candidate invoices + thread context to the Groq classifier so multi-invoice and vague replies resolve cleanly.

**Done when:** A test invoice sends a real email to your test inbox, you reply from Gmail with just `"Paid."`, and the poller fetches it and matches it to the right `INV-xxx`.

---

### Phase 3: Groq LLM Reply Classifier & Action Executor
**Goal:** Accurately classify every customer reply into one of the 4 behaviors and execute the right action.

- [x] **`classifier.py`** — Official `groq` Python SDK with structured JSON output (`response_format={"type": "json_object"}`) and strict Pydantic validation (1 retry on invalid JSON):
  ```json
  {
    "intent": "promise_to_pay | dispute | paid | other",
    "invoice_numbers": ["INV-101"],
    "promised_date": "2026-12-30",
    "promised_amount": 75090,
    "dispute_reason": null,
    "payment_reference": null,
    "summary": "Customer promised to pay INV-101 by 30 December.",
    "reason": "Explicit future payment commitment with a specific date.",
    "confidence": 0.96
  }
  ```
- [x] **Prompt design** — Include:
  - Today's date (`YYYY-MM-DD`) and day of week (for `"kal tak"`, `"this Friday"`, `"next week"`, `"31st"`, `"15 more days"`).
  - Exact definitions of the 4 intents matching `README.md`.
  - Rules for edge cases: partial payments with balance promises, TDS deductions, UTR references, conditional promises, auto-replies/OOO/unsubscribe (`other`), multi-invoice replies.
  - Customer's invoice list (invoice no, amount, due date, current status) and last outbound email subject/body.
- [x] **Action Executor (`process_inbound_reply`)** — For each matched invoice:
  - Store inbound email record linked to the invoice.
  - Update invoice fields & status via `state_machine.py` (`promise_to_pay` → `promised`, `dispute` → `disputed`, `paid` → `waiting_confirmation`, `other` → keep current status & continue playbook).
  - Default `promised_amount` to invoice amount if customer promised full payment without repeating the figure.
  - Write `reply_read` + `status_changed` entries to `activities` with Groq's `summary` and `reason`.
  - Guard against re-opening already `paid` or `closed` invoices automatically (log the reply for visibility instead).

**Done when:** All 41 replies in `sample_replies.md` classify cleanly through Groq with accurate intents, matched invoice numbers, dates, amounts, and dispute/payment notes.

---

### Phase 4: FastAPI Backend API & Background Scheduler
**Goal:** Expose clean REST endpoints and run the agent loop reliably in-process.

- [x] **Background Scheduler (`main.py` lifespan)** — Single `asyncio.create_task` running `agent.run_tick()` every `poll_interval_seconds` when `agent_running == true`:
  1. Send due playbook emails (`chasing` & `next_send_at <= now`).
  2. Flag silence (`chasing` & `current_step >= 3` & grace period elapsed → `no_reply`).
  3. Flag expired promises (`promised` & `promised_date < today` → `promise_expired`).
  4. Poll IMAP for new replies (when configured) and run `process_inbound_reply`.
  - Wrap each invoice operation in `try/except` and log errors to `activities` so one bad email never crashes the loop.
- [x] **REST Endpoints (`routes.py`)**:
  - `GET /api/health` — DB, Groq, SMTP, IMAP status flags.
  - `GET /api/summary` — Counts by status + total overdue/promised/paid INR amounts.
  - `GET /api/invoices` — Query params: `status`, `needs_attention`, `search`.
  - `GET /api/invoices/{invoice_no}` — Invoice details + email thread + activity log.
  - `PATCH /api/invoices/{invoice_no}` — Update `contact_email` (for testing) or `promised_date` (optional demo helper to expire a promise immediately).
  - `POST /api/invoices/start-chasing` — Start chasing all pending or selected invoice IDs.
  - `POST /api/invoices/{invoice_no}/action` — Human action (`confirm_paid`, `not_received`, `resolve_dispute`, `resume_chasing`, `close`) with optional `note`.
  - `GET /api/activity` — Paginated/filtered activity feed (`actor`, `event_type`, `invoice_no`).
  - `GET /api/settings` & `PATCH /api/settings` — Update `seconds_per_day`, `silence_grace_days`, `agent_running`, `poll_interval_seconds`.
  - `POST /api/agent/tick` — Manually trigger one tick immediately.
  - `POST /api/demo/reset` — Reset DB from `invoices.csv`.
  - `GET /api/demo/sample-replies` & `POST /api/demo/simulate-reply` — Browse and inject any of the 41 `sample_replies.md` messages (or custom text) into the exact same `process_inbound_reply` pipeline.

**Done when:** Every endpoint works via Swagger (`/docs`) and a simulated or real full cycle executes without manual DB edits.

---

### Phase 5: React Workspace Frontend
**Goal:** A clean, responsive, easy-to-demo workspace covering everything in `README.md`.

- [x] **Top Bar / Controls**:
  - App title, live status badge (`Running` / `Paused`), and KPI summary chips (`Needs Attention`, `Chasing`, `Promised`, `Paid`, `Closed`).
  - Playbook speed selector (`1 day = 10s` demo, `1 day = 30s`, `1 day = 24h` real), **Start/Pause** toggle, **Start Chasing**, **Run Tick Now**, **Simulate Reply**, and **Reset Demo**.
- [x] **`Needs Attention` tab** (default landing view):
  - Grouped or badged cards/rows showing: Customer, Invoice #, INR amount (`₹75,090`), Why it's there (`Says paid`, `Dispute`, `Promise date passed`, `No reply`), What the customer said (summary + extracted date/amount/UTR/dispute reason + expandable raw reply).
  - Exact context-aware buttons per reason:
    - *Says paid:* **Confirm Paid** | **Not Received (Resume)**
    - *Dispute:* **Mark Resolved (Resume)** | **Close Invoice** (note prompt)
    - *Promise date passed* / *No reply:* **Resume Chasing** | **Close Invoice** (note prompt)
- [x] **`All Invoices` tab**:
  - Search bar + status filter pills.
  - Table: Customer, Contact Email, Invoice #, Due Date, Amount (INR), Status badge, Step (`1/3`, `2/3`, `3/3`), Next Send / Promised Date.
  - Row click opens **`InvoiceDrawer.jsx`** showing full email thread (outbound + inbound), editable test email, and invoice-specific activity log.
- [x] **`Activity` tab**:
  - Chronological timeline of every agent and human action with filters (`All` / `Agent` / `Human`, event type, invoice search).
  - Clearly shows timestamp, actor badge, invoice #, what happened, and **why**.
- [x] **`TestReplyModal.jsx`**:
  - Dropdown of all 41 parsed entries from `sample_replies.md` (plus custom sender/subject/body option) so testers can exercise the real Groq pipeline in one click.
- [x] Auto-refresh polling (e.g., every 5 seconds) so live emails, replies, and escalations appear in the UI automatically.

**Done when:** You can open the browser, start chasing, watch emails send on a 10s/day cycle, reply via real email or simulator, see the invoice land in *Needs Attention*, act on it, and inspect every reason in *Activity*.

---

### Phase 6: Verification, Testing & Submission README
**Goal:** Confirm everything works end-to-end and prepare cleanly for the walkthrough interview.

- [x] **Classifier evaluation script** (`backend/test_sample_replies.py`):
  - Run all 41 replies from `sample_replies.md` against the real Groq API (with fresh seeded DB or dry mode).
  - Review accuracy on tricky cases: #2, #3/#4, #8, #11, #14, #19, #21, #26, #32, #35, #40, #41.
  - Tune prompt wording once if any edge case misclassifies.
- [ ] **Real email full-cycle smoke test** (with `TEST_EMAIL_OVERRIDE` and `SECONDS_PER_DAY=10`):
  1. Start chasing 4–5 test invoices.
  2. Invoice A: stay silent through Day 0 → Day 3 → Day 7 → grace → lands in `no_reply` → resume or close.
  3. Invoice B: reply `"Paid, UTR TEST123"` → lands in `waiting_confirmation` → test both *Not Received* and *Confirm Paid*.
  4. Invoice C: reply `"2 items damaged, hold payment"` → lands in `disputed` → *Mark Resolved* → chasing resumes.
  5. Invoice D: reply `"Will pay tomorrow"` → `promised` → trigger promise expiration → lands in `promise_expired` → *Resume Chasing*.
  6. Invoice E: reply `"Noted, forwarding to finance"` → logged as `other`, playbook continues sending step 2.
- [x] **Write `README.md`** covering:
  - Prerequisites (Python, Node, Groq API key, Gmail App Password / SMTP+IMAP creds).
  - Step-by-step setup & run instructions (backend + frontend).
  - How to run a full cycle in ~1–2 minutes (`SECONDS_PER_DAY=10`).
  - Brief walkthrough of architecture, matching strategy, Groq classification, state machine, and trade-offs/limitations (great prep for the deep dive round).
- [x] Double-check `.gitignore` excludes `.env`, `*.db`, `node_modules/`, `__pycache__/`, `.venv/`.

---

## Rough Time Estimate

| Phase | Effort |
|---|---|
| Phase 0: Setup & Config | ~15–20 min |
| Phase 1: DB, Seeding & State Machine | ~30–45 min |
| Phase 2: SMTP / IMAP & Matching | ~45–60 min |
| Phase 3: Groq Classifier & Executor | ~45–60 min |
| Phase 4: FastAPI Routes & Scheduler | ~45 min |
| Phase 5: React Workspace | ~60–90 min |
| Phase 6: E2E Testing (41 replies + real inbox) & README | ~45–60 min |
