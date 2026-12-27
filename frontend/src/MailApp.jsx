import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  Inbox,
  Mail,
  MailOpen,
  PenLine,
  RefreshCw,
  Reply,
  Send,
  X,
} from "lucide-react";
import "./mail.css";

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

function formatTime(value) {
  if (!value) return "";
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function displayAddress(value) {
  return (value || "").split(",")[0].trim();
}

function MailComposer({ mode, message, invoices, profile, adminEmail, onClose, onSubmit, busy }) {
  const [to, setTo] = useState(
    mode === "reply"
      ? profile === "admin"
        ? displayAddress(message?.from_email)
        : displayAddress(message?.direction === "outbound" ? message?.from_email : message?.to_email)
      : profile === "admin"
        ? ""
        : adminEmail,
  );
  const [invoiceNo, setInvoiceNo] = useState(message?.invoice_no || "");
  const [subject, setSubject] = useState(
    mode === "reply" && message
      ? (message.subject.toLowerCase().startsWith("re:") ? message.subject : `Re: ${message.subject}`)
      : "",
  );
  const [body, setBody] = useState("");

  const submit = (event) => {
    event.preventDefault();
    onSubmit({
      to_email: to,
      subject,
      body,
      invoice_no: invoiceNo || null,
      reply_to_id: mode === "reply" ? message?.id : null,
      profile,
    });
  };

  return (
    <div className="mail-compose-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <form className="mail-compose" onSubmit={submit}>
        <div className="mail-compose-header">
          <div>
            <span className="mail-eyebrow">{profile === "admin" ? "ADMIN MAILBOX" : "CUSTOMER MAILBOX"}</span>
            <h2>{mode === "reply" ? "Reply" : "Compose email"}</h2>
          </div>
          <button type="button" className="mail-icon-button" onClick={onClose} aria-label="Close compose"><X size={18} /></button>
        </div>
        <label>
          To
          <input type="email" value={to} onChange={(event) => setTo(event.target.value)} required autoFocus />
        </label>
        <label>
          Link to invoice
          <select value={invoiceNo} onChange={(event) => setInvoiceNo(event.target.value)}>
            <option value="">No invoice</option>
            {invoices.map((invoice) => (
              <option value={invoice.invoice_no} key={invoice.invoice_no}>
                {invoice.invoice_no} · {invoice.customer}
              </option>
            ))}
          </select>
        </label>
        <label>
          Subject
          <input value={subject} onChange={(event) => setSubject(event.target.value)} required />
        </label>
        <label>
          Message
          <textarea value={body} onChange={(event) => setBody(event.target.value)} rows={8} required />
        </label>
        <p className="mail-compose-context">
          {profile === "admin"
            ? "Admin mail is stored locally and will not be delivered externally."
            : "Your customer reply enters the admin inbox and is automatically processed by the configured AI classifier."}
        </p>
        <div className="mail-compose-actions">
          <button type="button" className="mail-secondary-button" onClick={onClose}>Cancel</button>
          <button className="mail-primary-button" disabled={busy || !body.trim()}>
            {busy ? "Sending…" : <><Send size={15} />Send {profile === "admin" ? "locally" : "reply"}</>}
          </button>
        </div>
      </form>
    </div>
  );
}

export default function MailApp() {
  const [folder, setFolder] = useState("inbox");
  const [profile, setProfile] = useState("admin");
  const [search, setSearch] = useState("");
  const [mailbox, setMailbox] = useState({ items: [], total: 0, inbox_count: 0, sent_count: 0, unread_count: 0 });
  const [invoices, setInvoices] = useState([]);
  const [profiles, setProfiles] = useState([]);
  const [emailMode, setEmailMode] = useState("dummy");
  const [selectedId, setSelectedId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [composer, setComposer] = useState(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);

  const refresh = useCallback(async () => {
    const query = new URLSearchParams({ folder, profile, limit: "300" });
    if (search.trim()) query.set("search", search.trim());
    const data = await api(`/api/mail/messages?${query}`);
    setMailbox(data);
    setSelectedId((current) => data.items.some((item) => item.id === current)
      ? current
      : (data.items[0]?.id ?? null));
  }, [folder, profile, search]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    Promise.all([
      refresh(),
      api("/api/invoices"),
      api("/api/mail/profiles"),
      api("/api/settings"),
    ]).then(([, nextInvoices, nextProfiles, settings]) => {
      if (cancelled) return;
      setInvoices(nextInvoices);
      setProfiles(nextProfiles);
      setEmailMode(settings.email_mode || "dummy");
      setError("");
    }).catch((err) => {
      if (!cancelled) setError(err.message);
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; };
  }, [refresh, refreshKey]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      refresh().catch((err) => setError(err.message));
    }, 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return undefined;
    }
    let cancelled = false;
    api(`/api/mail/messages/${selectedId}?profile=${encodeURIComponent(profile)}`)
      .then(async (data) => {
        if (cancelled) return;
        setDetail(data);
        if (data.message.mailbox_folder === "inbox" && !data.message.is_read) {
          await api(`/api/mail/messages/${selectedId}/read?profile=${encodeURIComponent(profile)}`, { method: "POST" });
          if (!cancelled) setRefreshKey((key) => key + 1);
        }
      })
      .catch((err) => { if (!cancelled) setError(err.message); });
    return () => { cancelled = true; };
  }, [profile, selectedId]);

  const selected = useMemo(
    () => detail?.message || mailbox.items.find((item) => item.id === selectedId) || null,
    [detail, mailbox.items, selectedId],
  );

  const submitComposer = async (payload) => {
    setBusy(true);
    setError("");
    try {
      const result = await api("/api/mail/messages", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setFolder("sent");
      setSelectedId(result.message.id);
      if (profile === "admin") {
        setNotice("Email saved to Sent. No external email was sent.");
      } else if (result.outcomes?.length) {
        setNotice(`AI processed reply · ${result.outcomes.map((item) => `${item.invoice_no}: ${item.new_status}`).join(", ")}`);
      } else if (result.unmatched) {
        setNotice("Reply saved, but the AI could not match it to an invoice.");
      } else {
        setNotice("Reply sent and processed by the AI classifier.");
      }
      setComposer(null);
      setRefreshKey((key) => key + 1);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const folderLabels = [
    { id: "inbox", label: "Inbox", icon: Inbox, count: mailbox.inbox_count, badge: mailbox.unread_count },
    { id: "sent", label: "Sent", icon: Send, count: mailbox.sent_count },
    { id: "all", label: "All mail", icon: Mail, count: mailbox.total },
  ];
  const activeProfile = profiles.find((item) => item.id === profile);
  const adminEmail = profiles.find((item) => item.id === "admin")?.email || "accounts@procwing.local";
  const switchProfile = (nextProfile) => {
    setProfile(nextProfile);
    setFolder("inbox");
    setSelectedId(null);
    setDetail(null);
  };

  return (
    <div className="mail-app">
      <header className="mail-topbar">
        <div className="mail-brand">
          <span className="mail-brand-icon"><Mail size={18} /></span>
          <span><strong>ProcWing Mail</strong><small>Built-in local mailbox</small></span>
        </div>
        <div className="mail-top-actions">
          <label className="mail-profile-picker">
            <span>Viewing mailbox</span>
            <select value={profile} onChange={(event) => switchProfile(event.target.value)}>
              {profiles.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.id === "admin" ? "Admin" : item.label}
                </option>
              ))}
            </select>
          </label>
          <span className="mail-local-badge"><span />BUILT-IN MAIL</span>
          <a href="/" className="mail-workspace-link"><ArrowLeft size={15} />AR workspace</a>
        </div>
      </header>

      <main className="mail-layout">
        <aside className="mail-sidebar">
          <button className="mail-compose-button" onClick={() => setComposer({ mode: "send" })}>
            <PenLine size={16} />Compose
          </button>
          <nav aria-label="Mail folders">
            {folderLabels.map(({ id, label, icon: Icon, count, badge }) => (
              <button key={id} className={`mail-folder ${folder === id ? "active" : ""}`} onClick={() => setFolder(id)}>
                <Icon size={16} />
                <span>{label}</span>
                {badge > 0 && <b className="mail-unread-count">{badge}</b>}
                {badge === undefined && <small>{count}</small>}
              </button>
            ))}
          </nav>
          <div className="mail-sidebar-note">
            <span className="mail-mode-dot" />
            <div>
              <strong>{activeProfile?.id === "admin" ? "AR admin profile" : activeProfile?.label}</strong>
              <p>{activeProfile?.email}</p>
              <p>Agent delivery mode: {emailMode === "real" ? "Real SMTP/IMAP" : "Built-in local mail"}.</p>
            </div>
          </div>
          <div className="mail-sidebar-footer">
            Mail stays in this app. Replies sent from a customer profile are automatically classified by the configured AI service.
          </div>
        </aside>

        <section className="mail-list-panel">
          <div className="mail-list-heading">
            <div><span className="mail-eyebrow">MAILBOX</span><h1>{folderLabels.find((item) => item.id === folder)?.label}</h1></div>
            <button className="mail-icon-button" onClick={() => setRefreshKey((key) => key + 1)} aria-label="Refresh mailbox"><RefreshCw size={16} /></button>
          </div>
          <label className="mail-search">
            <span aria-hidden="true">⌕</span>
            <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search mail" aria-label="Search mail" />
          </label>
          {error && <div className="mail-error" role="alert">{error}<button onClick={() => setError("")} aria-label="Dismiss error"><X size={14} /></button></div>}
          {notice && <div className="mail-notice" role="status">{notice}<button onClick={() => setNotice("")} aria-label="Dismiss notice"><X size={14} /></button></div>}
          <div className="mail-message-list">
            {loading ? <div className="mail-list-empty">Loading mailbox…</div> : mailbox.items.length === 0 ? (
              <div className="mail-list-empty">
                <MailOpen size={25} />
                <strong>No messages here</strong>
                <span>{folder === "inbox" ? "Open a customer profile to read agent messages and reply as that customer." : "Compose a local email or refresh the mailbox."}</span>
              </div>
            ) : mailbox.items.map((item) => (
              <button
                key={item.id}
                className={`mail-list-item ${selectedId === item.id ? "selected" : ""} ${item.mailbox_folder === "inbox" && !item.is_read ? "unread" : ""}`}
                onClick={() => setSelectedId(item.id)}
              >
                <span className="mail-list-avatar">{(displayAddress(item.mailbox_folder === "sent" ? item.to_email : item.from_email)[0] || "?").toUpperCase()}</span>
                <span className="mail-list-copy">
                  <span className="mail-list-line"><strong>{displayAddress(item.mailbox_folder === "sent" ? item.to_email : item.from_email)}</strong><time>{formatTime(item.created_at)}</time></span>
                  <span className="mail-list-subject">{item.subject || "(no subject)"}</span>
                  <span className="mail-list-preview">{item.body}</span>
                </span>
                {item.mailbox_folder === "inbox" && !item.is_read && <span className="mail-unread-dot" />}
              </button>
            ))}
          </div>
          <div className="mail-list-footer">{mailbox.items.length} shown · {mailbox.total} total messages</div>
        </section>

        <section className="mail-reader">
          {!selected ? (
            <div className="mail-reader-empty"><MailOpen size={34} /><p>Select a message to read it.</p></div>
          ) : (
            <>
              <header className="mail-reader-header">
                <div className="mail-reader-subject-row">
                  <h2>{selected.subject || "(no subject)"}</h2>
                  <div className="mail-reader-actions">
                    {(profile !== "admin" || selected.direction === "inbound") && (
                      <button className="mail-secondary-button" onClick={() => setComposer({ mode: "reply", message: selected })}><Reply size={15} />Reply</button>
                    )}
                  </div>
                </div>
                <div className="mail-reader-meta">
                  <span className={`mail-direction-tag ${selected.mailbox_folder}`}>{selected.mailbox_folder === "inbox" ? "INBOX" : "SENT"}</span>
                  {selected.invoice_no && <span className="mail-invoice-tag">{selected.invoice_no} · {selected.customer}</span>}
                  <time>{formatTime(selected.created_at)}</time>
                </div>
              </header>
              <div className="mail-thread">
                {(detail?.thread || [selected]).map((item) => (
                  <article className={`mail-thread-message ${item.direction}`} key={item.id}>
                    <div className="mail-thread-avatar">{(displayAddress(item.from_email)[0] || "?").toUpperCase()}</div>
                    <div className="mail-thread-content">
                      <div className="mail-thread-sender">
                        <strong>
                          {(profile === "admin" && item.direction === "outbound") ||
                          (profile !== "admin" && item.direction === "inbound")
                            ? "You"
                            : displayAddress(item.from_email)}
                        </strong>
                        <time>{formatTime(item.created_at)}</time>
                      </div>
                      <div className="mail-thread-addresses">To: {item.to_email}</div>
                      <pre>{item.body}</pre>
                    </div>
                  </article>
                ))}
              </div>
            </>
          )}
        </section>
      </main>

      {composer && (
        <MailComposer
          mode={composer.mode}
          message={composer.message}
          invoices={invoices}
          profile={profile}
          adminEmail={adminEmail}
          onClose={() => setComposer(null)}
          onSubmit={submitComposer}
          busy={busy}
        />
      )}
    </div>
  );
}
