"""Focused CLI tests for ``mobe daemon proxy`` using a stubbed daemon port."""

from __future__ import annotations

import json
import os
from typing import Any

import pytest

from mobe.cli.commands.common.services import get_services
from mobe.error import codes

from .conftest import (
    SYNTHETIC_CREDENTIAL_ENDPOINT,
    SYNTHETIC_ENDPOINT,
    WORKER_ENV,
    FakeDaemon,
    invoke,
    proxy_state,
)


def test_help_and_bare_groups(daemon: FakeDaemon) -> None:
    proxy_help = invoke(["daemon", "proxy", "--help"])
    assert proxy_help.exit_code == 0, proxy_help.output
    for name in ("show", "set", "reset", "test"):
        assert name in proxy_help.stdout

    set_help = invoke(["daemon", "proxy", "set", "--help"])
    assert set_help.exit_code == 0, set_help.output
    for name in ("auto", "off", "custom"):
        assert name in set_help.stdout

    bare_proxy = invoke(["daemon", "proxy"])
    assert bare_proxy.exit_code == 2
    assert "Commands" in (bare_proxy.stdout + bare_proxy.stderr)

    bare_set = invoke(["daemon", "proxy", "set"])
    assert bare_set.exit_code == 2
    assert "Commands" in (bare_set.stdout + bare_set.stderr)
    assert daemon.calls == []


def test_show_json_and_human_rendering(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.get"] = proxy_state(
        revision=3,
        mode="auto",
        source="environment",
        noProxy=[".example.test"],
    )

    json_res = invoke(["daemon", "proxy", "show", "--json"])
    assert json_res.exit_code == 0, json_res.output
    assert json.loads(json_res.stdout) == {
        "ok": True,
        "revision": 3,
        "mode": "auto",
        "source": "environment",
        "noProxy": [".example.test"],
    }

    daemon.answers["daemon.proxy.get"] = proxy_state(
        revision=4,
        mode="custom",
        source="custom",
        endpoint=SYNTHETIC_ENDPOINT,
        noProxy=[".example.test", "api.example.test"],
    )
    human_res = invoke(["daemon", "proxy", "show"])
    assert human_res.exit_code == 0, human_res.output
    assert "mode: custom" in human_res.stdout
    assert "source: custom" in human_res.stdout
    assert "revision: 4" in human_res.stdout
    assert f"endpoint: {SYNTHETIC_ENDPOINT}" in human_res.stdout
    assert ".example.test, api.example.test" in human_res.stdout
    assert daemon.calls == [("daemon.proxy.get", {}), ("daemon.proxy.get", {})]


def test_set_auto_and_off_fetch_revision_when_omitted(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.get"] = proxy_state(revision=2)
    daemon.answers["daemon.proxy.set"] = lambda params: {
        "revision": params["expectedRevision"] + 1,
        "mode": params["mode"],
        "source": "direct",
        "noProxy": params["noProxy"],
    }

    auto_res = invoke(
        [
            "daemon",
            "proxy",
            "set",
            "auto",
            "--no-proxy",
            ".example.test",
            "--no-proxy",
            "api.example.test",
            "--json",
        ]
    )
    assert auto_res.exit_code == 0, auto_res.output
    assert json.loads(auto_res.stdout) == {
        "ok": True,
        "revision": 3,
        "mode": "auto",
        "source": "direct",
        "noProxy": [".example.test", "api.example.test"],
    }
    assert daemon.calls == [
        ("daemon.proxy.get", {}),
        (
            "daemon.proxy.set",
            {
                "expectedRevision": 2,
                "mode": "auto",
                "noProxy": [".example.test", "api.example.test"],
            },
        ),
    ]

    daemon.calls.clear()
    off_res = invoke(["daemon", "proxy", "set", "off", "--json"])
    assert off_res.exit_code == 0, off_res.output
    assert daemon.calls == [
        ("daemon.proxy.get", {}),
        ("daemon.proxy.set", {"expectedRevision": 2, "mode": "off", "noProxy": []}),
    ]


def test_set_custom_stdin_fetches_revision_and_does_not_mutate_env(
    daemon: FakeDaemon,
) -> None:
    before_env = dict(os.environ)
    daemon.answers["daemon.proxy.get"] = proxy_state(revision=1)
    daemon.answers["daemon.proxy.set"] = lambda params: {
        "revision": 2,
        "mode": "custom",
        "source": "custom",
        "endpoint": params["endpoint"],
        "noProxy": params["noProxy"],
    }

    result = invoke(
        [
            "daemon",
            "proxy",
            "set",
            "custom",
            "--stdin",
            "--no-proxy",
            ".example.test",
            "--json",
        ],
        stdin=f"{SYNTHETIC_ENDPOINT}\r\n",
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "ok": True,
        "revision": 2,
        "mode": "custom",
        "source": "custom",
        "endpoint": SYNTHETIC_ENDPOINT,
        "noProxy": [".example.test"],
    }
    assert daemon.calls == [
        ("daemon.proxy.get", {}),
        (
            "daemon.proxy.set",
            {
                "expectedRevision": 1,
                "mode": "custom",
                "endpoint": SYNTHETIC_ENDPOINT,
                "noProxy": [".example.test"],
            },
        ),
    ]
    assert dict(os.environ) == before_env


def test_explicit_expected_revision_skips_get(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.set"] = lambda params: {
        "revision": params["expectedRevision"] + 1,
        "mode": params["mode"],
        "source": "custom" if params["mode"] == "custom" else "direct",
        "noProxy": params["noProxy"],
        **({"endpoint": params["endpoint"]} if "endpoint" in params else {}),
    }

    off_res = invoke(["daemon", "proxy", "set", "off", "--expected-revision", "5", "--json"])
    assert off_res.exit_code == 0, off_res.output
    assert daemon.calls == [
        ("daemon.proxy.set", {"expectedRevision": 5, "mode": "off", "noProxy": []})
    ]

    daemon.calls.clear()
    custom_res = invoke(
        ["daemon", "proxy", "set", "custom", "--stdin", "--expected-revision", "6", "--json"],
        stdin=f"{SYNTHETIC_ENDPOINT}\n",
    )
    assert custom_res.exit_code == 0, custom_res.output
    assert daemon.calls == [
        (
            "daemon.proxy.set",
            {
                "expectedRevision": 6,
                "mode": "custom",
                "endpoint": SYNTHETIC_ENDPOINT,
                "noProxy": [],
            },
        )
    ]

    daemon.calls.clear()
    reset_res = invoke(["daemon", "proxy", "reset", "--expected-revision", "7", "--json"])
    assert reset_res.exit_code == 0, reset_res.output
    assert daemon.calls == [
        ("daemon.proxy.set", {"expectedRevision": 7, "mode": "auto", "noProxy": []})
    ]


def test_reset_fetches_revision_and_renders_human_output(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.get"] = proxy_state(
        revision=3, mode="custom", source="custom", endpoint=SYNTHETIC_ENDPOINT
    )
    daemon.answers["daemon.proxy.set"] = proxy_state(
        revision=4, mode="auto", source="direct", noProxy=[]
    )

    result = invoke(["daemon", "proxy", "reset"])

    assert result.exit_code == 0, result.output
    assert "mode: auto" in result.stdout
    assert "source: direct" in result.stdout
    assert "revision: 4" in result.stdout
    assert "noProxy: (none)" in result.stdout
    assert daemon.calls == [
        ("daemon.proxy.get", {}),
        ("daemon.proxy.set", {"expectedRevision": 3, "mode": "auto", "noProxy": []}),
    ]


def test_set_custom_never_accepts_endpoint_on_argv(daemon: FakeDaemon) -> None:
    for extra in (
        [SYNTHETIC_ENDPOINT],
        ["--endpoint", SYNTHETIC_ENDPOINT],
        ["--proxy", SYNTHETIC_ENDPOINT],
        ["--url", SYNTHETIC_ENDPOINT],
    ):
        result = invoke(["daemon", "proxy", "set", "custom", *extra], stdin=SYNTHETIC_ENDPOINT)
        assert result.exit_code == 2
        assert "No such command" not in result.output
    assert daemon.calls == []


def test_set_custom_requires_explicit_non_tty_stdin_and_never_echoes(
    daemon: FakeDaemon, tty: Any
) -> None:
    missing_flag = invoke(
        ["daemon", "proxy", "set", "custom", "--json"],
        stdin=SYNTHETIC_CREDENTIAL_ENDPOINT,
    )
    assert missing_flag.exit_code == 1
    assert json.loads(missing_flag.stdout)["code"] == codes.INVALID_ARGUMENT
    assert "pass-token" not in missing_flag.output
    assert "proxy.example.test" not in missing_flag.output

    tty(True)
    on_tty = invoke(
        ["daemon", "proxy", "set", "custom", "--stdin", "--json"],
        stdin=SYNTHETIC_CREDENTIAL_ENDPOINT,
    )
    assert on_tty.exit_code == 1
    assert json.loads(on_tty.stdout)["code"] == codes.INVALID_ARGUMENT
    assert "pass-token" not in on_tty.output
    assert daemon.calls == []


@pytest.mark.parametrize(
    "raw",
    [
        "", "   ", SYNTHETIC_CREDENTIAL_ENDPOINT,
        "first\nsecond\n", "embedded\rreturn", "http://" + "a" * 520 + ".example.test:8080",
    ],
    ids=["empty", "spaces", "userinfo", "multiline", "embedded-cr", "long"],
)
def test_daemon_rejects_invalid_custom_input_without_echo(daemon: FakeDaemon, raw: str) -> None:
    daemon.answers["daemon.proxy.set"] = get_services().CliError(
        codes.INVALID_ARGUMENT, "Daemon proxy settings are invalid."
    )
    result = invoke(
        ["daemon", "proxy", "set", "custom", "--stdin", "--expected-revision", "2", "--json"],
        stdin=raw + "\r\n",
    )
    assert daemon.calls == [
        ("daemon.proxy.set", {"mode": "custom", "expectedRevision": 2, "endpoint": raw, "noProxy": []})
    ]
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "ok": False, "code": codes.INVALID_ARGUMENT, "error": "Daemon proxy settings are invalid."
    }
    assert result.stderr == ""


def test_invalid_utf8_cannot_be_sent_as_a_string(daemon: FakeDaemon) -> None:
    result = invoke(["daemon", "proxy", "set", "custom", "--stdin", "--json"], stdin=b"\xff-pass-token")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == codes.INVALID_ARGUMENT
    assert "pass-token" not in result.output
    assert daemon.calls == []


def test_exclusion_validation_belongs_to_daemon(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.set"] = get_services().CliError(
        codes.INVALID_ARGUMENT, "Daemon proxy settings are invalid."
    )
    result = invoke([
        "daemon", "proxy", "set", "auto", "--no-proxy", "bad@example.test",
        "--expected-revision", "1", "--json",
    ])
    assert daemon.calls == [
        ("daemon.proxy.set", {"mode": "auto", "expectedRevision": 1, "noProxy": ["bad@example.test"]})
    ]
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == codes.INVALID_ARGUMENT
    assert "bad@example.test" not in result.output


def test_negative_expected_revision_rejected_before_ipc(daemon: FakeDaemon) -> None:
    for command in (
        ["daemon", "proxy", "set", "off", "--expected-revision", "-1", "--json"],
        ["daemon", "proxy", "reset", "--expected-revision", "-1", "--json"],
        ["daemon", "proxy", "test", "--expected-revision", "-1", "--json"],
    ):
        result = invoke(command)
        assert result.exit_code == 1
        assert json.loads(result.stdout)["code"] == codes.INVALID_ARGUMENT
    assert daemon.calls == []


def test_stale_revision_conflict_stops_with_single_dispatch(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.set"] = get_services().CliError(
        codes.PROXY_REVISION_CONFLICT,
        "Daemon proxy settings changed. Reload and try again.",
        {"currentRevision": 9},
    )

    result = invoke(["daemon", "proxy", "set", "off", "--expected-revision", "2", "--json"])

    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "ok": False,
        "code": codes.PROXY_REVISION_CONFLICT,
        "error": "Daemon proxy settings changed. Reload and try again.",
        "data": {"currentRevision": 9},
    }
    assert daemon.calls == [
        ("daemon.proxy.set", {"expectedRevision": 2, "mode": "off", "noProxy": []})
    ]


_UNCONFIRMED_WRITE = {
    "ok": False,
    "code": codes.SUBMIT_OUTCOME_UNKNOWN,
    "error": "Could not confirm the saved settings. Run mobe daemon proxy show before retrying.",
}


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("revision", [2, 3, 4, 5])
def test_custom_uses_daemon_normalization_and_revision(daemon, explicit, revision):
    raw = " HTTP://Proxy.Example.Test:8080/ "
    exclusions = [".Example.Test", ".example.test"]
    daemon.answers["daemon.proxy.get"] = proxy_state(
        revision=3, mode="custom", source="custom",
        endpoint="http://Proxy.Example.Test:8080/", noProxy=exclusions,
    )
    saved = proxy_state(
        revision=revision, mode="custom", source="custom",
        endpoint=SYNTHETIC_ENDPOINT, noProxy=[".example.test"],
    )
    daemon.answers["daemon.proxy.set"] = saved
    options = ["--expected-revision", "3"] if explicit else []
    result = invoke([
        "daemon", "proxy", "set", "custom", "--stdin", *options,
        "--no-proxy", exclusions[0], "--no-proxy", exclusions[1], "--json",
    ], stdin=raw)
    calls = [] if explicit else [("daemon.proxy.get", {})]
    assert daemon.calls == [*calls, ("daemon.proxy.set", {
        "expectedRevision": 3, "mode": "custom", "endpoint": raw, "noProxy": exclusions,
    })]
    if revision in (3, 4):
        assert result.exit_code == 0
        assert json.loads(result.stdout) == {"ok": True, **saved}
    else:
        assert result.exit_code == 1
        assert json.loads(result.stdout) == _UNCONFIRMED_WRITE
    assert result.stderr == ""


@pytest.mark.parametrize("result", [
    None, [],
    {"revision": 4, "mode": "auto", "noProxy": []},
    proxy_state(revision=True),
    proxy_state(revision=4, mode=[]),
    proxy_state(revision=4, source=None),
    proxy_state(revision=4, mode="custom", source="custom"),
    proxy_state(revision=4, mode="custom", source="custom", endpoint=[]),
    proxy_state(revision=4, extra=SYNTHETIC_CREDENTIAL_ENDPOINT),
    proxy_state(revision=4, noProxy="invalid"),
    proxy_state(revision=4, noProxy=[42]),
])
def test_unconfirmed_reset_reply_requires_show_before_retry(daemon: FakeDaemon, result) -> None:
    daemon.answers["daemon.proxy.get"] = proxy_state(revision=3, mode="off")
    daemon.answers["daemon.proxy.set"] = result
    response = invoke(["daemon", "proxy", "reset", "--json"])
    assert response.exit_code == 1
    assert json.loads(response.stdout) == _UNCONFIRMED_WRITE
    assert response.stderr == ""
    assert [name for name, _ in daemon.calls] == ["daemon.proxy.get", "daemon.proxy.set"]


@pytest.mark.parametrize("code", ["INVALID_RESPONSE", "INVALID_JSON"])
@pytest.mark.parametrize("json_output", [True, False])
def test_malformed_write_frame_does_not_echo_or_retry(
    daemon: FakeDaemon, code: str, json_output: bool
) -> None:
    daemon.answers["daemon.proxy.set"] = get_services().CliError(code, SYNTHETIC_CREDENTIAL_ENDPOINT)
    args = ["daemon", "proxy", "set", "off", "--expected-revision", "2"]
    result = invoke([*args, "--json"] if json_output else args)
    assert result.exit_code == 1
    if json_output:
        assert json.loads(result.stdout) == _UNCONFIRMED_WRITE
    else:
        assert _UNCONFIRMED_WRITE["error"] in result.stderr
    assert "proxy.example.test" not in result.output
    assert daemon.calls == [
        ("daemon.proxy.set", {"expectedRevision": 2, "mode": "off", "noProxy": []})
    ]


def test_unchanged_reset_can_refresh_the_effective_source(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.get"] = proxy_state(revision=3, source="environment")
    daemon.answers["daemon.proxy.set"] = proxy_state(revision=3, source="system")
    response = invoke(["daemon", "proxy", "reset", "--json"])
    assert response.exit_code == 0
    assert json.loads(response.stdout) == {"ok": True, **proxy_state(revision=3, source="system")}


def test_submit_outcome_unknown_stops_with_single_dispatch(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.set"] = get_services().CliError(
        codes.SUBMIT_OUTCOME_UNKNOWN,
        "The daemon could not confirm the change. Reload settings before retrying.",
    )

    result = invoke(["daemon", "proxy", "reset", "--expected-revision", "1", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == codes.SUBMIT_OUTCOME_UNKNOWN
    assert daemon.calls == [
        ("daemon.proxy.set", {"expectedRevision": 1, "mode": "auto", "noProxy": []})
    ]


@pytest.mark.parametrize(
    "code",
    [
        codes.INVALID_ARGUMENT,
        codes.CALLER_NOT_AUTHORIZED,
        codes.SERVICE_UNAVAILABLE,
        codes.DAEMON_ERROR,
    ],
)
def test_daemon_failures_preserve_code_and_omit_credentials(
    daemon: FakeDaemon, code: str
) -> None:
    daemon.answers["daemon.proxy.set"] = get_services().CliError(
        code, "Daemon proxy operation failed."
    )

    result = invoke(
        ["daemon", "proxy", "set", "custom", "--stdin", "--expected-revision", "0", "--json"],
        stdin=f"{SYNTHETIC_ENDPOINT}\n",
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == code
    assert "user-token" not in result.output
    assert "pass-token" not in result.output
    assert "proxy.example.test" not in result.output
    assert len(daemon.calls) == 1


def test_malformed_get_response_does_not_leak_endpoint_or_dispatch_set(
    daemon: FakeDaemon,
) -> None:
    daemon.answers["daemon.proxy.get"] = {
        "revision": "bad",
        "endpoint": SYNTHETIC_CREDENTIAL_ENDPOINT,
    }

    result = invoke(["daemon", "proxy", "reset", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["code"] == "INVALID_RESPONSE"
    assert "pass-token" not in result.output
    assert "proxy.example.test" not in result.output
    assert daemon.calls == [("daemon.proxy.get", {})]


@pytest.mark.parametrize("variable", WORKER_ENV)
@pytest.mark.parametrize(
    "command,method",
    [
        (["daemon", "proxy", "show"], "daemon.proxy.get"),
        (["daemon", "proxy", "set", "auto", "--expected-revision", "1"], "daemon.proxy.set"),
        (["daemon", "proxy", "set", "off", "--expected-revision", "1"], "daemon.proxy.set"),
        (["daemon", "proxy", "set", "custom", "--stdin", "--expected-revision", "1"], "daemon.proxy.set"),
        (["daemon", "proxy", "reset", "--expected-revision", "1"], "daemon.proxy.set"),
        (["daemon", "proxy", "test", "--expected-revision", "1"], "daemon.proxy.test"),
    ],
    ids=["show", "auto", "off", "custom", "reset", "test"],
)
def test_an_agent_session_reaches_the_daemon(
    monkeypatch: pytest.MonkeyPatch,
    daemon: FakeDaemon,
    command: list[str],
    method: str,
    variable: str,
) -> None:
    monkeypatch.setenv(variable, "mobe://synthetic/worker")

    result = invoke([*command, "--json"], stdin=SYNTHETIC_CREDENTIAL_ENDPOINT)

    assert [called for called, _ in daemon.calls] == [method], result.output
    assert not {"actor", "sessionRef", "onBehalfOf"} & set(daemon.calls[0][1])
    assert "pass-token" not in result.output


def test_proxy_test_returns_typed_unavailable_feedback(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.get"] = proxy_state(revision=2)
    daemon.answers["daemon.proxy.test"] = get_services().CliError(
        codes.METHOD_NOT_FOUND, "unknown daemon method daemon.proxy.test"
    )
    json_res = invoke(["daemon", "proxy", "test", "--json"])
    assert json_res.exit_code == 1
    assert json.loads(json_res.stdout) == {
        "ok": False,
        "code": codes.UNSUPPORTED_CAPABILITY,
        "error": "Daemon proxy link test is not available on this daemon.",
        "data": {"feature": "daemon.proxy.test", "available": False},
    }
    assert daemon.calls == [
        ("daemon.proxy.get", {}),
        ("daemon.proxy.test", {"expectedRevision": 2}),
    ]

    daemon.calls.clear()
    human_res = invoke(["daemon", "proxy", "test"])
    assert human_res.exit_code == 1
    assert "not available" in (human_res.stderr + human_res.stdout).lower()

    daemon.calls.clear()
    rev_res = invoke(["daemon", "proxy", "test", "--expected-revision", "0", "--json"])
    assert rev_res.exit_code == 1
    assert json.loads(rev_res.stdout)["code"] == codes.UNSUPPORTED_CAPABILITY
    assert daemon.calls == [("daemon.proxy.test", {"expectedRevision": 0})]


@pytest.mark.parametrize("overrides", [
    {"mode": "custom", "source": "custom", "endpoint": [SYNTHETIC_CREDENTIAL_ENDPOINT]},
    {"endpoint": SYNTHETIC_CREDENTIAL_ENDPOINT},
    {"source": [SYNTHETIC_CREDENTIAL_ENDPOINT]},
    {"noProxy": [None, SYNTHETIC_CREDENTIAL_ENDPOINT]},
    {"unexpected": SYNTHETIC_CREDENTIAL_ENDPOINT},
])
def test_show_rejects_malformed_structure_without_echo(daemon, overrides):
    daemon.answers["daemon.proxy.get"] = proxy_state(**overrides)
    result = invoke(["daemon", "proxy", "show", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == "INVALID_RESPONSE"
    assert "pass-token" not in result.output


def test_cli_treats_saved_strings_as_daemon_owned(daemon: FakeDaemon) -> None:
    saved = proxy_state(
        mode="custom", source="future-source", endpoint="future://" + "x" * 520,
        noProxy=["example.test"] * 129,
    )
    daemon.answers["daemon.proxy.get"] = saved
    result = invoke(["daemon", "proxy", "show", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {"ok": True, **saved}
