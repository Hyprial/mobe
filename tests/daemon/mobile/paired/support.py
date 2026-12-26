"""A paired phone and a desktop window on one daemon whose domain calls are recorded.

The pairing store, the page entry, the method table and the wire are real.  Only the domain
call (``_timed_handle``) and the readiness probes are stand-ins.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.api.ipc.page import run_page_call
from mobe.core.edge.api.ipc.page.serving import PageServingMixin
from mobe.core.edge.api.request_catalog.daemon import catalog
from mobe.core.edge.api.request_catalog.mobile import (
    CAPABILITY_METHOD_METADATA, CAPABILITY_SERVER_STREAM, derive_target_host, handle_hello, handle_rpc_request,
)
from mobe.core.edge.api.request_catalog.mobile.paired import paired_session
from mobe.kernel import daemon_request_examples

from ..stream.test_mobile_stream import _hello
from ..support import (
    CLIENT_PUBLIC_A, VECTOR_SERVER_PUBLIC, FakeDaemonApp, FakeForwardingSupervisor, bind_home_identity,
)

BOTH = (CAPABILITY_SERVER_STREAM, CAPABILITY_METHOD_METADATA)
KEY = "op_paired_" + "1" * 24
REQUEST_ID = "r_" + "B" * 22


class PhoneApp(PageServingMixin, FakeDaemonApp):
    epoch = "ep-1"
    has_onboarding_host = True

    def _timed_handle(self, method: str, params: dict[str, Any], **origin: Any) -> Any:
        self.calls.append((method, params, origin))
        self.gate.wait(10)
        answer = self.answers[method]
        if isinstance(answer, Exception):
            raise answer
        return answer


def example(name: str, part: str) -> dict[str, Any]:
    return next(
        row[part] for row in daemon_request_examples()[name]
        if isinstance(row.get("params"), dict) and isinstance(row.get("result"), dict)
    )


def pair(app: Any, target_host: str, public: str) -> str:
    store, owner_uid = app.mobile_access_store(), app.trusted_owner_uid()
    created = store.create(owner_uid=owner_uid, target_host=target_host)
    known = {"target_host": target_host, "secret": created.secret, "client_public": public,
             "tunnel_public": public, "expected_target_host": target_host}
    store.handle_pair_request(installation_name="Phone", **known)
    store.confirm(owner_uid=owner_uid, client_public=public)
    bearer = store.handle_pair_status(**known).bearer
    assert bearer is not None
    return bearer


class Phone:
    """One paired phone; ``connection`` is one verified connection of it."""

    def __init__(self, app: PhoneApp, public: str = CLIENT_PUBLIC_A) -> None:
        self.app, self.public = app, public
        self.host = derive_target_host(app.trusted_owner_uid() or "", VECTOR_SERVER_PUBLIC)
        self.bearer = pair(app, self.host, public)

    def hello(self, *capabilities: str) -> tuple[Any, dict[str, Any]]:
        frame = _hello(self.host, self.bearer, capabilities=list(capabilities or BOTH))
        return handle_hello(self.app, frame, peer_public=self.public)

    @contextmanager
    def connection(self, *capabilities: str) -> Any:
        session, reply = self.hello(*capabilities)
        assert session is not None, reply
        with paired_session(self.app, session) as served:
            yield Connection(self.app, served, {entry["name"]: entry for entry in reply["methods"]})


class Connection:
    def __init__(self, app: PhoneApp, session: Any, methods: dict[str, Any]) -> None:
        self.app, self.session, self.methods = app, session, methods

    def frame(self, name: str, params: Any, **changes: Any) -> dict[str, Any]:
        entry = self.methods.get(name, {"mutates": False})
        write = {"revision": entry["revision"], "operationKey": KEY} if entry["mutates"] else {}
        if write and "idempotencyKey" in entry["paramsSchema"].get("properties", {}):
            params = {**params, "idempotencyKey": KEY}
        return {"wire": "mobe-mobile/1", "type": "request", "requestId": REQUEST_ID,
                "method": name, "params": params, **write, **changes}

    def send(self, frame: dict[str, Any], **kwargs: Any) -> tuple[dict[str, Any], bool]:
        return handle_rpc_request(self.app, self.session, frame, **kwargs)

    def call(self, name: str, params: Any, **changes: Any) -> dict[str, Any]:
        return self.send(self.frame(name, params, **changes))[0]


class Window:
    """A desktop window of the same daemon."""

    def __init__(self, app: PhoneApp, name: str) -> None:
        self.app = app
        self.session = app._page_table().open(
            {"compat": 1, "appVersion": "1", "window": name}, daemon_version="1")

    def call(self, name: str, params: dict[str, Any]) -> Any:
        return run_page_call(
            name, params, session=self.session, sessions=self.app._page_table(), methods=self.app._page_catalog(),
            owner=self.app.owner, actor=None, phase="serving", epoch="ep-1",
            handle=lambda method, bound: self.app._page_handle({}, method, bound),
        )


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PhoneApp:
    monkeypatch.setattr(catalog, "READINESS_PROBES", {name: lambda _app: True for name in catalog.READINESS_PROBES})
    bind_home_identity(tmp_path)
    made = PhoneApp(
        mobe_home=tmp_path, forwarding_supervisor=FakeForwardingSupervisor(server_public=VECTOR_SERVER_PUBLIC))
    made._ipc_clients_lock = threading.Lock()
    made.open_subscription = lambda *_args, **_kwargs: None
    made.calls, made.answers, made.gate = [], {}, threading.Event()
    made.gate.set()
    return made
