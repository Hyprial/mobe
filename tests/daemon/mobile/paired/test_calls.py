"""One call of a negotiated phone: whose operation it is, what it may name, what it learns."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any

import pytest

from mobe.core.edge.api.ipc.page import paired
from mobe.core.edge.api.request_catalog.mobile import CAPABILITY_METHOD_METADATA, serve_stream_request
from mobe.kernel import (
    DaemonRequestError, PageMethod, canonical_user_uri, current_request_cancellation, daemon_request_declarations,
    ipc_errors,
)

from ..stream.test_mobile_stream import _BufferStream, _decode_first_frame_and_tail, _FakeSubscription, _open_event
from ..support import CLIENT_PUBLIC_B, TEST_OWNER
from .support import KEY, Phone, PhoneApp, Window, example
from .support import app as app

METHODS = PageMethod.from_catalog(
    [{**entry, "state": "available", "callable": True, "reason": None} for entry in daemon_request_declarations()]
)[0]
EXECUTES = sorted(method.name for method in METHODS.values() if method.confirmation == "execute")
WRITE, READ = "conversations.members.remove", "conversations.get"


def _params(name: str) -> dict[str, Any]:
    fields = METHODS[name].params_schema["properties"]
    selector = METHODS[name].binding["identity"].get("param")
    return {key: value for key, value in example(name, "params").items() if key in fields and key != selector}


@pytest.mark.parametrize("name", EXECUTES)
def test_a_preview_is_confirmed_only_by_the_phone_that_asked(app: PhoneApp, name: str) -> None:
    preview = METHODS[name].preview_of or f"{name}.preview"
    app.answers = {preview: example(preview, "result"), name: example(name, "result")}
    phone, other, window = Phone(app), Phone(app, CLIENT_PUBLIC_B), Window(app, "a")
    with phone.connection() as first:
        answer = first.call(preview, example(preview, "params"))
        assert answer["ok"], answer
    params = {**example(name, "params"), "operationId": answer["result"]["operationId"]}
    app.calls.clear()
    with other.connection() as stranger:
        refused = stranger.call(name, params)
        assert (refused["code"], refused["dispatch"]) == ("INVALID_ARGUMENT", "not-dispatched")
    with pytest.raises(DaemonRequestError):
        window.call(name, params)
    assert app.calls == []
    with phone.connection() as again:
        assert again.call(name, params)["ok"]
    assert [call[0] for call in app.calls] == [name]
    assert app.calls[0][2] == {"_trusted_message_origin": "ipc"}


def test_only_the_phone_that_started_a_relogin_can_see_or_cancel_it(app: PhoneApp) -> None:
    app.answers = {
        "auth.relogin": example("auth.relogin", "result"),
        "auth.operation.get": example("auth.operation.get", "result"),
        "auth.operation.cancel": example("auth.operation.cancel", "result"),
    }
    phone, other, window = Phone(app), Phone(app, CLIENT_PUBLIC_B), Window(app, "a")
    with phone.connection() as first:
        started = first.call("auth.relogin", _params("auth.relogin"))
        assert started["ok"], started
    params = {"operationId": started["result"]["operationId"]}
    operation = {**params, "kind": "login", "state": started["result"]["state"], "receiptId": None}
    app.answers["onboarding.status"] = {**example("onboarding.status", "result"), "operations": [operation]}

    with other.connection() as stranger:
        for method in ("auth.operation.get", "auth.operation.cancel"):
            refused = stranger.call(method, params)
            assert (refused.get("code"), refused["dispatch"]) == ("AUTH_OPERATION_NOT_FOUND", "not-dispatched")
            with pytest.raises(DaemonRequestError) as error:
                window.call(method, params)
            assert error.value.code == "AUTH_OPERATION_NOT_FOUND"
        assert [call[0] for call in app.calls] == ["auth.relogin"]
        status = stranger.call("onboarding.status", {})
        assert status["ok"], status
        assert status["result"]["operations"] == []

    with phone.connection() as again:
        status = again.call("onboarding.status", {})
        assert status["ok"], status
        assert status["result"]["operations"] == [operation]
        receipt = again.call("auth.operation.get", params)
        assert receipt["ok"], receipt
        assert receipt["result"]["operation"]["operationId"] == params["operationId"]
        cancelled = again.call("auth.operation.cancel", params)
        assert cancelled["ok"], cancelled
        assert cancelled["result"]["cancelled"] is True
    assert [(method, bound) for method, bound, _origin in app.calls[-2:]] == [
        ("auth.operation.get", params), ("auth.operation.cancel", params),
    ]


def test_a_window_named_like_the_pairing_does_not_get_its_operations(app: PhoneApp) -> None:
    app.answers = {"agent.reset.preview": example("agent.reset.preview", "result")}
    with Phone(app).connection() as phone:
        operation = phone.call("agent.reset.preview", example("agent.reset.preview", "params"))["result"]["operationId"]
        assert app._page_table().owns(phone.session.page, operation)
        assert not app._page_table().owns(Window(app, phone.session.binding_id).session, operation)


def test_connections_of_a_phone_take_no_window_and_end_with_themselves(app: PhoneApp) -> None:
    phone, table = Phone(app), app._page_table()
    with phone.connection() as first, phone.connection() as second:
        assert first.session.page is not second.session.page
        assert not first.session.page.ended.is_set()
        assert len(table) == 0
        with pytest.raises(DaemonRequestError), table.call(first.session.page.id):
            pass
    assert first.session.page.ended.is_set() and second.session.page.ended.is_set()


def test_a_revoked_phone_is_refused_at_once_and_another_phone_goes_on(app: PhoneApp) -> None:
    app.answers = {WRITE: example(WRITE, "result")}
    phone, other = Phone(app), Phone(app, CLIENT_PUBLIC_B)
    with phone.connection() as revoked, other.connection() as kept:
        app.mobile_access_store().revoke(owner_uid=app.trusted_owner_uid(), client_public=phone.public)
        answer = revoked.call(WRITE, _params(WRITE))
        assert (answer["code"], answer["dispatch"], answer["data"]) == (
            "CALLER_NOT_AUTHORIZED", "not-dispatched", {"reason": "binding-revoked"})
        assert app.calls == []
        assert kept.call(WRITE, _params(WRITE))["ok"]


def test_the_phone_never_names_its_user(app: PhoneApp) -> None:
    with Phone(app).connection() as phone:
        selectors = [
            m for m in app._page_catalog().values()
            if m.ready and m.mode == "unary" and m.binding["identity"]["mode"] != "none"
        ]
        assert selectors
        for method in selectors:
            for claimed in (canonical_user_uri(TEST_OWNER), "user:other"):
                field = method.binding["identity"]["param"]
                answer = phone.call(method.name, {field: claimed})
                assert answer["dispatch"] == "not-dispatched", method.name
                assert answer["code"] in {"INVALID_ARGUMENT", "CALLER_NOT_AUTHORIZED"}, method.name
    assert app.calls == []


def test_the_daemon_fills_in_the_user(app: PhoneApp) -> None:
    app.answers = {WRITE: example(WRITE, "result")}
    with Phone(app).connection() as phone:
        assert phone.call(WRITE, _params(WRITE))["ok"]
    assert app.calls[0][1][METHODS[WRITE].binding["identity"]["param"]] == canonical_user_uri(TEST_OWNER)


@pytest.mark.parametrize("name", ["targets", "message.query"])
def test_the_narrower_rules_of_older_phones_are_gone(app: PhoneApp, name: str) -> None:
    app.answers = {name: example(name, "result")}
    with Phone(app).connection() as phone:
        assert phone.call(name, _params(name))["ok"]


def test_a_write_names_its_revision_and_its_key(app: PhoneApp) -> None:
    app.answers = {WRITE: example(WRITE, "result"), "agent.reset": example("agent.reset", "result")}
    with Phone(app).connection() as phone:
        good = phone.frame(WRITE, _params(WRITE))
        without = {key: value for key, value in good["params"].items() if key != "idempotencyKey"}
        for changes, field in [
            ({"revision": None}, "revision"), ({"operationKey": "short"}, "operationKey"),
            ({"operationKey": "2" * 24}, "operationKey"), ({"params": without}, "operationKey"),
        ]:
            answer = phone.send({**good, **changes})[0]
            assert (answer["code"], answer["data"]) == ("INVALID_ARGUMENT", {"field": field}), changes
        stale = phone.send({**good, "revision": "sha256:stale"})[0]
        assert stale["code"] == "VERSION_MISMATCH" and stale["data"]["expected"] == good["revision"]
        keyed = phone.call("agent.reset", {**example("agent.reset", "params"), "idempotencyKey": KEY})
        assert keyed["code"] == "INVALID_ARGUMENT"
        assert app.calls == []
        assert phone.send(good)[0]["ok"]


def test_a_read_may_name_its_revision_and_has_no_key(app: PhoneApp) -> None:
    app.answers = {READ: example(READ, "result")}
    with Phone(app).connection() as phone:
        revision = phone.methods[READ]["revision"]
        assert phone.call(READ, _params(READ))["ok"]
        assert phone.call(READ, _params(READ), revision=revision)["ok"]
        assert phone.call(READ, _params(READ), revision="sha256:stale")["code"] == "VERSION_MISMATCH"
        assert phone.call(READ, _params(READ), operationKey=KEY)["data"] == {"field": "operationKey"}


@pytest.mark.parametrize(("name", "outcome", "code", "dispatch"), [
    (WRITE, DaemonRequestError(ipc_errors.CONVERSATION_NOT_FOUND, "x"), "CONVERSATION_NOT_FOUND", "dispatched"),
    (WRITE, DaemonRequestError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, "x"), "SUBMIT_OUTCOME_UNKNOWN", "unknown"),
    ("agent.reset", DaemonRequestError(ipc_errors.DAEMON_ERROR, "x"), "DAEMON_ERROR", "unknown"),
    ("agent.reset.preview", DaemonRequestError(ipc_errors.DAEMON_ERROR, "x"), "DAEMON_ERROR", "dispatched"),
    (WRITE, DaemonRequestError("PRIVATE", "secret"), "DAEMON_ERROR", "unknown"),
    (WRITE, RuntimeError("secret"), "DAEMON_ERROR", "unknown"),
    (WRITE, NameError("secret"), "DAEMON_ERROR", "unknown"),
    (WRITE, {"unexpected": True}, "INVALID_RESPONSE", "unknown"),
    (WRITE, ipc_errors.DaemonRestoringError("x"), "DAEMON_RESTORING", "not-dispatched"),
    (WRITE, ipc_errors.IpcTimeoutError("x"), "IPC_TIMEOUT", "unknown"),
    (WRITE, TimeoutError("x"), "IPC_TIMEOUT", "unknown"),
])
def test_the_answer_says_what_is_known(app: PhoneApp, name: str, outcome: Any, code: str, dispatch: str) -> None:
    app.answers = {"agent.reset.preview": example("agent.reset.preview", "result"), name: outcome}
    with Phone(app).connection() as phone:
        params = _params(name)
        if name == "agent.reset":
            preview = phone.call("agent.reset.preview", example("agent.reset.preview", "params"))
            params = {**params, "operationId": preview["result"]["operationId"]}
        answer, close = phone.send(phone.frame(name, params))
    assert (answer["code"], answer["dispatch"], close) == (code, dispatch, dispatch == "unknown")
    assert "secret" not in str(answer)


def test_an_operation_of_another_window_leaves_a_started_write_unknown(app: PhoneApp) -> None:
    app.answers = {"auth.login.begin": example("auth.login.begin", "result")}
    Window(app, "a").call("auth.login.begin", example("auth.login.begin", "params"))
    with Phone(app).connection() as phone:
        answer = phone.call("auth.login.begin", example("auth.login.begin", "params"))
    assert len(app.calls) == 2
    assert (answer["ok"], answer["dispatch"]) == (False, "unknown")


def test_a_call_that_takes_too_long_goes_on_and_is_unknown(app: PhoneApp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paired, "UNDECLARED_CALL_SECONDS", 0.2)
    app.answers = {WRITE: example(WRITE, "result")}
    app.gate.clear()
    try:
        with Phone(app).connection() as phone:
            answer, close = phone.send(phone.frame(WRITE, _params(WRITE)))
        assert (answer["code"], answer["dispatch"], close) == ("IPC_TIMEOUT", "unknown", True)
        assert [call[0] for call in app.calls] == [WRITE]
    finally:
        app.gate.set()


def test_the_declared_time_is_used() -> None:
    declared = [method for method in METHODS.values() if method.timeout_seconds is not None]
    assert declared
    for method in declared:
        assert method.deadline(paired.UNDECLARED_CALL_SECONDS) == method.timeout_seconds


def test_waiting_ends_when_the_phone_leaves(app: PhoneApp) -> None:
    app.answers = {WRITE: example(WRITE, "result")}
    app.gate.clear()
    try:
        with Phone(app).connection() as phone, pytest.raises(OSError):
            phone.send(phone.frame(WRITE, _params(WRITE)), peer_gone=lambda: bool(app.calls))
    finally:
        app.gate.set()


@pytest.mark.parametrize("ending", ["expired", "gone", "answered"])
@pytest.mark.parametrize(("name", "cancellable"), [("user.provider.login.status", True), (WRITE, False)])
def test_only_a_cancellable_call_is_told_that_nobody_waits(
    app: PhoneApp, monkeypatch: pytest.MonkeyPatch, name: str, cancellable: bool, ending: str,
) -> None:
    given: list[Any] = []
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def handler(_method: str, _params: dict[str, Any], **_origin: Any) -> Any:
        given.append(current_request_cancellation())
        entered.set()
        assert release.wait(10)
        finished.set()
        return example(name, "result")

    monkeypatch.setattr(app, "_timed_handle", handler)
    if ending == "answered":
        release.set()
    try:
        with Phone(app).connection() as phone:
            frame = phone.frame(name, _params(name))
            if ending == "gone":
                with pytest.raises(OSError):
                    phone.send(frame, peer_gone=entered.is_set)
            else:
                if ending == "expired":
                    monkeypatch.setattr(PageMethod, "deadline", lambda _method, _default: 0.3)
                answer = phone.send(frame)[0]
                assert answer.get("code") == ("IPC_TIMEOUT" if ending == "expired" else None), answer
        assert entered.wait(5)
        assert (given[0] is not None) is cancellable
        if cancellable:
            assert given[0].cancelled is (ending != "answered")
        assert finished.is_set() is (ending == "answered")
    finally:
        release.set()
    assert finished.wait(5)


def _open_stream(app: PhoneApp, connection: Any, **changes: Any) -> tuple[dict[str, Any], bytes]:
    stream = _BufferStream()
    frame = {**connection.frame("daemon.subscribe", {"agents": True, "groups": True}), "type": "stream-request", **changes}
    serve_stream_request(app, connection.session, frame, stream=stream)
    return _decode_first_frame_and_tail(bytes(stream.written))


def test_live_updates_follow_the_same_table(app: PhoneApp) -> None:
    opened: list[tuple[dict[str, Any], bool]] = []

    @contextmanager
    def updates(params: dict[str, Any], *, authorize: Any, agent_list: bool = False) -> Any:
        opened.append((params, agent_list))
        yield _FakeSubscription([{"result": _open_event()}])

    app.open_subscription = updates
    phone = Phone(app)
    with phone.connection() as live:
        revision = live.methods["daemon.subscribe"]["revision"]
        assert _open_stream(app, live, revision=revision)[0]["ok"]
        assert opened == [({"agents": True, "groups": True, "from": canonical_user_uri(TEST_OWNER)}, True)]
        for changes, code in [
            ({"revision": "sha256:stale"}, "VERSION_MISMATCH"), ({"params": {"from": "user:other"}}, "INVALID_ARGUMENT"),
            ({"params": []}, "INVALID_ARGUMENT"), ({"method": READ}, "INVALID_ARGUMENT"),
            ({"method": "ping"}, "METHOD_NOT_FOUND"),
        ]:
            assert _open_stream(app, live, **changes)[0]["code"] == code, changes
        assert live.call("daemon.subscribe", {})["code"] == "INVALID_ARGUMENT"
    with phone.connection(CAPABILITY_METHOD_METADATA) as unary:
        assert _open_stream(app, unary)[0]["code"] == "METHOD_NOT_FOUND"
        assert unary.call("daemon.subscribe", {})["code"] == "METHOD_NOT_FOUND"
    assert len(opened) == 1


def test_live_updates_end_for_a_revoked_phone_and_not_when_another_phone_changes(app: PhoneApp) -> None:
    subscription = _FakeSubscription([{"result": _open_event()}], wait_for_cancel=threading.Event())

    @contextmanager
    def updates(_params: dict[str, Any], **_transport: Any) -> Any:
        yield subscription

    app.open_subscription = updates
    phone = Phone(app)
    with phone.connection() as live:
        worker = threading.Thread(target=_open_stream, args=(app, live), daemon=True)
        worker.start()
        assert subscription.waiting_for_cancel.wait(5)
        Phone(app, CLIENT_PUBLIC_B)
        worker.join(0.3)
        assert worker.is_alive()
        app.mobile_access_store().revoke(owner_uid=app.trusted_owner_uid(), client_public=phone.public)
        worker.join(5)
        assert not worker.is_alive() and subscription.cancel_observed


@pytest.mark.parametrize("request_params", [
    {"name": "foo", "mode": "interactive", "harness": "external"},
    {"name": "foo", "mode": "interactive", "harness": "external",
     "connector": {"resume": True, "version": "a" * 32}},
    {"name": "foo", "mode": "interactive", "harness": "pi", "model": "pool/model",
     "connector": {"replace": True, "version": "a" * 32, "bindingRevision": 1, "operation": "switch"}},
])
def test_connector_control_requires_direct_local_ipc(app: PhoneApp, request_params: dict[str, Any]) -> None:
    with Phone(app).connection() as phone:
        assert not any(name.startswith("agent.connector.") for name in phone.methods)
        refused = phone.call("agent.start", request_params)
        assert (refused.get("code"), refused["dispatch"]) == ("INVALID_ARGUMENT", "not-dispatched"), refused
    with pytest.raises(DaemonRequestError) as caught:
        Window(app, "a").call("agent.start", request_params)
    assert caught.value.code == "INVALID_ARGUMENT"
    assert app.calls == []


def test_paired_native_start_still_dispatches(app: PhoneApp) -> None:
    params = {**example("agent.start", "params"), "harness": "pi"}
    app.answers = {"agent.start": example("agent.start", "result")}
    with Phone(app).connection() as phone:
        result = phone.call("agent.start", params)
        assert result["ok"], result
    assert app.calls == [("agent.start", params, {"_trusted_message_origin": "ipc"})]
