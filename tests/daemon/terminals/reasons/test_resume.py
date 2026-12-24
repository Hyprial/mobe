"""Resume-time forms, boundaries and degradation for quota stop reasons."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfoNotFoundError

import pytest

from mobe.core.app.terminals.reasons import classify_reason


ZONE = timezone(timedelta(hours=8))
ERROR_TIME = datetime(2026, 12, 24, 8, 14, 54, tzinfo=ZONE)


STAND_IN_ZONES = {
    "Asia/Shanghai": ZONE,
    "Asia/Calcutta": timezone(timedelta(hours=5, minutes=30)),
}
ZONE_LOADER = "mobe.core.app.terminals.reasons.resume.ZoneInfo"


@pytest.fixture
def stand_in_zones(monkeypatch) -> None:
    monkeypatch.setattr(ZONE_LOADER, STAND_IN_ZONES.__getitem__)


def quota_at(value: str, error_time: datetime = ERROR_TIME):
    return classify_reason(
        "claude",
        {
            "state": "error",
            "msg": f"429 usage limit (out of its allowance: not asked again before {value})",
        },
        error_time,
    )


def codex_at(
    value: str,
    error_time: datetime = ERROR_TIME,
    lead: str = "You’ve hit your usage limit. Try again at",
):
    return classify_reason(
        "codex",
        {"state": "error"},
        error_time,
        codex_error={
            "message": f"{lead} {value}.",
            "codex_error_info": "usage_limit_exceeded",
        },
    )


@pytest.mark.parametrize(
    ("value", "error_time", "expected"),
    [
        (
            "20:00 UTC",
            datetime(2026, 12, 24, 1, 0, tzinfo=ZONE),
            datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc),
        ),
        (
            "03:00 UTC+8",
            datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 25, 3, 0, tzinfo=ZONE),
        ),
    ],
)
def test_time_only_takes_error_day_in_the_text_zone(value, error_time, expected) -> None:
    result = quota_at(value, error_time)

    assert result.reason_class == "quota_until"
    assert result.resume_at == expected


@pytest.mark.parametrize(
    ("value", "error_time", "expected"),
    [
        (
            "Dec 31 20:00 UTC",
            datetime(2027, 1, 1, 1, 0, tzinfo=ZONE),
            datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc),
        ),
        (
            "Jan 1 08:00 UTC+8",
            datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc),
            datetime(2027, 1, 1, 8, 0, tzinfo=ZONE),
        ),
    ],
)
def test_date_without_year_takes_error_year_in_the_text_zone(value, error_time, expected) -> None:
    result = quota_at(value, error_time)

    assert result.reason_class == "quota_until"
    assert result.resume_at == expected


def test_codex_same_day_12_hour_form() -> None:
    """Source: openai/codex codex-rs/protocol/src/error.rs, format_retry_timestamp lines 1054-1059."""

    result = codex_at("3:05 PM")

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, 24, 15, 5, tzinfo=ZONE)


def test_codex_ordinal_date_12_hour_form() -> None:
    """Source: openai/codex codex-rs/protocol/src/error.rs lines 1060-1075, including day_suffix."""

    result = codex_at("Dec 27th, 2026 3:05 PM")

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, 27, 15, 5, tzinfo=ZONE)


@pytest.mark.parametrize(
    ("value", "day"),
    [("Dec 21st, 2026 3:05 PM", 21), ("Dec 22nd, 2026 3:05 PM", 22),
     ("Dec 23rd, 2026 3:05 PM", 23), ("Dec 24th, 2026 3:05 PM", 24)],
)
def test_codex_every_ordinal_suffix(value, day) -> None:
    """Source: openai/codex codex-rs/protocol/src/error.rs, day_suffix lines 1067-1075."""

    result = codex_at(value, datetime(2026, 12, 20, 0, 0, tzinfo=ZONE))

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, day, 15, 5, tzinfo=ZONE)


def test_codex_or_try_again_wording() -> None:
    """Source: openai/codex codex-rs/protocol/src/error.rs, retry_suffix_after_or."""

    result = codex_at("3:05 PM", lead="Switch to another model now, or try again at")

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, 24, 15, 5, tzinfo=ZONE)


def claude_resets(value: str, error_time: datetime = ERROR_TIME):
    return classify_reason(
        "claude",
        {"state": "error", "msg": f"You've hit your session limit · resets {value}"},
        error_time,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("3pm", datetime(2026, 12, 24, 15, 0, tzinfo=ZONE)),
        ("12pm", datetime(2026, 12, 24, 12, 0, tzinfo=ZONE)),
        ("12am", datetime(2026, 12, 25, 0, 0, tzinfo=ZONE)),
        ("3pm (Asia/Shanghai)", datetime(2026, 12, 24, 15, 0, tzinfo=ZONE)),
        (
            "1:20pm (Asia/Calcutta)",
            datetime(2026, 12, 24, 7, 50, tzinfo=timezone.utc),
        ),
        ("Dec 27 at 4:30am (Asia/Shanghai)", datetime(2026, 12, 27, 4, 30, tzinfo=ZONE)),
        ("3:45pm. Run /usage-credits", datetime(2026, 12, 24, 15, 45, tzinfo=ZONE)),
        ("3pm (Asia/Shanghai) · progress saved", datetime(2026, 12, 24, 15, 0, tzinfo=ZONE)),
    ],
)
@pytest.mark.usefixtures("stand_in_zones")
def test_claude_forms_from_public_reports(value, expected) -> None:
    """Source: titles of anthropics/claude-code issues 85682, 80903, 81561 and others."""

    result = claude_resets(value)

    assert result.reason_class == "quota_until"
    assert result.resume_at == expected


def test_named_zone_decides_the_day() -> None:
    result = claude_resets("8pm (UTC)", datetime(2026, 12, 24, 1, 0, tzinfo=ZONE))

    assert result.resume_at == datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("spend limit reached · resets Dec 27", datetime(2026, 12, 27, tzinfo=timezone.utc)),
        (
            "spend limit reached (daily; resets 2026-12-25 00:00 UTC)",
            datetime(2026, 12, 25, tzinfo=timezone.utc),
        ),
    ],
)
def test_claude_gateway_spend_cap_forms(message, expected) -> None:
    """Source: Claude Code public docs, /docs/en/errors, spend limit reached."""

    result = classify_reason("claude", {"state": "error", "msg": message}, ERROR_TIME)

    assert result.reason_class == "quota_until"
    assert result.resume_at == expected


@pytest.mark.parametrize(
    "message",
    [
        "You've hit your session limit",
        "You've hit your weekly limit · resets soon",
        "spend limit reached",
    ],
)
def test_claude_limit_without_a_time_is_quota_unknown(message) -> None:
    result = classify_reason("claude", {"state": "error", "msg": message}, ERROR_TIME)

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


@pytest.mark.parametrize(
    "value",
    ["3", "0pm", "13pm", "3pm (Nowhere/City)", "3pm (Asia/../x)"],
)
def test_claude_unreadable_forms(value) -> None:
    result = claude_resets(value)

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


@pytest.mark.usefixtures("stand_in_zones")
def test_naive_error_time_with_a_named_zone_reads_no_host_zone() -> None:
    result = claude_resets("3pm (Asia/Shanghai)", datetime(2026, 12, 24, 8, 0))

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


def test_named_zone_without_time_zone_data_is_quota_unknown(monkeypatch) -> None:
    def missing(name: str):
        raise ZoneInfoNotFoundError(name)

    monkeypatch.setattr(ZONE_LOADER, missing)

    result = claude_resets("3pm (Asia/Shanghai)")

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


def test_claude_lowercase_12_hour_form() -> None:
    """Source: Claude Code public docs, /docs/en/errors, session-limit example."""

    result = classify_reason(
        "claude",
        {"state": "error", "msg": "You've hit your session limit · resets 3:45pm"},
        ERROR_TIME,
    )

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, 24, 15, 45, tzinfo=ZONE)


def test_claude_weekday_12_hour_form() -> None:
    """Source: Claude Code public docs, /docs/en/errors, weekly-limit example."""

    result = classify_reason(
        "claude",
        {"state": "error", "msg": "You've hit your weekly limit · resets Mon 12:00am"},
        ERROR_TIME,
    )

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, 28, 0, 0, tzinfo=ZONE)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Dec 27 05:59 UTC+8", datetime(2026, 12, 27, 5, 59, tzinfo=ZONE)),
        ("December 27, 2026 05:59 UTC+8", datetime(2026, 12, 27, 5, 59, tzinfo=ZONE)),
        ("Dec 27 2026 05:59 UTC+8", datetime(2026, 12, 27, 5, 59, tzinfo=ZONE)),
        ("12/27/2026 05:59 UTC+8", datetime(2026, 12, 27, 5, 59, tzinfo=ZONE)),
        ("12/27 05:59 UTC+8", datetime(2026, 12, 27, 5, 59, tzinfo=ZONE)),
    ],
)
def test_month_first_date_forms(value, expected) -> None:
    result = quota_at(value)

    assert result.reason_class == "quota_until"
    assert result.resume_at == expected
    assert result.source == "status"


def test_claude_reset_wording_with_a_month_first_date() -> None:
    result = classify_reason(
        "claude",
        {"state": "error", "msg": "The usage limit has been reached; resets at Dec 27 05:59 UTC+8"},
        ERROR_TIME,
    )

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, 27, 5, 59, tzinfo=ZONE)


def test_time_only_uses_next_occurrence_after_error_time() -> None:
    later_same_day = quota_at("08:42 UTC+8")
    next_day = quota_at("08:42 UTC+8", datetime(2026, 12, 24, 9, 0, tzinfo=ZONE))
    exact_time = quota_at("08:42 UTC+8", datetime(2026, 12, 24, 8, 42, tzinfo=ZONE))

    assert later_same_day.resume_at == datetime(2026, 12, 24, 8, 42, tzinfo=ZONE)
    assert next_day.resume_at == datetime(2026, 12, 25, 8, 42, tzinfo=ZONE)
    assert exact_time.resume_at == datetime(2026, 12, 24, 8, 43, tzinfo=ZONE)


@pytest.mark.parametrize(
    ("value", "minute", "second", "expected"),
    [
        ("3:05 PM", 5, 0, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("3:05 PM", 5, 10, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("3:05 PM", 5, 59, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("3:05 PM", 6, 0, datetime(2026, 12, 25, 15, 5, tzinfo=ZONE)),
        ("Dec 24 3:05 PM", 5, 0, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("Dec 24 3:05 PM", 5, 10, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("Dec 24 3:05 PM", 5, 59, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("Dec 24 3:05 PM", 6, 0, None),
        ("Thu 3:05 PM", 5, 0, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("Thu 3:05 PM", 5, 10, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("Thu 3:05 PM", 5, 59, datetime(2026, 12, 24, 15, 6, tzinfo=ZONE)),
        ("Thu 3:05 PM", 6, 0, datetime(2026, 12, 31, 15, 5, tzinfo=ZONE)),
    ],
)
def test_error_inside_the_named_minute(value, minute, second, expected) -> None:
    result = quota_at(value, datetime(2026, 12, 24, 15, minute, second, tzinfo=ZONE))

    assert result.resume_at == expected
    assert result.reason_class == ("quota_unknown" if expected is None else "quota_until")


def test_a_time_with_a_year_gets_no_same_minute_allowance() -> None:
    result = quota_at("Dec 24 2026 3:05 PM", datetime(2026, 12, 24, 15, 5, 10, tzinfo=ZONE))

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


def test_time_only_comparison_uses_instant_not_wall_clock() -> None:
    error_time = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)

    result = quota_at("08:42 UTC+8", error_time)

    assert result.resume_at == datetime(2026, 12, 25, 8, 42, tzinfo=ZONE)
    assert result.resume_at > error_time


def test_time_only_rolls_into_next_year() -> None:
    error_time = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)

    result = quota_at("00:15 UTC", error_time)

    assert result.resume_at == datetime(2027, 1, 1, 0, 15, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("value", "expected_offset"),
    [("08:42 UTC-5", -5 * 60), ("08:42 UTC+08:30", 8 * 60 + 30), ("08:42 GMT+8", 8 * 60)],
)
def test_numeric_zone_forms(value, expected_offset) -> None:
    result = quota_at(value)

    assert result.reason_class == "quota_until"
    assert result.resume_at.utcoffset() == timedelta(minutes=expected_offset)


def test_without_a_zone_uses_the_error_time_zone() -> None:
    error_time = datetime(2026, 12, 24, 8, 0, tzinfo=timezone(timedelta(hours=-5)))

    result = quota_at("08:42", error_time)

    assert result.resume_at == datetime(2026, 12, 24, 8, 42, tzinfo=error_time.tzinfo)


def test_codex_date_and_zone_capture() -> None:
    result = classify_reason(
        "codex",
        {"state": "error"},
        ERROR_TIME,
        codex_error={
            "message": "usage limit exceeded; try again at Dec 27 05:59 UTC+8.",
            "codex_error_info": "usage_limit_exceeded",
        },
    )

    assert result.reason_class == "quota_until"
    assert result.resume_at == datetime(2026, 12, 27, 5, 59, tzinfo=ZONE)
    assert result.source == "codex"


def test_no_resume_time_is_quota_unknown() -> None:
    result = classify_reason(
        "claude",
        {"state": "error", "msg": "429 usage cap reached; no reset was supplied"},
        ERROR_TIME,
    )

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None
    assert result.source == "status"


@pytest.mark.parametrize(
    "value",
    [
        "tomorrow",
        "27 Dec 2026 05:59 UTC+8",
        "Feb 30 2027 05:59 UTC+8",
        "08:42 PST",
        "Mon",
        "08:42 UTC+25",
        "08:42 UTC+8:99",
        "25:42 UTC+8",
    ],
)
def test_unreadable_resume_time_degrades_to_quota_unknown(value) -> None:
    result = quota_at(value)

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None
    assert result.source == "status"


def test_more_than_seven_days_away_degrades_to_quota_unknown() -> None:
    result = quota_at("Jan 1 2027 08:42 UTC+8")

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


def test_exactly_seven_days_away_is_kept() -> None:
    error_time = datetime(2026, 12, 24, 8, 42, tzinfo=ZONE)

    result = quota_at("Dec 31 08:42 UTC+8", error_time)

    assert result.reason_class == "quota_until"
    assert result.resume_at == error_time + timedelta(days=7)


def test_naive_error_time_cannot_be_compared_with_zoned_resume_time() -> None:
    result = quota_at("08:42 UTC+8", datetime(2026, 12, 24, 8, 0))

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None
