"""Two serving daemons while teleport is rebuilt: both sides refuse, nothing moves.

Decision record (S6 slice A4, 2026-12-22):
- Overrides the module-scoped ``pair`` fixture locally to run the two serving
  daemons and the older source's ``TeleportLink`` session on python, rust, and
  both mixed python/rust source-vs-target directions via ``MOBE_TRANSPORT_IMPL``
  (for the isolated daemon subprocesses) and ``open_transport_session`` (for
  the in-process client).
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
import shutil
import socket
import tempfile
from uuid import uuid4

import pytest

from mobe.core.engine.teleport.errors import TeleportError
from mobe.core.engine.teleport.protocol import PrepareRequest
from mobe.core.engine.teleport.source.link import TeleportLink
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    open_transport_session,
    require_transport_impl,
)

from .conftest import (
    Pair,
    SOURCE_NODE,
    TARGET_NODE,
    _daemon,
    _stop,
    _stub_directory,
    agent_rows,
    free_tcp_endpoint,
    ok,
    short_temp_root,
    teleport,
)


@dataclass
class _TypedPair(Pair):
    source_impl: str = "python"
    target_impl: str = "python"


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.fixture(
    scope="module",
    params=[
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def pair(
    _warm_native_transport: None, request: pytest.FixtureRequest
) -> Iterator[_TypedPair]:
    source_impl, target_impl = request.param
    require_transport_impl(source_impl)
    require_transport_impl(target_impl)
    root = Path(tempfile.mkdtemp(prefix="tp-", dir=short_temp_root()))
    calls_log = root / "stub-calls.log"
    stubs = _stub_directory(root, calls_log)
    endpoint = free_tcp_endpoint()
    source = _daemon(root, "src", SOURCE_NODE, stubs, listen=endpoint)
    target = _daemon(root, "tgt", TARGET_NODE, stubs, connect=endpoint)
    source.env["MOBE_TRANSPORT_IMPL"] = source_impl
    target.env["MOBE_TRANSPORT_IMPL"] = target_impl
    try:
        with socket.socket() as offline:
            offline.bind(("127.0.0.1", 0))
            addr = f"127.0.0.1:{offline.getsockname()[1]}"
            for daemon in (source, target):
                daemon.env["MAGPIE_ADDR"] = addr
            source.start()
            target.start()
            running = [daemon.ps()["zenoh"]["transport"]["impl"] for daemon in (source, target)]
            assert running == [source_impl, target_impl]
            yield _TypedPair(
                root,
                source,
                target,
                calls_log,
                source_impl=source_impl,
                target_impl=target_impl,
            )
    finally:
        _stop(source)
        _stop(target)
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("dry_run", [True, False])
def test_teleport_run_is_refused_and_the_agent_stays(pair, dry_run):
    name = f"tp-stays-{int(dry_run)}"
    ok(pair.source, "agent.create", {"name": name})
    before = agent_rows(pair.source)[name]
    refused = teleport(pair.source, name, TARGET_NODE, dry_run=dry_run)
    assert refused["error"]["code"] == "TELEPORT_RUNTIME_UNSUPPORTED", refused
    assert agent_rows(pair.source)[name] == before
    assert name not in agent_rows(pair.target)
    assert pair.stub_calls() == []


def test_an_older_source_is_refused_at_prepare_over_zenoh(pair):
    owner = pair.source.env["MOBE_OWNER"]
    transport = open_transport_session(
        pair.source_impl, connect=(pair.source.env["MOBE_ZENOH_LISTEN"],)
    )
    try:
        request = PrepareRequest(
            uuid4().hex,
            "fixture",
            SOURCE_NODE,
            owner,
            "tp-older",
            f"agent:{owner}:fixture:tp-older",
            "claude",
            (),
        )
        with pytest.raises(TeleportError) as refused:
            TeleportLink(transport).prepare(SOURCE_NODE, request)
        assert refused.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    finally:
        transport.close()
