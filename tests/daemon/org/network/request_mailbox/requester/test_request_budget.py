"""``org.request`` derives one time budget per call from the method's declared deadline.

Decision (2026-12-10): a real staging issuer answered each mailbox request in
2.6 to 3.9 s, and the requester handed every mailbox call a hard-coded 5 s that
had to cover discovery, the token POST and the mailbox request together, so
``org.request`` failed nine times out of nine with ``SERVICE_UNAVAILABLE`` and
never delivered a request.  The budget is now derived at runtime from the
method's declared ``call_timeout_seconds``: each external step gets the smaller
of its own cap and what remains of the call, and a step that runs out or is
refused reports its name instead of a bare "could not complete".

The stub issuer answers behind a real TLS socket after a real wait, so the
daemon's own timeout is what cuts a request short, as on staging.
"""

from __future__ import annotations

import json
import operator
import ssl
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.cells.kinds.org.interface import OrgAddressV2, encode_address_v2
from mobe.core.domain.cells.kinds.org.network.request import requester
from mobe.core.domain.cells.kinds.org.network.request.requester import budget
from mobe.core.edge.api.request_catalog.org import ORG_REQUEST_SPEC
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import MEMBERSHIP_REPLY_MARGIN_SECONDS, DaemonRequestError, ipc_errors

from tests.daemon.identity.org_request_mailbox import test_betterauth_wire_and_jwks as wire
from tests.daemon.identity.org_request_mailbox.support import seed_bound_home
from tests.identity.devices.binding.support import issue_leaf, make_ca

PIN = "nodekey:" + "ab" * 32
UID = "00000000-0000-4000-8000-000000000002"
UNAVAILABLE = ipc_errors.SERVICE_UNAVAILABLE
STEPS = ("derive-key", "mailbox-post", "mailbox-read", "open-reply")
DISCOVERY = "/.well-known/openid-configuration"
TOKEN = "/api/auth/token"


class SlowIssuer(wire.BetterAuthV1StubServer):
    """The BetterAuth stub, delaying every answer by ``delay`` seconds.

    ``delays`` holds one path longer than the rest.  A request the daemon gave
    up on is still counted as arrived: ``arrivals`` records it when it reaches
    the server, before the wait.  The wait is
    interruptible, so ``__exit__`` wakes a handler still holding a connection
    the daemon abandoned and the server closes its side.
    """

    delay = 0.0

    def __init__(self) -> None:
        super().__init__()
        self._wake = threading.Event()
        self.arrivals: list[str] = []
        self.delays: dict[str, float] = {}
        outer = self

        class Delayed(self._server.RequestHandlerClass):
            def _handle(self) -> None:
                path = urlsplit(self.path).path
                with outer._lock:
                    outer.arrivals.append(path)
                    wait = max(outer.delay, outer.delays.get(path, 0.0))
                if wait and outer._wake.wait(wait):
                    return
                super()._handle()

        Delayed.do_GET = Delayed.do_POST = Delayed._handle
        self._server.RequestHandlerClass = Delayed

    def arrivals_since(self, mark: int) -> list[str]:
        """Paths that reached the server since ``mark``, answered or abandoned."""

        with self._lock:
            return list(self.arrivals[mark:])

    def __exit__(self, *_exc: object) -> None:
        self._wake.set()
        super().__exit__()


@pytest.fixture
def slow_issuer(monkeypatch, tmp_path):
    """A TLS BetterAuth stub; the test sets ``delay`` before entering the context manager."""

    def build() -> SlowIssuer:
        ca = make_ca()
        tls_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        leaf = issue_leaf(ca, tls_key.public_key(), common_name="localhost", ip_addresses=("127.0.0.1",))
        cert_path, key_path, root = (tmp_path / name for name in ("cert.pem", "key.pem", "ca.pem"))
        cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(tls_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        root.write_bytes(ca.pem)
        monkeypatch.setenv("SSL_CERT_FILE", str(root))
        monkeypatch.delenv("MOBE_OWNER", raising=False)
        monkeypatch.delenv("MOBE_USER_ID", raising=False)
        monkeypatch.setattr(wire, "UID", UID)
        server = SlowIssuer()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        server._server.socket = context.wrap_socket(server._server.socket, server_side=True)
        server.issuer = server.issuer.replace("http://", "https://", 1)
        return server

    return build


def _invoke(app, address: str) -> dict:
    return METHOD_REGISTRY.invoke(app, "org.request", {"address": address})


def _pending(app, address: str) -> None:
    with pytest.raises(DaemonRequestError) as caught:
        _invoke(app, address)
    assert caught.value.code == "REQUEST_PENDING", (caught.value.code, caught.value.data)


def _outcome(app, address: str) -> tuple:
    """``(code, data)`` of one call, or ``("ok", result)`` when it returns."""

    try:
        _invoke(app, address)
    except DaemonRequestError as error:
        return error.code, error.data
    return "ok", None


def _install(server, own_daemon_application, monkeypatch, tmp_path, prepare=None, *, cold=False, **deps):
    """A real daemon composition whose issuer is ``server`` and whose sidecar answers at once.

    Returns the app, the daemon's log rows and a shareable address whose
    mailbox id the stub issued.  Creating that mailbox is the authority side
    of the same daemon and talks to the stub too, so it runs first, at the
    stub's normal speed; ``prepare`` then makes the issuer slow or unwilling
    for the caller's requests alone. With cold=True the setup token expires
    inside the cache skew, so the requester must perform discovery and refresh.
    """

    home = seed_bound_home(tmp_path, server.issuer, owner=wire.OWNER, uid=UID)
    app = own_daemon_application(DaemonApplication(
        state_dir=home / "state", socket_path=home / "daemon.sock", mobe_home=home,
        node_id="node-test", **(deps or daemon_dependencies()),
    ))
    rows: list[tuple] = []
    emit = app._log

    def logging(level, domain, event, **fields):
        rows.append(((level, domain, event), fields))
        emit(level, domain, event, **fields)

    monkeypatch.setattr(app, "_log", logging)
    monkeypatch.setattr(app, "_forwarding_supervisor", SimpleNamespace(
        derive_client_key=lambda *_args, **_kwargs: wire.V1_NODEKEY,
        mailbox_open=lambda **params: {"payload": "private-example", "expiresAtMs": 4102444800000},
        close=lambda: None,
    ))
    link = SimpleNamespace(
        org="group-test",
        tailnet={"authority": {"serverPublic": PIN}, "expiresAtMs": 4102444800000},
        expires_at="2100-01-01T00:00:00Z",
    )
    monkeypatch.setattr(requester, "decode_invite", lambda text: link)
    with monkeypatch.context() as setup:
        if cold:
            setup.setattr(server, "access_token_ttl", 1)
        mailbox_id = app._request_mailbox_ports.mailbox.create_mailbox("group-test").mailbox_id
    address = encode_address_v2(OrgAddressV2("12345678-1234-4234-8234-123456789abc", server.issuer, mailbox_id, PIN))
    if prepare is not None:
        prepare(server)
    return app, rows, address


def _calls(server, start: int = 0) -> list[tuple[str, str, str | None]]:
    """``(method, path, bearer)`` of what the stub received since ``start``; None when unauthenticated."""

    with server._lock:
        received = list(server.received[start:])
    rows = []
    for row in received:
        scheme, _, token = row["headers"].get("authorization", "").partition(" ")
        path = row["path"]
        if path.startswith(f"{wire.V1_BASE}/request/"):
            path = f"{wire.V1_BASE}/request/<id>"
        rows.append((row["method"], path, token if scheme == "Bearer" else None))
    return rows


def _failures(rows: list[tuple]) -> list[dict]:
    return [fields for ((level, domain, event), fields) in rows if event == "org.request.failed"]


def _logged(rows: list[tuple]) -> str:
    return json.dumps([[list(row), fields] for row, fields in rows], default=str)


def test_three_slow_issuer_requests_finish_inside_the_declared_deadline(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    """(a) Discovery, the token POST and the mailbox POST take 3 s each.

    One 5 s budget for all three cut the token POST short, which left a refresh
    intent behind and answered ``IDENTITY_UNBOUND``; the mailbox POST was never
    sent. Under the declared deadline the request is posted and answered
    ``REQUEST_PENDING``.
    """

    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path, cold=True,
                                      prepare=lambda issuer: setattr(issuer, "delay", 3.0))
        mark = len(server.arrivals_since(0))
        started = time.monotonic()
        _pending(app, address)
        elapsed = time.monotonic() - started
        paths = server.arrivals_since(mark)
    assert [path for path in paths if path in (DISCOVERY, TOKEN, f"{wire.V1_BASE}/request")] == [
        DISCOVERY, TOKEN, f"{wire.V1_BASE}/request",
    ], paths
    assert elapsed < budget.DEFAULT_STEP_CAPS_SECONDS["mailbox-post"], elapsed
    assert _failures(rows) == []


def test_the_budget_is_derived_from_the_declared_deadline() -> None:
    assert ORG_REQUEST_SPEC.call_timeout_seconds == 60
    total = budget.call_budget_seconds(ORG_REQUEST_SPEC.call_timeout_seconds)
    assert total == ORG_REQUEST_SPEC.call_timeout_seconds - budget.CALL_MARGIN_SECONDS
    assert total < ORG_REQUEST_SPEC.call_timeout_seconds


def test_no_external_step_receives_more_than_its_cap_or_the_remaining_call() -> None:
    now = [1000.0]
    total = budget.call_budget_seconds(60)
    given = budget.CallBudget(total=total, started=now[0], clock=lambda: now[0])
    assert tuple(budget.DEFAULT_STEP_CAPS_SECONDS) == STEPS
    for step in STEPS:
        assert 0 < budget.step_allowance(step, given) == budget.DEFAULT_STEP_CAPS_SECONDS[step] < total
    now[0] = 1000.0 + total - 1.0
    for step in STEPS:
        assert budget.step_allowance(step, given) == pytest.approx(1.0)


def test_a_step_that_starts_with_nothing_left_is_reported_as_run_out() -> None:
    now = [1000.0]
    total = budget.call_budget_seconds(60)
    given = budget.CallBudget(total=total, started=now[0], clock=lambda: now[0])
    now[0] = 1000.0 + total
    for step in STEPS:
        with pytest.raises(DaemonRequestError) as caught:
            budget.step_allowance(step, given)
        assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": step, "reason": "timeout"})


def test_the_call_margin_covers_every_sidecar_reply_wait_and_the_daemon_answer() -> None:
    """Each sidecar call outlives its timeout by one reply margin; one more is left to answer."""

    assert budget.SIDECAR_STEPS == {"derive-key", "open-reply"}
    assert budget.CALL_MARGIN_SECONDS == (len(budget.SIDECAR_STEPS) + 1) * MEMBERSHIP_REPLY_MARGIN_SECONDS


def test_the_slowest_call_stays_inside_the_declared_deadline() -> None:
    """A call that spends the full cap on every step still answers before the caller's deadline."""
    total = budget.call_budget_seconds(ORG_REQUEST_SPEC.call_timeout_seconds)
    assert sum(budget.DEFAULT_STEP_CAPS_SECONDS.values()) < total


def test_step_caps_are_runtime_data_that_a_profile_can_override() -> None:
    overridden = budget.step_caps({"MOBE_ORG_REQUEST_MAILBOX_POST_SECONDS": "7.5"})
    assert overridden["mailbox-post"] == 7.5
    assert overridden["mailbox-read"] == budget.DEFAULT_STEP_CAPS_SECONDS["mailbox-read"]
    assert budget.step_caps({}) == dict(budget.DEFAULT_STEP_CAPS_SECONDS)


@pytest.mark.parametrize("bad", ["0", "-1", "nan", "inf", "abc"])
def test_an_unusable_step_cap_is_refused_before_any_request_is_sent(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer, bad
) -> None:
    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path)
        mark = len(server.arrivals_since(0))
        monkeypatch.setenv("MOBE_ORG_REQUEST_MAILBOX_POST_SECONDS", bad)
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(app, address)
        assert server.arrivals_since(mark) == []
    assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": "budget", "reason": "invalid"})
    assert _failures(rows) == [{"phase": "budget", "reason": "invalid"}]


def test_a_step_never_outlives_an_overridden_cap(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path, cold=True,
                                      prepare=lambda issuer: setattr(issuer, "delay", 3.0))
        mark = len(server.arrivals_since(0))
        monkeypatch.setenv("MOBE_ORG_REQUEST_MAILBOX_POST_SECONDS", "7.0")
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(app, address)
        paths = server.arrivals_since(mark)
    assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": "mailbox-post", "reason": "timeout"})
    assert paths.count(DISCOVERY) == 1 and paths.count(TOKEN) == 1, paths
    assert f"{wire.V1_BASE}/request" in paths, paths


def test_a_step_without_a_budget_is_given_its_cap_and_no_more(tmp_path) -> None:
    """Without a budget the step still gets its cap, never an unbounded wait."""

    from tests.daemon.org.network.request_mailbox.test_requester import ADDRESS as REQUESTER_ADDRESS
    from tests.daemon.org.network.request_mailbox.test_requester import Mailbox, rig

    seen: list[float] = []

    def post_request(mailbox_id, *, device_public_key, nonce, timeout):
        seen.append(timeout)
        raise TimeoutError()

    mailbox = Mailbox()
    mailbox.post_request = post_request
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox).request(REQUESTER_ADDRESS)
    assert seen == [budget.DEFAULT_STEP_CAPS_SECONDS["mailbox-post"]]
    assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": "mailbox-post", "reason": "timeout"})


def test_a_step_that_outlives_its_allowance_reports_that_step(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    server = slow_issuer()
    with server:
        app, rows, address = _install(
            server, own_daemon_application, monkeypatch, tmp_path, cold=True,
            prepare=lambda issuer: setattr(issuer, "delay", budget.DEFAULT_STEP_CAPS_SECONDS["mailbox-post"] + 4.0))
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(app, address)
    assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": "discovery", "reason": "timeout"})
    [failure] = _failures(rows)
    assert failure == {"phase": "discovery", "reason": "timeout"}
    assert rows[0][0] == ("warn", "org", "org.request.failed")
    text = _logged(rows)
    assert "opaque-mobe-access" not in text and wire.V1_REPLY_CT not in text and "refresh-" not in text


def test_a_refusing_mailbox_reports_the_step_that_was_refused(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    server = slow_issuer()
    with server:
        app, rows, address = _install(
            server, own_daemon_application, monkeypatch, tmp_path,
            prepare=lambda issuer: operator.setitem(issuer.force_once, f"{wire.V1_BASE}/request",
                                                   [(503, {"error": "db_down"}, {})]))
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(app, address)
    assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": "mailbox-post", "reason": "refused"})
    assert _failures(rows) == [{"phase": "mailbox-post", "reason": "refused"}]


def test_every_cause_the_requester_can_answer_is_declared() -> None:
    """Undeclared data on a declared code would collapse to ``DAEMON_ERROR``."""

    binding = METHOD_REGISTRY.get("org.request")
    phases = ["budget", *budget.DEFAULT_STEP_CAPS_SECONDS, "discovery", "token"]
    for phase in phases:
        for reason in ("timeout", "refused"):
            METHOD_REGISTRY._check_declared_error(
                binding, DaemonRequestError(UNAVAILABLE, "x", {"phase": phase, "reason": reason}))
    METHOD_REGISTRY._check_declared_error(
        binding, DaemonRequestError(UNAVAILABLE, "x", {"phase": "budget", "reason": "invalid"}))
    for undeclared in ({"phase": "token"}, {"phase": "token", "reason": "timeout", "issuer": "x"},
                       {"phase": "mailbox", "reason": "timeout"}):
        with pytest.raises(DaemonRequestError) as collapsed:
            METHOD_REGISTRY._check_declared_error(binding, DaemonRequestError(UNAVAILABLE, "x", undeclared))
        assert collapsed.value.code == ipc_errors.DAEMON_ERROR, undeclared


def test_a_bare_unavailable_from_another_path_is_still_declared(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    """The admission refuses an isolated daemon without data; that answer stays as it was."""

    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path)
        monkeypatch.setattr(app, "network_isolated", True, raising=False)
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(app, address)
    assert (caught.value.code, caught.value.data) == (UNAVAILABLE, None)
    assert _failures(rows) == []


def test_a_slow_sidecar_step_is_reported_as_its_own_step(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError

    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path)

        def derive(server_public, *, timeout):
            raise ForwardingSidecarError("Sidecar derive-client-key timed out.", code="SIDECAR_TIMEOUT")

        monkeypatch.setattr(app._forwarding_supervisor, "derive_client_key", derive, raising=False)
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(app, address)
    assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": "derive-key", "reason": "timeout"})
    assert _failures(rows) == [{"phase": "derive-key", "reason": "timeout"}]


def test_a_second_call_of_the_same_login_reuses_its_access_token(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    """Mailbox creation, posting and polling share one token for the same login."""

    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path)
        before = len(server.arrivals_since(0))
        _pending(app, address)
        first = _calls(server, before)
        clock = [time.time()]
        monkeypatch.setattr(requester.time, "time", lambda: clock[0])
        clock[0] += 16.0
        _pending(app, address)
        second = _calls(server, before + len(first))
        refreshes = server.refresh_counter
    token = wire.OPAQUE_ACCESS_PREFIX + "1"
    read = ("GET", f"{wire.V1_BASE}/request/<id>", token)
    assert first == [("POST", f"{wire.V1_BASE}/request", token), read]
    assert second == [read]
    assert refreshes == 1
    assert _failures(rows) == []


def test_caller_timeout_during_token_exchange_preserves_the_login(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    """The caller leaves at its deadline. A different operation can use the finished exchange."""

    def stall_token(issuer):
        issuer.delays[TOKEN] = budget.DEFAULT_STEP_CAPS_SECONDS["mailbox-post"] + 4.0

    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path, cold=True, prepare=stall_token)
        mark = len(server.arrivals_since(0))
        with pytest.raises(DaemonRequestError) as caught:
            _invoke(app, address)
        assert (caught.value.code, caught.value.data) == (UNAVAILABLE, {"phase": "token", "reason": "timeout"})
        assert _failures(rows) == [{"phase": "token", "reason": "timeout"}]
        assert server.arrivals_since(mark) == [DISCOVERY, TOKEN]
        app._request_mailbox_ports.mailbox.create_mailbox("group-other")
        assert server.arrivals_since(mark) == [DISCOVERY, TOKEN, f"{wire.V1_BASE}/mailbox"]
        assert server.refresh_counter == 2
        assert not (app.mobe_home / "secrets" / "refresh-intent.json").exists()


def test_a_refused_token_asks_for_a_new_login_and_is_not_a_failed_step(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    """An OAuth refusal ends the login; the caller must sign in again, not wait."""

    server = slow_issuer()
    with server:
        app, rows, address = _install(
            server, own_daemon_application, monkeypatch, tmp_path, cold=True,
            prepare=lambda issuer: operator.setitem(issuer.force_once, TOKEN, [(400, {"error": "invalid_grant"}, {})]))
        mark = len(server.arrivals_since(0))
        with pytest.raises(DaemonRequestError) as refused:
            _invoke(app, address)
        paths = server.arrivals_since(mark)
    assert refused.value.code == "IDENTITY_UNBOUND", (refused.value.code, refused.value.data)
    assert f"{wire.V1_BASE}/request" not in paths, paths
    assert _failures(rows) == []


def test_a_new_login_does_not_reuse_the_access_token_of_the_previous_one(
    tmp_path, own_daemon_application, monkeypatch, slow_issuer
) -> None:
    """The mailbox is kept per login: a new generation refreshes its own token."""

    server = slow_issuer()
    with server:
        app, rows, address = _install(server, own_daemon_application, monkeypatch, tmp_path)
        before = len(server.arrivals_since(0))
        _pending(app, address)
        first = _calls(server, before)
        clock = [time.time()]
        monkeypatch.setattr(requester.time, "time", lambda: clock[0])
        clock[0] += 16.0
        seed_bound_home(tmp_path, server.issuer, owner=wire.OWNER, uid=UID, generation=2,
                        refresh_token=server.active_refresh)
        outcome = _outcome(app, address)
        second = _calls(server, before + len(first))
        refreshes = server.refresh_counter
    old, new = wire.OPAQUE_ACCESS_PREFIX + "1", wire.OPAQUE_ACCESS_PREFIX + "2"
    read = f"{wire.V1_BASE}/request/<id>"
    assert outcome[0] == "REQUEST_PENDING", outcome
    assert first == [("POST", f"{wire.V1_BASE}/request", old), ("GET", read, old)]
    assert second == [("GET", DISCOVERY, None), ("POST", TOKEN, None), ("GET", read, new)]
    assert refreshes == 2
    assert _failures(rows) == []
