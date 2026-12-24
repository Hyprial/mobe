"""Parse quota resume text relative to the supplied error instant.

A time is 24-hour ``H:MM``, or 12-hour with am/pm where the minutes may be
absent. It may follow an English month and day (ordinal suffix, year and
``at`` optional), a numeric month-first or ISO date, or a weekday name. A month
and day without a time means 00:00, in UTC unless the text names a zone. A zone
is a UTC/GMT offset or a bracketed IANA name; without one the error zone
applies. The missing day, month and year come from the error time as seen in
that zone. A named zone the host cannot load, a naive error time, a local time
that does not exist and a text over ``_MAX_VALUE`` characters give no time.
Comparing and adding happen in UTC; of two instants for a repeated local time
the first one after the error is taken. The texts carry no seconds: a time
without a year that lies less than one minute before the error resumes one
minute after the time named. Otherwise candidates must be later than the error.
All are no more than seven days away. No wall clock or host zone is consulted.

Windows has no time zone database and this package adds none, so there, without
the ``tzdata`` package, a reset time with a named zone such as
``(Asia/Shanghai)`` gives "quota, time unknown".

Forms come from openai/codex ``codex-rs/protocol/src/error.rs``, the Claude
Code errors documentation, and titles of public anthropics/claude-code issues.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo


_ZONE_SUFFIX = re.compile(
    r"\s+(Z|(?:UTC|GMT)(?:[+-]\d{1,2}(?::?\d{2})?)?)$",
    re.IGNORECASE,
)
_NAMED_ZONE_SUFFIX = re.compile(r"\s*\(([^()\s]+)\)$")
_MONTH_NAME = (
    r"January|Jan|February|Feb|March|Mar|April|Apr|May|June|Jun|"
    r"July|Jul|August|Aug|September|Sep|October|Oct|November|Nov|December|Dec"
)
_NAMED_DATE = (
    rf"(?P<name>{_MONTH_NAME})\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
    r"(?:,?\s+(?P<year>\d{4}))?"
)
_DATE = (
    rf"(?:{_NAMED_DATE}"
    r"|(?P<month>\d{1,2})/(?P<nday>\d{1,2})(?:/(?P<nyear>\d{4}))?"
    r"|(?P<iyear>\d{4})-(?P<imonth>\d{2})-(?P<iday>\d{2})"
    r"|(?P<weekday>Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?"
    r"|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?))"
)
_CLOCK = r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?(?:\s*(?P<half>[ap]m))?"
_STAMP = re.compile(rf"(?:{_DATE},?\s+(?:at\s+)?)?{_CLOCK}", re.IGNORECASE)
_DATE_ONLY = re.compile(_NAMED_DATE, re.IGNORECASE)
_MAX_VALUE = 200
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _zone(token: str) -> timezone | None:
    upper = token.upper()
    if upper in {"Z", "UTC", "GMT"}:
        return timezone.utc
    match = re.fullmatch(r"(?:UTC|GMT)([+-])(\d{1,2})(?::?(\d{2}))?", upper)
    if match is None:
        return None
    sign, hours_text, minutes_text = match.groups()
    hours = int(hours_text)
    minutes = int(minutes_text or "0")
    if hours > 23 or minutes > 59:
        return None
    offset = timedelta(hours=hours, minutes=minutes)
    if sign == "-":
        offset = -offset
    try:
        return timezone(offset)
    except ValueError:
        return None


def _named_zone(name: str) -> tzinfo | None:
    fixed = _zone(name)
    if fixed is not None:
        return fixed
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None


@dataclass(frozen=True, slots=True)
class _Body:
    hour: int
    minute: int
    year: int | None = None
    month: int | None = None
    day: int | None = None
    weekday: int | None = None
    date_only: bool = False


def _clock(parts: dict[str, str | None]) -> tuple[int, int] | None:
    hour = int(parts["hour"])
    minute = int(parts["minute"] or "0")
    half = parts["half"]
    if half is None:
        return None if parts["minute"] is None else (hour, minute)
    if not 1 <= hour <= 12:
        return None
    return hour % 12 + (12 if half.lower() == "pm" else 0), minute


def _number(value: str | None) -> int | None:
    return int(value) if value else None


def _body(text: str) -> _Body | None:
    match = _DATE_ONLY.fullmatch(text)
    if match is not None:
        return _Body(
            0,
            0,
            year=_number(match["year"]),
            month=_MONTHS[match["name"][:3].lower()],
            day=int(match["day"]),
            date_only=True,
        )
    match = _STAMP.fullmatch(text)
    if match is None:
        return None
    parts = match.groupdict()
    clock = _clock(parts)
    if clock is None:
        return None
    name = parts["name"]
    weekday = parts["weekday"]
    return _Body(
        *clock,
        year=_number(parts["year"] or parts["nyear"] or parts["iyear"]),
        month=_MONTHS[name[:3].lower()] if name else _number(parts["month"] or parts["imonth"]),
        day=_number(parts["day"] or parts["nday"] or parts["iday"]),
        weekday=_WEEKDAYS.index(weekday[:3].lower()) if weekday else None,
    )


def _instants(wall: datetime, zone: tzinfo) -> list[datetime]:
    found: list[datetime] = []
    for fold in (0, 1):
        instant = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if instant.astimezone(zone).replace(tzinfo=None) == wall and instant not in found:
            found.append(instant)
    return sorted(found)


def _next(wall: datetime, body: _Body) -> datetime | None:
    if body.year is not None:
        return None
    if body.month is not None:
        return wall.replace(year=wall.year + 1)
    return wall + timedelta(days=7 if body.weekday is not None else 1)


def _resolve(body: _Body, zone: tzinfo, error_time: datetime) -> datetime | None:
    error = error_time.astimezone(timezone.utc)
    reference = error_time.astimezone(zone)
    wall = datetime(
        reference.year if body.year is None else body.year,
        reference.month if body.month is None else body.month,
        reference.day if body.day is None else body.day,
        body.hour,
        body.minute,
    )
    if body.weekday is not None:
        wall += timedelta(days=(body.weekday - reference.weekday()) % 7)
    found = _instants(wall, zone)
    passed = body.year is None and body.month is None and wall < reference.replace(tzinfo=None)
    if not found and not passed:
        return None
    current = [
        instant
        for instant in found
        if body.year is None and timedelta(0) <= error - instant < timedelta(minutes=1)
    ]
    if current:
        chosen = current[-1] + timedelta(minutes=1)
    else:
        chosen = next((instant for instant in found if instant > error), None)
    if chosen is None:
        following = _next(wall, body)
        if following is None:
            return None
        chosen = next((item for item in _instants(following, zone) if item > error), None)
    if chosen is None or chosen - error > timedelta(days=7):
        return None
    return chosen.astimezone(zone)


def parse_resume_time(value: str | None, error_time: datetime) -> datetime | None:
    """Return a usable resume instant, or None for absent, invalid or distant text."""

    if not value or len(value) > _MAX_VALUE or error_time.utcoffset() is None:
        return None
    text = value.strip()
    zone: tzinfo | None = None
    zone_match = _NAMED_ZONE_SUFFIX.search(text)
    if zone_match is not None:
        zone = _named_zone(zone_match.group(1))
    else:
        zone_match = _ZONE_SUFFIX.search(text)
        if zone_match is not None:
            zone = _zone(zone_match.group(1))
    if zone_match is not None:
        if zone is None:
            return None
        text = text[: zone_match.start()].strip()
    body = _body(text)
    if body is None:
        return None
    if zone is None:
        zone = timezone.utc if body.date_only else error_time.tzinfo
    try:
        return _resolve(body, zone, error_time)
    except (ValueError, OverflowError):
        return None


__all__ = ["parse_resume_time"]
