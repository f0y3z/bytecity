from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

DHAKA_TZ = timezone(timedelta(hours=6))
_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\+06:00$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def parse_ts(value: str) -> datetime:
    """Parse strict YYYY-MM-DDTHH:MM:SS+06:00 timestamp into timezone-aware datetime."""
    m = _TS_RE.match(value)
    if not m:
        raise ValueError(f"Invalid timestamp: {value!r}")
    year, month, day, hour, minute, second = map(int, m.groups())
    return datetime(year, month, day, hour, minute, second, tzinfo=DHAKA_TZ)


def parse_date(value: str) -> date:
    """Parse strict YYYY-MM-DD date."""
    m = _DATE_RE.match(value)
    if not m:
        raise ValueError(f"Invalid date: {value!r}")
    year, month, day = map(int, m.groups())
    return date(year, month, day)


def dhaka_hour(ts: datetime) -> int:
    return ts.astimezone(DHAKA_TZ).hour


def dhaka_hour_key(ts: datetime) -> str:
    local = ts.astimezone(DHAKA_TZ)
    return local.strftime("%Y-%m-%d %H")


def calendar_days_diff(ts: datetime, past_date: date) -> int:
    return (ts.astimezone(DHAKA_TZ).date() - past_date).days


def whole_minutes_between(later: datetime, earlier: datetime) -> int:
    return int((later - earlier).total_seconds()) // 60
