"""What one call of a page window may do, over the real declared methods."""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.edge.api.ipc.page import PageSessions, run_page_call
from mobe.kernel import (
    DaemonRequestError,
    PageMethod,
    canonical_user_uri,
    daemon_request_declarations,
    daemon_request_examples,
)

OWNER = "owner@example.test"
METHODS = PageMethod.from_catalog(
    [{**entry, "state": "available", "callable": True, "reason": None} for entry in daemon_request_declarations()]
)[0]


class Window:
    def __init__(self, table: PageSessions, name: str, answers: dict[str, Any]) -> None:
        self.table, self.name, self.answers = table, name, answers
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.open()

    def open(self) -> None:
        self.session = self.table.open(
            {"compat": 1, "appVersion": "1", "window": self.name}, daemon_version="1")

    def handle(self, name: str, params: dict[str, Any]) -> Any:
        self.sent.append((name, params))
        answer = self.answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def call(self, name: str, params: dict[str, Any], *, owner: str | None = OWNER, methods=METHODS) -> Any:
        return run_page_call(name, params, session=self.session, sessions=self.table, methods=methods,
                             owner=owner, actor=None, phase="serving", epoch="e1", handle=self.handle)

    def refused(self, name: str, params: dict[str, Any], **kwargs: Any) -> str:
        with pytest.raises(DaemonRequestError) as caught:
            self.call(name, params, **kwargs)
        return str(caught.value.code)


def _example(name: str, part: str) -> dict[str, Any]:
    return next(row[part] for row in daemon_request_examples()[name] if isinstance(row.get(part), dict))


def test_only_page_methods_are_reachable() -> None:
    window = Window(PageSessions(), "a", {})
    exposed = {entry["name"] for entry in daemon_request_declarations() if entry["httpExposed"]}
    hidden = sorted({entry["name"] for entry in daemon_request_declarations()} - exposed)
    assert hidden
    for name in [*hidden, "shutdown", "no.such.method", "daemon.subscribe"]:
        assert window.refused(name, {}) == "METHOD_NOT_FOUND"
    assert window.sent == []


def test_the_user_is_never_named_by_the_page() -> None:
    window = Window(PageSessions(), "a", {})
    selectors = [m for m in METHODS.values() if m.mode == "unary" and m.binding["identity"]["mode"] != "none"]
    assert selectors
    for method in selectors:
        field = method.binding["identity"]["param"]
        for claimed in (canonical_user_uri(OWNER), "user:other"):
            assert window.refused(method.name, {field: claimed}) in {"INVALID_ARGUMENT", "CALLER_NOT_AUTHORIZED"}
        assert window.refused(method.name, {}, owner=None) == "SENDER_NOT_AUTHENTICATED"
    assert window.sent == []


@pytest.mark.parametrize("name", sorted(m.name for m in METHODS.values() if m.confirmation == "execute"))
def test_a_preview_is_confirmed_only_in_the_window_that_asked_for_it(name: str) -> None:
    table = PageSessions()
    preview = METHODS[name].preview_of or f"{name}.preview"
    answers = {preview: _example(preview, "result"), name: _example(name, "result")}
    first, other = Window(table, "a", answers), Window(table, "b", answers)
    operation = first.call(preview, _example(preview, "params"))["operationId"]
    params = {**_example(name, "params"), "operationId": operation}
    assert other.refused(name, params) == "INVALID_ARGUMENT"
    assert other.sent == []
    first.open()
    first.call(name, params)
    assert first.sent[-1][0] == name


def test_a_sign_in_is_read_only_by_the_window_that_started_it() -> None:
    table = PageSessions()
    answers = {"auth.login.begin": _example("auth.login.begin", "result"),
               "auth.operation.get": _example("auth.operation.get", "result")}
    first, other = Window(table, "a", answers), Window(table, "b", answers)
    operation = first.call("auth.login.begin", _example("auth.login.begin", "params"), owner=None)["operationId"]
    assert other.refused("auth.operation.get", {"operationId": operation}, owner=None) == "AUTH_OPERATION_NOT_FOUND"
    table.end_all()
    first.open()
    assert first.call("auth.operation.get", {"operationId": operation})


def test_an_undeclared_error_and_an_undeclared_result_stay_inside() -> None:
    window = Window(PageSessions(), "a", {"onboarding.status": DaemonRequestError("PRIVATE", "secret path", {"x": 1})})
    with pytest.raises(DaemonRequestError) as caught:
        window.call("onboarding.status", {})
    assert (caught.value.code, caught.value.data) == ("DAEMON_ERROR", None) and "secret" not in str(caught.value)
    window.answers["onboarding.status"] = {"unexpected": True}
    assert window.refused("onboarding.status", {}) == "DAEMON_ERROR"


def test_messages_do_not_push_out_a_sign_in_or_a_preview() -> None:
    answers = {"auth.login.begin": _example("auth.login.begin", "result"),
               "auth.operation.get": _example("auth.operation.get", "result"),
               "agent.reset.preview": _example("agent.reset.preview", "result"),
               "message.send": _example("message.send", "result")}
    window = Window(PageSessions(), "a", answers)
    login = window.call("auth.login.begin", _example("auth.login.begin", "params"), owner=None)["operationId"]
    preview = window.call("agent.reset.preview", _example("agent.reset.preview", "params"))["operationId"]
    message = _example("message.send", "params")
    message.pop("from", None)
    for number in range(200):
        answers["message.send"] = {**answers["message.send"], "operationId": f"message-{number}"}
        window.call("message.send", message)
    assert window.table.owns(window.session, login) and window.table.owns(window.session, preview)


def test_many_previews_do_not_push_out_a_sign_in() -> None:
    answers = {"auth.login.begin": _example("auth.login.begin", "result")}
    window = Window(PageSessions(), "a", answers)
    login = window.call("auth.login.begin", _example("auth.login.begin", "params"), owner=None)["operationId"]
    for number in range(200):
        answers["agent.reset.preview"] = {**_example("agent.reset.preview", "result"), "operationId": f"preview-{number}"}
        window.call("agent.reset.preview", _example("agent.reset.preview", "params"))
    assert window.table.owns(window.session, login)
    assert window.table.owns(window.session, "preview-199") and not window.table.owns(window.session, "preview-0")


@pytest.mark.parametrize("name", ["auth.operation.get", "auth.operation.cancel"])
def test_a_sign_in_nobody_remembers_is_unknown_and_not_refused(name: str) -> None:
    window = Window(PageSessions(), "a", {})
    assert window.refused(name, {"operationId": "from-before-the-restart"}) == "PAGE_OPERATION_UNKNOWN"
    assert window.sent == []


def test_a_preview_nobody_remembers_is_refused() -> None:
    window = Window(PageSessions(), "a", {})
    params = {**_example("agent.reset", "params"), "operationId": "from-before-the-restart"}
    assert window.refused("agent.reset", params) == "INVALID_ARGUMENT"
    assert window.sent == []
