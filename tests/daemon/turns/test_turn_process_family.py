"""Turn-process family shape and Jev concurrency selection guards."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from mobe.core.app.processes.orphan_processes import OrphanProcessRegistry

from mobe.core.runtime.harness import (
    PythonHarnessProcess,
    SequentialTurnProcess,
    StreamingTurnProcess,
)
from mobe.core.runtime.ports import (
    BaseTurnProcess,
    ConcurrentTurnProcess,
)


def test_legacy_streaming_name_is_the_sequential_family() -> None:
    assert StreamingTurnProcess is SequentialTurnProcess
    assert issubclass(SequentialTurnProcess, BaseTurnProcess)


def test_concurrent_family_validates_a_positive_bound() -> None:
    process = ConcurrentTurnProcess(concurrency=10)
    assert process.concurrency == 10
    with pytest.raises(ValueError, match="capacity"):
        ConcurrentTurnProcess(concurrency=0)


def test_jev_adapter_is_a_concurrent_turn_family_member() -> None:
    assert issubclass(PythonHarnessProcess, ConcurrentTurnProcess)
    assert issubclass(PythonHarnessProcess, BaseTurnProcess)


def test_streaming_liveness_keeps_reconnecting_member_alive(tmp_path) -> None:
    process = object.__new__(SequentialTurnProcess)
    process._liveness_probe = None
    process._stopping = threading.Event()
    process._thread = SimpleNamespace(is_alive=lambda: True)
    process._lock = threading.Lock()
    process._client = SimpleNamespace(pid=111)
    process._connecting_client = None
    process._ready = threading.Event()
    process._ready.set()
    process.last_error = None
    identities = {111: "birth:111", 222: "birth:222"}
    registry = OrphanProcessRegistry(
        tmp_path / "orphans.json", identity_reader=identities.__getitem__
    )
    registry.observe_start("pi:worker", process, pid=111, marker="birth:111")
    process._connecting_client = SimpleNamespace(pid=222)
    registry.refresh_active_pid(
        "pi:worker", process, pid=process.pid, marker="birth:222"
    )
    registry.observe_stop("pi:worker", process, pid=None, marker=None)

    entry = registry.current_entry("pi:worker:111:birth:111")
    assert entry is not None
    observation = registry._observe(entry, process)

    assert process.pid == 222
    assert observation.state.value == "alive"
    assert observation.pid == 222
    assert observation.detail is None
