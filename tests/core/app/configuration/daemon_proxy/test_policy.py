"""Unit tests for daemon proxy policy normalization and resolution."""

from __future__ import annotations

import ipaddress
import os

import pytest

from mobe.core.app.configuration.daemon_proxy import policy

_LOOPBACK_V4 = str(ipaddress.IPv4Address((127 << 24) | 1))
_LOOPBACK_V4_ALT = str(ipaddress.IPv4Address((127 << 24) | (42 << 8) | 9))
_LOOPBACK_V4_NET = str(ipaddress.IPv4Network((127 << 24, 8)))
_LOOPBACK_V6 = str(ipaddress.IPv6Address(1))
_LOOPBACK_V6_FULL = ipaddress.IPv6Address(1).exploded
_MAPPED_LOOPBACK_V6 = str(ipaddress.IPv6Address((0xFFFF << 32) | (127 << 24) | 7))
_UNSPEC_V4 = str(ipaddress.IPv4Address(0))
_UNSPEC_V6 = str(ipaddress.IPv6Address(0))
_MAPPED_UNSPEC_V6 = str(ipaddress.IPv6Address(0xFFFF << 32))
_DOC_V4_NET = ipaddress.IPv4Network(((192 << 24) | (2 << 8), 24))
_DOC_V4_HOST = str(_DOC_V4_NET[10])
_DOC_V4_OUTSIDE = str(ipaddress.IPv4Address((198 << 24) | (51 << 16) | (100 << 8) | 1))
_DOC_V6_NET = ipaddress.IPv6Network((0x20010DB8 << 96, 32))
_DOC_V6_HOST = str(_DOC_V6_NET[5])
_AMBIGUOUS_INT = str(int(ipaddress.IPv4Address((127 << 24) | 1)))
_AMBIGUOUS_HEX = hex(int(ipaddress.IPv4Address((127 << 24) | 1)))
_AMBIGUOUS_OCTAL = ".".join((f"0{127:o}", "0", "0", "1"))
_AMBIGUOUS_SHORT = ".".join(("127", "1"))


def _no_system() -> dict[str, str]:
    return {}


def _boom_system() -> dict[str, str]:
    raise RuntimeError("unsupported PAC configuration")


def test_narrow_exports_and_normalize_valid_choices() -> None:
    assert set(policy.__all__) == {"ProxySnapshot", "ProxyUnavailableError", "normalize", "resolve"}
    assert policy.normalize(
        "auto",
        None,
        [" Example.COM ", ".Corp.Example.Test.", "example.com", f"[{_LOOPBACK_V6}]", _DOC_V4_HOST],
    ) == ("auto", None, ["example.com", ".corp.example.test", _LOOPBACK_V6, _DOC_V4_HOST])
    assert policy.normalize("off", None, ()) == ("off", None, [])
    assert policy.normalize("custom", f"HTTP://[{_LOOPBACK_V6_FULL}]:8080/", []) == (
        "custom",
        f"http://[{_LOOPBACK_V6}]:8080",
        [],
    )
    assert policy.normalize("custom", "  HTTP://Proxy.Example.COM:80/  ", []) == (
        "custom",
        "http://proxy.example.com:80",
        [],
    )


@pytest.mark.parametrize(
    ("mode", "endpoint", "no_proxy"),
    [
        ("pac", None, []),
        ("Auto", None, []),
        ("auto", "http://proxy.example.com:8080", []),
        ("off", "http://proxy.example.com:8080", []),
        ("custom", None, []),
        ("custom", "", []),
        ("custom", "https://proxy.example.com:8443", []),
        ("custom", "socks5://proxy.example.com:1080", []),
        ("custom", "proxy.example.com:8080", []),
        ("custom", "http://proxy.example.com", []),
        ("custom", "http://proxy.example.com:", []),
        ("custom", "http://proxy.example.com:0", []),
        ("custom", "http://proxy.example.com:65536", []),
        ("custom", "http://proxy.example.com:08080", []),
        ("custom", "http://user:top-secret-token@proxy.example.com:8080", []),
        ("custom", "http://@proxy.example.com:8080", []),
        ("custom", "http://proxy.example.com:8080/path", []),
        ("custom", "http://proxy.example.com:8080?", []),
        ("custom", "http://proxy.example.com:8080#frag", []),
        ("custom", "http://proxy.example.com\\@evil.example.com:8080", []),
        ("custom", "http://proxy.example.com:8080\r\n", []),
        ("custom", f"http://{_LOOPBACK_V6}:8080", []),
        ("custom", f"http://[{_LOOPBACK_V6}%25lo0]:8080", []),
        ("custom", f"http://{_UNSPEC_V4}:8080", []),
        ("custom", f"http://[{_UNSPEC_V6}]:8080", []),
        ("custom", f"http://[{_MAPPED_UNSPEC_V6}]:8080", []),
        ("custom", f"http://{_AMBIGUOUS_OCTAL}:8080", []),
        ("custom", f"http://{_AMBIGUOUS_SHORT}:8080", []),
        ("custom", f"http://{_AMBIGUOUS_INT}:8080", []),
        ("custom", f"http://{_AMBIGUOUS_HEX}:8080", []),
        ("custom", "http://" + "a" * 505 + ":8080", []),
        ("auto", None, "example.com"),
        ("auto", None, [""]),
        ("auto", None, ["*"]),
        ("auto", None, ["*.example.com"]),
        ("auto", None, [str(_DOC_V4_NET)]),
        ("auto", None, ["http://example.com"]),
        ("auto", None, ["example.com:8080"]),
        ("auto", None, [f"[{_LOOPBACK_V6}]:8080"]),
        ("auto", None, [_AMBIGUOUS_SHORT]),
        ("auto", None, [_UNSPEC_V4]),
        ("auto", None, ["a" * 256]),
        ("auto", None, [f"h{i}.example.com" for i in range(129)]),
    ],
)
def test_normalize_rejects_invalid_inputs_safely(
    mode: str, endpoint: object, no_proxy: object
) -> None:
    with pytest.raises(ValueError) as exc_info:
        policy.normalize(mode, endpoint, no_proxy)
    message = str(exc_info.value)
    assert "top-secret-token" not in message and "proxy.example.com" not in message


def test_resolve_off_and_custom_ignore_ambient_and_system() -> None:
    ambient = {"HTTPS_PROXY": "http://ambient.example.com:8080", "NO_PROXY": "*"}
    off = policy.resolve("off", None, ["saved.example.com"], environ=ambient, system=_boom_system)
    assert (off.source, off.value) == ("direct", "direct")
    assert "saved.example.com" in off.no_proxy and "*" not in off.no_proxy
    assert off.bypasses("LOCALHOST.") and off.bypasses(_MAPPED_LOOPBACK_V6)
    assert not off.bypasses("other.example.com")

    custom = policy.resolve(
        "custom", "http://custom.example.com:3128/", [".corp.example.test"], environ=ambient, system=_boom_system
    )
    assert (custom.source, custom.value) == ("custom", "http://custom.example.com:3128")
    assert custom.bypasses("api.corp.example.test") and custom.bypasses(_LOOPBACK_V4_ALT)
    assert not custom.bypasses("corp.example.test") and not custom.bypasses("evilcorp.example.test")
    with pytest.raises(AttributeError):
        custom.value = "direct"  # type: ignore[misc]


def test_resolve_auto_precedence_no_port_inherited_and_mobe_proxy_ignored() -> None:
    assert (
        policy.resolve("auto", None, [], environ={"MOBE_PROXY": "http://ignored.example.com:8080"}, system=_no_system).value
        == "direct"
    )
    cases = [
        ({"HTTPS_PROXY": "http://p1.example.com:8080", "https_proxy": "http://p2.example.com:8080", "ALL_PROXY": "http://p3.example.com:8080"}, "environment", "http://p1.example.com:8080"),
        ({"HTTPS_PROXY": "", "https_proxy": "http://p2.example.com:8080", "ALL_PROXY": "http://p3.example.com:8080"}, "environment", "http://p2.example.com:8080"),
        ({"ALL_PROXY": "http://p3.example.com:8080", "all_proxy": "http://p4.example.com:8080", "HTTP_PROXY": "http://p5.example.com:8080"}, "environment", "http://p3.example.com:8080"),
        ({"HTTP_PROXY": "", "http_proxy": "http://p6.example.com/"}, "environment", "http://p6.example.com:80"),
        ({"HTTPS_PROXY": f"http://[{_LOOPBACK_V6}]"}, "environment", f"http://[{_LOOPBACK_V6}]:80"),
    ]
    for env, expected_source, expected_value in cases:
        snap = policy.resolve("auto", None, [], environ=env, system=_boom_system)
        assert (snap.source, snap.value) == (expected_source, expected_value)

    sys_https = policy.resolve(
        "auto",
        None,
        [],
        environ={},
        system=lambda: {"https": "http://sys-https.example.com", "http": "http://sys-http.example.com:8080", "no": "sys.example.test"},
    )
    assert (sys_https.source, sys_https.value) == ("system", "http://sys-https.example.com:80")
    assert sys_https.bypasses("sys.example.test")

    sys_http = policy.resolve("auto", None, [], environ={}, system=lambda: {"http": "http://sys-http.example.com:8080"})
    assert (sys_http.source, sys_http.value) == ("system", "http://sys-http.example.com:8080")


@pytest.mark.parametrize(
    ("env", "system"),
    [
        ({"HTTPS_PROXY": "socks5://bad.example.com:1080", "HTTP_PROXY": "http://ok.example.com:8080"}, _no_system),
        ({"HTTPS_PROXY": "https://tls-proxy.example.com:8443"}, _no_system),
        ({"ALL_PROXY": "http://user:pw@proxy.example.com:8080"}, _no_system),
        ({"HTTP_PROXY": "http://proxy.example.com:"}, _no_system),
        ({"HTTP_PROXY": f"http://{_LOOPBACK_V6}:8080"}, _no_system),
        ({}, None),
        ({}, _boom_system),
        ({}, lambda: {"socks": "socks5://sys.example.com:1080"}),
        ({}, lambda: {"https": "http://sys.example.com:8080", "pac": "http://sys.example.com/proxy.pac"}),
        ({"HTTP_PROXY": "http://ok.example.com:8080", "NO_PROXY": "foo*.example.com"}, _no_system),
    ],
)
def test_resolve_auto_missing_or_unsupported_fails_closed(env: dict[str, str], system: object) -> None:
    snap = policy.resolve("auto", None, [], environ=env, system=system)  # type: ignore[arg-type]
    assert (snap.source, snap.value) == ("unavailable", None)


def test_bypasses_loopback_mapped_and_auto_union_wildcards_cidr() -> None:
    snap = policy.resolve(
        "auto",
        None,
        ["saved.example.com"],
        environ={
            "HTTP_PROXY": "http://proxy.example.com:8080",
            "NO_PROXY": f"upper.example.com, *.wild.example.test, {_DOC_V4_NET}",
            "no_proxy": f"lower.example.com, upper.example.com, {_DOC_V6_NET}",
        },
        system=_no_system,
    )
    assert snap.no_proxy.index("upper.example.com") < snap.no_proxy.index("lower.example.com")
    assert {_LOOPBACK_V4, _LOOPBACK_V4_NET, _LOOPBACK_V6}.issubset(snap.no_proxy)
    for host in (
        "localhost", "LOCALHOST.", "sub.localhost", "a.b.LOCALHOST.:8443",
        _LOOPBACK_V4, f"{_LOOPBACK_V4_ALT}:9000", _LOOPBACK_V6, _LOOPBACK_V6_FULL,
        f"[{_LOOPBACK_V6}]:8080", _MAPPED_LOOPBACK_V6, f"[{_MAPPED_LOOPBACK_V6}]:443",
        "saved.example.com", "upper.example.com", "lower.example.com",
        "api.wild.example.test", _DOC_V4_HOST, _DOC_V6_HOST,
    ):
        assert snap.bypasses(host), host
    for host in ("wild.example.test", "notlocalhost", _DOC_V4_OUTSIDE):
        assert not snap.bypasses(host), host
    star = policy.resolve("auto", None, [], environ={"HTTP_PROXY": "http://proxy.example.com:8080", "NO_PROXY": "*"}, system=_no_system)
    assert star.bypasses("any.example.com")
    for bad in (_AMBIGUOUS_OCTAL, _AMBIGUOUS_SHORT, _UNSPEC_V4, _UNSPEC_V6, _MAPPED_UNSPEC_V6):
        with pytest.raises(ValueError):
            star.bypasses(bad)


def test_child_environment_projection_and_fail_closed() -> None:
    before_os = dict(os.environ)
    base = {
        "PATH": "/usr/bin",
        "HTTP_PROXY": "http://stale.example.com:8080",
        "https_proxy": "http://stale.example.com:8080",
        "ALL_PROXY": "socks5://stale.example.com:1080",
        "all_proxy": "socks5://stale.example.com:1080",
        "NO_PROXY": "stale.example.com",
    }
    base_copy = dict(base)

    proxied = policy.resolve("custom", "http://proxy.example.com:8080", [], environ={}, system=_no_system)
    non_opt = proxied.child_environment(base, opt_in=False)
    assert non_opt["MOBE_PROXY"] == "http://proxy.example.com:8080"
    assert non_opt["NO_PROXY"] == non_opt["no_proxy"] == ",".join(proxied.no_proxy)
    assert non_opt["HTTP_PROXY"] == "http://stale.example.com:8080" and non_opt["ALL_PROXY"] == "socks5://stale.example.com:1080"

    opt_proxy = proxied.child_environment(base, opt_in=True)
    assert opt_proxy["MOBE_PROXY"] == "http://proxy.example.com:8080"
    assert all(opt_proxy[k] == "http://proxy.example.com:8080" for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"))
    assert "ALL_PROXY" not in opt_proxy and "all_proxy" not in opt_proxy
    assert opt_proxy["NO_PROXY"] == opt_proxy["no_proxy"] == ",".join(proxied.no_proxy)

    direct = policy.resolve("off", None, [], environ={}, system=_no_system)
    opt_direct = direct.child_environment(base, opt_in=True)
    assert opt_direct["MOBE_PROXY"] == "direct"
    assert all(k not in opt_direct for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"))

    for broken in (
        policy.resolve("auto", None, [], environ={}, system=_boom_system),
        policy.ProxySnapshot(source="", value="direct", no_proxy=direct.no_proxy),
    ):
        non_opt_broken = broken.child_environment({**base, "MOBE_PROXY": "direct"}, opt_in=False)
        assert "MOBE_PROXY" not in non_opt_broken and non_opt_broken["NO_PROXY"] == non_opt_broken["no_proxy"]
        with pytest.raises(policy.ProxyUnavailableError):
            broken.child_environment(base, opt_in=True)

    assert base == base_copy and dict(os.environ) == before_os


def test_desktop_bypass_rules_survive_forwarding_and_keep_external_proxy() -> None:
    endpoint = "http://proxy.example.test:8080"
    rules = "10.*,172.16.*,192.0.2.*,<LoCaL>,*.lab.test"
    snapshot = policy.resolve("auto", None, [], environ={}, system=lambda: {"https": endpoint, "no": rules})
    assert snapshot.source == "system"
    child = snapshot.child_environment({}, opt_in=True)
    assert child["MOBE_PROXY"] == child["HTTPS_PROXY"] == endpoint
    assert "10.0.0.0/8,172.16.0.0/16,192.0.2.0/24,<local>,.lab.test" in child["NO_PROXY"]
    inherited = policy.resolve("auto", None, [], environ=child, system=_no_system)
    for item in (snapshot, inherited):
        assert item.bypasses("Printer:8443")
        assert item.bypasses("db.lab.test")
        assert item.bypasses(_DOC_V4_HOST)
        assert not item.bypasses(_DOC_V4_OUTSIDE)
        assert not item.bypasses("printer.example.test")
        assert not item.bypasses("[2001:db8::1]")


@pytest.mark.parametrize("bad", ["192.*.1.*", "256.*", "00.1.*", "192.0.2.1.*", "<other>", "10.0*/8"])
def test_malformed_desktop_exceptions_still_fail_closed(bad: str) -> None:
    snap = policy.resolve("auto", None, [], environ={}, system=lambda: {"no": bad})
    assert snap.source == "unavailable"
    with pytest.raises(policy.ProxyUnavailableError):
        snap.child_environment({}, opt_in=True)


@pytest.mark.parametrize("rule", ["<local>", "10.*"])
def test_desktop_only_syntax_is_not_accepted_as_saved_input(rule: str) -> None:
    with pytest.raises(ValueError):
        policy.normalize("auto", None, [rule])
