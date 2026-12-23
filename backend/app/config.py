from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent

load_dotenv(BACKEND_DIR / ".env")


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    return int(value.strip())


def _is_real_secret(value: str) -> bool:
    if not value:
        return False
    lowered = value.strip().lower()
    placeholders = ("your_", "example.com", "changeme", "replace_")
    return not any(lowered.startswith(p) for p in placeholders)


@dataclass(frozen=True)
class Settings:
    groq_api_key: str
    groq_model: str

    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_pass: str
    from_email: str
    from_name: str

    imap_host: str
    imap_port: int
    imap_user: str
    imap_pass: str

    test_email_override: str
    send_real_emails: bool

    seconds_per_day: int
    poll_interval_seconds: int
    silence_grace_days: int

    db_path: Path
    invoices_csv_path: Path
    playbook_json_path: Path
    sample_replies_path: Path
    cors_origins: tuple[str, ...]

    @property
    def is_groq_configured(self) -> bool:
        return _is_real_secret(self.groq_api_key)

    @property
    def is_smtp_configured(self) -> bool:
        return all(
            [
                bool(self.smtp_host),
                self.smtp_port > 0,
                _is_real_secret(self.smtp_user),
                _is_real_secret(self.smtp_pass),
                _is_real_secret(self.from_email),
            ]
        )

    @property
    def is_imap_configured(self) -> bool:
        return all(
            [
                bool(self.imap_host),
                self.imap_port > 0,
                _is_real_secret(self.imap_user),
                _is_real_secret(self.imap_pass),
            ]
        )


def load_settings() -> Settings:
    raw_db_path = os.getenv("DB_PATH", "data/followup.db").strip() or "data/followup.db"
    db_path = Path(raw_db_path)
    if not db_path.is_absolute():
        db_path = BACKEND_DIR / db_path

    raw_origins = os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    )
    cors_origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())

    smtp_user = os.getenv("SMTP_USER", "").strip()
    from_email = os.getenv("FROM_EMAIL", smtp_user).strip()

    return Settings(
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip(),
        smtp_host=os.getenv("SMTP_HOST", "").strip(),
        smtp_port=_parse_int(os.getenv("SMTP_PORT"), 587),
        smtp_user=smtp_user,
        smtp_pass=os.getenv("SMTP_PASS", "").strip(),
        from_email=from_email,
        from_name=os.getenv("FROM_NAME", "Accounts Receivable").strip(),
        imap_host=os.getenv("IMAP_HOST", "").strip(),
        imap_port=_parse_int(os.getenv("IMAP_PORT"), 993),
        imap_user=os.getenv("IMAP_USER", "").strip(),
        imap_pass=os.getenv("IMAP_PASS", "").strip(),
        test_email_override=os.getenv("TEST_EMAIL_OVERRIDE", "").strip(),
        send_real_emails=_parse_bool(os.getenv("SEND_REAL_EMAILS"), True),
        seconds_per_day=max(1, _parse_int(os.getenv("SECONDS_PER_DAY"), 10)),
        poll_interval_seconds=max(1, _parse_int(os.getenv("POLL_INTERVAL_SECONDS"), 10)),
        silence_grace_days=max(0, _parse_int(os.getenv("SILENCE_GRACE_DAYS"), 3)),
        db_path=db_path,
        invoices_csv_path=PROJECT_ROOT / "invoices.csv",
        playbook_json_path=PROJECT_ROOT / "playbook.json",
        sample_replies_path=PROJECT_ROOT / "sample_replies.md",
        cors_origins=cors_origins,
    )


settings = load_settings()
