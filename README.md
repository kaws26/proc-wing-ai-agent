# Follow-Up Agent

This project follows up overdue invoices by email, reads and classifies customer replies, updates invoice state, and sends cases needing a person to a small review workspace. It uses a configurable email playbook, Groq for reply classification, SQLite for local persistence, and includes a built-in mailbox for safe demos.

## Demo quick start

From a fresh checkout, these commands install dependencies and start both services:

```powershell
git clone https://github.com/kaws26/proc-wing-ai-agent.git
cd proc-wing-ai-agent
python setup.py
# Edit backend/.env: add a Groq API key and set SEND_REAL_EMAILS=false.
python start.py
```

`setup.py` creates the backend virtual environment, installs Python and frontend dependencies, and creates `backend/.env` from the example if needed. The `.env` edit is required for AI reply classification and keeps the demo from sending external email.

Expected startup addresses:

```text
http://localhost:5173       AR workspace
http://localhost:5173/mail  built-in mailbox
http://127.0.0.1:8000/docs  API documentation
```

In the workspace, start chasing pending invoices, run a tick to save the first reminders to the local mailbox, then choose **Simulate reply** and submit a sample. The expected result is a matched invoice, a Groq classification, and a status or activity update. The sample and result depend on the selected reply and configured model. A fresh database loads 43 invoices.

## What it does

- Sends the day 0, day 3, and day 7 email steps from [`playbook.json`](playbook.json); the timing can be accelerated. Implemented in `backend/app/agent.py`, `backend/app/email_service.py`, and `backend/app/state_machine.py`.
- Reads unseen messages from the configured IMAP inbox, matches replies to invoices, and classifies them through Groq. Implemented in `backend/app/email_service.py`, `backend/app/classifier.py`, and `backend/app/executor.py`.
- Stops chasing on promises, disputes, and paid claims; records replies that do not fit those categories and escalates silence. Implemented in `backend/app/state_machine.py`.
- Provides a human queue, searchable invoice list, invoice detail pages, and activity history. Implemented in `frontend/src/App.jsx` and `backend/app/routes.py`.
- Provides real SMTP/IMAP mode and a local-only built-in mailbox at `/mail`, with Admin and invoice-customer profiles. Customer-profile replies use the same classifier and invoice state machine. Implemented in `frontend/src/MailApp.jsx` and `backend/app/routes.py`.
- Seeds the 43 assignment invoices from `invoices.csv`; `sample_replies.md` contains 41 test replies.

## How it works

```text
invoices.csv + playbook.json
          |
          v
Start chasing --> scheduler tick --> render and send due reminder --> SQLite email/activity log
                                         ^                              |
                                         |                              v
                     IMAP unseen reply -- parse/dedupe/match --> Groq classifier
                                                                      |
                                              +-----------------------+-------------------+
                                              |                       |                   |
                                         promise/dispute/paid        other         silence/expired
                                              |                       |                   |
                                              +------------ SQLite state + activity -------+
                                                                      |
                                                                      v
                                                         AR workspace / Needs attention
```

1. The CSV seeds invoices as `pending`. Starting a chase sets an invoice to `chasing` and makes step 1 due immediately.
2. The scheduler reads due work from SQLite. It processes real-mode replies before selecting reminders, so a newly received promise or payment claim can prevent another reminder in that tick.
3. Outbound reminders are rendered from the playbook and saved with a message ID. Real mode sends them with SMTP; built-in mode stores them locally.
4. Real inbound mail is fetched from `INBOX` using IMAP `UNSEEN`. The reply is parsed, duplicate-checked, matched, and classified. A successful result updates the invoice and logs an activity. Customer-profile replies in the built-in mailbox enter the same reply processor without external IMAP.
5. A reviewer resolves a queue case, or the agent escalates after the promise date passes or the playbook and silence grace period expire.

### Invoice states and transitions

| State | Meaning and typical transition |
|---|---|
| `pending` | Seeded, not yet chased. Starting a chase moves it to `chasing`. |
| `chasing` | Follow-up is active. A promise moves it to `promised`; a dispute to `disputed`; a paid claim to `waiting_confirmation`; an `other` reply leaves the state unchanged. Silence after the final step and grace period moves it to `no_reply`. |
| `promised` | Promise date/amount are recorded and reminders stop. A date earlier than the current local date moves it to `promise_expired`. |
| `waiting_confirmation` | Customer says paid; a reviewer confirms payment (`paid`) or marks it not received (resume `chasing`). |
| `disputed` | Customer disputes the invoice; a reviewer resolves it (resume `chasing`) or closes it. |
| `promise_expired` | Promise date passed; a reviewer resumes chasing or closes it. |
| `no_reply` | Playbook and grace period elapsed without a qualifying reply; a reviewer resumes chasing or closes it. |
| `paid` | Human-confirmed payment. Agent classification does not change this terminal state. |
| `closed` | Human-closed invoice. Agent classification does not change this terminal state. |

Manual status changes are also available from the invoice page for every supported state. Manually setting `chasing` restarts the playbook from step 1; other manual changes stop scheduled sends. Every transition or manual edit is recorded in `activities` with actor, event type, summary, reason, and optional details (`backend/app/db.py`, `backend/app/state_machine.py`).

## Reply handling

`backend/app/classifier.py` prompts Groq for one of four intents and structured invoice/payment details. `backend/app/email_service.py` matches in this order: message thread headers, explicit `INV-*` references in subject/body, plus-address tags such as `you+inv101@gmail.com`, then sender email. Sender matching can select all invoices for that contact when the reply does not identify one.

| Customer reply | Agent behavior |
|---|---|
| Promise to pay | Records the promised date, amount (defaults to the invoice amount if omitted), and any payment reference; stops chasing. If the promise date passes, escalates to the workspace. |
| Dispute | Records the reason, stops chasing, and adds the invoice to the workspace. |
| Says already paid | Stops chasing and adds the invoice to the workspace for human payment confirmation. |
| Anything else | Saves the summary and raw reply, logs the classification, and leaves the current state/playbook unchanged. This includes requests to resend an invoice, out-of-office replies, “Unsubscribe,” and wrong-contact messages. |
| No match | Saves the inbound message and an unmatched activity entry; there is no invoice to put in the queue. |

The model returns a `confidence` value constrained to 0–1 and the value is stored in activity details. **There is no confidence threshold or low-confidence escalation today.** Malformed output is retried once; if it still fails, processing reports an error rather than applying a guessed state. Failed real IMAP replies remain unseen for a later retry. The simulator and built-in customer profiles require a configured Groq key too.

## Playbook and timing

`playbook.json` defines three steps at days 0, 3, and 7. After each successful send, the next step is scheduled relative to the preceding playbook day. After the final step, `SILENCE_GRACE_DAYS` determines when an unchanged `chasing` invoice becomes `no_reply`.

`SECONDS_PER_DAY` scales playbook delays; `POLL_INTERVAL_SECONDS` controls how often the background scheduler checks for work. Both can also be changed in **Follow-up settings**. With 10 seconds per simulated day, the scheduled gaps are about 30 seconds and 40 seconds, followed by a 30-second silence grace period: about 100 seconds from the first send to no-reply escalation, plus scheduler interval overhead. The Run tick button sends due work immediately. Promise expiry uses the machine's actual local calendar date; it is not accelerated by `SECONDS_PER_DAY`.

## Workspace

- **My queue:** Filters cases for paid claims, disputes, expired promises, and silence. Reviewers can confirm payment, mark it not received, resolve a dispute, resume chasing, or close the invoice with an optional note.
- **Customers & invoices:** Searches and filters all invoices, starts selected pending invoices, and opens an invoice detail page with billing/follow-up data, email thread, and activity history. The detail page can edit status, contact email, and promised date.
- **Activity:** Shows a filterable event history by actor, event type, or invoice.
- **Follow-up settings:** Starts/pauses the scheduler and changes email mode, playbook speed, polling interval, and silence grace period. Connected-service status is read from the environment configuration.
- **Built-in mail (`/mail`):** Switches between the AR Admin profile and invoice-customer profiles. Inbox, Sent, All mail, search, read state, compose, and reply are supported. Admin messages and simulated customer replies are local records; no external mail is sent from this UI. Customer replies are classified automatically.

## Setup and configuration

### Prerequisites

The clean-clone setup and build were verified with Python 3.15.3, Node.js 26.15.1, and npm 11.21.3 on Windows. The repository does not pin minimum runtime versions. Python dependencies are declared in `backend/requirements.txt`; frontend versions are locked by `frontend/package-lock.json`.

Run `python setup.py` from the repository root. It creates `backend/.venv`, installs `backend/requirements.txt`, copies `backend/.env.example` to `backend/.env` if missing, and runs `npm ci` in `frontend/`. Do not commit `backend/.env`.

Set `GROQ_API_KEY` for reply classification and the demo simulator. For real mode, configure a mailbox you control and set `TEST_EMAIL_OVERRIDE` to route assignment invoices away from their placeholder `.example.com` recipients.

| Variable | Purpose | Example value | Required |
|---|---|---|---|
| `GROQ_API_KEY` | Groq authentication for classification | `your_groq_api_key_here` | For classifying replies |
| `GROQ_MODEL` | Groq model name | `llama-3.3-70b-versatile` | No; default shown |
| `SMTP_HOST` | Outbound SMTP server | `smtp.gmail.com` | For real email sending |
| `SMTP_PORT` | SMTP port; 587 uses STARTTLS | `587` | For real email sending |
| `SMTP_USER` | SMTP login | `you@gmail.com` | For real email sending |
| `SMTP_PASS` | SMTP password/app password | `your_app_password` | For real email sending |
| `FROM_EMAIL` | Sender address; defaults to `SMTP_USER` | `you@gmail.com` | For real email sending |
| `FROM_NAME` | Display name for outbound reminders | `Accounts Receivable` | No |
| `IMAP_HOST` | Inbound IMAP server | `imap.gmail.com` | For real reply polling |
| `IMAP_PORT` | IMAP over SSL port | `993` | For real reply polling |
| `IMAP_USER` | IMAP login for the monitored inbox | `you@gmail.com` | For real reply polling |
| `IMAP_PASS` | IMAP password/app password | `your_app_password` | For real reply polling |
| `TEST_EMAIL_OVERRIDE` | Redirect assignment reminders to a controlled inbox; plus-tags identify invoices | `you@gmail.com` | Required by the workspace safety check for real sends |
| `SEND_REAL_EMAILS` | Initial delivery mode (`false` selects local sending) | `false` | No; see default in `.env.example` |
| `SECONDS_PER_DAY` | Simulated-day length in seconds | `10` | No; default shown |
| `POLL_INTERVAL_SECONDS` | Scheduler interval in seconds | `10` | No; default shown |
| `SILENCE_GRACE_DAYS` | Simulated days to wait after final reminder | `3` | No; default shown |
| `DB_PATH` | SQLite path, relative to `backend/` unless absolute | `data/followup.db` | No; default shown |
| `CORS_ORIGINS` | Allowed frontend origins, comma-separated | `http://localhost:5173,http://127.0.0.1:5173` | No; default shown |

Get a Groq key from [Groq Console](https://console.groq.com/keys). For Gmail, enable 2-Step Verification and create an [app password](https://myaccount.google.com/apppasswords); use it for the SMTP and IMAP password values. Gmail or Workspace policy may restrict app passwords. Keep keys out of source control and use a test mailbox, not customer addresses. Restart the backend after editing `.env`.

`backend/.env.example` currently sets `SEND_REAL_EMAILS=true`; set it to `false` for a local-only first run. The workspace **Email delivery mode** setting persists `real`/`dummy` in SQLite and synchronizes the legacy send flag. `TEST_EMAIL_OVERRIDE` changes recipients, not SMTP credentials or delivery mode.

## Running

From the repository root:

```powershell
python start.py
```

The script starts FastAPI at `127.0.0.1:8000` and Vite at `127.0.0.1:5173`; press `Ctrl+C` to stop both. In separate terminals, run `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload` from `backend/` and `npm run dev` from `frontend/`. API docs are at `/docs`.

For a local demo, set `SEND_REAL_EMAILS=false` or choose **Built-in mail** in settings before starting the agent. Start chasing, run a tick, then use **Simulate reply** to process one of the 41 entries in `sample_replies.md`. Simulation does not send an external email, but it does call Groq and therefore needs `GROQ_API_KEY`. `/mail` customer-profile replies likewise enter the normal classifier/state-machine path; Admin compose is local-only.

For real mode, configure SMTP, IMAP, and `TEST_EMAIL_OVERRIDE`, then select **Real email**. The agent sends reminders through SMTP and polls only `INBOX` unseen messages through IMAP. It checks up to 25 unseen messages per tick, with no age cutoff; old unread messages can be processed if they match. Use a dedicated test inbox. Manual tick is available from the UI or `POST /api/agent/tick`.

Reset sample data with **Reset demo data** in the workspace; this clears invoices, email records, and activities before reseeding from `invoices.csv`.

## Project structure

```text
Assignment.md                   Original take-home brief
invoices.csv                    43 seeded invoice records
playbook.json                   Reminder content and day offsets
sample_replies.md               41 customer reply examples
setup.py / start.py             Install and launch both services
backend/
  .env.example                  Environment variable template
  requirements.txt              Python dependency ranges
  app/
    main.py                     FastAPI app and in-process scheduler
    routes.py                   Workspace, demo, settings, and mail APIs
    agent.py                    Tick order: replies, due mail, escalations
    email_service.py            SMTP, IMAP, parsing, and invoice matching
    classifier.py               Groq prompt, JSON validation, normalization
    executor.py                 Deduplicate, match, classify, persist, execute
    state_machine.py            Invoice transitions and reviewer actions
    db.py / seeder.py           SQLite schema, activity log, CSV/playbook loading
    clock.py / models.py        Date helpers and typed request/result models
tests/
  unit/                          State-cycle component smoke test
  integration/                   Scheduler and built-in mailbox tests
  e2e/                           Live sample-reply Groq evaluation
  README.md                      Test groups and conventions
test.py                          Cross-platform standard-library test runner
frontend/
  src/App.jsx                   AR workspace and invoice details
  src/MailApp.jsx               Built-in Admin/customer mailbox
  src/*.css                     Workspace and mailbox styles
  package.json / package-lock.json
```

## Design decisions and trade-offs

- **FastAPI + one in-process scheduler:** keeps local setup simple and exposes both API and workspace operations. It is not a distributed worker; run one backend instance for this demo.
- **SQLite:** no separate database service is needed, and invoice state, email rows, settings, and audit events survive restarts. It is a single-machine demo store, not a production multi-tenant database.
- **Groq structured JSON:** one prompt returns an intent and extracted invoice/payment fields. This keeps execution in deterministic Python state transitions, but classification still depends on a remote model and its availability.
- **Standard-library SMTP/IMAP:** avoids an additional email SDK. The trade-off is polling unseen messages rather than receiving webhooks.
- **React + Vite:** supports a fast local single-page workspace and `/mail` UI; the development server proxies API requests to FastAPI.
- **Built-in mailbox:** allows local send/reply flows without SMTP quotas. It simulates customer identity and mail; it is not an authenticated email client.

## Safety and reliability

- Inbound duplicates are checked by `Message-ID`; the email table also has a unique message ID. IMAP fetch uses `BODY.PEEK[]` and marks a message seen only after successful processing. Processing errors are logged and leave the message unread for retry.
- The scheduler has a per-process tick lock. SQLite transactions roll back on exceptions. These protections do not provide distributed locking or exactly-once SMTP delivery.
- Real sends require configured SMTP. The workspace additionally requires a test-recipient override before starting real sends. Backend sending refuses assignment placeholder domains without an override. Keep real mode off until a controlled recipient is configured.
- The model output is schema-validated and retried once when malformed. The numeric confidence is recorded but not used to gate status changes. There is no low-confidence queue or special stop-mailing handling.
- Customer reply text is external, untrusted input. It is placed in the classifier prompt and only the validated result reaches the fixed state machine; the code has no explicit prompt-injection defense or adversarial test suite. Do not treat model output as proof of payment or dispute validity.
- SQLite stores invoice contact details and email bodies as local plaintext. No login, role-based authorization, encryption-at-rest, retention policy, or automated deletion is implemented. Groq receives the reply and invoice context for classification; review its data policy before using real customer data.
- For unmatched replies, the raw message and an activity record are retained. The UI binds to loopback by default; do not expose this demo directly to a public network.

## Testing

Run the complete offline Python suite from the repository root:

```powershell
python test.py
```

The runner uses the `backend/.venv` created by setup when available, checks Python dependencies, clears email credentials for offline runs, and skips the network-dependent Groq evaluation by default. It supports `--unit`, `--integration`, `--e2e`, `--fast`, `-k <pattern>`, `-v`, and `--coverage`. Group options can be combined. `--coverage` uses Python's standard-library `trace` module and writes reports to `coverage/`.

Examples:

```powershell
python test.py --unit
python test.py --integration
python test.py --e2e
# PowerShell: set the environment variable before opting in to Groq API usage.
$env:GROQ_API_KEY = "your_groq_api_key_here"
python test.py --e2e --network
python test.py -k local_state -v
python test.py --coverage
```

`--e2e` skips the live 41-sample Groq evaluation unless `--network` is explicitly supplied. The live evaluation requires `GROQ_API_KEY` in the process environment (the runner does not load keys from `backend/.env` for network tests), uses external API quota, and never sends SMTP/IMAP mail. The offline tests cover tick ordering, local mailbox/profile behavior with the classifier mocked, and a state-machine cycle including manual changes.

The frontend has no test runner; verify its production build separately:

```powershell
cd frontend
npm run build
```

There are no live SMTP/IMAP integration tests. A successful frontend build does not verify external email-provider behavior or Groq classification quality.

## Limitations and future work

- `other` includes out-of-office, unsubscribe/stop-email, and wrong-contact replies; all are logged and the playbook continues. There is no suppression list or contact-change workflow.
- Confidence is retained for review but has no threshold. Low-confidence classifications can still change state.
- The live 41-sample Groq evaluation is model-dependent; no provider result is assumed by the offline suite.
- Real SMTP delivery, real IMAP polling, and real provider credentials were not exercised in this README verification.
- Customer profiles in `/mail` are generated from invoice contacts, not authenticated user accounts. Mailbox data is only a local simulation.
- The scheduler is one process; SQLite data has no built-in backup, migration framework, retention policy, or multi-user access control.
- Follow-up timing is accelerated, but promise-date expiry uses the actual local calendar date. Attachments are not processed as payment evidence.

Possible next steps are authenticated reviewer/customer access, configurable category policies and confidence review, opt-out/contact-update workflows, provider integration tests, and a persistent background queue.

## Troubleshooting

1. **`python` or `npm` is not found:** install Python and Node.js/npm, open a new terminal, and confirm `python --version` and `npm --version` work before running `python setup.py`.
2. **The reply simulator says Groq is not configured:** put a valid `GROQ_API_KEY` in `backend/.env`, restart the backend, and check **Follow-up settings**. A missing key prevents classification but not workspace browsing.
3. **The page loads but API calls fail:** keep both services running; confirm FastAPI is at `127.0.0.1:8000` and Vite at `127.0.0.1:5173`. Check the backend terminal and `http://127.0.0.1:8000/api/health`.
4. **Real sending is blocked or uses placeholder addresses:** use dummy mode for a local demo. For real mode, set SMTP credentials and `TEST_EMAIL_OVERRIDE` to a mailbox you control, then restart the backend.
5. **Gmail authentication or inbound replies fail:** use a Gmail app password rather than the account password, check SMTP/IMAP host and ports, enable IMAP for the mailbox, and confirm replies arrive in `INBOX` as unseen messages.

## Author and submission notes

**Author:** Kawaljeet Singh<br>
**Assignment:** Follow-Up Agent — AI invoice follow-up take-home submission
