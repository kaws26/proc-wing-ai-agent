import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  Clock3,
  FileText,
  ListTodo,
  Mail,
  Menu,
  MessageSquareText,
  Pause,
  Play,
  RotateCcw,
  Send,
  Settings2,
  X,
} from "lucide-react";

const ATTENTION_LABELS = {
  waiting_confirmation: "Says paid",
  disputed: "Dispute",
  promise_expired: "Promise date passed",
  no_reply: "No reply",
};

const INVOICE_STATUSES = [
  "pending",
  "chasing",
  "promised",
  "waiting_confirmation",
  "disputed",
  "promise_expired",
  "no_reply",
  "paid",
  "closed",
];

async function api(path, options) {
  const response = await fetch(path, {
    headers: options?.body ? { "Content-Type": "application/json" } : undefined,
    ...options,
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      detail = body.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return response.json();
}

function formatInr(value) {
  return `₹${Number(value || 0).toLocaleString("en-IN")}`;
}

function formatTime(value) {
  if (!value) return "-";
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function StatusBadge({ status }) {
  return <span className={`status-badge status-${status}`}>{status.replaceAll("_", " ")}</span>;
}

function AttentionCard({ invoice, onAction, busy = false }) {
  const [rawOpen, setRawOpen] = useState(false);
  const reason = ATTENTION_LABELS[invoice.status] || invoice.status;
  const closeAction = () => {
    const note = window.prompt("Close invoice with a note (optional):", "");
    if (note === null) return;
    onAction(invoice.invoice_no, "close", note);
  };

  return (
    <article className="attention-card">
      <div className="attention-main">
        <div>
          <span className="invoice-no">{invoice.invoice_no}</span>
          <h3>{invoice.customer}</h3>
        </div>
        <strong className="amount">{formatInr(invoice.amount_inr)}</strong>
      </div>
      <div className="reason-line">
        <span className="reason-badge">{reason}</span>
        {invoice.attention_reason === "dispute" && invoice.dispute_reason && (
          <span>{invoice.dispute_reason}</span>
        )}
      </div>
      {invoice.last_reply_summary && (
        <p className="reply-summary">{invoice.last_reply_summary}</p>
      )}
      <div className="reply-facts">
        {invoice.promised_date && <span>Promised: {invoice.promised_date}</span>}
        {invoice.promised_amount && <span>Amount: {formatInr(invoice.promised_amount)}</span>}
        {invoice.payment_reference && <span>UTR/ref: {invoice.payment_reference}</span>}
      </div>
      {invoice.last_reply_raw && (
        <>
          <button className="text-button" onClick={() => setRawOpen((open) => !open)}>
            {rawOpen ? "Hide" : "View"} raw reply
          </button>
          {rawOpen && <pre className="raw-reply">{invoice.last_reply_raw}</pre>}
        </>
      )}
      <div className="card-actions">
        {invoice.status === "waiting_confirmation" && (
          <>
            <button className="primary" disabled={busy} onClick={() => onAction(invoice.invoice_no, "confirm_paid")}>Confirm Paid</button>
            <button disabled={busy} onClick={() => onAction(invoice.invoice_no, "not_received")}>Not Received (Resume)</button>
          </>
        )}
        {invoice.status === "disputed" && (
          <>
            <button className="primary" disabled={busy} onClick={() => onAction(invoice.invoice_no, "resolve_dispute")}>Mark Resolved (Resume)</button>
            <button disabled={busy} onClick={closeAction}>Close Invoice</button>
          </>
        )}
        {(invoice.status === "promise_expired" || invoice.status === "no_reply") && (
          <>
            <button className="primary" disabled={busy} onClick={() => onAction(invoice.invoice_no, "resume_chasing")}>Resume Chasing</button>
            <button disabled={busy} onClick={closeAction}>Close Invoice</button>
          </>
        )}
      </div>
    </article>
  );
}

function TestReplyModal({ open, onClose, onSubmit }) {
  const [samples, setSamples] = useState([]);
  const [mode, setMode] = useState("sample");
  const [sampleId, setSampleId] = useState("");
  const [invoiceNo, setInvoiceNo] = useState("");
  const [fromEmail, setFromEmail] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState(null);

  useEffect(() => {
    if (open) {
      api("/api/demo/sample-replies")
        .then(setSamples)
        .catch((error) => setResult({ error: `Could not load sample replies: ${error.message}` }));
      setResult(null);
    }
  }, [open]);

  const selectedSample = samples.find((sample) => sample.id === Number(sampleId));
  if (!open) return null;

  const submit = async () => {
    setSubmitting(true);
    setResult(null);
    try {
      const payload = mode === "sample"
        ? { sample_id: Number(sampleId), invoice_no: invoiceNo || null }
        : { invoice_no: invoiceNo || null, from_email: fromEmail || null, subject: subject || null, body };
      const data = await onSubmit(payload);
      setResult(data);
    } catch (error) {
      setResult({ error: error.message });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="modal">
        <div className="modal-header">
          <h2>Simulate Customer Reply</h2>
          <button className="icon-button" onClick={onClose}>×</button>
        </div>
        <div className="segmented">
          <button className={mode === "sample" ? "active" : ""} onClick={() => setMode("sample")}>Sample reply</button>
          <button className={mode === "custom" ? "active" : ""} onClick={() => setMode("custom")}>Custom reply</button>
        </div>
        {mode === "sample" ? (
          <>
            <label>
              Reply
              <select value={sampleId} onChange={(event) => setSampleId(event.target.value)}>
                <option value="">Select one of 41 samples</option>
                {samples.map((sample) => (
                  <option key={sample.id} value={sample.id}>#{sample.id} — {sample.customer}</option>
                ))}
              </select>
            </label>
            {selectedSample && (
              <div className="sample-preview">
                <div><strong>Sample #{selectedSample.id} · {selectedSample.customer}</strong><span>{selectedSample.invoice_nos.join(", ") || "No invoice tag"}</span></div>
                <pre>{selectedSample.body}</pre>
              </div>
            )}
          </>
        ) : (
          <>
            <label>From email<input value={fromEmail} onChange={(event) => setFromEmail(event.target.value)} placeholder="customer@example.com" /></label>
            <label>Subject<input value={subject} onChange={(event) => setSubject(event.target.value)} placeholder="Re: Invoice follow-up" /></label>
            <label>Body<textarea value={body} onChange={(event) => setBody(event.target.value)} rows={5} /></label>
          </>
        )}
        <label>Invoice number (optional)<input value={invoiceNo} onChange={(event) => setInvoiceNo(event.target.value)} placeholder="INV-101" /></label>
        {result && (
          <div className={result.error ? "form-error" : "form-result"}>
            {result.error ? result.error : (
              <>
                <strong>Matched {result.matched_invoice_nos?.join(", ") || "no invoices"} · {result.classification?.intent || "unmatched"}</strong>
                {result.classification && <p>{result.classification.summary}</p>}
                {result.classification?.promised_date && <small>Promised date: {result.classification.promised_date}</small>}
                {result.classification?.promised_amount != null && <small> · Amount: {formatInr(result.classification.promised_amount)}</small>}
                {result.classification?.payment_reference && <small><br />Payment reference: {result.classification.payment_reference}</small>}
                {result.classification?.dispute_reason && <small><br />Dispute: {result.classification.dispute_reason}</small>}
                {result.outcomes?.map((outcome) => <small className="reply-outcome" key={outcome.invoice_no}>{outcome.invoice_no}: {outcome.previous_status} → {outcome.new_status}</small>)}
              </>
            )}
          </div>
        )}
        <div className="modal-actions">
          <button onClick={onClose}>Close</button>
          <button className="primary" disabled={submitting || (mode === "sample" ? !sampleId : !body.trim())} onClick={submit}>
            {submitting ? "Processing..." : "Send Reply"}
          </button>
        </div>
      </div>
    </div>
  );
}

function InvoicePage({ detail, onUpdate, busy }) {
  const [email, setEmail] = useState(detail?.invoice.contact_email || "");
  const [promisedDate, setPromisedDate] = useState(detail?.invoice.promised_date || "");

  useEffect(() => {
    setEmail(detail?.invoice.contact_email || "");
    setPromisedDate(detail?.invoice.promised_date || "");
  }, [detail?.invoice.invoice_no, detail?.invoice.contact_email, detail?.invoice.promised_date]);

  if (!detail) return null;
  const { invoice, emails, activities } = detail;
  return (
    <section className="invoice-detail">
      <header className="invoice-detail-hero surface-panel">
        <div>
          <p className="workspace-eyebrow">INVOICE PROFILE</p>
          <div className="invoice-detail-ident">
            <span className="invoice-no">{invoice.invoice_no}</span>
            <StatusBadge status={invoice.status} />
          </div>
          <h2>{invoice.customer}</h2>
          <p>{invoice.contact_name} <span>·</span> {invoice.contact_email}</p>
        </div>
        <label className="status-control">
          Invoice status
          <select
            value={invoice.status}
            disabled={busy}
            onChange={(event) => onUpdate(invoice.invoice_no, { status: event.target.value })}
          >
            {INVOICE_STATUSES.map((status) => (
              <option key={status} value={status}>{status.replaceAll("_", " ")}</option>
            ))}
          </select>
          <small>Manual changes are recorded in the activity history.</small>
        </label>
      </header>

      <div className="invoice-detail-layout">
        <div className="invoice-detail-main">
          <section className="surface-panel detail-section">
            <div className="detail-section-heading">
              <div><h2>Invoice details</h2><p>Billing, follow-up, and payment information.</p></div>
              <strong className="detail-total">{formatInr(invoice.amount_inr)}</strong>
            </div>
            <dl className="detail-fields">
              <div><dt>Invoice date</dt><dd>{invoice.invoice_date || "-"}</dd></div>
              <div><dt>Due date</dt><dd>{invoice.due_date || "-"}</dd></div>
              <div><dt>Contact person</dt><dd>{invoice.contact_name || "-"}</dd></div>
              <div><dt>Contact email</dt><dd>{invoice.contact_email || "-"}</dd></div>
              <div><dt>Follow-up step</dt><dd>{invoice.status === "chasing" ? `${invoice.current_step}/3` : "-"}</dd></div>
              <div><dt>Chasing started</dt><dd>{formatTime(invoice.chasing_started_at)}</dd></div>
              <div><dt>Last email sent</dt><dd>{formatTime(invoice.last_sent_at)}</dd></div>
              <div><dt>Next follow-up</dt><dd>{formatTime(invoice.next_send_at)}</dd></div>
              <div><dt>Promised date</dt><dd>{invoice.promised_date || "-"}</dd></div>
              <div><dt>Promised amount</dt><dd>{invoice.promised_amount != null ? formatInr(invoice.promised_amount) : "-"}</dd></div>
              <div><dt>Payment reference</dt><dd>{invoice.payment_reference || "-"}</dd></div>
              <div><dt>Last updated</dt><dd>{formatTime(invoice.updated_at)}</dd></div>
              {invoice.attention_reason && <div><dt>Attention reason</dt><dd>{invoice.attention_reason.replaceAll("_", " ")}</dd></div>}
              {invoice.dispute_reason && <div><dt>Dispute details</dt><dd>{invoice.dispute_reason}</dd></div>}
              {invoice.resolution_note && <div><dt>Resolution note</dt><dd>{invoice.resolution_note}</dd></div>}
            </dl>
            {invoice.last_reply_summary && (
              <div className="invoice-reply-summary">
                <strong>Latest reply summary</strong>
                <p>{invoice.last_reply_summary}</p>
                {invoice.last_reply_raw && <details><summary>View original reply</summary><pre>{invoice.last_reply_raw}</pre></details>}
              </div>
            )}
          </section>

          <section className="surface-panel detail-section">
            <div className="detail-section-heading">
              <div><h2>Email thread</h2><p>{emails.length} message{emails.length === 1 ? "" : "s"} linked to this invoice.</p></div>
            </div>
            {emails.length === 0 ? <p className="muted detail-empty">No emails yet.</p> : (
              <div className="invoice-email-thread">
                {emails.map((item) => (
                  <article className={`email-item ${item.direction}`} key={item.id}>
                    <div className="email-item-meta">
                      <strong>{item.direction === "outbound" ? "Sent by ProcWing" : "Customer reply"}</strong>
                      <time>{formatTime(item.created_at)}</time>
                    </div>
                    <b>{item.subject}</b>
                    <p className="email-addresses">From {item.from_email} · To {item.to_email}</p>
                    <pre>{item.body}</pre>
                  </article>
                ))}
              </div>
            )}
          </section>

          <section className="surface-panel detail-section">
            <div className="detail-section-heading">
              <div><h2>Activity history</h2><p>Status changes, agent actions, and invoice updates.</p></div>
            </div>
            {activities.length === 0 ? <p className="muted detail-empty">No activity recorded yet.</p> : (
              <div className="invoice-activity">
                {activities.map((item) => (
                  <article className="mini-activity" key={item.id}>
                    <div><StatusBadge status={item.actor} /><span>{formatTime(item.created_at)}</span></div>
                    <strong>{item.summary}</strong>
                    <p>{item.reason}</p>
                  </article>
                ))}
              </div>
            )}
          </section>
        </div>

        <aside className="invoice-detail-sidebar">
          <section className="surface-panel detail-section">
            <div className="detail-section-heading"><div><h2>Contact details</h2><p>Update the invoice recipient.</p></div></div>
            <label className="email-edit">
              Email address
              <div>
                <input value={email} onChange={(event) => setEmail(event.target.value)} />
                <button className="primary" disabled={busy} onClick={() => onUpdate(invoice.invoice_no, { contact_email: email })}>Save</button>
              </div>
            </label>
          </section>
          {["promised", "promise_expired"].includes(invoice.status) && (
            <section className="surface-panel detail-section">
              <div className="detail-section-heading"><div><h2>Payment promise</h2><p>Keep the expected payment date current.</p></div></div>
              <label className="email-edit">
                Promised payment date
                <div>
                  <input
                    type="date"
                    value={promisedDate || ""}
                    onChange={(event) => setPromisedDate(event.target.value)}
                  />
                  <button
                    className="primary"
                    disabled={busy}
                    onClick={() => onUpdate(invoice.invoice_no, { promised_date: promisedDate })}
                  >
                    Save
                  </button>
                </div>
              </label>
            </section>
          )}
        </aside>
      </div>
    </section>
  );
}

export default function App() {
  const [activeTab, setActiveTab] = useState("attention");
  const [summary, setSummary] = useState(null);
  const [settings, setSettings] = useState(null);
  const [health, setHealth] = useState(null);
  const [invoices, setInvoices] = useState([]);
  const [activities, setActivities] = useState([]);
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [activityFilter, setActivityFilter] = useState({ actor: "", event_type: "", invoice_no: "" });
  const [selectedInvoices, setSelectedInvoices] = useState([]);
  const [queueFilter, setQueueFilter] = useState("all");
  const [replyModal, setReplyModal] = useState(false);
  const [invoicePage, setInvoicePage] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [nextSummary, nextSettings, nextHealth, nextInvoices, nextActivity] = await Promise.all([
        api("/api/summary"),
        api("/api/settings"),
        api("/api/health"),
        api("/api/invoices"),
        api("/api/activity?limit=200"),
      ]);
      setSummary(nextSummary);
      setSettings(nextSettings);
      setHealth(nextHealth);
      setInvoices(nextInvoices);
      setActivities(nextActivity.items);
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    const invoiceNo = invoicePage?.invoice?.invoice_no;
    if (!invoiceNo) return undefined;
    const timer = window.setInterval(async () => {
      try {
        setInvoicePage(await api(`/api/invoices/${encodeURIComponent(invoiceNo)}`));
      } catch (err) {
        setError(err.message);
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [invoicePage?.invoice?.invoice_no]);

  const attention = useMemo(
    () => invoices.filter((invoice) => invoice.needs_attention),
    [invoices],
  );
  const filteredInvoices = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return invoices.filter((invoice) =>
      (!statusFilter || invoice.status === statusFilter) &&
      (!needle ||
        invoice.customer.toLowerCase().includes(needle) ||
        invoice.contact_email.toLowerCase().includes(needle) ||
        invoice.invoice_no.toLowerCase().includes(needle))
    );
  }, [invoices, search, statusFilter]);

  const runAction = async (invoiceNo, action, note) => {
    setBusy(invoiceNo);
    try {
      await api(`/api/invoices/${encodeURIComponent(invoiceNo)}/action`, {
        method: "POST",
        body: JSON.stringify({ action, note: note || null }),
      });
      setError("");
      setNotice(`${action.replaceAll("_", " ")} completed for ${invoiceNo}.`);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };

  const updateSettings = async (patch) => {
    if (
      (patch.agent_running === true && settings?.email_mode === "real") ||
      (patch.email_mode === "real" && settings?.agent_running)
    ) {
      if (!ensureSafeSending()) return;
    }
    try {
      const next = await api("/api/settings", { method: "PATCH", body: JSON.stringify(patch) });
      setSettings(next);
      setError("");
      setNotice("Agent settings updated.");
      await refresh();
    } catch (err) {
      setError(err.message);
    }
  };

  const ensureSafeSending = () => {
    if (settings?.email_mode !== "real") return true;
    if (!health?.smtp_configured) {
      setError("Real sending is enabled, but SMTP is not configured. Configure SMTP in backend/.env or turn off real sending in Follow-up settings.");
      setActiveTab("settings");
      return false;
    }
    if (!health?.test_email_override_set) {
      setError("Sending was blocked: TEST_EMAIL_OVERRIDE is empty. Set it in backend/.env to route these sample invoices to your inbox, restart the backend, and confirm it appears in Follow-up settings.");
      setActiveTab("settings");
      return false;
    }
    return true;
  };

  const startChasing = async (invoiceNos = []) => {
    if (settings?.agent_running && !ensureSafeSending()) return;
    setBusy("all");
    try {
      const result = await api("/api/invoices/start-chasing", {
        method: "POST",
        body: JSON.stringify({ invoice_nos: invoiceNos, auto_start_agent: false }),
      });
      setSelectedInvoices([]);
      setError("");
      setNotice(`${result.started_count} invoice${result.started_count === 1 ? "" : "s"} queued for chasing${result.skipped?.length ? ` · ${result.skipped.length} skipped` : ""}.`);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };

  const runTick = async () => {
    if (!ensureSafeSending()) return;
    setBusy("tick");
    try {
      const result = await api("/api/agent/tick", { method: "POST" });
      await refresh();
      const tickNotice = `Tick complete · ${result.emails_sent || 0} emails sent · ${result.replies_processed || 0} replies processed · ${result.silence_escalated || 0} silence escalations · ${result.promises_expired || 0} expired promises.`;
      setNotice(tickNotice);
      setError(result.errors?.length ? result.errors.join(" · ") : "");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };

  const resetDemo = async () => {
    if (!window.confirm("Reset all invoices, emails, and activity?")) return;
    setBusy("reset");
    try {
      await api("/api/demo/reset", { method: "POST" });
      setSelectedInvoices([]);
      setInvoicePage(null);
      setNotice("Demo data reset.");
      setError("");
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };

  const openInvoice = async (invoiceNo) => {
    try {
      setInvoicePage(await api(`/api/invoices/${encodeURIComponent(invoiceNo)}`));
    } catch (err) {
      setError(err.message);
    }
  };

  const updateInvoice = async (invoiceNo, patch) => {
    setBusy(invoiceNo);
    try {
      await api(`/api/invoices/${encodeURIComponent(invoiceNo)}`, { method: "PATCH", body: JSON.stringify(patch) });
      setInvoicePage(await api(`/api/invoices/${encodeURIComponent(invoiceNo)}`));
      setError("");
      setNotice(`Updated ${invoiceNo}.`);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };

  const activityItems = useMemo(() => activities.filter((item) =>
    (!activityFilter.actor || item.actor === activityFilter.actor) &&
    (!activityFilter.event_type || item.event_type === activityFilter.event_type) &&
    (!activityFilter.invoice_no || item.invoice_no?.toLowerCase().includes(activityFilter.invoice_no.toLowerCase()))
  ), [activities, activityFilter]);

  const eventTypes = useMemo(() => [...new Set(activities.map((item) => item.event_type))].sort(), [activities]);
  const visibleAttention = useMemo(() => {
    if (queueFilter === "all") return attention;
    const filterStatuses = {
      paid: ["waiting_confirmation"],
      disputes: ["disputed"],
      promises: ["promise_expired"],
      silence: ["no_reply"],
    };
    return attention.filter((invoice) => filterStatuses[queueFilter]?.includes(invoice.status));
  }, [attention, queueFilter]);

  const pageMeta = {
    attention: ["My queue", "The cases that need your judgment. Routine follow-ups keep moving in the background."],
    invoices: ["Customers & invoices", "Search balances, review the email thread, and manage active follow-ups."],
    activity: ["Activity", "A complete, filterable history of agent and human actions."],
    settings: ["Follow-up settings", "Control the agent schedule, email delivery, and demo timing."],
  }[activeTab];
  const currentPageMeta = invoicePage
    ? [invoicePage.invoice.invoice_no, `Invoice details for ${invoicePage.invoice.customer}.`]
    : pageMeta;

  const navigation = [
    { id: "attention", label: "My queue", icon: ListTodo, badge: attention.length },
    { id: "invoices", label: "Customers & invoices", icon: FileText },
    { id: "activity", label: "Activity", icon: Activity },
  ];

  const navigate = (view) => {
    setActiveTab(view);
    setInvoicePage(null);
    setMobileNavOpen(false);
  };

  return (
    <div className="app-shell">
      {mobileNavOpen && <button className="mobile-nav-scrim" onClick={() => setMobileNavOpen(false)} aria-label="Close navigation" />}
      <aside className={`sidebar ${mobileNavOpen ? "sidebar-open" : ""}`}>
        <div className="sidebar-brand">
          <div className="brand-mark">
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path d="M4 17L10 7L14 13L20 5" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
              <circle cx="20" cy="5" r="2" fill="currentColor" />
            </svg>
          </div>
          <div><strong>ProcWing</strong><span>AR Agent</span></div>
          <button className="sidebar-close" onClick={() => setMobileNavOpen(false)} aria-label="Close navigation"><X size={17} /></button>
        </div>
        <button className="quick-ask" onClick={() => setReplyModal(true)}>
          <MessageSquareText size={15} /><span>Simulate a customer reply</span><ArrowUpRight size={14} />
        </button>
        <nav className="sidebar-nav" aria-label="Primary navigation">
          <p className="nav-section-label">WORKSPACE</p>
          {navigation.map(({ id, label, icon: Icon, badge }) => (
            <button key={id} className={`nav-item ${activeTab === id ? "active" : ""}`} onClick={() => navigate(id)}>
              <Icon size={17} strokeWidth={1.8} /><span>{label}</span>
              {badge > 0 && <span className="nav-count">{badge}</span>}
            </button>
          ))}
          <a className="nav-item" href="/mail">
            <Mail size={17} strokeWidth={1.8} /><span>Built-in mail</span>
          </a>
          <p className="nav-section-label manage-label">MANAGE AGENT</p>
          <button className={`nav-item ${activeTab === "settings" ? "active" : ""}`} onClick={() => navigate("settings")}>
            <Settings2 size={17} strokeWidth={1.8} /><span>Follow-up settings</span>
          </button>
        </nav>
        <div className="sidebar-footer">
          <div className="user-profile">
            <span className="user-avatar">A</span>
            <span><strong>Accounts receivable</strong><small>Workspace</small></span>
          </div>
          <button className="reset-link" onClick={resetDemo} disabled={busy === "reset"}>
            <RotateCcw size={14} />Reset demo data
          </button>
        </div>
      </aside>

      <div className="main-column">
        <header className="workspace-header">
          <div className="mobile-brand-row">
            <button className="mobile-menu" onClick={() => setMobileNavOpen(true)} aria-label="Open navigation"><Menu size={19} /></button>
            <div className="mobile-brand"><strong>ProcWing</strong><span>AR Agent</span></div>
          </div>
          <div className="header-status">
            <span className={`live-indicator ${settings?.agent_running ? "running" : ""}`} />
            <span>{settings?.agent_running ? "Agent running" : "Agent paused"}</span>
            <span className="header-separator" />
            <span className="header-sync">Live · refreshes every 5 sec</span>
          </div>
          <div className="header-actions">
            <button className="button secondary-button" onClick={runTick} disabled={busy === "tick"}>
              <Play size={14} />{busy === "tick" ? "Running…" : "Run tick"}
            </button>
            <button className="button primary-button" onClick={() => setReplyModal(true)}>
              <MessageSquareText size={14} />Simulate reply
            </button>
            <button
              className={`button ${settings?.agent_running ? "secondary-button" : "primary-button"}`}
              onClick={() => updateSettings({ agent_running: !settings?.agent_running })}
            >
              {settings?.agent_running ? <Pause size={14} /> : <Play size={14} />}
              {settings?.agent_running ? "Pause agent" : "Start agent"}
            </button>
          </div>
        </header>

        <main className="main-content">
          {error && <div className="global-error" role="alert">{error}<button onClick={() => setError("")} aria-label="Dismiss error"><X size={15} /></button></div>}
          {notice && <div className="global-notice" role="status">{notice}<button onClick={() => setNotice("")} aria-label="Dismiss notification"><X size={15} /></button></div>}
          <div className="page-heading">
            <div>
              <p className="workspace-eyebrow">MEERA’S WORKSPACE</p>
              <h1>{currentPageMeta[0]}</h1>
              <p className="page-description">{currentPageMeta[1]}</p>
            </div>
            {invoicePage ? (
              <button className="button secondary-button" onClick={() => setInvoicePage(null)}>Back to workspace</button>
            ) : activeTab === "attention" && (
              <button className="button primary-button" onClick={() => startChasing()} disabled={busy === "all"}>
                <Send size={14} />{busy === "all" ? "Starting…" : "Start chasing pending"}
              </button>
            )}
          </div>

          {invoicePage && <InvoicePage detail={invoicePage} onUpdate={updateInvoice} busy={busy === invoicePage.invoice.invoice_no} />}

          {!invoicePage && activeTab === "attention" && (
            <>
              <section className="queue-metrics">
                <article className="metric-card">
                  <span className="metric-icon accent-icon"><ListTodo size={17} /></span>
                  <span><small>Needs your attention</small><strong>{summary?.needs_attention_count ?? attention.length}</strong></span>
                </article>
                <article className="metric-card">
                  <span className="metric-icon danger-icon"><AlertTriangle size={17} /></span>
                  <span><small>Disputes</small><strong>{summary?.counts_by_status.disputed || 0}</strong></span>
                </article>
                <article className="metric-card">
                  <span className="metric-icon info-icon"><CheckCircle2 size={17} /></span>
                  <span><small>Payment confirmation</small><strong>{summary?.counts_by_status.waiting_confirmation || 0}</strong></span>
                </article>
                <article className="metric-card">
                  <span className="metric-icon warn-icon"><Clock3 size={17} /></span>
                  <span><small>Promises / silence</small><strong>{(summary?.counts_by_status.promise_expired || 0) + (summary?.counts_by_status.no_reply || 0)}</strong></span>
                </article>
              </section>
              <section className="surface-panel queue-panel">
                <div className="panel-heading">
                  <div><h2>Needs your attention</h2><p>Review the customer context and choose the next action.</p></div>
                  <div className="queue-filters" role="tablist" aria-label="Filter attention queue">
                    {[["all", "All work"], ["paid", "Says paid"], ["disputes", "Disputes"], ["promises", "Promise passed"], ["silence", "No reply"]].map(([value, label]) => (
                      <button key={value} role="tab" aria-selected={queueFilter === value} className={queueFilter === value ? "selected" : ""} onClick={() => setQueueFilter(value)}>{label}</button>
                    ))}
                  </div>
                </div>
                {visibleAttention.length === 0 ? (
                  <div className="empty-state">
                    <CheckCircle2 size={30} />
                    <h2>{attention.length === 0 ? "You’re all caught up" : "No cases in this filter"}</h2>
                    <p>{attention.length === 0 ? "The agent is handling routine follow-ups. Replies and escalations will appear here." : "Choose another filter to see other cases."}</p>
                  </div>
                ) : <div className="queue-list">{visibleAttention.map((invoice) => (
                  <AttentionCard key={invoice.id} invoice={invoice} onAction={runAction} busy={busy === invoice.invoice_no} />
                ))}</div>}
              </section>
            </>
          )}

          {!invoicePage && activeTab === "invoices" && (
            <section className="surface-panel invoice-panel">
              <div className="invoice-toolbar">
                <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search customer, email, or invoice…" aria-label="Search invoices" />
                <div className="invoice-toolbar-actions">
                  {selectedInvoices.length > 0 && <span className="selection-count">{selectedInvoices.length} selected</span>}
                  <button className="button primary-button" onClick={() => startChasing(selectedInvoices)} disabled={busy === "all"}>
                    <Send size={14} />{selectedInvoices.length ? "Start selected" : "Start all pending"}
                  </button>
                </div>
              </div>
              <div className="status-pills" role="tablist" aria-label="Filter invoices">
                <button className={!statusFilter ? "active" : ""} onClick={() => setStatusFilter("")}>All <span>{invoices.length}</span></button>
                {["pending", "chasing", "promised", "waiting_confirmation", "disputed", "promise_expired", "no_reply", "paid", "closed"].map((status) => (
                  <button key={status} className={statusFilter === status ? "active" : ""} onClick={() => setStatusFilter(status)}>{status.replaceAll("_", " ")}</button>
                ))}
              </div>
              <div className="table-wrap">
                <table>
                  <thead><tr><th className="select-column">Select</th><th>Customer</th><th>Contact</th><th>Invoice</th><th>Due date</th><th>Amount</th><th>Status</th><th>Step</th><th>Next / Promised</th></tr></thead>
                  <tbody>
                    {filteredInvoices.map((invoice) => (
                      <tr key={invoice.id} onClick={() => openInvoice(invoice.invoice_no)}>
                        <td className="select-column" onClick={(event) => event.stopPropagation()}>
                          {invoice.status === "pending" && <input
                            type="checkbox"
                            aria-label={`Select ${invoice.invoice_no}`}
                            checked={selectedInvoices.includes(invoice.invoice_no)}
                            onChange={(event) => setSelectedInvoices((selected) => event.target.checked
                              ? [...selected, invoice.invoice_no]
                              : selected.filter((item) => item !== invoice.invoice_no))}
                          />}
                        </td>
                        <td><strong>{invoice.customer}</strong></td>
                        <td>{invoice.contact_email}</td>
                        <td className="table-invoice-no">{invoice.invoice_no}</td>
                        <td>{invoice.due_date}</td>
                        <td>{formatInr(invoice.amount_inr)}</td>
                        <td><StatusBadge status={invoice.status} /></td>
                        <td>{invoice.status === "chasing" ? `${invoice.current_step}/3` : "-"}</td>
                        <td>{invoice.promised_date || (invoice.next_send_at ? formatTime(invoice.next_send_at) : "-")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {filteredInvoices.length === 0 && <div className="table-empty">No invoices match this search.</div>}
              </div>
            </section>
          )}

          {!invoicePage && activeTab === "activity" && (
            <section className="surface-panel activity-panel">
              <div className="activity-filters">
                <div className="actor-pills">
                  {["", "agent", "human", "system"].map((actor) => (
                    <button key={actor || "all"} className={activityFilter.actor === actor ? "active" : ""} onClick={() => setActivityFilter((current) => ({ ...current, actor }))}>{actor || "All actors"}</button>
                  ))}
                </div>
                <select value={activityFilter.event_type} onChange={(event) => setActivityFilter((current) => ({ ...current, event_type: event.target.value }))}>
                  <option value="">All event types</option>
                  {eventTypes.map((type) => <option key={type} value={type}>{type.replaceAll("_", " ")}</option>)}
                </select>
                <input value={activityFilter.invoice_no} onChange={(event) => setActivityFilter((current) => ({ ...current, invoice_no: event.target.value }))} placeholder="Search invoice" aria-label="Search activity by invoice" />
              </div>
              {activityItems.length === 0 ? <div className="empty-state"><Activity size={28} /><h2>No activity found</h2><p>Agent and reviewer actions will be recorded here.</p></div> : (
                <div className="timeline">
                  {activityItems.map((item) => (
                    <article className="timeline-item" key={item.id}>
                      <div className="timeline-dot" />
                      <div className="timeline-meta">
                        <StatusBadge status={item.actor} />
                        {item.invoice_no && <button className="invoice-link" onClick={() => openInvoice(item.invoice_no)}>{item.invoice_no}</button>}
                        <time>{formatTime(item.created_at)}</time>
                      </div>
                      <h3>{item.summary}</h3>
                      <p>{item.reason}</p>
                    </article>
                  ))}
                </div>
              )}
            </section>
          )}

          {!invoicePage && activeTab === "settings" && (
            <div className="settings-layout">
              <section className="surface-panel settings-panel">
                <div className="settings-section-title"><h2>Agent controls</h2><p>Configure how the follow-up agent runs.</p></div>
                <div className="setting-row">
                  <div><strong>Background scheduler</strong><p>Automatically send due reminders and check replies.</p></div>
                  <button className={`switch ${settings?.agent_running ? "on" : ""}`} role="switch" aria-checked={Boolean(settings?.agent_running)} onClick={() => updateSettings({ agent_running: !settings?.agent_running })}><span /></button>
                </div>
                <label className="setting-row setting-input">
                  <span><strong>Email delivery mode</strong><p>Built-in mail keeps all agent email local. Real mode uses configured SMTP and IMAP.</p></span>
                  <select value={settings?.email_mode || "dummy"} onChange={(event) => updateSettings({ email_mode: event.target.value })}>
                    <option value="dummy">Built-in mail (local only)</option>
                    <option value="real">Real email (SMTP / IMAP)</option>
                  </select>
                </label>
                <div className="setting-row">
                  <div><strong>Built-in mailbox</strong><p>View messages, compose local emails, and simulate customer replies.</p></div>
                  <a className="button secondary-button" href="/mail">Open mail</a>
                </div>
                <label className="setting-row setting-input">
                  <span><strong>Playbook speed</strong><p>How long one simulated day takes.</p></span>
                  <select value={settings?.seconds_per_day || 10} onChange={(event) => updateSettings({ seconds_per_day: Number(event.target.value) })}>
                    <option value={10}>1 day = 10 seconds</option>
                    <option value={30}>1 day = 30 seconds</option>
                    <option value={86400}>1 day = 24 hours</option>
                  </select>
                </label>
                <label className="setting-row setting-input">
                  <span><strong>Scheduler interval</strong><p>How often the agent checks for work.</p></span>
                  <select value={settings?.poll_interval_seconds || 10} onChange={(event) => updateSettings({ poll_interval_seconds: Number(event.target.value) })}>
                    {[5, 10, 30, 60].map((seconds) => <option key={seconds} value={seconds}>{seconds} seconds</option>)}
                  </select>
                </label>
                <label className="setting-row setting-input">
                  <span><strong>No-reply grace period</strong><p>Simulated days after the final email before escalation.</p></span>
                  <select value={settings?.silence_grace_days ?? 3} onChange={(event) => updateSettings({ silence_grace_days: Number(event.target.value) })}>
                    {[0, 1, 2, 3, 5, 7].map((days) => <option key={days} value={days}>{days} days</option>)}
                  </select>
                </label>
              </section>
              <section className="surface-panel integrations-panel">
                <div className="settings-section-title"><h2>Connected services</h2><p>Configured from <code>backend/.env</code>.</p></div>
                {[["Database", health?.db_ok, "SQLite invoice and activity store"], ["Groq", health?.groq_configured, health?.groq_model || "Reply classification"], ["SMTP", health?.smtp_configured, "Outbound invoice reminders"], ["IMAP", health?.imap_configured, "Inbound reply polling"], ["Test recipient override", health?.test_email_override_set, settings?.test_email_override || "Set TEST_EMAIL_OVERRIDE in backend/.env"]].map(([label, ok, detail]) => (
                  <div className="integration-row" key={label}>
                    <span className={`integration-dot ${ok ? "connected" : ""}`} />
                    <span><strong>{label}</strong><small>{detail}</small></span>
                    <span className={`integration-status ${ok ? "connected" : ""}`}>{ok ? "Connected" : "Not configured"}</span>
                  </div>
                ))}
                {settings?.email_mode === "real" && (!health?.smtp_configured || !health?.test_email_override_set) && (
                  <div className="settings-warning"><AlertTriangle size={16} /><span>Real email mode is enabled. Confirm SMTP and your test recipient override before starting a chase.</span></div>
                )}
              </section>
            </div>
          )}
        </main>
      </div>

      <TestReplyModal open={replyModal} onClose={() => setReplyModal(false)} onSubmit={async (payload) => {
        const result = await api("/api/demo/simulate-reply", { method: "POST", body: JSON.stringify(payload) });
        await refresh();
        return result;
      }} />
    </div>
  );
}
