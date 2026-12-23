from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

InvoiceStatus = Literal[
    "pending",
    "chasing",
    "promised",
    "waiting_confirmation",
    "disputed",
    "promise_expired",
    "no_reply",
    "paid",
    "closed",
]

ReplyIntent = Literal["promise_to_pay", "dispute", "paid", "other"]

HumanAction = Literal[
    "confirm_paid",
    "not_received",
    "resolve_dispute",
    "resume_chasing",
    "close",
]

Actor = Literal["agent", "human", "system"]

NEEDS_ATTENTION_STATUSES: tuple[InvoiceStatus, ...] = (
    "waiting_confirmation",
    "disputed",
    "promise_expired",
    "no_reply",
)

TERMINAL_STATUSES: tuple[InvoiceStatus, ...] = ("paid", "closed")

ATTENTION_REASON_MAP: dict[InvoiceStatus, str] = {
    "waiting_confirmation": "says_paid",
    "disputed": "dispute",
    "promise_expired": "promise_date_passed",
    "no_reply": "no_reply",
}


class PlaybookStep(BaseModel):
    step: int
    name: str
    day: int
    subject: str
    body: str


class SampleReply(BaseModel):
    id: int
    customer: str
    invoice_nos: list[str]
    body: str


class ClassificationResult(BaseModel):
    intent: ReplyIntent
    invoice_numbers: list[str] = Field(default_factory=list)
    promised_date: str | None = None
    promised_amount: float | None = None
    dispute_reason: str | None = None
    payment_reference: str | None = None
    summary: str
    reason: str
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
