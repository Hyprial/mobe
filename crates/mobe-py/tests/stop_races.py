"""Stop/failure races driven by callbacks inside the native engine.

Run through engine_behavior.py; each ordering is forced without sleeps.
"""

import threading

from behavior_support import (
    Sink,
    calling_factory,
    check,
    make_engine,
    make_engine_with,
    native,
    wait_until,
)


def stop_during_failure() -> None:
    """A failing self-stop needs a confirmer even if nobody calls stop again."""
    for budget in (0, 3):
        for self_stop in (True, False):
            sink = Sink()
            eng = make_engine_with({"writer": (budget, 10, 0, 0, 0)}, sink)
            entered, release = threading.Event(), threading.Event()
            accepted = []

            def fail():
                entered.set()
                release.wait(5)
                if self_stop:
                    accepted.append(eng.stop(aid, "writer", 0))
                raise RuntimeError("write failed")

            aid = eng.spawn("writer", calling_factory, 4, "writer", sink.dead_letter)
            try:
                assert eng.tell(aid, "writer", fail) == 0
                assert entered.wait(5)
                for item in ("first", "second"):
                    assert eng.tell(aid, "writer", item) == 0
                if not self_stop:
                    assert not eng.stop(aid, "writer", 0)
                release.set()
                assert wait_until(
                    lambda: eng.snapshot(aid, "writer")[0] == "stopped"
                ), sink.kinds()
                assert accepted == ([True] if self_stop else [])
                assert eng.snapshot(aid, "writer") == ("stopped", 1, 0, 0, 0)
                assert eng.tell(aid, "writer", "late") == 2
                assert not eng.reset(aid, "writer")
                assert eng.stop(aid, "writer", 0)
                assert sink.dead == [("first", "stopped"), ("second", "stopped")]
                assert sink.kinds() == ["child_failed", "child_stopped"]
            finally:
                release.set()
                assert eng.shutdown(5)
    check("stop during handler failure")


def stop_during_respawn() -> None:
    """Stop inside the second build, before a success or a factory failure."""
    for fails in (True, False):
        sink = Sink()
        eng = make_engine_with({"writer": (3, 10, 0, 0, 0)}, sink)
        attempts, stops = [], []

        def factory():
            attempts.append(1)
            if len(attempts) == 2:
                stops.append(eng.stop(aid, "writer", 0))
                if fails:
                    raise RuntimeError("restart failed")
            return lambda _: 1 / 0

        aid = eng.spawn("writer", factory, 1, "writer")
        try:
            assert eng.tell(aid, "writer", "fail") == 0
            assert wait_until(lambda: len(stops) == 1)
            assert stops == [False]
            assert eng.stop(aid, "writer", 5)
            assert eng.snapshot(aid, "writer") == ("stopped", 1, 0, 0, 1)
        finally:
            assert eng.shutdown(5)
        assert len(attempts) == 2
        assert sink.kinds().count("child_failed") == 1 + int(fails)
        assert sink.kinds().count("restart_scheduled") == 1
        assert sink.kinds().count("child_stopped") == 1
        assert "child_restarted" not in sink.kinds()
    check("stop during respawn")


def stop_from_failure_sink() -> None:
    """Stop after the budget decision but before its follow-up event."""
    for budget in (0, 3):
        sink = Sink()
        eng = make_engine_with({"writer": (budget, 10, 0, 0, 0)}, sink)
        stopped = []

        def on_event(event):
            if event[0] == "child_failed":
                stopped.append(eng.stop(aid, "writer", 1))

        aid = eng.spawn("writer", lambda: lambda _: 1 / 0, 1, "writer", None, on_event)
        assert eng.tell(aid, "writer", "fail") == 0
        assert wait_until(lambda: bool(stopped))
        assert eng.shutdown(5)
        assert stopped == [True]
        assert sink.kinds() == ["child_stopped", "child_failed"], sink.kinds()
    check("stop from failure sink")


def stop_during_initial_build() -> None:
    """An engine-wide drain can finish while a first factory runs."""
    for keyed in (False, True):
        for fails in (False, True):
            eng = make_engine()
            drained = []

            def factory():
                drained.append(eng.drain(None, 1)[0])
                if fails:
                    raise ValueError("first build failed")
                return calling_factory()

            try:
                pair = ("group", "key") if keyed else (None, None)
                try:
                    eng.spawn(
                        "writer", factory, 1, "state_authority", None, None, *pair
                    )
                except native.ActorSpawnError:
                    assert fails
                except RuntimeError:
                    assert not fails
                else:
                    raise AssertionError("installed after engine drain")
                assert drained == [True]
            finally:
                assert eng.shutdown(5)
    check("stop during initial build")
