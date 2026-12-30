"""Snapshot swaps of one agent are not refused by writes to another agent.

Decision record (KP-234, 2026-12-07; ruling by t1rd)
- ``AgentRegistryView.compare_and_swap`` used the agent domain's global
  version as the expected version, so a write to any other agent between
  reading that version and the domain applying the update refused the swap.
  Concurrent ``agent start`` of distinct agents then returned
  ``AGENT_VERSION_CONFLICT`` after the worker was already running, and the
  member's native session ref was never recorded.
- The fence is per agent: the domain compares the caller's expected snapshot
  with the stored agent while it applies the update.  A later write to the
  same agent still refuses the swap and keeps that write.
- The interleavings are injected at the domain command boundary, so they do
  not depend on the order of reads inside ``compare_and_swap``.  The eight
  concurrent starts meet at a barrier before their snapshot writes, so the
  refused case is reproduced every run rather than by chance.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import threading
from concurrent.futures import ThreadPoolExecutor

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import HarnessLaunchSpec
from tests.support.members.model_binding import bind_launch

SWAP_PREFIX = "agent-command:cas:"
STARTS = 8


def _is_swap(command: object) -> bool:
    return str(getattr(command, "correlation_id", "")).startswith(SWAP_PREFIX)


def _intercept_swaps(app, monkeypatch, before_swap):
    domains = app.agents._domains
    original = domains.call_agent

    def call_agent(command, *args, **kwargs):
        if _is_swap(command):
            before_swap(command)
        return original(command, *args, **kwargs)

    monkeypatch.setattr(domains, "call_agent", call_agent)


def test_swap_survives_a_write_to_another_agent(app, monkeypatch) -> None:
    app.agents.create("first")
    app.agents.create("second")
    snapshot = app.agents.get("first")
    fired = []

    def other_agent_writes(command):
        if not fired:
            fired.append(command.name)
            other = app.agents.get("second")
            app.agents.save(replace(other, model="other-write"))

    _intercept_swaps(app, monkeypatch, other_agent_writes)
    assert app.agents.compare_and_swap(snapshot, replace(snapshot, last_session_id="thread-1")) is True
    assert fired == [snapshot.actor]
    assert app.agents.get("first").last_session_id == "thread-1"
    assert app.agents.get("second").model == "other-write"


def test_later_write_to_the_same_agent_still_refuses_the_swap(app, monkeypatch) -> None:
    app.agents.create("first")
    snapshot = app.agents.get("first")
    fired = []

    def same_agent_writes(command):
        if not fired:
            fired.append(command.name)
            app.agents.save(replace(app.agents.get("first"), model="later-write"))

    _intercept_swaps(app, monkeypatch, same_agent_writes)
    assert app.agents.compare_and_swap(snapshot, replace(snapshot, last_session_id="thread-1")) is False
    assert fired == [snapshot.actor]
    stored = app.agents.get("first")
    assert stored.model == "later-write"
    assert stored.last_session_id is None


@dataclass
class _SessionProcess:
    session_ref: str
    running: bool = True
    pid: int | None = None

    def stop(self) -> None:
        self.running = False


def test_eight_concurrent_starts_all_succeed_and_keep_their_session(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch,
) -> None:
    names = [f"member-{index}" for index in range(STARTS)]
    for name in names:
        (tmp_path / name).mkdir()
        app.agents.create(name, cwd=str(tmp_path / name))
    lifecycle_host(lambda spec: _SessionProcess(f"thread-{spec.name}"))
    for name in names:
        bind_launch(app, HarnessLaunchSpec("codex", name, False))
    barrier = threading.Barrier(STARTS, timeout=10)

    def meet(_command):
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass

    _intercept_swaps(app, monkeypatch, meet)

    def start(name):
        try:
            result = METHOD_REGISTRY.invoke(app, "agent.start", {
                "name": name, "harness": "codex", "cwd": str(tmp_path / name),
            })
        except Exception as error:
            return name, f"{type(error).__name__}: {getattr(error, 'code', '')} {error}"
        return name, "ok" if result.get("running") is True else repr(result)

    with ThreadPoolExecutor(max_workers=STARTS) as pool:
        outcomes = dict(pool.map(start, names))
    assert outcomes == {name: "ok" for name in names}
    sessions = {name: app.agents.get(name).last_session_id for name in names}
    assert sessions == {name: f"thread-{name}" for name in names}
