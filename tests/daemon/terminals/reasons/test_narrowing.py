"""Narrow rules: unseen wording is refused, documented wording keeps its class.

Sources named per test. "samples" means the collected hc-only results, "docs"
the Claude Code errors page at code.claude.com/docs/en/errors, and "codex"
openai/codex at c38deaad741577294d6fc4769532ec6c3d07dc79. Real DST cases load
America/New_York from the host and fail if it has no time zone data.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from mobe.core.app.terminals.reasons import classify_reason
from mobe.core.app.terminals.reasons.classifier import MAX_TEXT, _match


ZONE = timezone(timedelta(hours=8))
ERROR_TIME = datetime(2026, 12, 24, 8, 14, 54, tzinfo=ZONE)


def classify(harness, message, error_time=ERROR_TIME, **extra):
    return classify_reason(harness, {"state": "error", "msg": message}, error_time, **extra)


def codex(info, message="", error_time=ERROR_TIME):
    return classify_reason(
        "codex",
        {"state": "error"},
        error_time,
        codex_error={"message": message, "codex_error_info": info},
    )


@pytest.mark.parametrize(
    ("harness", "message"),
    [
        ("claude", 'API Error: 502 {"error":{"type":"authentication_error"}}'),
        ("claude", "API Error: 401 Unauthorized (ref 429)"),
        ("claude", "API Error: 429 OAuth token rate limit reached · resets 3pm"),
        ("claude", "API Error: 502 stream reset 2 times after timeout"),
        ("claude", "API Error: Connection reset at 15:05 UTC"),
        ("claude", "API Error: 400 max_tokens=512 exceeds model limit"),
        ("claude", "API Error: 404 model claude-sonnet-5-500 not found"),
        ("claude", "You've hit your context limit"),
        ("pi", '502: {"message":"token has expired. Usually temporary"}'),
        ("pi", "Error: 401 Unauthorized (timed out refreshing token)"),
        ("pi", '502: {"type":"authentication_error","message":"OAuth token expired"}'),
        ("pi", "50000 tokens exceed model limit"),
        ("pi", "42900 tokens exceeded"),
    ],
)
def test_invented_message_is_refused(harness, message) -> None:
    """Source: invented by the review, to prove a refusal."""

    result = classify(harness, message)

    assert result.reason_class == "unrecognised"
    assert result.resume_at is None


def test_invented_too_long_behind_a_401_prefix_is_not_login() -> None:
    """Source: invented by the review; context_length_exceeded is in the samples."""

    assert classify("pi", "40100: context_length_exceeded").reason_class == "too_long"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("OAuth token revoked · Please run /login", "login"),
        ("Please run /login · API Error: 401 OAuth access token has expired", "login"),
        ("Failed to authenticate: OAuth session expired and could not be refreshed", "login"),
        ("Invalid API key · Fix external API key", "login"),
        ("API Error: Server is temporarily limiting requests (not your usage limit)", "transient"),
        ("Request timed out", "transient"),
        ("API Error: Connection lost mid-response. The response above may be incomplete.", "transient"),
        ("You've hit your org's monthly spend limit · visit the admin page", "quota_unknown"),
        ("API Error: Request rejected (429) · this may be a temporary capacity issue.", "quota_unknown"),
        ("PROMPT IS TOO LONG", "too_long"),
    ],
)
def test_claude_documented_wording(message, expected) -> None:
    """Source: docs; the upper-case case is invented to show case is ignored."""

    assert classify("claude", message).reason_class == expected


@pytest.mark.parametrize(
    "message",
    [
        "You've hit your session limit. Resets at 3:45pm",
        "Usage limit reached · limit resets 3:45pm",
        "You've hit your weekly limit · resets Thursday 3:45pm",
    ],
)
def test_reset_next_to_quota_wording(message) -> None:
    """Source: docs wording; capital R and the full weekday are invented variants."""

    result = classify("claude", message)

    assert result.resume_at == datetime(2026, 12, 24, 15, 45, tzinfo=ZONE)


@pytest.mark.parametrize(
    "value",
    [
        "8pm (UTC -5)",
        "8pm (Eastern Time)",
        "8pm (UTC -5",
        "10:30pm (",
        "8pm — Eastern Time",
        "Dec 0 08:42 UTC+8",
        "00/25 08:42 UTC+8",
        "2026-12-00 08:42 UTC+8",
        "0000-12-25 00:00 UTC",
        "Dec 0",
        "8pm " + "x" * 200,
    ],
)
def test_time_that_cannot_be_read_whole_is_unknown(value) -> None:
    """Source: invented, to prove a refusal; the carrier sentence is from the docs."""

    result = classify("claude", f"You've hit your session limit · resets {value}")

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ("unauthorized", "login"),
        ("rate_limit_exceeded", "quota_unknown"),
        ("gateway_spend_limit_exceeded", "quota_unknown"),
        ({"http_connection_failed": {"http_status_code": None}}, "transient"),
        ({"response_stream_disconnected": {"http_status_code": None}}, "transient"),
        ({"http_connection_failed": {"http_status_code": 403}}, "unrecognised"),
        ("sandbox_error", "unrecognised"),
    ],
)
def test_codex_enumeration(info, expected) -> None:
    """Source: codex protocol.rs CodexErrorInfo and error.rs to_codex_protocol_error."""

    assert codex(info).reason_class == expected


def test_codex_message_is_not_read_as_a_code() -> None:
    """Source: invented by the review; the info name is from codex protocol.rs."""

    result = codex("unauthorized", "upstream returned internal_server_error")

    assert result.reason_class == "login"


def test_codex_last_full_stop_is_optional() -> None:
    """Source: codex error.rs retry_suffix, with the full stop removed."""

    result = codex("usage_limit_exceeded", "You’ve hit your usage limit. Try again at 3:05 PM")

    assert result.resume_at == datetime(2026, 12, 24, 15, 5, tzinfo=ZONE)


@pytest.mark.parametrize(
    ("value", "error_utc", "expected_utc"),
    [
        ("1:45am", (11, 1, 6, 30, 0), (11, 1, 6, 45)),
        ("1:15am", (11, 1, 5, 30, 0), (11, 1, 6, 15)),
        ("1:15am", (11, 1, 6, 15, 30), (11, 1, 6, 16)),
        ("1:59am", (11, 1, 5, 59, 30), (11, 1, 6, 0)),
    ],
)
def test_repeated_hour_takes_the_first_instant_after_the_error(
    value, error_utc, expected_utc
) -> None:
    """Source: invented instants at the 2026 New York fall-back."""

    zone = ZoneInfo("America/New_York")
    error_time = datetime(2026, *error_utc, tzinfo=timezone.utc).astimezone(zone)

    result = classify("claude", f"You've hit your session limit · resets {value}", error_time)

    expected = datetime(2026, *expected_utc, tzinfo=timezone.utc)
    assert result.resume_at.astimezone(timezone.utc) == expected


@pytest.mark.parametrize(
    ("value", "error_time"),
    [
        ("2:30am (America/New_York)", datetime(2026, 3, 8, 5, 0, tzinfo=timezone.utc)),
        ("Nov 7 10:00am (America/New_York)", datetime(2026, 10, 31, 14, 0, tzinfo=timezone.utc)),
    ],
)
def test_missing_local_time_and_real_seven_days(value, error_time) -> None:
    """Source: invented; the gap and a span of seven days and one hour."""

    ZoneInfo("America/New_York")

    result = classify("claude", f"You've hit your session limit · resets {value}", error_time)

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


def test_naive_error_time_gives_no_time() -> None:
    """Source: invented, to prove a refusal."""

    result = classify(
        "claude", "You've hit your session limit · resets 3pm", datetime(2026, 12, 24, 8, 0)
    )

    assert result.resume_at is None


@pytest.mark.parametrize("extra", [1, 100_000])
def test_text_over_the_limit_is_not_matched_and_is_cut(extra) -> None:
    """Source: invented; two sizes show that the text read does not grow."""

    head = "Prompt is too long "
    result = classify("claude", head + "a" * (MAX_TEXT - len(head) + extra))

    assert result.reason_class == "unrecognised"
    assert len(result.text) <= MAX_TEXT


def test_text_at_the_limit_is_matched() -> None:
    """Source: invented boundary case."""

    head = "Prompt is too long "

    assert classify("claude", head + "a" * (MAX_TEXT - len(head))).reason_class == "too_long"


def test_long_codex_message_still_uses_the_error_info() -> None:
    """Source: invented boundary case."""

    result = codex("unauthorized", "x" * (MAX_TEXT + 1))

    assert result.reason_class == "login"


def test_cut_does_not_leave_part_of_a_secret() -> None:
    """Source: invented; the address is assembled at run time."""

    address = "someone" + "@" + "example" + ".invalid"
    result = classify("claude", "a " * ((MAX_TEXT - 6) // 2) + address)

    assert "someon" not in result.text


@pytest.mark.parametrize(
    ("template", "kept"),
    [
        ("Authorization: Bearer {s} rejected", "rejected"),
        ("url: http://127.0.0.1:1/v1?api_key={s}&x=1", "127.0.0.1:1/v1"),
        ("access_token={s} failed", "failed"),
        ('{{"api_key": "{s}"}}', "api_key"),
        ("Incorrect API key provided: sk-{s}", "Incorrect API key"),
        ("clone https://user:{s}@host.invalid/repo failed", "host.invalid/repo"),
    ],
)
def test_secrets_are_hidden(template, kept) -> None:
    """Source: invented secrets; only the loopback address shape is from samples."""

    secret = "Zz9" + "Qq8" * 4
    result = classify("claude", template.format(s=secret))

    assert secret not in result.text
    assert kept in result.text


def test_codex_text_is_used_only_for_a_codex_error_state() -> None:
    """Source: invented, to prove a refusal."""

    error = {"message": "from the session file", "codex_error_info": "unauthorized"}
    other = classify_reason("claude", {"state": "error"}, ERROR_TIME, codex_error=error)
    idle = classify_reason("codex", {"state": "idle"}, ERROR_TIME, codex_error=error)

    assert other.text == ""
    assert idle.text == ""


def test_a_note_in_a_rule_does_not_disable_it() -> None:
    """Source: invented rule."""

    rules = ({"class": "x", "text": "a", "note": "b"},)

    assert _match(rules, {"text": "a"}) == ("x", None)
