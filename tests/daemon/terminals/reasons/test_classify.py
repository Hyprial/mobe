"""Classification samples and source-priority checks for terminal stop reasons."""

from datetime import datetime, timedelta, timezone
from importlib.resources import files

import pytest

from mobe.core.app.terminals.reasons import classify_reason


ERROR_TIME = datetime(2026, 12, 24, 8, 14, 54, tzinfo=timezone(timedelta(hours=8)))


@pytest.mark.parametrize(
    ("harness", "status", "codex_error", "expected", "source"),
    [
        pytest.param(
            "claude",
            {
                "state": "error",
                "msg": "API Error: 429 usage limit (out of its allowance: not asked again before 08:42 UTC+8)",
            },
            None,
            "quota_until",
            "status",
            id="claude-quota-until",
        ),
        pytest.param(
            "claude",
            {"state": "error", "msg": "API Error: 429 every account at its usage cap or its usage unread"},
            None,
            "quota_unknown",
            "status",
            id="claude-quota-unknown",
        ),
        pytest.param(
            "claude",
            {
                "state": "error",
                "msg": "API Error: 502 sign-in has expired. This is a server-side issue, usually temporary.",
            },
            None,
            "login",
            "status",
            id="login-beats-temporary",
        ),
        pytest.param(
            "claude",
            {"state": "blocked", "kind": "auth", "msg": "Not logged in · Please run /login"},
            None,
            "login",
            "status",
            id="claude-auth-kind",
        ),
        pytest.param(
            "claude",
            {"state": "error", "msg": "API Error: 500 Internal server error"},
            None,
            "transient",
            "status",
            id="claude-server-error",
        ),
        pytest.param(
            "claude",
            {"state": "error", "msg": "API Error: Repeated 529 Overloaded errors"},
            None,
            "transient",
            "status",
            id="claude-overloaded",
        ),
        pytest.param(
            "claude",
            {"state": "error", "msg": "API Error: Connection refused (ECONNREFUSED)"},
            None,
            "transient",
            "status",
            id="claude-connection-refused",
        ),
        pytest.param(
            "claude",
            {"state": "error", "msg": "Prompt is too long"},
            None,
            "too_long",
            "status",
            id="claude-too-long",
        ),
        pytest.param(
            "claude",
            {"state": "error", "msg": "There's an issue with the selected model (fake-model)"},
            None,
            "model",
            "status",
            id="claude-model",
        ),
        pytest.param(
            "claude",
            {"state": "blocked", "kind": "permission", "msg": "Do you trust this folder?"},
            None,
            "trust",
            "status",
            id="claude-trust",
        ),
        pytest.param(
            "claude",
            {"state": "blocked", "kind": "permission", "msg": "Allow this tool?"},
            None,
            "permission",
            "status",
            id="claude-permission",
        ),
        pytest.param(
            "codex",
            {"state": "error"},
            {
                "message": "exceeded retry limit, last status: 429 Too Many Requests",
                "codex_error_info": {"response_too_many_failed_attempts": {"http_status_code": 429}},
            },
            "quota_unknown",
            "codex",
            id="codex-quota-unknown",
        ),
        pytest.param(
            "codex",
            {"state": "error"},
            {
                "message": "unexpected status 401 Unauthorized: invalid credential",
                "codex_error_info": {"http_connection_failed": {"http_status_code": 401}},
            },
            "login",
            "codex",
            id="codex-login-code",
        ),
        pytest.param(
            "codex",
            {"state": "error"},
            {"message": "high demand", "codex_error_info": "internal_server_error"},
            "transient",
            "codex",
            id="codex-internal-error",
        ),
        pytest.param(
            "codex",
            {"state": "error"},
            {
                "message": "unexpected status 503 Service Unavailable: Overloaded",
                "codex_error_info": {"http_connection_failed": {"http_status_code": 503}},
            },
            "transient",
            "codex",
            id="codex-overloaded",
        ),
        pytest.param(
            "codex",
            {"state": "error"},
            {
                "message": "Codex ran out of room in the model's context window",
                "codex_error_info": "context_window_exceeded",
            },
            "too_long",
            "codex",
            id="codex-context-window",
        ),
        pytest.param(
            "codex",
            {"state": "error"},
            {"message": "The model does not exist", "codex_error_info": "model_not_found"},
            "model",
            "codex",
            id="codex-model",
        ),
        pytest.param(
            "pi",
            {
                "state": "error",
                "msg": '429: {"message":"usage limit (out of its allowance: not asked again before 08:42 UTC+8)"}',
            },
            None,
            "quota_until",
            "status",
            id="pi-quota-until",
        ),
        pytest.param(
            "pi",
            {"state": "error", "msg": '429: {"message":"every account at its usage cap"}'},
            None,
            "quota_unknown",
            "status",
            id="pi-quota-unknown",
        ),
        pytest.param(
            "pi",
            {"state": "error", "msg": '401: {"code":"invalid_api_key"}'},
            None,
            "login",
            "status",
            id="pi-login",
        ),
        pytest.param(
            "pi",
            {"state": "error", "msg": '500: {"message":"Internal server error"}'},
            None,
            "transient",
            "status",
            id="pi-server-error",
        ),
        pytest.param(
            "pi",
            {"state": "error", "msg": '503: {"code":"server_overloaded"}'},
            None,
            "transient",
            "status",
            id="pi-overloaded",
        ),
        pytest.param(
            "pi",
            {"state": "error", "msg": '400: {"code":"context_length_exceeded"}'},
            None,
            "too_long",
            "status",
            id="pi-too-long",
        ),
        pytest.param(
            "pi",
            {"state": "error", "msg": '404: {"code":"model_not_found"}'},
            None,
            "model",
            "status",
            id="pi-model",
        ),
        pytest.param(
            "pi",
            {"state": "error", "msg": "Connection error."},
            None,
            "transient",
            "status",
            id="pi-connection-error",
        ),
        pytest.param(
            "agy",
            {"state": "blocked", "kind": "auth", "msg": "Sign in required"},
            None,
            "login",
            "status",
            id="agy-login",
        ),
        pytest.param(
            "agy",
            {"state": "blocked", "kind": "permission", "msg": "Trust this folder?"},
            None,
            "trust",
            "status",
            id="agy-trust",
        ),
        pytest.param(
            "agy",
            {"state": "blocked", "kind": "permission", "msg": "Approve this tool?"},
            None,
            "permission",
            "status",
            id="agy-permission",
        ),
    ],
)
def test_collected_sample_classes(harness, status, codex_error, expected, source) -> None:
    result = classify_reason(harness, status, ERROR_TIME, codex_error=codex_error)

    assert result.reason_class == expected
    assert result.source == source


def test_hook_has_highest_priority() -> None:
    result = classify_reason(
        "claude",
        {"state": "error", "msg": "API Error: 500 Internal server error"},
        ERROR_TIME,
        hook_reason="authentication_failed",
    )

    assert result.reason_class == "login"
    assert result.source == "hook"


def test_status_has_priority_over_codex_error() -> None:
    result = classify_reason(
        "codex",
        {"state": "error", "msg": "token has expired"},
        ERROR_TIME,
        codex_error={"message": "high demand", "codex_error_info": "internal_server_error"},
    )

    assert result.reason_class == "login"
    assert result.source == "status"


def test_codex_error_accepts_a_bare_error_code() -> None:
    result = classify_reason(
        "codex",
        {"state": "error"},
        ERROR_TIME,
        codex_error="internal_server_error",
    )

    assert result.reason_class == "transient"
    assert result.source == "codex"
    assert result.text == ""


def test_codex_error_is_not_a_source_for_other_harnesses() -> None:
    result = classify_reason(
        "claude",
        {"state": "error", "msg": "something new"},
        ERROR_TIME,
        hook_reason="authentication_failed",
        codex_error={"codex_error_info": "internal_server_error"},
    )
    other = classify_reason(
        "pi",
        {"state": "error", "msg": "something new"},
        ERROR_TIME,
        hook_reason="authentication_failed",
        codex_error={"codex_error_info": "internal_server_error"},
    )

    assert result.reason_class == "login"
    assert result.source == "hook"
    assert other.reason_class == "unrecognised"
    assert other.source == "none"


def test_unknown_harness_and_unrecognised_error() -> None:
    unknown = classify_reason("unknown", {"state": "error", "msg": "429 usage limit"}, ERROR_TIME)
    new_error = classify_reason("claude", {"state": "error", "msg": "a new failure"}, ERROR_TIME)

    assert unknown.reason_class == "unrecognised"
    assert unknown.source == "none"
    assert new_error.reason_class == "unrecognised"
    assert new_error.source == "none"
    assert new_error.resume_at is None
    assert new_error.text == "a new failure"


@pytest.mark.parametrize("state", ["done", "working", "idle", "starting", "unknown", None])
@pytest.mark.parametrize(
    "message",
    [
        "You are out of quota until 08:42 UTC+8",
        "HTTP 429 means usage limit",
        "Please run /login because sign-in has expired",
        "retry after 500 errors",
    ],
)
def test_non_error_chat_bait_is_never_classified(state, message) -> None:
    result = classify_reason(
        "claude",
        {"state": state, "msg": message},
        ERROR_TIME,
        hook_reason="authentication_failed",
        codex_error={"codex_error_info": {"http_status_code": 401}},
    )

    assert result.reason_class == "not-an-error"
    assert result.source == "state"
    assert result.resume_at is None
    assert result.text == message


def test_every_output_path_redacts_email_addresses() -> None:
    first = "account" + "@" + "example" + "." + "invalid"
    second = "other" + "@" + "sample" + "." + "test"
    cases = [
        classify_reason(
            "claude",
            {"state": "error", "msg": f"{first} sign-in has expired; usually temporary"},
            ERROR_TIME,
        ),
        classify_reason(
            "codex",
            {"state": "error"},
            ERROR_TIME,
            codex_error={"message": f"{first} token has expired", "codex_error_info": "unlisted"},
        ),
        classify_reason("claude", {"state": "error", "msg": f"new failure from {first}"}, ERROR_TIME),
        classify_reason("claude", {"state": "done", "msg": f"chat mentions {first} and {second}"}, ERROR_TIME),
    ]

    for result in cases:
        assert first not in result.text
        assert "[email redacted]" in result.text
    assert second not in cases[-1].text
    assert cases[-1].text.count("[email redacted]") == 2


def test_only_supported_template_data_is_packaged() -> None:
    package = files("mobe.core.app.terminals.reasons").joinpath("templates")

    assert {entry.name for entry in package.iterdir() if entry.name.endswith(".json")} == {
        "agy.json",
        "claude.json",
        "codex.json",
        "pi.json",
    }
