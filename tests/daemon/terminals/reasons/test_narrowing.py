"""Narrow rules: unseen wording is refused, documented wording keeps its class.

Sources named per test. "samples" means the collected hc-only results, "docs"
the Claude Code errors page at code.claude.com/docs/en/errors, "hooks" its
hooks page, and "codex" openai/codex at
c38deaad741577294d6fc4769532ec6c3d07dc79. DST cases use a New York zone defined
here with the 2026 rules, so they need no time zone data on the host.
"""

import json
import re
from datetime import datetime, timedelta, timezone, tzinfo
from importlib.resources import files

import pytest

from mobe.core.app.terminals.reasons import classify_reason
from mobe.core.app.terminals.reasons.classifier import MAX_TEXT, _REDACTIONS, _match
from mobe.core.app.terminals.reasons.resume import parse_resume_time


ZONE = timezone(timedelta(hours=8))
ERROR_TIME = datetime(2026, 12, 24, 8, 14, 54, tzinfo=ZONE)


class NewYork2026(tzinfo):
    """America/New_York for 2026: EDT from 8 March 07:00 to 1 November 06:00 UTC."""

    def utcoffset(self, value):
        if value is None:
            return timedelta(hours=-5)
        wall = value.replace(tzinfo=None, fold=0)
        if datetime(2026, 3, 8, 2) <= wall < datetime(2026, 3, 8, 3):
            summer = value.fold == 1
        elif datetime(2026, 11, 1, 1) <= wall < datetime(2026, 11, 1, 2):
            summer = value.fold == 0
        else:
            summer = datetime(2026, 3, 8, 3) <= wall < datetime(2026, 11, 1, 1)
        return timedelta(hours=-4 if summer else -5)

    def dst(self, value):
        return self.utcoffset(value) - timedelta(hours=-5)

    def tzname(self, value):
        return "EDT" if self.dst(value) else "EST"

    def fromutc(self, value):
        instant = value.replace(tzinfo=None)
        start, end = datetime(2026, 3, 8, 7), datetime(2026, 11, 1, 6)
        local = instant + timedelta(hours=-4 if start <= instant < end else -5)
        repeated = end <= instant < end + timedelta(hours=1)
        return local.replace(tzinfo=self, fold=int(repeated))


NEW_YORK = NewYork2026()
ZONE_LOADER = "mobe.core.app.terminals.reasons.resume.ZoneInfo"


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

    error_time = datetime(2026, *error_utc, tzinfo=timezone.utc).astimezone(NEW_YORK)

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
def test_missing_local_time_and_real_seven_days(value, error_time, monkeypatch) -> None:
    """Source: invented; the gap and a span of seven days and one hour."""

    monkeypatch.setattr(ZONE_LOADER, {"America/New_York": NEW_YORK}.__getitem__)

    local = error_time.astimezone(NEW_YORK)

    result = classify("claude", f"You've hit your session limit · resets {value}", local)

    assert result.reason_class == "quota_unknown"
    assert result.resume_at is None


@pytest.mark.parametrize(
    ("utc", "local", "offset", "fold"),
    [
        ((1, 15, 12, 0), (1, 15, 7, 0), -5, 0),
        ((3, 8, 6, 59), (3, 8, 1, 59), -5, 0),
        ((3, 8, 7, 0), (3, 8, 3, 0), -4, 0),
        ((7, 4, 12, 0), (7, 4, 8, 0), -4, 0),
        ((11, 1, 5, 30), (11, 1, 1, 30), -4, 0),
        ((11, 1, 6, 30), (11, 1, 1, 30), -5, 1),
        ((11, 1, 7, 0), (11, 1, 2, 0), -5, 0),
        ((12, 1, 12, 0), (12, 1, 7, 0), -5, 0),
    ],
)
def test_the_test_zone_follows_new_york_2026(utc, local, offset, fold) -> None:
    """Source: the US rule, second Sunday of March and first Sunday of November."""

    value = datetime(2026, *utc, tzinfo=timezone.utc).astimezone(NEW_YORK)

    assert value.replace(tzinfo=None) == datetime(2026, *local)
    assert value.fold == fold
    assert value.utcoffset() == timedelta(hours=offset)
    assert value.astimezone(timezone.utc) == datetime(2026, *utc, tzinfo=timezone.utc)
    skipped = datetime(2026, 3, 8, 2, 30, tzinfo=NEW_YORK)
    assert skipped.utcoffset() == timedelta(hours=-5)
    assert skipped.replace(fold=1).utcoffset() == timedelta(hours=-4)


def test_model_not_found_hook() -> None:
    """Source: hooks, StopFailure matcher values."""

    result = classify("claude", "API Error: 500 Internal server error", hook_reason="model_not_found")

    assert result.reason_class == "model"
    assert result.source == "hook"


@pytest.mark.parametrize("hook", ["rate_limit", "server_error"])
def test_hooks_that_would_hide_the_text_are_not_rules(hook) -> None:
    """Source: hooks for the values; sign-in wording is from the samples."""

    result = classify("claude", "API Error: 502 sign-in has expired", hook_reason=hook)

    assert result.reason_class == "login"
    assert result.source == "status"


@pytest.mark.parametrize(
    ("harness", "message"),
    [("claude", "account's rate limit"), ("codex", "token has expired")],
)
def test_wording_without_a_source_is_refused(harness, message) -> None:
    """Source: none found, to prove a refusal."""

    assert classify(harness, message).reason_class == "unrecognised"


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


def test_long_codex_message_is_not_read_in_part() -> None:
    """Source: invented boundary case."""

    result = codex("unauthorized", "x" * (MAX_TEXT + 1))

    assert result.reason_class == "unrecognised"
    assert result.source == "none"


@pytest.mark.parametrize(
    ("harness", "status", "extra"),
    [
        (
            "codex",
            {"state": "error"},
            {
                "codex_error": {
                    "message": "sign-in has expired " + "x" * MAX_TEXT,
                    "codex_error_info": {"http_connection_failed": {"http_status_code": 502}},
                }
            },
        ),
        (
            "codex",
            {"state": "error", "msg": "sign-in has expired " + "x" * MAX_TEXT},
            {"codex_error": {"codex_error_info": "internal_server_error"}},
        ),
        ("claude", {"state": "blocked", "kind": "permission", "msg": "x" * (MAX_TEXT + 1)}, {}),
        ("agy", {"state": "blocked", "kind": "permission", "msg": "x" * (MAX_TEXT + 1)}, {}),
        ("claude", {"state": "blocked", "kind": "k" * (MAX_TEXT + 1)}, {}),
        ("claude", {"state": "error", "msg": "Prompt is too long"}, {"hook_reason": "h" * 4001}),
    ],
)
def test_any_text_over_the_limit_is_unrecognised(harness, status, extra) -> None:
    """Source: invented, to prove a refusal."""

    result = classify_reason(harness, status, ERROR_TIME, **extra)

    assert result.reason_class == "unrecognised"
    assert result.source == "none"


def unbounded_repeats(node) -> bool:
    if isinstance(node, re._parser.SubPattern):
        node = list(node)
    if not isinstance(node, (list, tuple)):
        return False
    if len(node) == 2 and str(node[0]) in {"MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"}:
        if node[1][1] == re._parser.MAXREPEAT:
            return True
    return any(unbounded_repeats(item) for item in node)


@pytest.mark.parametrize("harness", ["agy", "claude", "codex", "pi"])
def test_no_template_pattern_repeats_without_a_bound(harness) -> None:
    """Source: invented rule check; it reads the patterns and measures no time."""

    templates = files("mobe.core.app.terminals.reasons").joinpath("templates")
    document = json.loads(templates.joinpath(f"{harness}.json").read_text(encoding="utf-8"))
    unbounded = [
        pattern
        for rule in document["rules"]
        for key, pattern in rule.items()
        if key != "class" and unbounded_repeats(re._parser.parse(pattern))
    ]

    assert unbounded == []


@pytest.mark.parametrize(
    "secret_line",
    [
        "x-api-key: {s}",
        "api-key: {s}",
        "api_key: {s}",
        'api_key: "{s}"',
        "token: {s}",
        "secret: {s}",
        "password: {s}",
        '401: "{{\\"api_key\\": \\"{s}\\"}}"',
        "Authorization: Basic {s}",
        "Authorization: Bearer 42|{s}",
        "Authorization: Bearer a:{s}",
        "ghs_{s}",
        "ghu_{s}",
        "ghr_{s}",
    ],
)
def test_more_secret_forms_are_hidden(secret_line) -> None:
    """Source: invented values in the forms the second review names."""

    secret = "Zz9" + "Qq8" * 4

    result = classify("claude", secret_line.format(s=secret) + " rejected")

    assert secret not in result.text
    assert "rejected" in result.text


def test_gateway_time_comes_before_the_upstream_reset() -> None:
    """Source: gateway wrapper from the samples around the docs limit wording."""

    result = classify(
        "claude",
        "API Error: Request rejected (429) · Claude: You've hit your session limit · "
        "resets 11pm (Asia/Shanghai). (out of its allowance: not asked again before 08:42 UTC+8)",
    )

    assert result.resume_at == datetime(2026, 12, 24, 8, 42, tzinfo=ZONE)


@pytest.mark.parametrize(
    "message",
    [
        "YOU'VE HIT YOUR WEEKLY LIMIT · RESETS THU 3:45PM",
        "You've hit your session limit · resets AT 3:45pm",
    ],
)
def test_reset_time_ignores_case(message) -> None:
    """Source: docs wording with invented capitals."""

    assert classify("claude", message).resume_at == datetime(2026, 12, 24, 15, 45, tzinfo=ZONE)


def test_gap_earlier_the_same_day_means_the_next_day(monkeypatch) -> None:
    """Source: docs wording; the instants are invented around the 2026 spring change."""

    monkeypatch.setattr(ZONE_LOADER, {"America/New_York": NEW_YORK}.__getitem__)
    error_time = datetime(2026, 3, 9, 1, 35, tzinfo=timezone.utc)

    result = classify(
        "claude",
        "You've hit your session limit · resets 2:35am (America/New_York)",
        error_time,
    )

    assert result.resume_at.astimezone(timezone.utc) == datetime(
        2026, 3, 9, 6, 35, tzinfo=timezone.utc
    )


def test_codex_too_many_attempts_without_a_status_is_transient() -> None:
    """Source: codex protocol.rs, ResponseTooManyFailedAttempts with an optional status."""

    info = {"response_too_many_failed_attempts": {"http_status_code": None}}

    assert codex(info).reason_class == "transient"


def test_an_over_long_resume_value_is_refused() -> None:
    """Source: invented; readable apart from its length."""

    assert parse_resume_time("8pm" + " " * 200 + "(UTC)", ERROR_TIME) is None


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


AT = chr(64)
BACKSLASH = chr(92)


@pytest.mark.parametrize(
    "form",
    [
        "{local}%40{domain}",
        "{local}%2540{domain}",
        "j\u00f6{local}{at}{domain}",
        "{local}{at}[{ip}]",
        "{local}{at}\u4f8b\u3048.{domain}",
        "{local}\uff20{domain}",
        "{local}\ufe6b{domain}",
        "{local}{bs}u0040{domain}",
        '"{local}"{at}{domain}',
        "<{local}{at}{domain}>",
        '{{"email":"{local}{at}{domain}"}}',
    ],
)
def test_every_address_form_is_hidden(form) -> None:
    """Source: invented values in the forms the third review names, and close ones."""

    local, domain = "perso" + "nq", "exam" + "ple.inva" + "lid"
    ip = ".".join(["192", "0", "2", "1"])
    address = form.format(local=local, domain=domain, ip=ip, at=AT, bs=BACKSLASH)

    result = classify("claude", f"bad {address} rejected")

    assert result.text == "bad [email redacted] rejected"


@pytest.mark.parametrize("depth", [1, 2, 3, 7, 15])
def test_escaped_credentials_are_hidden_at_any_depth(depth) -> None:
    """Source: invented values; an error body escaped again inside another string."""

    secret = "Zz9" + "Qq8" * 4
    quote = BACKSLASH * depth + '"'
    body = f"{quote}api_key{quote}: {quote}{secret}{quote}"

    result = classify("claude", "401: {" + body + "} rejected")

    assert secret not in result.text
    assert "rejected" in result.text


@pytest.mark.parametrize(
    "value",
    [
        "a1b2c3d4" * 5,
        "Ab3" * 14,
        "Qx7/Lm2+" + "Tz9kPqR4vNw8Ys1Bd6HfGj3" + "==",
    ],
)
def test_a_long_random_run_is_hidden_without_a_key_name(value) -> None:
    """Source: invented values."""

    result = classify("claude", f"got {value} back")

    assert result.text == "got [redacted] back"


@pytest.mark.parametrize(
    "message",
    [
        "model claude-sonnet-4-5-20250929 not found",
        "model us.anthropic.claude-3-5-sonnet-20241022-v2:0 not found",
        "model gpt-6.3-codex-max-2026-12-01 not found",
        "read /srv/sessions/2026/12/24/rollout-2026-12-24T08-14-54-0199aaaa-bbbb-7ccc.jsonl",
        "GET http://127.0.0.1:8080/v1/usage_report/messages?starting_at=2026-12-01T00:00:00Z",
        "request id 123e4567-e89b-12d3-a456-426614174000 failed",
        "see https://docs.claude.com/en/docs/claude-code/errors#oauth-token-revoked",
        "API Error: Repeated 529 Overloaded errors",
        "not asked again before 08:42 UTC+8",
    ],
)
def test_ordinary_error_text_stays_readable(message) -> None:
    """Source: invented ids and paths in the shapes of ordinary errors; a guard."""

    assert classify("claude", message).text == message


def test_hiding_does_not_change_the_class() -> None:
    """Source: invented values around wording from the docs."""

    hidden = "a1b2c3d4" * 5 + " perso" + AT + "host"

    result = classify("claude", f"Prompt is too long {hidden}")

    assert result.reason_class == "too_long"
    assert result.text == "Prompt is too long [redacted] [email redacted]"


def test_no_hiding_pattern_repeats_without_a_bound() -> None:
    """Source: invented rule check; it reads the patterns and measures no time."""

    unbounded = [
        pattern.pattern
        for pattern, _ in _REDACTIONS
        if unbounded_repeats(re._parser.parse(pattern.pattern))
    ]

    assert unbounded == []


@pytest.mark.parametrize("head", ["key=a'" * 266, "key=a'" * 265 + "x" * 21])
def test_text_that_grows_while_hidden_is_not_split(head) -> None:
    """Source: invented; the key rule lengthens the run past the input limit; a guard."""

    local, domain = "perso" + "nq", "exam" + "ple.inva" + "lid"

    result = classify("claude", head + local + AT + domain)

    assert "pers" not in result.text
    assert "exam" not in result.text
    assert "lid" not in result.text
