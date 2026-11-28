"""Date tokens and presets (FLT-04; 04 §7.4, §7.5).

Grammar::

    token  := anchor { ("+" | "-") integer unit }
    anchor := today | yesterday | tomorrow
            | start_of_<period> | end_of_<period>
            | start_of_last_<period> | end_of_last_<period>
            | start_of_next_<period> | end_of_next_<period>
    period := week | month | quarter | year
    unit   := d | w | m | y

Offsets apply left to right; month and year arithmetic clamps to the last day of
the month. The week starts on Monday (ISO) unless the definition declares
``week_start = "payroll"``, in which case the caller passes the payroll week start
(``time_clock_settings.week_start_day``).

The golden vectors in ``tests/reports/vectors/date_tokens.json`` are shared with
the TypeScript twin.
"""

from __future__ import annotations

import calendar
import re
from datetime import UTC, date, datetime, timedelta

from app.core.datetimes import office_tz

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
ISO_WEEK_START = 0

PERIODS = ("week", "month", "quarter", "year")
_ANCHOR_RE = re.compile(
    r"^(today|yesterday|tomorrow|(start|end)_of_(?:(last|next)_)?(week|month|quarter|year))"
)
_OFFSET_RE = re.compile(r"([+-])(\d+)([dwmy])")
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

#: preset -> (from token, to token). ``custom`` has no pair.
PRESETS: dict[str, tuple[str, str]] = {
    "today": ("today", "today"),
    "yesterday": ("yesterday", "yesterday"),
    "week_to_date": ("start_of_week", "today"),
    "this_week": ("start_of_week", "end_of_week"),
    "last_week": ("start_of_last_week", "end_of_last_week"),
    "last_2_weeks": ("start_of_last_week-1w", "end_of_last_week"),
    "month_to_date": ("start_of_month", "today"),
    "this_month": ("start_of_month", "end_of_month"),
    "last_month": ("start_of_last_month", "end_of_last_month"),
    "quarter_to_date": ("start_of_quarter", "today"),
    "this_quarter": ("start_of_quarter", "end_of_quarter"),
    "last_quarter": ("start_of_last_quarter", "end_of_last_quarter"),
    "year_to_date": ("start_of_year", "today"),
    "this_year": ("start_of_year", "end_of_year"),
    "last_year": ("start_of_last_year", "end_of_last_year"),
    "last_7_days": ("today-6d", "today"),
    "last_30_days": ("today-29d", "today"),
    "last_90_days": ("today-89d", "today"),
    "trailing_12_months": ("start_of_month-11m", "today"),
    "upcoming_benefit_year": ("start_of_next_month", "start_of_next_month+1y-1d"),
}
PRESET_NAMES = (*PRESETS.keys(), "custom")


class DateTokenError(ValueError):
    pass


def add_months(d: date, months: int) -> date:
    idx = d.year * 12 + (d.month - 1) + months
    y, m = divmod(idx, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _period_start(d: date, period: str, week_start: int) -> date:
    if period == "week":
        return d - timedelta(days=(d.weekday() - week_start) % 7)
    if period == "month":
        return d.replace(day=1)
    if period == "quarter":
        return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)
    return date(d.year, 1, 1)


def _shift_period(start: date, period: str, n: int) -> date:
    if period == "week":
        return start + timedelta(weeks=n)
    if period == "month":
        return add_months(start, n)
    if period == "quarter":
        return add_months(start, 3 * n)
    return add_months(start, 12 * n)


def _anchor(name: str, today: date, week_start: int) -> date:
    if name == "today":
        return today
    if name == "yesterday":
        return today - timedelta(days=1)
    if name == "tomorrow":
        return today + timedelta(days=1)
    m = _ANCHOR_RE.match(name)
    if m is None:  # resolve_token matched already
        raise DateTokenError(f"not a date token: {name!r}")
    edge, rel, period = m.group(2), m.group(3), m.group(4)
    start = _period_start(today, period, week_start)
    if rel == "last":
        start = _shift_period(start, period, -1)
    elif rel == "next":
        start = _shift_period(start, period, 1)
    if edge == "start":
        return start
    return _shift_period(start, period, 1) - timedelta(days=1)


def is_token(value: str) -> bool:
    m = _ANCHOR_RE.match(value)
    if not m:
        return False
    rest = value[m.end() :]
    return _OFFSET_RE.sub("", rest) == ""


def resolve_token(token: str, today: date, week_start: int = ISO_WEEK_START) -> date:
    """Resolve a relative token against ``today`` (already in the reference zone)."""
    m = _ANCHOR_RE.match(token)
    if not m:
        raise DateTokenError(f"not a date token: {token!r}")
    rest = token[m.end() :]
    if _OFFSET_RE.sub("", rest) != "":
        raise DateTokenError(f"not a date token: {token!r}")
    d = _anchor(m.group(1), today, week_start)
    for sign, num, unit in _OFFSET_RE.findall(rest):
        n = int(num) * (1 if sign == "+" else -1)
        if unit == "d":
            d += timedelta(days=n)
        elif unit == "w":
            d += timedelta(weeks=n)
        elif unit == "m":
            d = add_months(d, n)
        else:
            d = add_months(d, 12 * n)
    return d


def parse_date_value(value: str) -> date | str:
    """ISO ``YYYY-MM-DD`` -> date; a token is returned unchanged; else raise."""
    if not isinstance(value, str):
        raise DateTokenError(f"not a date: {value!r}")
    v = value.strip()
    if _ISO_RE.match(v):
        try:
            return date.fromisoformat(v)
        except ValueError as exc:
            raise DateTokenError(str(exc)) from exc
    if is_token(v):
        return v
    raise DateTokenError(f"not a date or token: {value!r}")


def resolve_value(value: date | str, today: date, week_start: int = ISO_WEEK_START) -> date:
    return value if isinstance(value, date) else resolve_token(value, today, week_start)


def resolve_preset(preset: str, today: date, week_start: int = ISO_WEEK_START) -> tuple[date, date]:
    if preset not in PRESETS:
        raise DateTokenError(f"unknown preset {preset!r}")
    f, t = PRESETS[preset]
    return resolve_token(f, today, week_start), resolve_token(t, today, week_start)


def week_start_index(day_name: str | None) -> int:
    return WEEKDAYS.get((day_name or "").strip().lower(), WEEKDAYS["sunday"])


def today_in(tz_name: str | None, now: datetime | None = None) -> date:
    """The date in ``tz_name`` at ``now`` (UTC-aware or naive UTC; default: now)."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(office_tz(tz_name)).date()
