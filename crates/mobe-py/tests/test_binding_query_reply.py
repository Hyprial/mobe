"""Exercise real query replies through the session authority over both transports.

Run with the staged native extension and PYTHONPATH=src:. via
``uv run --no-sync pytest crates/mobe-py/tests/test_binding_query_reply.py``.
"""

from __future__ import annotations

import socket
from contextlib import ExitStack

import pytest
import zenoh

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)
from mobe.core.edge.adapters.transport.transport.session_actor import (
    TransportSessionAuthority,
)
from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig

BLOB = "mobe/v1/org/fs/blob/test"
STATUS = "mobe/v1/msg/status/test"
FAILED = "QUERY_HANDLER_FAILED"


@pytest.fixture(params=["python", "rust"])
def authorities(request, monkeypatch, tmp_path):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        endpoint = f"tcp/127.0.0.1:{probe.getsockname()[1]}"

    with ExitStack() as lifetime:
        def open_authority(config):
            native = build_native_transport(config, implementation=request.param)
            try:
                authority = TransportSessionAuthority(
                    native,
                    actor_host_fallback=standalone_actor_host_registry,
                    scheduler_factory=create_generation_scheduler,
                )
            except BaseException:
                native.close()
                raise
            lifetime.callback(authority.close)
            return authority

        owner = open_authority(ZenohConfig(listen=(endpoint,)))

        def connect():
            return open_authority(ZenohConfig(connect=(endpoint,)))

        yield owner, connect, lifetime


@pytest.mark.parametrize("result_type", [list, iter, tuple])
def test_authority_accepts_query_reply_iterables(authorities, result_type):
    owner, connect, lifetime = authorities
    registration = owner.declare_query_handler(
        BLOB, lambda selector, payload: result_type([(selector, payload)])
    )
    lifetime.callback(registration.close)
    errors: list[str] = []
    replies = connect().query(BLOB, b"answer", timeout=2, errors=errors, all_replies=True)
    assert [(reply.key, reply.payload) for reply in replies] == [(BLOB, b"answer")]
    assert errors == []


@pytest.mark.parametrize("failure", ["exception", "invalid_item"])
def test_authority_keeps_replies_before_iterator_failure(authorities, failure):
    owner, connect, lifetime = authorities

    def answer(selector, _payload):
        yield iter((zenoh.KeyExpr(selector), bytearray(b"first")))
        if failure == "exception":
            raise RuntimeError("second reply failed")
        yield (selector,)

    registration = owner.declare_query_handler(BLOB, answer)
    lifetime.callback(registration.close)
    errors: list[str] = []
    replies = connect().query(BLOB, b"request", timeout=2, errors=errors, all_replies=True)
    assert [(reply.key, reply.payload) for reply in replies] == [(BLOB, b"first")]
    assert errors == [FAILED]


@pytest.mark.parametrize("value, expected", [
    (b"plain", b"plain"),
    (bytearray(b"mutable"), b"mutable"),
    ("utf-8: 雪", "utf-8: 雪".encode()),
    (zenoh.ZBytes(b"native"), b"native"),
    (None, None),
])
def test_queryable_receives_full_selector_and_replies_on_key(authorities, value, expected):
    owner, connect, lifetime = authorities
    seen: list[str] = []

    def answer(selector):
        seen.append(selector)
        return value

    registration = owner.declare_queryable(STATUS, answer)
    lifetime.callback(registration.close)
    errors: list[str] = []
    selector = f"{STATUS}?field=a%3Bb;limit=1"
    replies = connect().get(selector, timeout=2, errors=errors)
    assert seen == [selector]
    assert [(reply.key, reply.payload) for reply in replies] == (
        [] if expected is None else [(STATUS, expected)]
    )
    assert errors == []


def test_multi_reply_receives_full_selector(authorities):
    owner, connect, lifetime = authorities
    selector = f"{BLOB}?limit=1"
    seen = []

    def answer(query_selector, payload):
        seen.append((query_selector, payload))
        yield BLOB, b""

    registration = owner.declare_query_handler(BLOB, answer)
    lifetime.callback(registration.close)
    errors: list[str] = []
    replies = connect().query(selector, b"", timeout=2, errors=errors, all_replies=True)
    assert seen == [(selector, b"")]
    assert [(reply.key, reply.payload) for reply in replies] == [(BLOB, b"")]
    assert errors == []
