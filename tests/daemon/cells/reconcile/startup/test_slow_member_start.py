"""The cell reconciler starts members directly; it must not launch one twice either (#2729)."""

import subprocess
import sys
import threading
from dataclasses import replace

from mobe.core.app.composition.cells.reconcile import AppMemberEffectPort, CellReconcileStartBarrier
from mobe.core.domain.cells.reconcile.effects import DictLocalMemberFacts
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.startup.test_startup_adopt import (
    _CompletionSink,
    _ensure_intent,
    _World,
)


def test_a_member_whose_start_timed_out_is_not_launched_again_while_it_is_open(tmp_path, monkeypatch):
    world = _World(tmp_path, barrier=CellReconcileStartBarrier(opened=False))
    actor, launch, children, answer = world.harnesses.actor, world.launcher.start, [], threading.Event()

    def start(spec):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        children.append(child)
        assert answer.wait(30)
        process = launch(spec)
        end = process.stop

        def stop():
            child.kill()
            child.wait(5)
            end()

        process.pid, process.stop = child.pid, stop
        return process

    monkeypatch.setattr(world.launcher, "start", start)
    monkeypatch.setattr(actor, "_start_timeout_seconds", 0.1)
    effects = AppMemberEffectPort(world.app, facts_port=DictLocalMemberFacts({}))
    sink = _CompletionSink()
    effects.bind_coordinator(sink)
    try:
        for attempt in (1, 2):
            effects.submit(replace(_ensure_intent(world.worker), attempt_id=f"a{attempt}"))
            wait_until(lambda: len(sink.completions) == attempt, timeout=10)
            assert not sink.completions[-1].succeeded
            assert len(children) == 1 and children[0].poll() is None
        assert "has not ended yet" in sink.completions[1].error_detail
        answer.set()
        wait_until(lambda: not actor._start_inflight and children[0].poll() is not None, timeout=10)
        effects.submit(replace(_ensure_intent(world.worker), attempt_id="a3"))
        wait_until(lambda: len(children) == 2, timeout=10)
        assert sum(child.poll() is None for child in children) == 1
    finally:
        answer.set()
        effects.close()
        world.close()
        for child in children:
            child.kill()
            child.wait(5)
