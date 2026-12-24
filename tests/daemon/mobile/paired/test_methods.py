"""What a negotiated phone is told it may call: the page's own table, nothing else."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.ipc.page import PairedPageMixin
from mobe.core.edge.api.request_catalog.mobile import (
    CAPABILITY_METHOD_METADATA, CAPABILITY_SERVER_STREAM, LEGACY_MOBILE_WHITELIST, compute_catalog_digest,
)
from mobe.core.edge.api.request_catalog.mobile.paired import (
    MAX_CANONICAL_INTEGER, published_entry, published_schema,
)
from mobe.kernel import PageMethod, daemon_request_declarations

from .support import Phone, PhoneApp
from .support import app as app


def _plain(value: Any) -> Any:
    if hasattr(value, "items"):
        return {key: _plain(item) for key, item in value.items()}
    return [_plain(item) for item in value] if isinstance(value, (list, tuple)) else value


def _differences(ours: Any, page: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    if isinstance(ours, dict) and isinstance(page, dict):
        for key in ours.keys() | page.keys():
            if key in ours and key in page:
                yield from _differences(ours[key], page[key], (*path, key))
            else:
                yield (*path, key), page.get(key, "missing on the page")
    elif ours != page:
        yield path, page


def _unreadable(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every number the phone's canonical JSON refuses, wherever it stands."""

    if isinstance(value, dict):
        for key, item in value.items():
            yield from _unreadable(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _unreadable(item, (*path, str(index)))
    elif isinstance(value, float) or (type(value) is int and abs(value) > MAX_CANONICAL_INTEGER):
        yield path, value


def test_the_real_daemon_offers_the_page_entry() -> None:
    assert issubclass(DaemonApplication, PairedPageMixin)


def test_methods_and_rules_are_those_of_the_page(app: PhoneApp) -> None:
    page = app._page_catalog()
    reply = Phone(app).hello()[1]
    assert reply["capabilities"] == [CAPABILITY_SERVER_STREAM, CAPABILITY_METHOD_METADATA]
    assert [entry["name"] for entry in reply["methods"]] == sorted(page)
    assert len(page) > len(LEGACY_MOBILE_WHITELIST)
    for entry in reply["methods"]:
        method = page[entry["name"]]
        for ours, theirs in ((entry["paramsSchema"], method.params_schema), (entry["resultSchema"], method.result_schema)):
            for path, value in _differences(ours, _plain(theirs)):
                assert path[-1] in {"minimum", "maximum"} and abs(value) > MAX_CANONICAL_INTEGER, (method.name, path)
        assert entry["callable"] == method.ready, method.name
        assert entry["mutates"] == method.mutates and entry.get("mode", "unary") == method.mode
        assert entry["confirmation"] == method.confirmation
        assert entry.get("preview") == (None if method.preview is None else _plain(method.preview))
        assert entry.get("previewOf") == method.preview_of
        assert entry["timeoutSeconds"] == (method.timeout_seconds or 90)
    assert reply["catalogDigest"] == compute_catalog_digest(reply["methods"])
    assert reply["verifiedWrites"] == sorted(m.name for m in page.values() if m.mutates and m.ready)


def test_no_declared_method_sends_the_phone_a_number_it_cannot_read() -> None:
    """One such number makes the phone refuse the whole hello, so every method is checked."""

    methods = PageMethod.from_catalog(
        [{**entry, "state": "available", "callable": True, "reason": None} for entry in daemon_request_declarations()]
    )[0]
    assert methods
    found = {
        name: list(_unreadable(published_entry(method, ready=True))) for name, method in sorted(methods.items())
    }
    assert {name: numbers for name, numbers in found.items() if numbers} == {}


@pytest.mark.parametrize("schema", [
    {"enum": [2**53]}, {"const": -(2**53)}, {"default": 0.5}, {"multipleOf": 0.01}, {"maximum": 1.5},
    {"anyOf": [{"properties": {"a": {"examples": [2**63]}}}]},
])
def test_the_check_sees_a_number_in_any_place(schema: dict[str, Any]) -> None:
    assert list(_unreadable(published_schema(schema)))


def test_only_a_bound_beyond_the_limit_is_left_out() -> None:
    schema = {"properties": {"maximum": {"type": "integer", "maximum": 2**63 - 1, "minimum": 0}}, "maxLength": 3}
    assert published_schema(schema) == {
        "properties": {"maximum": {"type": "integer", "minimum": 0}}, "maxLength": 3}


def test_each_capability_is_decided_alone(app: PhoneApp) -> None:
    phone = Phone(app)
    metadata = phone.hello(CAPABILITY_METHOD_METADATA)[1]
    assert metadata["capabilities"] == [CAPABILITY_METHOD_METADATA]
    assert {entry["name"] for entry in metadata["methods"]} == {
        method.name for method in app._page_catalog().values() if method.mode == "unary"}
    assert phone.hello(CAPABILITY_SERVER_STREAM)[1]["capabilities"] == [CAPABILITY_SERVER_STREAM]
    assert "capabilities" not in phone.hello("unknown-future")[1]


def test_the_phones_session_and_its_subscription_see_one_catalog(app: PhoneApp) -> None:
    """The phone refuses a subscription whose digest is not the one of its session."""

    phone = Phone(app)
    subscription = (CAPABILITY_SERVER_STREAM, CAPABILITY_METHOD_METADATA)
    session = phone.hello(*subscription, "owner-name")[1]
    assert phone.hello(*subscription)[1]["catalogDigest"] == session["catalogDigest"]
    assert phone.hello(CAPABILITY_SERVER_STREAM)[1]["catalogDigest"] != session["catalogDigest"]


def test_a_method_added_to_the_page_needs_no_entry_for_the_phone(app: PhoneApp, monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    page = app._page_catalog()
    added = replace(next(m for m in page.values() if m.mutates and m.ready), name="sample.added")
    monkeypatch.setattr(app, "_page_catalog", lambda: {**page, added.name: added})
    reply = Phone(app).hello()[1]
    assert added.name in {entry["name"] for entry in reply["methods"]}
    assert added.name in reply["verifiedWrites"]


def test_a_method_that_is_not_ready_is_no_verified_write(app: PhoneApp) -> None:
    app.has_onboarding_host = False
    reply = Phone(app).hello()[1]
    waiting = {entry["name"] for entry in reply["methods"] if not entry["callable"]}
    assert waiting and waiting.isdisjoint(reply["verifiedWrites"])
    assert {entry["state"] for entry in reply["methods"] if entry["name"] in waiting} == {"not-ready"}


def test_methods_of_this_computer_only_stay_unknown(app: PhoneApp) -> None:
    local = sorted(entry["name"] for entry in daemon_request_declarations() if not entry["httpExposed"])
    assert local
    with Phone(app).connection() as phone:
        for name in [*local, "page.open", "page.methods", "shutdown", "no.such.method"]:
            answer = phone.call(name, {})
            assert (answer["code"], answer["dispatch"]) == ("METHOD_NOT_FOUND", "not-dispatched"), name
    assert app.calls == []
