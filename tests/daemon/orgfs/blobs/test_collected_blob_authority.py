"""A collected blob authority releases its threads and files with a registration outstanding (#2872).

Decision record (file header; no inline comments by repository rule):
- Nobody waits for a known-space registration (#2813), so the last reference
  can go while one is in the mailbox, queued in the effect lane, or finished
  but not yet reported. Python clears the weak references of collected objects
  before it runs their finalizers; the authority's callbacks then find no owner
  and the outstanding call is never settled.
- ``_GatedHost`` parks the call at one of these places in front of the
  authority's own callback, without a reference to the authority. The gate opens
  0.2 s after the first close by a finalizer has begun. The weak references are
  gone by then, so the callback always runs without an owner.
- The receipt of such a call says that the outcome is unknown: behind the
  completion gate the registration has been written.
- ``gc`` is off and collected by hand on the main thread, where a finalizer
  closes inline: when ``gc.collect()`` returns, the release has ended.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
import gc
from pathlib import Path
import threading

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blob_authority import (
    BlobAuthority,
    _RegisterKnownSpaces,
)
from mobe.core.engine.port.host import ActorHost, create_actor_host

PLACES = ["mailbox", "lane", "completion"]
SPACE = "registered-space"


class _GatedHost:
    """The real host, with a gate before one callback of the blob authority."""

    def __init__(self, host: ActorHost, place: str) -> None:
        self._host = host
        self._place = place
        self.gate = threading.Event()
        self.gate.set()
        self.parked = threading.Event()
        self._collecting = False
        self._opener: threading.Timer | None = None

    def __getattr__(self, name: str):
        return getattr(self._host, name)

    def _behind_gate(self, place: str, callback):
        def gated(argument):
            if place == self._place and not self.gate.is_set():
                self.parked.set()
                assert self.gate.wait(20)
            return callback(argument)

        return gated

    def spawn(self, spec):
        if spec.name != "orgfs-blob-authority":
            return self._host.spawn(spec)
        factory = spec.handler_factory
        return self._host.spawn(replace(spec, handler_factory=lambda: self._behind_gate("mailbox", factory())))

    def effect_lane(self, *, name, execute, complete, **options):
        if name == "orgfs-blob-effects":
            execute = self._behind_gate("lane", execute)
            complete = self._behind_gate("completion", complete)
        return self._host.effect_lane(name=name, execute=execute, complete=complete, **options)

    def close_began(self) -> None:
        if self._collecting and self._opener is None:
            self._opener = threading.Timer(0.2, self.gate.set)
            self._opener.start()

    def collect(self) -> None:
        self._collecting = True
        try:
            gc.collect()
        finally:
            self.gate.set()
        assert self._opener is not None
        self._opener.join()


def _reporting_close(close, gated_host: _GatedHost):
    def reported(self, *args, **options):
        gated_host.close_began()
        return close(self, *args, **options)

    return reported


@pytest.fixture
def gated(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[_GatedHost]:
    host = create_actor_host()
    was_enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    gated_host = _GatedHost(host, request.param)
    for owner in (BlobAuthority, OrgFsRuntime):
        monkeypatch.setattr(owner, "close", _reporting_close(owner.close, gated_host))
    try:
        yield gated_host
    finally:
        gated_host.gate.set()
        if was_enabled:
            gc.enable()
        host.shutdown(5.0)


def _released(threads: tuple[threading.Thread, ...], store) -> None:
    assert [thread.name for thread in threads if thread.is_alive()] == []
    assert store._db is None


@pytest.mark.parametrize("gated", PLACES, indirect=True)
def test_a_collected_authority_releases_everything_with_a_registration_outstanding(
    gated: _GatedHost, tmp_path: Path
) -> None:
    blobs = BlobAuthority(tmp_path, actor_host=gated)
    threads, store = blobs._effects._threads, blobs._store
    gated.gate.clear()
    receipt = blobs._call(_RegisterKnownSpaces(frozenset({SPACE})))
    assert gated.parked.wait(5)
    cycle: list[object] = [blobs]
    cycle.append(cycle)
    del blobs, cycle

    gated.collect()

    _released(threads, store)
    assert receipt.done.is_set() and receipt.error is not None


@pytest.mark.parametrize("gated", PLACES, indirect=True)
def test_a_runtime_dropped_after_a_failed_close_releases_everything(
    gated: _GatedHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    close_lifecycle = OrgFsRuntime._close_lifecycle
    failures = [False]

    def fail_once(self, *, timeout: float) -> bool:
        return failures.pop() if failures else close_lifecycle(self, timeout=timeout)

    monkeypatch.setattr(OrgFsRuntime, "_close_lifecycle", fail_once)
    runtime = OrgFsRuntime(tmp_path, node_id="node-a", author="user:owner", actor_host=gated)
    threads, store = runtime.blobs._effects._threads, runtime.blobs._store
    runtime.blobs.has("0" * 64)
    gated.gate.clear()
    runtime.facade.create_space("team")
    assert gated.parked.wait(5)
    with pytest.raises(TimeoutError, match="directory lifecycle"):
        runtime.close()
    del runtime

    gated.collect()

    assert failures == []
    _released(threads, store)


@pytest.mark.parametrize("gated", PLACES, indirect=True)
def test_an_explicit_close_still_waits_until_the_registration_is_written(
    gated: _GatedHost, tmp_path: Path
) -> None:
    blobs = BlobAuthority(tmp_path, actor_host=gated)
    threads, store = blobs._effects._threads, blobs._store
    gated.gate.clear()
    receipt = blobs._call(_RegisterKnownSpaces(frozenset({SPACE})))
    assert gated.parked.wait(5)
    opener = threading.Timer(0.2, gated.gate.set)
    opener.start()

    assert blobs.close()

    opener.join()
    _released(threads, store)
    assert receipt.done.is_set() and receipt.error is None
    assert blobs.known_space_ids() == {SPACE}
