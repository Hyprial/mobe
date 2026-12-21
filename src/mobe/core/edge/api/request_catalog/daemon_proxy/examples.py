"""Synthetic contract examples for daemon.proxy.get, daemon.proxy.set, and daemon.proxy.test."""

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
                ipc_errors.LOCAL_OPERATOR_REQUIRED,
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
                ipc_errors.LOCAL_OPERATOR_REQUIRED,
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

def _leg(
    status: str, elapsed_ms: int, *, used_proxy: bool = False, location: str | None = None
) -> dict[str, object]:
    leg: dict[str, object] = {"status": status, "elapsedMs": elapsed_ms, "usedProxy": used_proxy}
    if location is not None:
        leg["location"] = location
    return leg


def _test_case(
    name: str,
    description: str,
    revision: int,
    route: str,
    verdict: str,
    direct: dict[str, object],
    through: dict[str, object] | None = None,
) -> MethodExample:
    result: dict[str, object] = {
        "revision": revision,
        "route": route,
        "direct": direct,
        "verdict": verdict,
    }
    if through is not None:
        result["through"] = through
    return MethodExample(name, "success", description, {"expectedRevision": revision}, result=result)


_TEST_EXAMPLES = MethodExampleSet(
    "daemon.proxy.test",
    cases=(
        _test_case(
            "proxy-working",
            "Verify a custom proxy at revision 3 with verified tunnel transport and no IP literals.",
            3,
            "proxy",
            "working",
            _leg("ok", 90, location="US"),
            _leg("ok", 145, used_proxy=True, location="SG"),
        ),
        _test_case(
            "direct-ok",
            "Run a link test when the saved revision resolves to direct transport.",
            0,
            "direct",
            "direct",
            _leg("ok", 85, location="US"),
        ),
        _test_case(
            "proxy-same-exit",
            "Report same_exit for matching exits over a verified proxy; exitAddress is optional.",
            2,
            "proxy",
            "same_exit",
            _leg("ok", 88, location="US"),
            _leg("ok", 132, used_proxy=True, location="US"),
        ),
        _test_case(
            "proxy-failed-direct-ok",
            "Report verdict failed when the proxied leg fails even if the direct control succeeds.",
            4,
            "proxy",
            "failed",
            _leg("ok", 82, location="US"),
            _leg("timeout", 5000, used_proxy=True),
        ),
        _test_case(
            "proxy-bypassed",
            "Report bypassed when the proxied leg succeeds without an observed proxy tunnel.",
            5,
            "proxy",
            "bypassed",
            _leg("ok", 80, location="US"),
            _leg("ok", 84, used_proxy=False, location="US"),
        ),
        _test_case(
            "proxy-working-control-failed",
            "Keep a direct control failure visible while reporting working for a verified proxy leg.",
            6,
            "proxy",
            "working",
            _leg("network_error", 120),
            _leg("ok", 160, used_proxy=True, location="SG"),
        ),
        MethodExample(
            "caller-url-rejected",
            "invalid-params",
            "Reject caller-supplied destinations on daemon.proxy.test.",
            {"expectedRevision": 3, "url": "https://example.test"},
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT,
                "daemon.proxy.test params do not match the declared schema at <root>",
            ),
        ),
        MethodExample(
            "revision-conflict",
            "domain-error",
            "Reject a link test for a stale expectedRevision and return currentRevision only.",
            {"expectedRevision": 0},
            error=MethodExampleError(
                ipc_errors.PROXY_REVISION_CONFLICT,
                "Daemon proxy settings changed. Reload and try again.",
                data={"currentRevision": 3},
            ),
        ),
        MethodExample(
            "denied",
            "domain-error",
            "Reject callers other than an admitted local operator.",
            {"expectedRevision": 3},
            error=MethodExampleError(
                ipc_errors.LOCAL_OPERATOR_REQUIRED,
                "Daemon proxy methods require an admitted local operator.",
            ),
        ),
        MethodExample(
            "unavailable",
            "domain-error",
            "Report an unavailable policy, unreadable store, or concurrent test on the same home.",
            {"expectedRevision": 3},
            error=MethodExampleError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "Daemon proxy test is unavailable.",
            ),
        ),
    ),
    empty_not_applicable="A completed link test always returns a route, direct leg, and verdict.",
)

EXAMPLES = (_GET_EXAMPLES, _SET_EXAMPLES, _TEST_EXAMPLES)

__all__ = ["EXAMPLES"]
