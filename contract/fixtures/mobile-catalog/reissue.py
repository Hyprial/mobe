"""Issue or check the mobile catalog samples; see the README beside this file.

``legacy`` uses only names that commit 891b26cf32 also has, so the same script issues the
sample from that tree.  Its application is a stand-in with the page entry mixed in, because a
real daemon has one too; the methods answer from the declared examples.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
FILES = {"paired": HERE / "paired-catalog.json", "legacy": HERE / "legacy-answers.json"}
KEY = "op_sample_" + "1" * 24
REQUEST_ID = "r_" + "B" * 22


def paired() -> dict[str, Any]:
    from mobe.core.edge.api.request_catalog.mobile.paired import published_entry
    from mobe.core.edge.api.request_catalog.mobile.wire import compute_catalog_digest
    from mobe.kernel import PageMethod, daemon_request_declarations

    entries = [
        {**entry, "state": "available", "callable": True, "reason": None} for entry in daemon_request_declarations()
    ]
    methods = PageMethod.from_catalog(entries)[0]
    published = [published_entry(methods[name], ready=True) for name in sorted(methods)]
    return {"catalogDigest": compute_catalog_digest(published), "methods": published}


def legacy() -> dict[str, Any]:
    from tests.daemon.mobile.support import CLIENT_PUBLIC_A

    from mobe import __version__
    from mobe.core.edge.api.request_catalog.mobile import handle_hello, handle_rpc_request, serve_stream_request
    from mobe.core.edge.api.request_catalog.mobile.wire import encode_frame
    from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
    from mobe.kernel import daemon_request_examples

    def text(raw: bytes) -> str:
        return raw.decode("utf-8", "backslashreplace").replace(json.dumps(__version__), '"VERSION"')

    answers: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as home:
        app, hello = _legacy_phone(Path(home))
        sessions = {}
        for label, capabilities in {"plain": None, "stream": ["server-stream", "unknown-future"]}.items():
            frame = hello if capabilities is None else {**hello, "capabilities": capabilities}
            sessions[label], reply = handle_hello(app, frame, peer_public=CLIENT_PUBLIC_A)
            answers[f"hello {label}"] = text(encode_frame(reply)[4:])
        published = {entry["name"]: entry for entry in reply["methods"]}

        def ask(label: str, session: str, name: str, outcome: Any, **changes: Any) -> None:
            registry = SimpleNamespace(get=METHOD_REGISTRY.get, invoke=lambda *_args: _settle(outcome))
            frame = {**_request(name, published), **changes}
            frame = {key: value for key, value in frame.items() if value is not ...}
            answer, close = handle_rpc_request(app, sessions[session], frame, registry=registry)
            answers[label] = [text(encode_frame(answer)[4:]), close]

        for name, entry in published.items():
            if "mode" in entry:
                continue
            for index, row in enumerate(daemon_request_examples()[name]):
                params = _sendable(entry, row.get("params") or {})
                ask(f"{name} example {index}", "plain", name, row.get("result"), params=params)
            row = next(row for row in daemon_request_examples()[name] if isinstance(row.get("result"), dict))
            params = _sendable(entry, row.get("params") or {})
            for label, outcome in _failures(METHOD_REGISTRY.get(name).spec).items():
                ask(f"{name} {label}", "plain", name, outcome, params=params)
            for label, changes in _bad_envelopes(entry, params).items():
                ask(f"{name} {label}", "plain", name, row["result"], **{"params": params, **changes})
        for session in sessions:
            for name in ("daemon.subscribe", "agent.list", "page.methods"):
                ask(f"{name} as a call, {session}", session, name, {}, params={})

        for session in sessions:
            for label, changes in {
                "opened": {}, "stale": {"revision": "sha256:stale"}, "named user": {"params": {"from": "user:other"}},
                "wrong method": {"method": "targets"}, "unknown method": {"method": "agent.list"},
            }.items():
                stream = _Written()
                serve_stream_request(app, sessions[session], {
                    "wire": hello["wire"], "type": "stream-request", "requestId": REQUEST_ID,
                    "method": "daemon.subscribe", "params": {}, **changes}, stream=stream)
                answers[f"stream {label}, {session}"] = text(bytes(stream.data))
    return answers


class _Written:
    def __init__(self) -> None:
        self.data = bytearray()

    def sendall(self, data: bytes) -> None:
        self.data.extend(data)

    def settimeout(self, _timeout: float | None) -> None:
        return None


def _legacy_phone(home: Path) -> tuple[Any, dict[str, Any]]:
    from tests.daemon.mobile.stream.test_mobile_stream import _hello, _pair
    from tests.daemon.mobile.support import (
        VECTOR_SERVER_PUBLIC, FakeClock, FakeDaemonApp, FakeForwardingSupervisor, bind_home_identity,
    )

    from mobe.core.edge.api.ipc.page.serving import PageServingMixin
    from mobe.core.edge.api.request_catalog.mobile import derive_target_host

    class Phone(PageServingMixin, FakeDaemonApp):
        epoch = "ep-1"

    owner = bind_home_identity(home)
    app = Phone(
        mobe_home=home, forwarding_supervisor=FakeForwardingSupervisor(server_public=VECTOR_SERVER_PUBLIC),
        clock_ms=FakeClock(),
    )
    app._ipc_clients_lock = threading.Lock()
    app.inbox_service_ready = True

    @contextmanager
    def updates(_params: dict[str, Any], **_transport: Any) -> Any:
        frames = [{"result": {"type": "reset", "seq": 1, "epoch": "ep-1", "phase": "serving", "reason": "open"}}]
        yield SimpleNamespace(next_frame=lambda _cancelled: frames.pop() if frames else None)

    app.open_subscription = updates
    host = derive_target_host(owner, VECTOR_SERVER_PUBLIC)
    return app, _hello(host, _pair(app, owner, host))


def _request(name: str, published: dict[str, Any]) -> dict[str, Any]:
    entry = published.get(name, {})
    write = {"revision": entry["revision"], "operationKey": KEY} if entry.get("mutates") else {}
    return {"wire": "mobe-mobile/1", "type": "request", "requestId": REQUEST_ID, "method": name, "params": {}, **write}


def _sendable(entry: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    fields = entry["paramsSchema"].get("properties", {})
    sent = {key: value for key, value in params.items() if key in fields}
    if entry["mutates"] and "idempotencyKey" in fields:
        sent["idempotencyKey"] = KEY
    if entry["name"] == "targets":
        sent["kind"] = "agent"
    return sent


def _failures(spec: Any) -> dict[str, Any]:
    from mobe.kernel import DaemonRequestError, ipc_errors

    declared = {
        f"declared {error.code}": DaemonRequestError(error.code, "refused /private/x", {"reason": "sample", "path": "/x"})
        for error in spec.errors
    }
    return {
        **declared,
        "undeclared": DaemonRequestError("PRIVATE", "secret"), "broken": RuntimeError("secret"),
        "restoring": ipc_errors.DaemonRestoringError("restoring"), "timeout": ipc_errors.IpcTimeoutError("late"),
        "outside its shape": {"unexpected": True}, "not JSON": {"value": object()},
    }


def _bad_envelopes(entry: dict[str, Any], params: dict[str, Any]) -> dict[str, dict[str, Any]]:
    cases = {
        "params no object": {"params": []}, "named user": {"params": {**params, "from": "user:other"}},
        "unknown field": {"params": {**params, "unknownField": 1}}, "extra key": {"extra": 1},
        "bad id": {"requestId": "x"}, "other wire": {"wire": "mobe-mobile/2"},
    }
    if entry["mutates"]:
        return {
            **cases, "no revision": {"revision": ...}, "stale revision": {"revision": "sha256:stale"},
            "no key": {"operationKey": ...}, "short key": {"operationKey": "x"}, "other key": {"operationKey": "2" * 24},
        }
    return {**cases, "key on a read": {"operationKey": KEY}, "revision no text": {"revision": 1}}


def _settle(outcome: Any) -> Any:
    if isinstance(outcome, Exception):
        raise outcome
    return outcome


ISSUERS = {"paired": paired, "legacy": legacy}


def render(sample: dict[str, Any]) -> str:
    """One line for each method or answer, so a difference names it."""

    lines = []
    for key, value in sample.items():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            rows = ",\n".join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in value)
            lines.append(f"{json.dumps(key)}: [\n{rows}\n]")
        else:
            lines.append(f"{json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}")
    return "{\n" + ",\n".join(lines) + "\n}\n"


def main(arguments: list[str]) -> int:
    name, write = arguments[0], "--write" in arguments
    text = render(ISSUERS[name]())
    if write:
        FILES[name].write_text(text, encoding="utf-8")
        return 0
    same = FILES[name].is_file() and FILES[name].read_text(encoding="utf-8") == text
    print(f"{FILES[name].name}: {'same' if same else 'different'}")
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
