"""Observe real urllib request dispatch at the TCP and TLS boundaries."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from unittest.mock import Mock
import urllib.request

import pytest

from mobe.core.app.configuration.daemon_proxy.policy import resolve
from mobe.core.app.configuration.daemon_proxy.transport import (
    DaemonProxyTransportError,
    proxy_handler,
)

LOOPBACK = str(ipaddress.IPv4Address(0x7F000001))
PROXY = "http://proxy.example:3128"


@pytest.fixture(autouse=True)
def isolated_routes(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError("unexpected DNS")))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        value = "*" if name == "NO_PROXY" else "http://ambient.example:9999"
        monkeypatch.setenv(name, value)
        monkeypatch.setenv(name.lower(), value)


class PlainHTTPSHandler(urllib.request.HTTPSHandler):
    """An ordinary HTTPS handler subclass with no overrides."""


def assert_redacted(error, category, reason):
    assert type(error) is DaemonProxyTransportError
    assert error.category == category
    assert error.reason == reason
    assert str(error) == f"<urlopen error {reason}>"
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize("extra_handler", [False, True], ids=["default", "https-subclass"])
def test_loopback_alias_pins_tcp_and_preserves_tls_hostname(monkeypatch, extra_handler):
    dial = Mock()
    wrap = Mock(side_effect=ssl.SSLError("private TLS sentinel"))
    monkeypatch.setattr(socket, "create_connection", dial)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    route = proxy_handler(resolve("custom", PROXY, [], environ={}), resolver=lambda host: (LOOPBACK,))
    extra = [PlainHTTPSHandler()] if extra_handler else []
    opener = urllib.request.build_opener(route, *extra)
    with pytest.raises(DaemonProxyTransportError) as raised:
        opener.open("https://alias.example:8443/check", timeout=2)
    dial.assert_called_once()
    assert dial.call_args.args[0] == (LOOPBACK, 8443)
    wrap.assert_called_once()
    assert wrap.call_args.kwargs["server_hostname"] == "alias.example"
    assert_redacted(raised.value, "tls_failed", "TLS verification failed")


@pytest.mark.parametrize(
    "mode,endpoint,destination,category,reason",
    [
        ("off", None, ("remote.example", 80), "direct_failed", "direct transport failed"),
        ("custom", PROXY, ("proxy.example", 3128), "proxy_failed", "proxy transport failed"),
    ],
)
def test_failed_socket_is_redacted_without_retry(monkeypatch, mode, endpoint, destination, category, reason):
    dial = Mock(side_effect=OSError("private connection sentinel"))
    monkeypatch.setattr(socket, "create_connection", dial)
    opener = urllib.request.build_opener(proxy_handler(resolve(mode, endpoint, [], environ={})))
    with pytest.raises(DaemonProxyTransportError) as raised:
        opener.open("http://remote.example/resource", timeout=2)
    dial.assert_called_once()
    assert dial.call_args.args[0] == destination
    assert_redacted(raised.value, category, reason)


def test_incomplete_http_dispatch_cannot_fall_through(monkeypatch):
    class UnexpectedFallback(urllib.request.HTTPHandler):
        def http_open(self, req):
            pytest.fail("a second HTTP handler ran")

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", lambda *_a, **_kw: None)
    route = proxy_handler(resolve("off", None, [], environ={}))
    opener = urllib.request.build_opener(route, UnexpectedFallback())
    with pytest.raises(DaemonProxyTransportError) as raised:
        opener.open("http://remote.example/", timeout=1)
    assert_redacted(raised.value, "direct_failed", "direct transport failed")


def test_route_replaces_all_three_implicit_handlers():
    route = proxy_handler(resolve("off", None, [], environ={}))
    opener = urllib.request.build_opener(route)
    for kind in (urllib.request.ProxyHandler, urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
        assert [handler for handler in opener.handlers if isinstance(handler, kind)] == [route]
