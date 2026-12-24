from __future__ import annotations
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate

import pytest

from mobe.core.runtime.ports import (
    HarnessLauncher as HarnessLauncherProtocol,
    HarnessStartError,
)
from mobe.kernel import HarnessLaunchSpec
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.protocol.common import summarize_stderr


def test_launcher_implements_daemon_protocol_without_concrete_dependency() -> None:
    launcher = HarnessLauncher(python_delivery_gate=python_worker_delivery_gate)

    assert isinstance(launcher, HarnessLauncherProtocol)


def test_unknown_harness_is_refused() -> None:
    launcher = HarnessLauncher(python_delivery_gate=python_worker_delivery_gate)

    with pytest.raises(HarnessStartError):
        launcher.start(HarnessLaunchSpec("smoke-signals", "worker"))


def test_start_error_surfaces_bounded_last_eight_stderr_lines() -> None:
    stderr = "\n".join(
        [f"discard-{i}" for i in range(3)]
        + ["x" * 8192 + "fatal-tail"]
        + [f"recent-{i}" for i in range(7)]
    )

    tail = summarize_stderr(stderr.encode("utf-8"))
    error = HarnessStartError("claude", (), "process exited", stderr_tail=tail)

    lines = error.stderr_tail.splitlines()
    assert len(lines) <= 8
    assert len(error.stderr_tail.encode("utf-8")) <= 4 * 1024
    assert lines[0].startswith("… [truncated] ")
    assert error.stderr_tail.endswith("recent-6")
    assert "discard-0" not in error.stderr_tail
    assert error.stderr_tail in str(error)


def test_start_error_redacts_six_credential_shapes() -> None:
    leaked = {
        "api-key": "api_key=api-value",
        "token": "TOKEN: token-value",
        "secret": "client-secret=secret-value",
        "password": "password: password-value",
        "credential": "credential=credential-value",
        "authorization": "Authorization: Bearer authorization-value",
    }
    stderr = ("\n".join(leaked.values()) + "\n").encode("utf-8")

    surfaced = summarize_stderr(stderr)

    assert surfaced.count("[REDACTED]") == 6
    for secret in (
        "api-value",
        "token-value",
        "secret-value",
        "password-value",
        "credential-value",
        "authorization-value",
    ):
        assert secret not in surfaced


def test_start_error_redacts_authorization_schemes_and_payloads() -> None:
    leaked = (
        "Authorization: Basic dXNlcjpwYXNz",
        "Authorization: Digest digest-response-value",
        "authorization: basic lowercase-payload",
    )
    stderr = ("\n".join(leaked) + "\n").encode("utf-8")

    surfaced = summarize_stderr(stderr)

    assert surfaced.lower().count("authorization: [redacted]") == 3
    for secret in (
        "dXNlcjpwYXNz",
        "digest-response-value",
        "lowercase-payload",
    ):
        assert secret not in surfaced


def test_harness_launcher_requires_an_injected_delivery_gate() -> None:
    with pytest.raises(TypeError, match="python_delivery_gate"):
        HarnessLauncher()  # type: ignore[call-arg]
