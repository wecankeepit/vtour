"""Google's quota day and month: US Pacific time (America/Los_Angeles), whatever this PC's clock zone.

Google's daily quotas reset at midnight Pacific and the Maps Platform's monthly free usage is a Pacific calendar
month. The pool ledgers kept local (US Eastern) days until 2026-11-24, when the Map Tiles day stop (15,000) answered
429 from 00:13 to 03:00 EST: by Google's day it was still the 23rd.

No tz database is needed (this Windows Python has no tzdata): US Pacific is UTC-8, and UTC-7 from the second Sunday of
March at 02:00 PST (10:00 UTC) to the first Sunday of November at 02:00 PDT (09:00 UTC), the rule since 2007.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    first = datetime(year, month, 1, tzinfo=timezone.utc)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def offset_hours(utc: datetime) -> int:
    """-7 in daylight time, else -8, for a UTC instant."""
    utc = utc.astimezone(timezone.utc)
    start = _nth_sunday(utc.year, 3, 2) + timedelta(hours=10)    # 02:00 PST
    end = _nth_sunday(utc.year, 11, 1) + timedelta(hours=9)      # 02:00 PDT
    return -7 if start <= utc < end else -8


def pacific(utc: datetime | None = None) -> datetime:
    """The Pacific wall-clock time of a UTC instant (now when None), as an aware datetime."""
    utc = (utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return utc.astimezone(timezone(timedelta(hours=offset_hours(utc))))


def today(utc: datetime | None = None) -> str:
    """Google's quota day, "YYYY-MM-DD"."""
    return pacific(utc).strftime("%Y-%m-%d")


def month(utc: datetime | None = None) -> str:
    """Google's quota month, "YYYY-MM"."""
    return pacific(utc).strftime("%Y-%m")


def month_of(stamp: str) -> str:
    """The Pacific month of an ISO time with a zone ("...Z" or "+hh:mm"); a stamp without one (a plain date, or a
    local time) is taken as it reads."""
    s = str(stamp or "")
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return s[:7]
    return month(t) if t.tzinfo else s[:7]


def next_midnight(utc: datetime | None = None) -> datetime:
    """The start of Google's next quota day (00:00 Pacific), as a UTC instant."""
    p = pacific(utc)
    nd = (p + timedelta(days=1)).date()
    local = datetime(nd.year, nd.month, nd.day, tzinfo=timezone.utc)   # 00:00 on that date, as if UTC
    off = offset_hours(local + timedelta(hours=8))                    # the offset then (00:00 is never a DST switch)
    return local - timedelta(hours=off)
