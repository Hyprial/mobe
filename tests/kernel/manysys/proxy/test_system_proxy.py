# Decision record (test_system_proxy, N1-OS 2026-12-12):
# - Verifies static OS proxy lookup on darwin, win32 and linux using fully
#   mocked OS sources without reading machine settings or environment proxies.
"""Focused tests for ``mobe.kernel.manysys.system_proxy_settings``."""

from __future__ import annotations

import ipaddress
import plistlib
import sys
from types import ModuleType, SimpleNamespace

import pytest

from mobe.kernel import manysys
from mobe.kernel.impl.manysys import system_proxy


_PROXY_ENV_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)
_FORBIDDEN_ERROR_TOKENS = (
    "secret", "darwin", "macos", "windows", "winreg",
    "registry", "systemconfiguration", "scutil",
)


def _seed_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _PROXY_ENV_KEYS:
        monkeypatch.setenv(key, "http://env-proxy.example:9999")


def _install_fake_winreg(
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, object] | None = None,
    *,
    open_error: BaseException | None = None,
) -> None:
    store = dict(values or {})

    class FakeKey:
        def Close(self) -> None:
            return None

    def open_key(_root: object, _subkey: str) -> FakeKey:
        if open_error is not None:
            raise open_error
        return FakeKey()

    def query_value_ex(_key: FakeKey, name: str) -> tuple[object, int]:
        if name not in store:
            raise FileNotFoundError(name)
        return (store[name], 1)

    fake_winreg = ModuleType("winreg")
    fake_winreg.HKEY_CURRENT_USER = object()
    fake_winreg.OpenKey = open_key
    fake_winreg.QueryValueEx = query_value_ex
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)


def _assert_safe_error(message: str) -> None:
    lowered = message.lower()
    for token in _FORBIDDEN_ERROR_TOKENS:
        assert token not in lowered


def test_darwin_static_http_https_and_exceptions_ignore_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_proxy_env(monkeypatch)
    loopback_v6 = str(ipaddress.IPv6Address(1))
    monkeypatch.setattr(system_proxy.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_proxy,
        "_read_darwin_system_store",
        lambda: {
            "HTTPEnable": 1, "HTTPProxy": "localhost", "HTTPPort": 8080,
            "HTTPSEnable": 1, "HTTPSProxy": loopback_v6, "HTTPSPort": 8443,
            "SOCKSEnable": 1, "SOCKSProxy": "localhost", "SOCKSPort": 1080,
            "ExceptionsList": ["localhost", " *.example.org ", ""],
        },
    )
    assert manysys.system_proxy_settings() == {
        "http": "http://localhost:8080",
        "https": f"http://[{loopback_v6}]:8443",
        "no": "localhost,*.example.org",
    }


def test_darwin_no_static_proxy_returns_empty_with_stale_pac_and_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_proxy_env(monkeypatch)
    monkeypatch.setattr(system_proxy.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_proxy,
        "_read_darwin_system_store",
        lambda: {
            "HTTPEnable": 0, "HTTPSEnable": 0,
            "ProxyAutoConfigEnable": 0,
            "ProxyAutoConfigURLString": "http://localhost:8080/stale.pac",
            "ExceptionsList": ["*.example.org"],
        },
    )
    assert manysys.system_proxy_settings() == {}


@pytest.mark.parametrize(
    "raw_store",
    [
        {"ProxyAutoConfigEnable": 1, "ProxyAutoConfigURLString": "http://secret-pac.example/p.pac"},
        {"ProxyAutoDiscoveryEnable": 1},
        {"SOCKSEnable": 1, "SOCKSProxy": "secret-socks.example", "SOCKSPort": 1080},
        {"HTTPEnable": 1, "HTTPProxy": "secret-host.example", "HTTPPort": 8080, "HTTPUser": "secret-user"},
        {"HTTPEnable": 1, "HTTPProxy": "", "HTTPPort": 8080},
        {"HTTPEnable": 1, "HTTPProxy": "secret-host.example", "HTTPPort": 70000},
    ],
)
def test_darwin_rejects_unsupported_pac_credentials_and_corrupt(
    monkeypatch: pytest.MonkeyPatch,
    raw_store: dict[str, object],
) -> None:
    monkeypatch.setattr(system_proxy.sys, "platform", "darwin")
    monkeypatch.setattr(system_proxy, "_read_darwin_system_store", lambda: raw_store)
    with pytest.raises(ValueError) as exc_info:
        manysys.system_proxy_settings()
    _assert_safe_error(str(exc_info.value))


def test_darwin_ctypes_store_reads_plist_and_fails_on_null(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = plistlib.dumps(
        {"HTTPEnable": 1, "HTTPProxy": "localhost", "HTTPPort": 3128},
        fmt=plistlib.FMT_BINARY,
    )
    released: list[int] = []

    class FakeFn:
        def __init__(self, fn):
            self._fn = fn

        def __call__(self, *args):
            return self._fn(*args)

    sc_lib = SimpleNamespace(SCDynamicStoreCopyProxies=FakeFn(lambda _store: 101))
    cf_lib = SimpleNamespace(
        CFPropertyListCreateData=FakeFn(lambda *_args: 202),
        CFDataGetLength=FakeFn(lambda _data: len(payload)),
        CFDataGetBytePtr=FakeFn(lambda _data: 303),
        CFRelease=FakeFn(lambda ref: released.append(ref)),
    )

    monkeypatch.setattr(system_proxy.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_proxy.ctypes,
        "CDLL",
        lambda path: sc_lib if "SystemConfiguration" in path else cf_lib,
    )
    monkeypatch.setattr(system_proxy.ctypes, "string_at", lambda _ptr, _n: payload)
    assert manysys.system_proxy_settings() == {"http": "http://localhost:3128"}
    assert released == [202, 101]

    sc_lib.SCDynamicStoreCopyProxies = FakeFn(lambda _store: 0)
    with pytest.raises(ValueError) as exc_info:
        manysys.system_proxy_settings()
    _assert_safe_error(str(exc_info.value))


def test_windows_static_proxies_override_and_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_proxy_env(monkeypatch)
    monkeypatch.setattr(system_proxy.sys, "platform", "win32")

    _install_fake_winreg(
        monkeypatch,
        {"ProxyEnable": 1, "ProxyServer": "localhost:8080", "ProxyOverride": "localhost; *.example.org ;"},
    )
    assert manysys.system_proxy_settings() == {
        "http": "http://localhost:8080",
        "https": "http://localhost:8080",
        "no": "localhost,*.example.org",
    }

    _install_fake_winreg(
        monkeypatch,
        {"ProxyEnable": 1, "ProxyServer": "http=localhost:8080;https=localhost:8443;socks=localhost:1080"},
    )
    assert manysys.system_proxy_settings() == {
        "http": "http://localhost:8080",
        "https": "http://localhost:8443",
    }

    _install_fake_winreg(
        monkeypatch,
        {"ProxyEnable": 0, "ProxyServer": "localhost:8080", "ProxyOverride": "localhost"},
    )
    assert manysys.system_proxy_settings() == {}

    _install_fake_winreg(monkeypatch, open_error=FileNotFoundError("missing"))
    assert manysys.system_proxy_settings() == {}


@pytest.mark.parametrize(
    ("values", "open_error"),
    [
        ({"ProxyEnable": 0, "AutoConfigURL": "http://secret-pac.example/wpad.dat"}, None),
        ({"ProxyEnable": 0, "AutoDetect": 1}, None),
        ({"ProxyEnable": 1, "ProxyServer": "socks=secret-socks.example:1080"}, None),
        ({"ProxyEnable": 1, "ProxyServer": "socks5://secret-socks.example:1080"}, None),
        ({"ProxyEnable": 1, "ProxyServer": "http=secret-user:secret-pass@secret-host.example:8080"}, None),
        ({"ProxyEnable": 1, "ProxyServer": ""}, None),
        ({"ProxyEnable": 1, "ProxyServer": "http=localhost:8080;broken"}, None),
        (None, PermissionError("secret-hive")),
    ],
)
def test_windows_rejects_pac_wpad_socks_credentials_and_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, object] | None,
    open_error: BaseException | None,
) -> None:
    monkeypatch.setattr(system_proxy.sys, "platform", "win32")
    _install_fake_winreg(monkeypatch, values, open_error=open_error)
    with pytest.raises(ValueError) as exc_info:
        manysys.system_proxy_settings()
    _assert_safe_error(str(exc_info.value))


@pytest.mark.parametrize("platform_name", ["linux", "freebsd"])
def test_non_darwin_non_windows_returns_empty_and_ignores_env(
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
) -> None:
    _seed_proxy_env(monkeypatch)
    monkeypatch.setattr(system_proxy.sys, "platform", platform_name)
    assert manysys.system_proxy_settings() == {}


@pytest.mark.parametrize("extras", [{}, {"ExceptionsList": ["*.lan"]}, {"ExceptionsList": ["<local>"]}])
def test_macos_preserves_simple_host_bypass_and_explicit_exceptions(extras):
    result = system_proxy._parse_darwin_settings({
        "HTTPEnable": 1,
        "HTTPProxy": "localhost",
        "HTTPPort": 9876,
        "ExcludeSimpleHostnames": 1,
        **extras,
    })
    assert result["no"].split(",").count("<local>") == 1
    assert set(result["no"].split(",")) == {"<local>", *extras.get("ExceptionsList", [])}
