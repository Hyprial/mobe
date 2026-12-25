"""A busy sign-in service must not cost the login (#2504).

Only the service's own answer counts as "not accepted".  Every answer that leaves the outcome open keeps the
protection of KP-271: the intent stays and the next refresh asks for a new sign-in.  Time is a fake clock in
the refresh module, so no test waits.
"""

from __future__ import annotations

import base64
import json
import random
import socket
import urllib.error
import urllib.request
from pathlib import Path
from threading import Event

import pytest

from mobe.core.app.configuration.daemon_proxy.transport import DaemonProxyTransportError
from mobe.core.app.configuration.network_profile import issuer_transport
from mobe.core.app.user_key.issuer import bridge
from mobe.core.domain.cells.kinds.user.onboarding.credentials import refresh
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox import auth
from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
from mobe.core.runtime import ports as runtime_ports
from mobe.identity import HttpTransport, IdentityCredentialService, IdentityError

from .support import BUSY_TEXT, CLIENTS, Issuer, busy, intent, mailbox_port, make_registry_claim_port, registry_call


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(refresh, "_clock", fake)
    return fake


def fail(call) -> Exception:
    with pytest.raises(Exception) as caught:
        call()
    return caught.value


def wait_ms(error: Exception) -> int:
    value = getattr(error, "retry_after_ms", None) or getattr(error, "data", {}).get("retryAfterMs")
    assert type(value) is int, repr(error)
    return value


def detail(error: Exception) -> str:
    """The closed word of the failure, whichever client raised it."""

    return getattr(error, "detail", None) or getattr(error, "reason", None) or error.code


def assert_busy(name: str, error: Exception) -> None:
    if name == "mint":
        assert (type(error).__name__, detail(error)) == ("IssuerUnavailable", "login-busy"), repr(error)
    elif name == "action":
        assert getattr(error, "code", None) == "RATE_LIMITED", repr(error)
        assert wait_ms(error) >= 7000
    else:
        assert "UNAVAILABLE" in error.code, repr(error)
        assert (error.detail, error.step) == ("login-busy", "token")


def assert_not_busy(error: Exception) -> None:
    assert getattr(error, "code", "") != "RATE_LIMITED" and detail(error) != "login-busy"


def succeed(name: str, call) -> None:
    if name == "mint":
        assert detail(fail(call)) == "no-id-token"
    else:
        call()


@pytest.mark.parametrize("name", CLIENTS)
def test_a_busy_answer_keeps_the_login_and_the_next_refresh_works(tmp_path: Path, clock: Clock, name: str):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        call = CLIENTS[name](home, issuer)
        issuer.answers = [busy("7")]
        error = fail(call)
        assert not intent(home).exists()
        assert_busy(name, error)
        clock.now += 6.9
        assert_busy_again = fail(call)
        assert type(assert_busy_again) is type(error)
        assert len(issuer.token_calls) == 1
        clock.now += 3600
        succeed(name, call)
        assert len(issuer.token_calls) == 2
        assert not intent(home).exists()


@pytest.mark.parametrize("other", CLIENTS)
@pytest.mark.parametrize("first", CLIENTS)
def test_every_client_shares_the_wait(tmp_path: Path, clock: Clock, first: str, other: str):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        issuer.answers = [busy("7")]
        assert_busy(first, fail(CLIENTS[first](home, issuer)))
        fail(CLIENTS[other](home, issuer))
        assert len(issuer.token_calls) == 1
        assert not intent(home).exists()
        clock.now += 3600
        succeed(other, CLIENTS[other](home, issuer))


def test_a_linked_path_to_the_home_shares_the_wait(tmp_path: Path, clock: Clock):
    with Issuer() as issuer:
        home = refused_home(issuer, tmp_path)
        link = tmp_path / "link"
        link.symlink_to(home, target_is_directory=True)
        assert_busy("action", fail(CLIENTS["action"](link, issuer)))
        assert len(issuer.token_calls) == 1


def test_the_wait_belongs_to_one_home(tmp_path: Path, clock: Clock):
    with Issuer() as issuer:
        refused, other = issuer.home(tmp_path, "one"), issuer.home(tmp_path, "two")
        issuer.answers = [busy("7")]
        assert_busy("registry", fail(registry_call(refused, issuer)))
        assert registry_call(other, issuer)() == ()


@pytest.mark.parametrize("value", ["9999", "9" * 30, "9" * 5000])
def test_a_huge_hint_is_followed_only_up_to_a_limit(tmp_path: Path, clock: Clock, value: str):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        call = CLIENTS["action"](home, issuer)
        issuer.answers = [busy(value)]
        waited = wait_ms(fail(call)) / 1000
        assert 300 <= waited <= 450
        assert not intent(home).exists()
        clock.now += waited + 1
        assert call() == "done"


@pytest.mark.parametrize("value", ["0", "-3"])
def test_an_unusable_wait_grows_and_success_resets_it(tmp_path: Path, clock: Clock, value: str,
                                                       monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(random, "random", lambda: 0.0)
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        call = CLIENTS["action"](home, issuer)
        waits = []
        for _ in range(12):
            issuer.answers = [busy(value)]
            waits.append(wait_ms(fail(call)))
            assert not intent(home).exists()
            clock.now += waits[-1] / 1000 + 1
        assert waits[0] < waits[1] < waits[2]
        assert waits == sorted(waits) and waits[-1] == waits[-2] <= 3_600_000
        assert call() == "done"
        issuer.answers = [busy(value)]
        assert wait_ms(fail(call)) == waits[0]


UNKNOWN = {
    "not-json": (429, b"<html>busy</html>", {"X-Retry-After": "7"}),
    "empty": (429, b"", {"X-Retry-After": "7"}),
    "list": (429, json.dumps([BUSY_TEXT]).encode(), {"X-Retry-After": "7"}),
    "no-message": (429, b"{}", {"X-Retry-After": "7"}),
    "message-not-text": (429, b'{"message": 7}', {"X-Retry-After": "7"}),
    "empty-message": (429, b'{"message": ""}', {"X-Retry-After": "7"}),
    "more-fields": (429, b'{"message": "busy", "proxy": 1}', {"X-Retry-After": "7"}),
    "no-header": busy(None),
    "other-header": (*busy(None)[:2], {"Retry-After": "7"}),
    "blank-header": busy(""),
    "word-header": busy("soon"),
    "fraction-header": busy("1.5"),
    "server-error": (503, *busy("7")[1:]),
    "gateway-timeout": (504, b"", {}),
    "redirect": (302, b"", {"Location": "/elsewhere", "X-Retry-After": "7"}),
    "lost-answer": (0, b"", {}),
}


@pytest.mark.parametrize("transport", ("plain", "daemon"))
@pytest.mark.parametrize("answer", UNKNOWN)
@pytest.mark.parametrize("name", CLIENTS)
def test_an_open_outcome_still_needs_a_new_sign_in(
    tmp_path: Path, clock: Clock, name: str, answer: str, transport: str,
):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        call = CLIENTS[name](home, issuer, TRANSPORTS[transport](home))
        issuer.answers = [UNKNOWN[answer]]
        first = fail(call)
        assert_not_busy(first)
        assert intent(home).exists()
        clock.now += 3600
        fail(call)
        assert len(issuer.token_calls) == 1
        assert intent(home).exists()


@pytest.mark.parametrize("name", CLIENTS)
def test_a_refresh_that_runs_out_of_time_still_needs_a_new_sign_in(
    tmp_path: Path, clock: Clock, name: str, monkeypatch: pytest.MonkeyPatch,
):
    release = Event()
    monkeypatch.setattr(auth, "_REFRESH_BUDGET_S", 0.5)
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        limit = {} if name in ("registry", "mailbox") else {"timeout": 0.5}
        call = CLIENTS[name](home, issuer, **limit)

        def held():
            release.wait(10)
            return busy("7")

        issuer.answers = [held]
        try:
            fail(call)
        finally:
            release.set()
        assert intent(home).exists()
        fail(call)
        assert len(issuer.token_calls) == 1


TRANSPORTS = {"plain": lambda home: HttpTransport(), "daemon": lambda home: issuer_transport({}, home=home)}


def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def unreachable_after_lookup(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """Let the endpoint lookup work, then make every new connection fail the way the system does."""

    lookup, resolve, closed = OidcClient.fetch_endpoints, socket.getaddrinfo, closed_port()

    def broken(host, port, *args, **kwargs):
        if how == "no-address":
            raise socket.gaierror(socket.EAI_NONAME, "name not known")
        return resolve("127.0.0.1", closed, *args, **kwargs)

    def found(self, *args, **kwargs):
        endpoints = lookup(self, *args, **kwargs)
        monkeypatch.setattr(socket, "getaddrinfo", broken)
        return endpoints

    monkeypatch.setattr(OidcClient, "fetch_endpoints", found)


@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize(("status", "reachable"), [
    (301, True), (302, True), (303, True), (307, True), (308, True), (302, False),
])
@pytest.mark.parametrize("name", CLIENTS)
def test_an_answer_that_points_elsewhere_is_not_followed_and_still_needs_a_new_sign_in(
    tmp_path: Path, clock: Clock, name: str, status: int, reachable: bool, transport: str,
):
    with Issuer() as issuer, Issuer() as elsewhere:
        target = elsewhere.url if reachable else f"http://127.0.0.1:{closed_port()}"
        home = issuer.home(tmp_path)
        call = CLIENTS[name](home, issuer, TRANSPORTS[transport](home))
        issuer.answers = [(status, b"", {"Location": f"{target}/moved"})]
        fail(call)
        assert len(issuer.token_calls) == 1
        assert intent(home).exists()
        fail(call)
        assert len(issuer.token_calls) == 1
        assert elsewhere.paths == []


@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("how", ("refused", "no-address"))
@pytest.mark.parametrize("name", CLIENTS)
def test_an_unreachable_service_does_not_cost_the_login(
    tmp_path: Path, clock: Clock, name: str, how: str, transport: str, monkeypatch: pytest.MonkeyPatch,
):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        call = CLIENTS[name](home, issuer, TRANSPORTS[transport](home))
        with monkeypatch.context() as network:
            unreachable_after_lookup(network, how)
            error = fail(call)
        assert_not_busy(error)
        assert detail(error) in ("issuer-unreachable", "ISSUER_UNREACHABLE"), repr(error)
        assert issuer.token_calls == []
        assert not intent(home).exists()
        succeed(name, call)
        assert len(issuer.token_calls) == 1


def _fail_refresh_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport_error: urllib.error.URLError,
) -> Path:
    open_request = urllib.request.OpenerDirector.open

    def fail_post(opener, request, *args, **kwargs):
        if request.get_method() == "POST":
            raise transport_error
        return open_request(opener, request, *args, **kwargs)

    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        with monkeypatch.context() as network:
            network.setattr(urllib.request.OpenerDirector, "open", fail_post)
            with pytest.raises(IdentityError) as caught:
                CLIENTS["action"](home, issuer)()
        assert caught.value.code == "ISSUER_UNREACHABLE"
        assert caught.value.__cause__ is transport_error
    return home


def test_a_daemon_proxy_error_can_confirm_that_refresh_was_never_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The daemon's typed connection failure lets refresh clear its intent."""

    transport_error = DaemonProxyTransportError("direct_failed", "direct transport failed", not_connected=True)
    home = _fail_refresh_post(tmp_path, monkeypatch, transport_error)
    assert not intent(home).exists()
    transport_error_type = getattr(runtime_ports, "HttpTransportError", None)
    assert transport_error_type is not None
    assert isinstance(transport_error, transport_error_type)


def test_a_plain_url_error_with_not_connected_leaves_the_refresh_outcome_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A matching attribute cannot vouch that the refresh request never left."""

    transport_error = urllib.error.URLError(TimeoutError("timed out"))
    setattr(transport_error, "not_connected", True)
    home = _fail_refresh_post(tmp_path, monkeypatch, transport_error)
    assert intent(home).exists()


@pytest.mark.parametrize("name", CLIENTS)
def test_a_refused_login_still_ends(tmp_path: Path, clock: Clock, name: str):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        issuer.answers = [(400, b'{"error": "invalid_grant"}', {})]
        error = fail(CLIENTS[name](home, issuer))
        assert_not_busy(error)
        assert detail(error) in ("refresh-refused", "REFRESH_FAILED")
        assert not intent(home).exists()


def test_the_present_token_stays_in_use_until_it_runs_out(tmp_path: Path, clock: Clock):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        registry, mailbox = make_registry_claim_port(home, issuer=issuer.url), mailbox_port(home, issuer)
        registry._tokens._clock = mailbox._tokens._clock = clock
        assert registry.list_orgs(timeout=5) == ()
        issuer.answers = [busy("7")] * 50
        shared = registry._tokens._tokens
        for _ in range(9):
            clock.now += 28
            assert registry.list_orgs(timeout=5) == ()
            mailbox.create_mailbox("12345678-1234-4234-8234-123456789abc", timeout=5)
            with shared.guard:
                running = list(shared.refreshing.values())
            for flight in running:
                flight.future.exception(timeout=5)
        assert 1 < len(issuer.token_calls) < 9
        clock.now += 90
        for port in (registry.list_orgs, lambda **kw: mailbox.create_mailbox(
                "12345678-1234-4234-8234-123456789abc", **kw)):
            error = fail(lambda: port(timeout=5))
            assert (error.detail, error.step) == ("login-busy", "token")
        assert not intent(home).exists()
        issuer.answers = []
        clock.now += 7200
        assert registry.list_orgs(timeout=5) == ()


def refused_home(issuer: Issuer, root: Path) -> Path:
    home = issuer.home(root)
    issuer.answers = [busy("200")]
    assert_busy("action", fail(CLIENTS["action"](home, issuer)))
    return home


def test_a_new_login_is_not_held_and_binds_its_key(tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(bridge, "load_keys", lambda _issuer, _get: {})
    key = base64.b64encode(b"k" * 32).decode()
    with Issuer() as issuer:
        home = refused_home(issuer, tmp_path)
        issuer.sign_in(home)
        issuer.documents = {
            "challenge": {"challengeId": "c", "challenge": "sign", "expiresAt": 1, "keyId": bridge._key_id(key)},
            "bind": {"binding": "bound", "expiresAt": 2, "keyId": bridge._key_id(key)},
            "lookup": {"binding": "bound", "revocations": "none"},
        }
        issue, _keys = bridge.user_key_binding(
            IdentityCredentialService(), home=home, issuer=issuer.url, client_id="mobe", transport=HttpTransport(),
        )
        assert issue(device_uid="device", public_key=key, subject="subject", sign=lambda text: text) == {
            "binding": "bound", "revocations": "none",
        }
        assert len(issuer.token_calls) == 2
        assert not intent(home).exists()


def test_the_same_login_is_still_held_after_a_rotation(tmp_path: Path, clock: Clock):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        call = CLIENTS["action"](home, issuer)
        assert call() == "done"
        issuer.answers = [busy("200")]
        assert_busy("action", fail(call))
        assert_busy("action", fail(call))
        assert len(issuer.token_calls) == 2
        assert issuer.token_calls[0] != issuer.token_calls[1]


def test_a_refused_new_login_starts_its_own_wait_and_is_kept(tmp_path: Path, clock: Clock):
    random.seed(2504)
    with Issuer() as issuer:
        home = refused_home(issuer, tmp_path)
        issuer.sign_in(home)
        issuer.answers = [busy("7")]
        call = CLIENTS["action"](home, issuer)
        error = fail(call)
        assert_busy("action", error)
        waited = wait_ms(error) / 1000
        assert waited < 200
        assert not intent(home).exists()
        assert_busy("mint", fail(CLIENTS["mint"](home, issuer)))
        assert len(issuer.token_calls) == 2
        clock.now += waited + 1
        assert call() == "done"


def test_homes_refused_together_come_back_apart_and_signed_in(tmp_path: Path, clock: Clock):
    random.seed(2504)
    with Issuer() as issuer:
        homes = [issuer.home(tmp_path, f"h{index}") for index in range(8)]
        calls = [CLIENTS["action"](home, issuer) for home in homes]
        issuer.answers = [busy("7")] * len(homes)
        due = [clock.now + wait_ms(fail(call)) / 1000 for call in calls]
        assert not any(intent(home).exists() for home in homes)
        ordered = sorted(due)
        assert len({round(moment, 2) for moment in due}) == len(homes)
        assert ordered[-1] - ordered[0] > 1
        for moment, call in sorted(zip(due, calls, strict=True), key=lambda pair: pair[0]):
            clock.now = max(clock.now, moment + 0.001)
            assert call() == "done"


def test_nothing_secret_is_in_the_error(tmp_path: Path, clock: Clock):
    with Issuer() as issuer:
        home = issuer.home(tmp_path)
        for name in CLIENTS:
            issuer.answers = [busy("7", "marker-from-the-service")]
            error = fail(CLIENTS[name](home, issuer))
            assert_busy(name, error)
            assert not intent(home).exists()
            for text in (repr(error), str(error), repr(getattr(error, "data", None)), repr(error.__cause__)):
                assert "marker" not in text and "secret" not in text
            clock.now += 3600
