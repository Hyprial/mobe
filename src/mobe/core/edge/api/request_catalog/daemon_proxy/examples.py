"""Synthetic contract examples for daemon.proxy.get and daemon.proxy.set."""

from __future__ import annotations

from mobe.kernel import MethodExample, MethodExampleError, MethodExampleSet, ipc_errors

_SYNTHETIC_ENDPOINT = "http://proxy.example.test:8080"

_GET_EXAMPLES = MethodExampleSet(
    "daemon.proxy.get",
    cases=(
        MethodExample(
            "custom-configured",
            "success",
            "Read a saved custom daemon proxy configuration.",
            {},
            result={
                "revision": 3,
                "mode": "custom",
                "source": "custom",
                "endpoint": _SYNTHETIC_ENDPOINT,
                "noProxy": [".example.test"],
            },
        ),
        MethodExample(
            "auto-environment",
            "success",
            "Read auto mode resolving through an environment proxy without exposing its address.",
            {},
            result={
                "revision": 1,
                "mode": "auto",
                "source": "environment",
                "noProxy": [],
            },
        ),
        MethodExample(
            "default-unconfigured",
            "unconfigured",
            "No saved daemon proxy file defaults to revision 0 in auto mode.",
            {},
            result={
                "revision": 0,
                "mode": "auto",
                "source": "direct",
                "noProxy": [],
            },
            reason="Absence of daemon-proxy.json defaults to revision 0 in auto mode with direct resolution.",
        ),
        MethodExample(
            "unexpected-param",
            "invalid-params",
            "Reject unexpected parameters on daemon.proxy.get.",
            {"extra": True},
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT,
                "daemon.proxy.get params do not match the declared schema at <root>",
            ),
        ),
        MethodExample(
            "denied",
            "domain-error",
            "Reject callers other than an admitted local operator.",
            {},
            error=MethodExampleError(
                ipc_errors.CALLER_NOT_AUTHORIZED,
                "Daemon proxy methods require an admitted local operator.",
            ),
        ),
        MethodExample(
            "unavailable",
            "domain-error",
            "Report an unreadable or unsafe daemon proxy store.",
            {},
            error=MethodExampleError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "Daemon proxy settings are unavailable.",
            ),
        ),
    ),
)

_SET_EXAMPLES = MethodExampleSet(
    "daemon.proxy.set",
    cases=(
        MethodExample(
            "set-custom",
            "success",
            "Save a custom HTTP proxy with an exclusion suffix.",
            {
                "expectedRevision": 0,
                "mode": "custom",
                "endpoint": _SYNTHETIC_ENDPOINT,
                "noProxy": [".example.test"],
            },
            result={
                "revision": 1,
                "mode": "custom",
                "source": "custom",
                "endpoint": _SYNTHETIC_ENDPOINT,
                "noProxy": [".example.test"],
            },
        ),
        MethodExample(
            "reset-auto",
            "success",
            "Reset to auto mode with an empty exclusion list at a new revision.",
            {
                "expectedRevision": 1,
                "mode": "auto",
                "noProxy": [],
            },
            result={
                "revision": 2,
                "mode": "auto",
                "source": "direct",
                "noProxy": [],
            },
        ),
        MethodExample(
            "endpoint-in-off-mode",
            "invalid-params",
            "Reject an endpoint outside custom mode.",
            {
                "expectedRevision": 0,
                "mode": "off",
                "endpoint": _SYNTHETIC_ENDPOINT,
                "noProxy": [],
            },
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT,
                "daemon.proxy.set params do not match the declared schema at <root>",
            ),
        ),
        MethodExample(
            "unsupported-endpoint-scheme",
            "semantic-param-error",
            "Reject a custom endpoint with an unsupported proxy scheme.",
            {
                "expectedRevision": 0,
                "mode": "custom",
                "endpoint": "socks5://proxy.example.test:1080",
                "noProxy": [],
            },
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT,
                "Invalid daemon proxy settings.",
            ),
        ),
        MethodExample(
            "revision-conflict",
            "domain-error",
            "Reject a write with a stale expectedRevision and return currentRevision only.",
            {
                "expectedRevision": 0,
                "mode": "off",
                "noProxy": [],
            },
            error=MethodExampleError(
                ipc_errors.PROXY_REVISION_CONFLICT,
                "Daemon proxy settings changed. Reload and try again.",
                data={"currentRevision": 2},
            ),
        ),
        MethodExample(
            "denied",
            "domain-error",
            "Reject callers other than an admitted local operator.",
            {
                "expectedRevision": 0,
                "mode": "off",
                "noProxy": [],
            },
            error=MethodExampleError(
                ipc_errors.CALLER_NOT_AUTHORIZED,
                "Daemon proxy methods require an admitted local operator.",
            ),
        ),
        MethodExample(
            "unavailable",
            "domain-error",
            "Report an unreadable or unsafe daemon proxy store.",
            {
                "expectedRevision": 0,
                "mode": "off",
                "noProxy": [],
            },
            error=MethodExampleError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "Daemon proxy settings are unavailable.",
            ),
        ),
        MethodExample(
            "outcome-unknown",
            "domain-error",
            "Report an uncertain atomic commit that requires a fresh read.",
            {
                "expectedRevision": 0,
                "mode": "off",
                "noProxy": [],
            },
            error=MethodExampleError(
                ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
                "The daemon could not confirm the change. Reload settings before retrying.",
            ),
        ),
    ),
    empty_not_applicable="A successful replacement always returns the committed daemon proxy state.",
)

EXAMPLES = (_GET_EXAMPLES, _SET_EXAMPLES)

__all__ = ["EXAMPLES"]
