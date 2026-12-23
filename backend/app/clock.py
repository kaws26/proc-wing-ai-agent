from __future__ import annotations

from datetime import date, datetime, timedelta, timezone


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local_today() -> date:
    return datetime.now().astimezone().date()


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def effective_delay_seconds(days: float, seconds_per_day: int) -> float:
    return max(0.0, float(days) * max(1, int(seconds_per_day)))


def add_playbook_days(
    base_dt: datetime, days: float, seconds_per_day: int
) -> datetime:
    return base_dt + timedelta(seconds=effective_delay_seconds(days, seconds_per_day))


def is_promise_expired(
    promised_date: str | None, today: date | None = None
) -> bool:
    if not promised_date:
        return False
    try:
        target = date.fromisoformat(promised_date.strip())
    except ValueError:
        return False
    ref_today = today if today is not None else local_today()
    return target < ref_today


def format_inr(amount: int | float) -> str:
    """Format a number using Indian digit grouping (e.g. 449460 -> 4,49,460)."""
    negative = amount < 0
    value = abs(amount)
    if isinstance(value, float) and not value.is_integer():
        int_part, dec_part = f"{value:.2f}".split(".")
        suffix = f".{dec_part}"
    else:
        int_part = str(int(round(value)))
        suffix = ""

    if len(int_part) <= 3:
        formatted = int_part
    else:
        last_three = int_part[-3:]
        rest = int_part[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        formatted = f"{','.join(groups)},{last_three}"

    return f"-{formatted}{suffix}" if negative else f"{formatted}{suffix}"
