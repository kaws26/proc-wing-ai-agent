from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from groq import BadRequestError, Groq
from pydantic import ValidationError

from .clock import format_inr, local_today
from .config import Settings, settings as default_settings
from .email_service import InboundEmail, MatchResult
from .models import ClassificationResult

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)

SYSTEM_PROMPT = """You are an accounts receivable follow-up assistant.
Classify a customer's email reply to an overdue invoice reminder into EXACTLY ONE intent and extract structured details.

INTENTS:
1. "promise_to_pay": The customer commits to paying in the future (full payment, remaining balance after a partial payment, Hindi/Hinglish promise like "kal tak ho jayega", conditional future payment like "once our buyer pays in January", or requesting a specific extension like "15 more days" / "once MD is back next week").
   - If the customer says they paid ONLY PART of the invoice and promises the remaining balance on a future date, classify as "promise_to_pay". Put the partial payment info in "payment_reference", the remaining balance amount (if determinable) in "promised_amount", and the balance due date in "promised_date".
   - If multiple future installment dates are given, set "promised_date" to the FINAL date when the balance will be cleared, and record the installment schedule in "payment_reference" and "summary".
   - Resolve relative dates using the provided TODAY date into YYYY-MM-DD:
     * "kal tak" / "tomorrow" -> today + 1 day
     * "this Friday" -> upcoming Friday on or after today
     * "next week" -> today + 7 days
     * "15 more days" -> today + 15 days
     * "31st" -> the 31st of the current month (or next month if already past)
     * "month end" / "end of January" -> last calendar day of that month
     * "mid-January" -> YYYY-01-15
     * "in January" (no specific day) -> YYYY-01-31
     * "this week" -> upcoming Saturday/end of current week
   - If a date is in a month earlier than today's month (e.g. "2nd Jan" or "5th Jan" when today is December), use NEXT year!
   - If the customer promises to pay the full invoice without repeating the amount, set "promised_amount" to null.
2. "dispute": The customer raises a problem or disagreement preventing payment (damaged goods, rate/PO mismatch, temperature excursion, missing GRN / invoice not on books / needs delivery challan, short shipment, pending credit note adjustment, freight charge dispute, etc.). Put the clear reason in "dispute_reason".
3. "paid": The customer claims the invoice has ALREADY been fully paid, processed, or settled (even if reflecting in 2-3 working days, or after standard TDS deduction like 2% TDS, or settled against an earlier advance). Put UTR, TDS, advance, or payment date details in "payment_reference".
4. "other": Anything else that is NOT a promise to pay, NOT a dispute, and NOT a claim of payment — e.g., asking to resend the invoice copy, forwarding to finance, out of office / OOO, giving a new AP email or new contact person, "Noted.", "Ok", "Will check and revert", automated ticket responses, "stop emailing" / "Unsubscribe".

MATCHING INVOICE NUMBERS:
- Always return "invoice_numbers" as a JSON array of strings (e.g. ["INV-101"]).
- If the reply mentions specific invoice numbers (including multiple like INV-109, INV-110, INV-111), include ALL of them.
- If the reply does NOT mention an invoice number (e.g. "Paid.", "Noted.", "Ok", "Already paid"), use the Thread Invoice if provided; otherwise pick the most relevant candidate invoice(s).
- For vague replies like "Will clear this along with the other one", include the thread/candidate invoice and mention the cross-reference in "summary" / "reason".

OUTPUT:
Return ONLY a single valid JSON object with EXACTLY these keys:
{
  "intent": "promise_to_pay" | "dispute" | "paid" | "other",
  "invoice_numbers": ["INV-XXX"],
  "promised_date": "YYYY-MM-DD" or null,
  "promised_amount": number or null,
  "dispute_reason": string or null,
  "payment_reference": string or null,
  "summary": "Concise 1-sentence summary of what the customer said",
  "reason": "Short explanation of why this intent and invoice match were chosen",
  "confidence": number between 0.0 and 1.0
}"""


def _format_invoice_list(invoices: list[dict[str, Any]]) -> str:
    if not invoices:
        return "(none)"
    lines: list[str] = []
    for inv in invoices:
        lines.append(
            f"- {inv['invoice_no']} | {inv['customer']} | Rs {format_inr(inv['amount_inr'])} "
            f"| due {inv['due_date']} | status={inv['status']}"
        )
    return "\n".join(lines)


def _build_user_prompt(
    inbound: InboundEmail,
    match: MatchResult,
    today: date,
) -> str:
    weekday = today.strftime("%A")
    thread_line = match.thread_invoice_no or "(none)"
    last_out = (
        f"Subject: {match.last_outbound_subject}\n{match.last_outbound_body or ''}"
        if match.last_outbound_subject
        else "(none)"
    )

    return (
        f"TODAY: {today.isoformat()} ({weekday})\n"
        f"MATCH SOURCE: {match.match_source}\n"
        f"THREAD INVOICE: {thread_line}\n\n"
        f"CANDIDATE INVOICES:\n{_format_invoice_list(match.candidate_invoices)}\n\n"
        f"ALL INVOICES FOR THIS CUSTOMER:\n{_format_invoice_list(match.customer_invoices)}\n\n"
        f"LAST OUTBOUND EMAIL:\n{last_out}\n\n"
        f"INBOUND CUSTOMER REPLY:\n"
        f"From: {inbound.from_email}\n"
        f"Subject: {inbound.subject}\n"
        f"Body:\n{inbound.body}\n"
    )


def _clean_json_text(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = _CODE_FENCE_RE.sub("", text).strip()
    return text


def _normalize_result(
    result: ClassificationResult, match: MatchResult
) -> ClassificationResult:
    valid_pool = {
        inv["invoice_no"].upper()
        for inv in (match.customer_invoices + match.candidate_invoices)
    }

    normalized_invs: list[str] = []
    for inv_no in result.invoice_numbers:
        cleaned = inv_no.strip().upper()
        if not cleaned:
            continue
        if valid_pool and cleaned not in valid_pool:
            continue
        if cleaned not in normalized_invs:
            normalized_invs.append(cleaned)

    if not normalized_invs:
        if match.thread_invoice_no:
            normalized_invs = [match.thread_invoice_no.upper()]
        elif match.candidate_invoices:
            normalized_invs = [
                inv["invoice_no"].upper() for inv in match.candidate_invoices
            ]

    return result.model_copy(update={"invoice_numbers": normalized_invs})


def classify_reply(
    inbound: InboundEmail,
    match: MatchResult,
    *,
    today: date | None = None,
    cfg: Settings = default_settings,
    max_retries: int = 1,
) -> ClassificationResult:
    """Classify an inbound customer email using Groq structured JSON output."""
    if not cfg.is_groq_configured:
        raise RuntimeError(
            "GROQ_API_KEY is not configured. Set it in backend/.env or environment variables."
        )

    ref_today = today if today is not None else local_today()
    client = Groq(api_key=cfg.groq_api_key)
    user_prompt = _build_user_prompt(inbound, match, ref_today)

    messages: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        raw_content = ""
        try:
            response = client.chat.completions.create(
                model=cfg.groq_model,
                messages=messages,
                temperature=0.0,
                response_format={"type": "json_object"},
                max_completion_tokens=2048,
            )
            raw_content = (response.choices[0].message.content or "").strip()
            cleaned = _clean_json_text(raw_content)
            parsed = ClassificationResult.model_validate_json(cleaned)
            return _normalize_result(parsed, match)
        except BadRequestError as exc:
            last_error = exc
            if "json_validate_failed" not in str(exc) or attempt >= max_retries:
                raise
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Return a concise, complete JSON object matching the exact schema "
                        "with no extra prose."
                    ),
                }
            )
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            last_error = exc
            if attempt >= max_retries:
                break
            if raw_content:
                messages.append({"role": "assistant", "content": raw_content})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your JSON failed validation: {exc}. "
                        "Reply ONLY with a valid JSON object matching the required schema."
                    ),
                }
            )

    raise RuntimeError(
        f"Groq returned invalid classification JSON after {max_retries + 1} attempts: {last_error}"
    )
