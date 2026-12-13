"""Focused CLI tests for ``mobe daemon proxy test`` using a stubbed daemon port."""

from __future__ import annotations

import ipaddress
import json
import os
from typing import Any

import pytest

from mobe.cli.commands.common.services import get_services
from mobe.error import codes

from .conftest import SYNTHETIC_CREDENTIAL_ENDPOINT as _CRED, SYNTHETIC_ENDPOINT as _END, FakeDaemon, invoke, proxy_state

_V4, _V6 = ipaddress.IPv4Address, ipaddress.IPv6Address
_PUB_A = str(_V4((93 << 24) | (184 << 16) | (216 << 8) | 34))
_PUB_B = str(_V4((93 << 24) | (184 << 16) | (216 << 8) | 35))
_PUB_V6 = str(_V6((0x26062800 << 96) | 1))
_BAD_IPS = (
    str(_V4((127 << 24) | 1)),
    str(_V4((10 << 24) | 1)),
    str(_V4((100 << 24) | (64 << 16) | 1)),
    str(_V4((169 << 24) | (254 << 16) | 1)),
    str(_V4((224 << 24) | 1)),
    str(_V4((198 << 24) | (51 << 16) | (100 << 8) | 1)),
    str(_V6(1)),
    str(_V6((0xFD00 << 112) | 1)),
    str(_V6((0xFFFF << 32) | (93 << 24) | (184 << 16) | (216 << 8) | 34)),
    _CRED,
)


def _run(*args: str) -> Any:
    return invoke(["daemon", "proxy", "test", *args])


def _leg(status: str = "ok", ms: int = 80, proxy: bool = False, ip: Any = ..., loc: Any = ..., **extra: Any) -> dict[str, Any]:
    leg: dict[str, Any] = {"status": status, "elapsedMs": ms, "usedProxy": proxy}
    if ip is not ...:
        leg["exitAddress"] = ip
    if loc is not ...:
        leg["location"] = loc
    leg.update(extra)
    return leg


def _res(verdict: str, route: str = "direct", rev: int = 1, direct: dict[str, Any] | None = None, through: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"revision": rev, "route": route, "verdict": verdict, "direct": direct if direct is not None else _leg()}
    if through is not None:
        body["through"] = through
    body.update(extra)
    return body


def test_help_and_argument_guards(daemon: FakeDaemon) -> None:
    help_res = _run("--help")
    assert help_res.exit_code == 0 and all(w in help_res.stdout.lower() for w in ("cloudflare", "trace", "https", "direct", "control"))
    for extra in (("https://example.test/trace",), ("--url", "https://example.test/trace"), ("--endpoint", _END)):
        assert _run(*extra).exit_code == 2
    overflow = _run("--expected-revision", str(2**53), "--json")
    assert overflow.exit_code == 1 and json.loads(overflow.stdout)["code"] == codes.INVALID_ARGUMENT
    assert daemon.calls == []


def test_revision_resolution_and_optional_leg_fields(daemon: FakeDaemon) -> None:
    before_env = dict(os.environ)
    daemon.answers["daemon.proxy.get"] = proxy_state(revision=4)
    daemon.answers["daemon.proxy.test"] = _res("direct", rev=4, direct=_leg(ms=0, ip=_PUB_A, loc="US"))
    auto = _run("--json")
    assert auto.exit_code == 0 and json.loads(auto.stdout) == {"ok": True, **daemon.answers["daemon.proxy.test"]}
    assert daemon.calls == [("daemon.proxy.get", {}), ("daemon.proxy.test", {"expectedRevision": 4})]

    daemon.calls.clear()
    daemon.answers["daemon.proxy.test"] = _res("working", "proxy", 0, _leg(ms=40), _leg(ms=90, proxy=True))
    explicit = _run("--expected-revision", "0", "--json")
    assert explicit.exit_code == 0 and json.loads(explicit.stdout)["verdict"] == "working"
    assert daemon.calls == [("daemon.proxy.test", {"expectedRevision": 0})] and dict(os.environ) == before_env


def test_failed_verdict_exits_nonzero_with_ok_false_and_leg_statuses(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.test"] = _res("failed", "proxy", 2, _leg(ms=55, ip=_PUB_A, loc="US"), _leg("tls_error", 110, True))
    json_res = _run("--expected-revision", "2", "--json")
    assert json_res.exit_code == 1 and json.loads(json_res.stdout) == {"ok": False, **daemon.answers["daemon.proxy.test"]}
    human = _run("--expected-revision", "2")
    assert human.exit_code == 1 and _PUB_A in human.stdout
    assert all(tok in human.stdout.lower() for tok in ("proxy leg failed", "direct control succeeded", "tls"))

    daemon.answers["daemon.proxy.test"] = _res("failed", "direct", 2, _leg("timeout", 5000))
    direct_json = _run("--expected-revision", "2", "--json")
    assert direct_json.exit_code == 1 and json.loads(direct_json.stdout) == {"ok": False, **daemon.answers["daemon.proxy.test"]}


def test_distinct_human_text_across_verdicts_and_statuses(daemon: FakeDaemon) -> None:
    cases = [
        (_res("working", "proxy", 1, _leg("timeout", 5000), _leg(ms=140, proxy=True, ip=_PUB_V6, loc="DE")), 0, ("working", "direct control failed", "timed out", _PUB_V6)),
        (_res("same_exit", "proxy", 1, _leg(loc="US"), _leg(proxy=True, loc="US")), 0, ("same_exit", "matches direct")),
        (_res("same_exit", "proxy", 1, _leg(ip=_PUB_A, loc="US"), _leg(proxy=True, ip=_PUB_A, loc="US")), 0, ("same_exit", "matches direct")),
        (_res("bypassed", "proxy", 1, _leg(ip=_PUB_A), _leg(proxy=False, ip=_PUB_A)), 0, ("bypassed", "did not use proxy")),
        (_res("failed", "direct", 1, _leg("timeout", 5000)), 1, ("direct route failed", "timed out")),
        (_res("failed", "direct", 1, _leg("tls_error", 90)), 1, ("direct route failed", "tls")),
    ]
    outputs: list[str] = []
    for answer, code, tokens in cases:
        daemon.answers["daemon.proxy.test"] = answer
        res = _run("--expected-revision", "1")
        assert res.exit_code == code and all(tok in res.stdout.lower() for tok in tokens)
        outputs.append(res.stdout)
    assert len(set(outputs)) == len(cases)


def test_errors_never_retry_or_leak_and_preserve_unavailable_status(daemon: FakeDaemon) -> None:
    err = get_services().CliError
    daemon.answers["daemon.proxy.get"] = err(codes.METHOD_NOT_FOUND, f"raw {_CRED}")
    old = _run("--json")
    assert old.exit_code == 1 and json.loads(old.stdout) == {
        "ok": False, "code": codes.UNSUPPORTED_CAPABILITY,
        "error": "Daemon proxy link test is not available on this daemon.",
        "data": {"feature": "daemon.proxy.test", "available": False},
    }
    assert daemon.calls == [("daemon.proxy.get", {})] and "pass-token" not in old.output

    daemon.calls.clear()
    daemon.answers["daemon.proxy.test"] = err(codes.PROXY_REVISION_CONFLICT, f"raw {_CRED}", {"currentRevision": 9, "raw": _CRED})
    conflict = _run("--expected-revision", "2", "--json")
    assert conflict.exit_code == 1 and json.loads(conflict.stdout) == {
        "ok": False, "code": codes.PROXY_REVISION_CONFLICT,
        "error": "Daemon proxy settings changed. Reload and try again.", "data": {"currentRevision": 9},
    }
    assert daemon.calls == [("daemon.proxy.test", {"expectedRevision": 2})] and "pass-token" not in conflict.output

    daemon.calls.clear()
    daemon.answers["daemon.proxy.test"] = err(codes.PROXY_REVISION_CONFLICT, "raw", {"currentRevision": _CRED})
    bad = _run("--expected-revision", "2", "--json")
    assert bad.exit_code == 1 and "data" not in json.loads(bad.stdout) and "pass-token" not in bad.output

    for code in (codes.METHOD_NOT_FOUND, codes.SERVICE_UNAVAILABLE, codes.CALLER_NOT_AUTHORIZED, codes.INVALID_ARGUMENT, codes.DAEMON_ERROR):
        daemon.calls.clear()
        daemon.answers["daemon.proxy.test"] = err(code, f"raw {_CRED}", {"detail": _CRED})
        res = _run("--expected-revision", "2", "--json")
        payload = json.loads(res.stdout)
        want = codes.UNSUPPORTED_CAPABILITY if code == codes.METHOD_NOT_FOUND else code
        assert res.exit_code == 1 and payload["ok"] is False and payload["code"] == want
        assert "pass-token" not in res.output and "proxy.example.test" not in res.output and len(daemon.calls) == 1


def test_link_maps_an_older_daemon_retired_code_to_daemon_error(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.test"] = get_services().CliError(
        "PROTOCOL_ERROR", f"raw {_CRED}", {"detail": _CRED}
    )

    result = _run("--expected-revision", "2", "--json")

    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "ok": False,
        "code": codes.DAEMON_ERROR,
        "error": "Daemon proxy link test failed.",
    }
    assert daemon.calls == [("daemon.proxy.test", {"expectedRevision": 2})]


def test_link_reply_uses_the_packaged_method_schema(daemon: FakeDaemon, monkeypatch) -> None:
    from mobe import kernel

    declaration = next(row for row in kernel.daemon_request_declarations() if row["name"] == "daemon.proxy.test")
    declaration["resultSchema"]["properties"]["direct"]["properties"]["elapsedMs"]["maximum"] = 20
    monkeypatch.setattr(kernel, "daemon_request_declarations", lambda: [declaration])
    daemon.answers["daemon.proxy.test"] = _res("direct", direct=_leg(ms=21))
    result = _run("--expected-revision", "1", "--json")

    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == "INVALID_RESPONSE"
    assert "elapsedMs" not in result.output
    assert daemon.calls == [("daemon.proxy.test", {"expectedRevision": 1})]


def test_revision_mismatch_returns_invalid_response_without_printing_fields(daemon: FakeDaemon) -> None:
    daemon.answers["daemon.proxy.get"] = proxy_state(revision=4)
    daemon.answers["daemon.proxy.test"] = _res("direct", rev=5, direct=_leg(ms=42, ip=_PUB_A, loc="US"))
    for args in (("--expected-revision", "4", "--json"), ("--expected-revision", "4"), ("--json",)):
        res = _run(*args)
        assert res.exit_code == 1
        if "--json" in args:
            assert json.loads(res.stdout) == {"ok": False, "code": "INVALID_RESPONSE", "error": "Invalid daemon proxy link test response."}
        assert _PUB_A not in res.output and "US" not in res.output and "elapsedMs" not in res.output


@pytest.mark.parametrize(
    "bad_result",
    [
        _res("direct", extra=_CRED),
        _res("direct", through=_leg(proxy=True)),
        _res("working", "proxy"),
        _res("direct", direct=_leg("timeout")),
        _res("working", "proxy", 1, _leg(ip=_PUB_A), _leg("timeout", 90, True)),
        _res("working", "proxy", 1, _leg(ip=_PUB_A), _leg(proxy=False, ip=_PUB_B)),
        _res("working", "proxy", 1, _leg(ip=_PUB_A), _leg(proxy=True, ip=_PUB_A)),
        _res("direct", direct=_leg(proxy=True)),
        _res("direct", direct=_leg(ms=5001)),
        _res("failed", direct=_leg("timeout", ip=_PUB_A)),
        _res("failed", direct=_leg("timeout", loc="US")),
        _res("direct", direct=_leg(loc="us")),
        _res("direct", direct=_leg(raw=_CRED)),
        *(_res("direct", direct=_leg(ip=bad_ip)) for bad_ip in _BAD_IPS),
    ],
)
def test_rejects_untrusted_or_inconsistent_results(daemon: FakeDaemon, bad_result: dict[str, Any]) -> None:
    daemon.answers["daemon.proxy.test"] = bad_result
    res = _run("--expected-revision", "1", "--json")
    assert res.exit_code == 1 and json.loads(res.stdout)["code"] == "INVALID_RESPONSE"
    assert "pass-token" not in res.output and "proxy.example.test" not in res.output
