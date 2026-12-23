# Follow-Up Agent

A local demo of an invoice follow-up agent built with FastAPI, SQLite, React, SMTP/IMAP, and Groq.

The agent sends the configured playbook emails, reads and classifies customer replies, updates invoice state, escalates exceptions to a human workspace, and records every action in an activity log.

## Prerequisites

- Windows with PowerShell
- Python 3.11 or later
- Node.js 18 or later
- A Groq API key
- Optional: Gmail SMTP/IMAP credentials and a test inbox

For Gmail, create app passwords for the SMTP and IMAP accounts. Gmail's normal account password will not work.

## Setup

The easiest setup is from the repository root:

```powershell
python setup.py
```

This creates `backend/.venv`, installs backend requirements, creates `backend/.env` if missing, and runs `npm ci` or `npm install` for the frontend.

You can still set up each side manually:

```powershell
cd backend
python -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
cd ..

cd frontend
npm install
cd ..
```

Edit `backend/.env` and configure at least `GROQ_API_KEY`. For a local UI-only demo, set:

```dotenv
SEND_REAL_EMAILS=false
SECONDS_PER_DAY=10
POLL_INTERVAL_SECONDS=10
SILENCE_GRACE_DAYS=3
```

To send and receive real email, configure `SMTP_*`, `IMAP_*`, and `FROM_EMAIL` with credentials for a mailbox you control. To route all invoice messages to that mailbox instead of the placeholder addresses in `invoices.csv`, set `TEST_EMAIL_OVERRIDE` to the mailbox:

```dotenv
TEST_EMAIL_OVERRIDE=you@gmail.com
SEND_REAL_EMAILS=true
```

For Gmail, use a Gmail App Password in `SMTP_PASS` and `IMAP_PASS`, and set `SMTP_USER`, `FROM_EMAIL`, and `IMAP_USER` to your mailbox. The agent sends to `you+inv101@gmail.com`, `you+inv102@gmail.com`, and so on. Gmail delivers these plus-address variants to the same inbox; the invoice-specific tag helps the agent match replies. Keep `IMAP_USER`/`IMAP_PASS` configured for the same inbox if you want the agent to poll replies. `TEST_EMAIL_OVERRIDE` redirects recipients only; it does not configure SMTP or enable sending. Restart the backend after changing `backend/.env`.

Outbound reminders include a responsive HTML layout with invoice details and an equivalent plain-text alternative for email clients that do not display HTML.
As a safeguard, real sends to the assignment's `example.com`, `example.net`, or `example.org` placeholder addresses are refused unless an override is configured.

## Run

From the repository root, start both services with:

```powershell
python start.py
```

This starts FastAPI on `127.0.0.1:8000` and Vite on `127.0.0.1:5173`. The Vite dev server proxies `/api/*` to FastAPI, so the frontend and backend are fully connected. Open `http://localhost:5173` or `http://127.0.0.1:5173`.

Press `Ctrl+C` to stop both processes.

To run the services in separate terminals:

Terminal 1:

```powershell
cd backend
.\\.venv\\Scripts\\Activate.ps1
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Terminal 2:

```powershell
cd frontend
npm run dev
```

Open `http://localhost:5173`.

API documentation is at `http://127.0.0.1:8000/docs`.

## Demo

1. Select `1 day = 10s`.
2. Click **Start** to enable the background scheduler.
3. Click **Start Chasing** to move pending invoices into `chasing`.
4. Use **Run Tick Now** to send due steps immediately.
5. Use **Simulate Reply** to exercise the real Groq classification pipeline with any of the 41 samples or a custom reply.
6. Open **Needs Attention** for disputes, unpaid confirmations, expired promises, and no-reply escalations.
7. Use **All Invoices** to inspect email threads and edit a test email address.
8. Use **Reset Demo** to restore the database from `invoices.csv`.

With `SECONDS_PER_DAY=10`, a full playbook cycle sends step 1 at once, step 2 after 30 seconds, step 3 after 40 more seconds, then escalates after the configured 3-simulated-day grace period.

## Verification

Run the 41-case Groq classifier evaluation:

```powershell
cd backend
.\\.venv\\Scripts\\Activate.ps1
python test_sample_replies.py
```

Build the frontend:

```powershell
cd frontend
npm run build
```

## How It Works

- **Matching:** `email_service.py` matches replies using IMAP thread headers, explicit `INV-*` tags, plus-address recipient tags, and the customer's sender email.
- **Classification:** `classifier.py` sends the reply and matched invoice context to Groq and requires a structured `promise_to_pay`, `dispute`, `paid`, or `other` result.
- **Execution:** `executor.py` deduplicates messages, stores inbound email threads, and applies one classification across each matched invoice.
- **State transitions:** `state_machine.py` controls chasing, promised, disputed, waiting-confirmation, no-reply, promise-expired, paid, and closed states plus allowed human actions.
- **Scheduler:** `main.py` runs one in-process async loop. `agent.py` sends due emails, flags silence and expired promises, and polls IMAP.
- **Persistence:** SQLite stores invoices, emails, activities, and runtime settings. The database is not committed to source control.

The agent reopens terminal states only through an explicit human action, and unmatched replies are retained as activity and inbound email records rather than silently discarded.
