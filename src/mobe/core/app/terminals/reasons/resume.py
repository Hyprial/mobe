"""Parse quota resume text relative to the supplied error instant.

English month-first dates, numeric month-first dates and time-only forms are
accepted. Fixed UTC/GMT offsets override the error zone; otherwise the error
zone applies. Candidates must be later than the error and no more than seven
days away. No wall clock is consulted.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone


_ZONE_SUFFIX = re.compile(
    r"\s+(Z|(?:UTC|GMT)(?:[+-]\d{1,2}(?::?\d{2})?)?)$",
    re.IGNORECASE,
)
_TIME = r"(?P<hour>\d{1,2}):(?P<minute>\d{2})"
_MONTH_NAME = (
    r"January|Jan|February|Feb|March|Mar|April|Apr|May|June|Jun|"
    r"July|Jul|August|Aug|September|Sep|October|Oct|November|Nov|December|Dec"
)
_MONTH_FIRST = re.compile(
    rf"(?P<month>{_MONTH_NAME})\s+(?P<day>\d{{1,2}})"
    rf"(?:,?\s+(?P<year>\d{{4}}))?\s+{_TIME}",
    re.IGNORECASE,
)
_NUMERIC_FIRST = re.compile(
    rf"(?P<month>\d{{1,2}})/(?P<day>\d{{1,2}})"
    rf"(?:/(?P<year>\d{{4}}))?\s+{_TIME}",
)
_TIME_ONLY = re.compile(_TIME)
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


def _body_parts(body: str) -> tuple[int | None, int, int, int, int, bool] | None:
    match = _MONTH_FIRST.fullmatch(body)
    if match is not None:
        parts = match.groupdict()
        month = _MONTHS[parts["month"][:3].lower()]
    else:
        match = _NUMERIC_FIRST.fullmatch(body)
        if match is not None:
            parts = match.groupdict()
            month = int(parts["month"])
        else:
            match = _TIME_ONLY.fullmatch(body)
            if match is None:
                return None
            parts = match.groupdict()
            return None, 0, 0, int(parts["hour"]), int(parts["minute"]), False
    year = int(parts["year"]) if parts["year"] else None
    return year, month, int(parts["day"]), int(parts["hour"]), int(parts["minute"]), True


def _later(candidate: datetime, error_time: datetime) -> bool | None:
    try:
        return candidate > error_time
    except TypeError:
        return None


def parse_resume_time(value: str | None, error_time: datetime) -> datetime | None:
    """Return a usable resume instant, or None for absent, invalid or distant text."""

    if not value:
        return None
    text = value.strip()
    zone_match = _ZONE_SUFFIX.search(text)
    zone = None
    if zone_match is not None:
        zone = _zone(zone_match.group(1))
        if zone is None:
            return None
        text = text[: zone_match.start()].strip()
    parts = _body_parts(text)
    if parts is None:
        return None
    year, month, day, hour, minute, has_date = parts
    try:
        candidate = datetime(
            year or error_time.year,
            month or error_time.month,
            day or error_time.day,
            hour,
            minute,
            tzinfo=zone or error_time.tzinfo,
        )
    except ValueError:
        return None

    later = _later(candidate, error_time)
    if later is None:
        return None
    if not later:
        if has_date and year is not None:
            return None
        try:
            candidate = (
                candidate.replace(year=candidate.year + 1)
                if has_date
                else candidate + timedelta(days=1)
            )
        except ValueError:
            return None
    later = _later(candidate, error_time)
    if later is not True:
        return None
    try:
        if candidate - error_time > timedelta(days=7):
            return None
    except TypeError:
        return None
    return candidate


__all__ = ["parse_resume_time"]
