"""Resume-time forms, boundaries and degradation for quota stop reasons."""

from datetime import datetime, timedelta, timezone

import pytest

from mobe.core.app.terminals.reasons import classify_reason


ZONE = timezone(timedelta(hours=8))
ERROR_TIME = datetime(2026, 12, 24, 8, 14, 54, tzinfo=ZONE)


def quota_at(value: str, error_time: datetime = ERROR_TIME):
    return classify_reason(
        "claude",
        {
            "state": "error",
            "msg": f"429 usage limit (out of its allowance: not asked again before {value})",
        },
        error_time,
    )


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
    assert exact_time.resume_at == datetime(2026, 12, 25, 8, 42, tzinfo=ZONE)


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
