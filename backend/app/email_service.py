from __future__ import annotations

import email
import imaplib
import html
import re
import smtplib
import sqlite3
import uuid
from dataclasses import dataclass, field
from email.header import decode_header
from email.message import EmailMessage, Message
from email.utils import formataddr, make_msgid, parseaddr
from html.parser import HTMLParser
from typing import Any

from .clock import format_inr, to_iso, utc_now
from .config import Settings, settings as default_settings
from .db import insert_email
from .models import PlaybookStep

_INV_RE = re.compile(r"\bINV-(\d+)\b", re.IGNORECASE)
_PLUS_INV_RE = re.compile(r"\+inv[-_]?(\d+)(?=@)", re.IGNORECASE)
_MSG_ID_RE = re.compile(r"<[^>]+>")
_QUOTE_SPLIT_PATTERNS = [
    re.compile(r"^On .+wrote:\s*$", re.IGNORECASE),
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}\s*$", re.IGNORECASE),
    re.compile(r"^From:\s+.+$", re.IGNORECASE),
    re.compile(r"^_{5,}\s*$"),
]


@dataclass
class OutboundResult:
    invoice_id: int
    invoice_no: str
    recipient: str
    subject: str
    body: str
    message_id: str
    dry_run: bool
    email_row_id: int | None


@dataclass
class InboundEmail:
    message_id: str
    in_reply_to: str
    references: list[str]
    from_email: str
    to_emails: list[str]
    subject: str
    body: str
    raw_body: str
    date_header: str
    imap_uid: bytes | None = None
    is_agent_outbound: bool = False


@dataclass
class MatchResult:
    candidate_invoices: list[dict[str, Any]] = field(default_factory=list)
    customer_invoices: list[dict[str, Any]] = field(default_factory=list)
    match_source: str = "unmatched"
    thread_invoice_no: str | None = None
    last_outbound_subject: str | None = None
    last_outbound_body: str | None = None


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip = True
        elif tag in {"br", "p", "div", "li", "tr"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = False
        elif tag in {"p", "div"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)


def html_to_text(html_content: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html_content)
    text = parser.get_text()
    lines = [line.rstrip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _decode_header_value(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            encoding = charset or "utf-8"
            try:
                parts.append(chunk.decode(encoding, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _normalize_email(addr: str | None) -> str:
    if not addr:
        return ""
    _, parsed = parseaddr(addr)
    return parsed.strip().lower()


def _strip_plus_tag(email_addr: str) -> str:
    if "@" not in email_addr:
        return email_addr
    local, domain = email_addr.split("@", 1)
    if "+" in local:
        local = local.split("+", 1)[0]
    return f"{local}@{domain}".lower()


def resolve_recipient_email(
    contact_email: str,
    invoice_no: str,
    cfg: Settings = default_settings,
) -> str:
    """Return recipient address, applying TEST_EMAIL_OVERRIDE with +invXXX tag if set."""
    override = cfg.test_email_override.strip()
    if not override:
        return contact_email.strip()

    if "@" not in override:
        return override

    local, domain = override.split("@", 1)
    base_local = local.split("+", 1)[0]
    tag = re.sub(r"[^a-z0-9]", "", invoice_no.lower())
    return f"{base_local}+{tag}@{domain}"


def render_playbook_email(
    invoice: sqlite3.Row | dict[str, Any],
    step: PlaybookStep,
) -> tuple[str, str]:
    """Render subject and body templates from playbook.json with clean [INV-XXX] tag."""
    invoice_no = str(invoice["invoice_no"])
    context = {
        "contact_name": str(invoice["contact_name"]),
        "invoice_no": invoice_no,
        "amount_inr": format_inr(invoice["amount_inr"]),
        "due_date": str(invoice["due_date"]),
        "customer": str(invoice["customer"]),
    }
    subject = step.subject.format(**context).strip()
    body = step.body.format(**context).strip()

    # Keep subject readable while ensuring explicit [INV-XXX] tag for matching
    bracket_tag = f"[{invoice_no}]"
    if bracket_tag not in subject:
        if invoice_no in subject:
            subject = subject.replace(invoice_no, bracket_tag, 1)
        else:
            subject = f"{bracket_tag} {subject}"

    return subject, body


def render_playbook_html(
    invoice: sqlite3.Row | dict[str, Any],
    step: PlaybookStep,
    body: str,
) -> str:
    """Render a responsive, email-client-friendly HTML version of the plain-text email."""
    paragraphs = [
        f'<p style="margin:0 0 16px;line-height:1.65;color:#344054;">{html.escape(part).replace(chr(10), "<br>")}</p>'
        for part in re.split(r"\n\s*\n", body.strip())
        if part.strip()
    ]
    content = "\n".join(paragraphs)
    step_name = html.escape(step.name)
    invoice_no = html.escape(str(invoice["invoice_no"]))
    customer = html.escape(str(invoice["customer"]))
    amount = html.escape(format_inr(invoice["amount_inr"]))
    due_date = html.escape(str(invoice["due_date"]))

    return f"""\
<!doctype html>
<html lang="en">
  <body style="margin:0;padding:0;background:#f3f5f9;font-family:Arial,Helvetica,sans-serif;color:#172033;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f5f9;padding:32px 12px;">
      <tr><td align="center">
        <table role="presentation" width="600" cellspacing="0" cellpadding="0" style="width:100%;max-width:600px;background:#ffffff;border:1px solid #e4e7ec;border-radius:12px;overflow:hidden;">
          <tr><td style="padding:22px 30px;background:#172554;border-bottom:4px solid #6366f1;">
            <div style="font-size:18px;font-weight:700;color:#ffffff;letter-spacing:.2px;">Accounts Receivable</div>
            <div style="margin-top:5px;font-size:12px;color:#c7d2fe;">PAYMENT FOLLOW-UP</div>
          </td></tr>
          <tr><td style="padding:30px;">
            <div style="display:inline-block;padding:5px 10px;border-radius:999px;background:#eef2ff;color:#4338ca;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.5px;">{step_name}</div>
            <h1 style="margin:14px 0 20px;font-size:23px;line-height:1.3;color:#172033;">Invoice payment follow-up</h1>
            <div style="margin-bottom:22px;padding:16px 18px;background:#f8fafc;border:1px solid #eaecf0;border-radius:9px;">
              <div style="font-size:12px;color:#667085;margin-bottom:5px;">INVOICE FOR {customer.upper()}</div>
              <div style="font-size:16px;font-weight:700;color:#344054;">{invoice_no}</div>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-top:13px;">
                <tr>
                  <td style="width:50%;font-size:12px;color:#667085;">Outstanding amount<br><strong style="display:inline-block;margin-top:4px;font-size:18px;color:#172033;">₹{amount}</strong></td>
                  <td style="font-size:12px;color:#667085;">Due date<br><strong style="display:inline-block;margin-top:6px;font-size:14px;color:#172033;">{due_date}</strong></td>
                </tr>
              </table>
            </div>
            {content}
            <div style="margin-top:24px;padding-top:16px;border-top:1px solid #eaecf0;color:#667085;font-size:12px;line-height:1.6;">
              Please reply directly to this email if you have already made the payment or need help with this invoice.
            </div>
          </td></tr>
          <tr><td style="padding:16px 30px;background:#f8fafc;color:#98a2b3;font-size:11px;line-height:1.5;">
            This message relates to invoice {invoice_no}. Please retain this email for your records.
          </td></tr>
        </table>
      </td></tr>
    </table>
  </body>
</html>"""


def _make_message_id(invoice_no: str, step_no: int, from_email: str) -> str:
    domain = from_email.split("@", 1)[1] if "@" in from_email else "followup.local"
    safe_inv = re.sub(r"[^a-z0-9]", "", invoice_no.lower())
    token = uuid.uuid4().hex[:12]
    return make_msgid(idstring=f"{safe_inv}-s{step_no}-{token}", domain=domain)


def _get_thread_headers(
    conn: sqlite3.Connection, invoice_id: int
) -> tuple[str | None, str | None]:
    rows = conn.execute(
        """
        SELECT message_id FROM emails
        WHERE invoice_id = ? AND direction = 'outbound' AND message_id IS NOT NULL
        ORDER BY id ASC
        """,
        (invoice_id,),
    ).fetchall()
    msg_ids = [r["message_id"] for r in rows if r["message_id"]]
    if not msg_ids:
        return None, None
    return msg_ids[-1], " ".join(msg_ids)


def send_playbook_email(
    conn: sqlite3.Connection,
    invoice: sqlite3.Row,
    step: PlaybookStep,
    *,
    send_real: bool | None = None,
    cfg: Settings = default_settings,
) -> OutboundResult:
    """Render, optionally send via SMTP, and persist an outbound playbook email."""
    should_send_real = cfg.send_real_emails if send_real is None else send_real
    recipient = (
        resolve_recipient_email(invoice["contact_email"], invoice["invoice_no"], cfg)
        if should_send_real
        else invoice["contact_email"].strip()
    )
    subject, body = render_playbook_email(invoice, step)
    html_body = render_playbook_html(invoice, step, body)

    from_addr = cfg.from_email or "ar@followup.local"
    message_id = _make_message_id(invoice["invoice_no"], step.step, from_addr)
    in_reply_to, references = _get_thread_headers(conn, invoice["id"])

    dry_run = not should_send_real
    if should_send_real:
        if not cfg.is_smtp_configured:
            raise RuntimeError(
                "SMTP is not configured. Fill SMTP_* values in backend/.env or set SEND_REAL_EMAILS=false."
            )
        recipient_domain = recipient.rsplit("@", 1)[-1].lower()
        if (
            not cfg.test_email_override
            and recipient_domain in {"example.com", "example.net", "example.org"}
        ):
            raise RuntimeError(
                f"Refusing to send {invoice['invoice_no']} to placeholder address {recipient}. "
                "Set TEST_EMAIL_OVERRIDE to a controlled inbox or update the invoice contact email."
            )
        msg = EmailMessage()
        msg["From"] = formataddr((cfg.from_name, cfg.from_email))
        msg["To"] = recipient
        msg["Reply-To"] = cfg.imap_user if cfg.is_imap_configured else cfg.from_email
        msg["Subject"] = subject
        msg["Message-ID"] = message_id
        msg["X-Followup-Agent"] = "outbound"
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
        if references:
            msg["References"] = references
        msg.set_content(body)
        msg.add_alternative(html_body, subtype="html")

        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=20) as server:
            server.ehlo()
            if cfg.smtp_port == 587:
                server.starttls()
                server.ehlo()
            server.login(cfg.smtp_user, cfg.smtp_pass)
            server.send_message(msg)

    email_row_id = insert_email(
        conn,
        invoice_id=invoice["id"],
        direction="outbound",
        message_id=message_id,
        in_reply_to=in_reply_to,
        from_email=from_addr,
        to_email=recipient,
        subject=subject,
        body=body,
        created_at=to_iso(utc_now()),
    )

    return OutboundResult(
        invoice_id=invoice["id"],
        invoice_no=invoice["invoice_no"],
        recipient=recipient,
        subject=subject,
        body=body,
        message_id=message_id,
        dry_run=dry_run,
        email_row_id=email_row_id,
    )


def strip_quoted_reply(text: str) -> str:
    """Remove quoted history lines from an email reply while preserving new text."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept: list[str] = []

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(">"):
            if kept:
                break
            continue

        # Handle Gmail wrapped "On Mon, Dec 22, 2026 at ... \n wrote:" headers
        if any(pat.match(stripped) for pat in _QUOTE_SPLIT_PATTERNS):
            break
        if (
            stripped.lower().startswith("on ")
            and i + 1 < len(lines)
            and lines[i + 1].strip().lower().endswith("wrote:")
        ):
            break

        kept.append(line)

    cleaned = "\n".join(kept).strip()
    return cleaned if cleaned else text.strip()


def _extract_body_from_message(msg: Message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")

            if content_type == "text/plain":
                plain_parts.append(decoded)
            elif content_type == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        return "\n".join(plain_parts).strip()
    if html_parts:
        return html_to_text("\n".join(html_parts))
    return ""


def parse_raw_email(raw_bytes: bytes, imap_uid: bytes | None = None) -> InboundEmail:
    msg = email.message_from_bytes(raw_bytes)
    message_id = _decode_header_value(msg.get("Message-ID")) or f"<local-{uuid.uuid4().hex}@followup.local>"
    in_reply_to = _decode_header_value(msg.get("In-Reply-To"))

    ref_raw = _decode_header_value(msg.get("References"))
    references = _MSG_ID_RE.findall(ref_raw) if ref_raw else []
    if in_reply_to and in_reply_to not in references:
        references.append(in_reply_to)

    from_email = _normalize_email(_decode_header_value(msg.get("From")))

    to_headers: list[str] = []
    for hdr in ("To", "Cc", "Delivered-To", "X-Original-To"):
        for val in msg.get_all(hdr, []):
            decoded = _decode_header_value(val)
            for piece in decoded.split(","):
                normalized = _normalize_email(piece)
                if normalized and normalized not in to_headers:
                    to_headers.append(normalized)

    subject = _decode_header_value(msg.get("Subject"))
    raw_body = _extract_body_from_message(msg)
    body = strip_quoted_reply(raw_body)
    is_outbound = _decode_header_value(msg.get("X-Followup-Agent")).lower() == "outbound"

    return InboundEmail(
        message_id=message_id,
        in_reply_to=in_reply_to,
        references=references,
        from_email=from_email,
        to_emails=to_headers,
        subject=subject,
        body=body,
        raw_body=raw_body,
        date_header=_decode_header_value(msg.get("Date")),
        imap_uid=imap_uid,
        is_agent_outbound=is_outbound,
    )


def fetch_unread_imap_replies(
    conn: sqlite3.Connection,
    *,
    cfg: Settings = default_settings,
    limit: int = 25,
) -> list[InboundEmail]:
    """Fetch unseen replies via IMAP using BODY.PEEK[] (does not mark seen prematurely)."""
    if not cfg.is_imap_configured:
        return []

    replies: list[InboundEmail] = []
    with imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port) as imap:
        imap.login(cfg.imap_user, cfg.imap_pass)
        imap.select("INBOX")
        status, data = imap.uid("search", None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return []

        uids = data[0].split()[-limit:]
        for uid in uids:
            f_status, msg_data = imap.uid("fetch", uid, "(BODY.PEEK[])")
            if f_status != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                    raw_bytes = bytes(part[1])
                    break
            if raw_bytes is None:
                continue

            parsed = parse_raw_email(raw_bytes, imap_uid=uid)
            if parsed.is_agent_outbound:
                continue

            existing = conn.execute(
                "SELECT 1 FROM emails WHERE message_id = ?",
                (parsed.message_id,),
            ).fetchone()
            if existing is not None:
                continue

            replies.append(parsed)

    return replies


def mark_imap_messages_seen(
    uids: list[bytes],
    *,
    cfg: Settings = default_settings,
) -> None:
    if not uids or not cfg.is_imap_configured:
        return
    with imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port) as imap:
        imap.login(cfg.imap_user, cfg.imap_pass)
        imap.select("INBOX")
        for uid in uids:
            imap.uid("store", uid, "+FLAGS", r"(\Seen)")


def _rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def _extract_invoice_nos(text: str) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for num in _INV_RE.findall(text or ""):
        inv = f"INV-{num}"
        if inv not in seen:
            seen.add(inv)
            ordered.append(inv)
    return ordered


def _load_last_outbound(
    conn: sqlite3.Connection, invoice_id: int
) -> tuple[str | None, str | None]:
    row = conn.execute(
        """
        SELECT subject, body FROM emails
        WHERE invoice_id = ? AND direction = 'outbound'
        ORDER BY id DESC LIMIT 1
        """,
        (invoice_id,),
    ).fetchone()
    if not row:
        return None, None
    return row["subject"], row["body"]


def match_invoices(
    conn: sqlite3.Connection,
    inbound: InboundEmail,
) -> MatchResult:
    """Match an inbound reply to candidate invoice(s) using headers, plus-tags, regex, and sender."""
    candidate_rows: list[sqlite3.Row] = []
    match_source = "unmatched"
    thread_invoice_no: str | None = None

    # 1. Thread headers: In-Reply-To / References -> emails.message_id
    header_ids = list(inbound.references)
    if inbound.in_reply_to and inbound.in_reply_to not in header_ids:
        header_ids.insert(0, inbound.in_reply_to)

    for ref_id in header_ids:
        row = conn.execute(
            """
            SELECT i.* FROM emails e
            JOIN invoices i ON i.id = e.invoice_id
            WHERE e.message_id = ?
            LIMIT 1
            """,
            (ref_id.strip(),),
        ).fetchone()
        if row is not None:
            thread_invoice_no = row["invoice_no"]
            candidate_rows = [row]
            match_source = "thread_header"
            break

    # 2. Explicit INV-XXX mentions in subject + body (may expand thread match to multi-invoice!)
    explicit_invs = _extract_invoice_nos(f"{inbound.subject}\n{inbound.body}")
    if explicit_invs:
        placeholders = ",".join("?" for _ in explicit_invs)
        regex_rows = conn.execute(
            f"SELECT * FROM invoices WHERE UPPER(invoice_no) IN ({placeholders}) ORDER BY invoice_no",
            [inv.upper() for inv in explicit_invs],
        ).fetchall()
        if regex_rows:
            if not candidate_rows:
                candidate_rows = list(regex_rows)
                match_source = "invoice_regex"
            else:
                # Merge any extra explicitly mentioned invoices (e.g. customer replied to INV-109 thread mentioning INV-109, INV-110, INV-111)
                seen_ids = {r["id"] for r in candidate_rows}
                for rr in regex_rows:
                    if rr["id"] not in seen_ids:
                        candidate_rows.append(rr)
                        seen_ids.add(rr["id"])

    # 3. Plus-address tag in recipient headers (e.g. you+inv101@gmail.com)
    if not candidate_rows:
        tagged_invs: list[str] = []
        for to_addr in inbound.to_emails:
            for num in _PLUS_INV_RE.findall(to_addr):
                inv = f"INV-{num}"
                if inv not in tagged_invs:
                    tagged_invs.append(inv)
        if tagged_invs:
            placeholders = ",".join("?" for _ in tagged_invs)
            tag_rows = conn.execute(
                f"SELECT * FROM invoices WHERE UPPER(invoice_no) IN ({placeholders}) ORDER BY invoice_no",
                tagged_invs,
            ).fetchall()
            if tag_rows:
                candidate_rows = list(tag_rows)
                match_source = "plus_tag"

    # 4. Sender email lookup (stripping optional +tag)
    sender_norm = _normalize_email(inbound.from_email)
    sender_base = _strip_plus_tag(sender_norm)
    if not candidate_rows and sender_norm:
        sender_rows = conn.execute(
            """
            SELECT * FROM invoices
            WHERE LOWER(contact_email) = ? OR LOWER(contact_email) = ?
            ORDER BY invoice_no
            """,
            (sender_norm, sender_base),
        ).fetchall()
        if sender_rows:
            candidate_rows = list(sender_rows)
            match_source = "sender_email"

    # Load all invoices for matched customer(s) so Groq always has complete context
    customer_rows: list[sqlite3.Row] = []
    if candidate_rows:
        customers = sorted({r["customer"] for r in candidate_rows})
        placeholders = ",".join("?" for _ in customers)
        customer_rows = conn.execute(
            f"SELECT * FROM invoices WHERE customer IN ({placeholders}) ORDER BY invoice_no",
            customers,
        ).fetchall()

    last_subject: str | None = None
    last_body: str | None = None
    if candidate_rows:
        last_subject, last_body = _load_last_outbound(conn, candidate_rows[0]["id"])

    return MatchResult(
        candidate_invoices=_rows_to_dicts(candidate_rows),
        customer_invoices=_rows_to_dicts(customer_rows),
        match_source=match_source,
        thread_invoice_no=thread_invoice_no,
        last_outbound_subject=last_subject,
        last_outbound_body=last_body,
    )
