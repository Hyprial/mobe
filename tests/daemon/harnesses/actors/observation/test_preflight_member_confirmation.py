# Decision record (KP-281, t1rd ruling 2026-12-07, fix A):
# - The real window: the caller's reconcile only submits a facts poll for an
#   owned process (``refresh``) and answers from the owner's cached facts. The
#   poll settles later, and the actor publishes the exit only when the
#   owner's ProcessFactsObserved reaches it. An agent.start preflight that
#   reads status() in between saw the exited member as running and answered
#   AGENT_ALREADY_RUNNING.
# - These tests build that state without sleeps: the fake process blocks the
#   poll's facts read until the reconcile has answered, and the owner's
#   observer is parked so the settled facts never reach the actor on their
#   own. The projection still says running when the preflight runs.
# - Fix A: only when the preflight sees the same member running, it asks the
#   harness runtime to confirm that member's observation. The confirmation
#   joins a fresh facts poll on the runtime's I/O worker, never inside an
#   actor turn, and the caller waits at most until its deadline. A member
#   that is still running, or a confirmation that does not finish in time,
#   is refused with AGENT_ALREADY_RUNNING as before.
# - Every case runs on both compositions: the daemon's HarnessPortClient
#   over a HarnessRuntimeActor (what agent.start sees in production) and
#   ManagedHarnessRuntime. A first version covered only the latter and
#   missed that the port client had no confirmation entry.
# - The confirmation is answered only after the projection is published.
#   The actor also publishes after a handled command, but only once the
#   handler has returned, i.e. after the caller was already answered. One
#   test pins that order: the member dies between polls, so the owner's
#   cached facts still say running; the joined poll is held until the
#   confirm command's own turn has published (still running), and the
#   actor is held right after the answer. Only the publish before the
#   answer can show the exit to the re-read (mutation M2 survived the
#   first version, whose earlier poll had already refreshed the cache).
# - When the owner's ProcessFactsObserved wins the race, the exit is
#   handled and the record moves on before the confirmation completes.
#   That completion must still confirm (600 pinned T1 runs: 5 of 11 real
#   windows were refused as stale). One test makes the observation win by
#   holding the confirmation's poll until the exit is published.
# - Bypassing the stale check is safe only because the preflight decides on
#   the status it re-reads after the confirmation, never on the
#   confirmation itself (t1rd 2026-12-08). One test confirms the old
#   process while another start runs the same member under a new
#   generation; the re-read sees it running and the request is refused.
#   Mutation M13 (pass on a completed confirmation) must fail it.
# - A poll that fails is refused as before, even when a re-read would now
#   pass: the ruling allows a pass only on a completed confirmation.
# - Teardown stops the runtime until its drain is complete and asserts it.
#   A member that has exited leaves the first stop incomplete; the
#   unclosed orphan collection then appended to the next test's reused
#   tmp_path journal and failed its load with a sequence gap.
# - KP-342 (2026-12-09): a test that needs the exit already handled waits
#   until the record has dropped its process and the published status no
#   longer says running, reconciling against a 5 s deadline
#   with a short sleep. It used to stop after 50 back-to-back reconciles.
#   On a loaded runner the facts poll had not settled by then, so the
#   record still held its owner. The wait now follows the same rule as the
#   not-running preflight case.
"""agent.start's running-member refusal must rest on a confirmed observation."""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from concurrent.futures import Future
import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.agent_start.preflight import check_member
from mobe.core.app.composition import CorrelatedDomainEvents, DomainCommandError, HarnessPortClient
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.runtime.harness import HarnessMemberObservationConfirmed
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.kernel import (
    DaemonRequestError,
    HarnessLaunchSpec,
    ProcessLiveness,
    ProcessLivenessState,
)

SPEC = HarnessLaunchSpec("jev", "offline", True)
AGENT = SimpleNamespace(agent_id="a.offline", actor=SPEC.name)


class Process:
    pid = None
    last_error = None

    def __init__(self) -> None:
        self.alive = True
        self.hold: threading.Event | None = None
        self.held = threading.Event()

    @property
    def running(self) -> bool:
        hold = self.hold
        if hold is not None:
            self.held.set()
            hold.wait(10)
        return self.alive

    def stop(self) -> None:
        self.alive = False

    def liveness(self) -> ProcessLiveness:
        return ProcessLiveness(
            ProcessLivenessState.ALIVE if self.alive else ProcessLivenessState.DEAD,
            observed=False,
        )


def _running(runtime) -> bool:
    row, = runtime.status()
    return row["running"] is True


def _actor(runtime) -> HarnessRuntimeActor:
    if isinstance(runtime, HarnessPortClient):
        return runtime.actor
    return runtime._actor


def _stop(runtime) -> None:
    deadline = time.monotonic() + 10
    runtime.stop()
    while not runtime.drain_complete and time.monotonic() < deadline:
        time.sleep(0.01)
        runtime.stop()
    assert runtime.drain_complete


def _daemon_call(call, *args) -> Future:
    result = Future()

    def run() -> None:
        try:
            value = call(*args)
        except BaseException as error:
            result.set_exception(error)
        else:
            result.set_result(value)

    threading.Thread(target=run, daemon=True).start()
    return result


def _compose(composition, launcher, home):
    options = dict(
        clock=lambda: 0.0, restart_backoff_seconds=60, failure_budget=0,
        orphan_state_path=home / "orphans.json",
    )
    if composition == "managed":
        return ManagedHarnessRuntime(launcher, **options)
    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(launcher, event_sink=events, actor_host_fallback=standalone_actor_host_registry, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process, **options)
    return HarnessPortClient(actor, events, timeout=10)


@pytest.fixture(params=["port", "managed"])
def composition(request) -> str:
    return request.param


def _member(tmp_path_factory, composition):
    processes: list[Process] = []

    class Launcher:
        def start(self, _spec):
            process = Process()
            processes.append(process)
            return process

    home = tmp_path_factory.mktemp("hc")
    runtime = _compose(composition, Launcher(), home)
    runtime.start(SPEC)
    for _ in range(50):
        if _running(runtime):
            break
        runtime.reconcile()
    assert _running(runtime) and len(processes) == 1
    app = SimpleNamespace(
        _harnesses=runtime,
        _agent_registry=SimpleNamespace(secret_inventory=lambda _actor: ()),
        mobe_home=home,
        state_dir=home / "state",
        _member_terminal_supervisor=SimpleNamespace(member_snapshot=lambda _key: None),
    )
    return runtime, processes[0], app


def _park_observer(runtime, monkeypatch) -> threading.Event:
    record, = _actor(runtime)._records.values()
    settled = threading.Event()
    monkeypatch.setattr(
        record.process, "_observer", lambda _token, _facts: settled.set()
    )
    return settled


def _unobserved_exit(runtime, process, monkeypatch) -> None:
    settled = _park_observer(runtime, monkeypatch)
    release = threading.Event()
    process.hold = release
    process.alive = False
    assert runtime.reconcile() == 0
    assert process.held.wait(5)
    process.hold = None
    release.set()
    assert settled.wait(5)
    assert _running(runtime)


def test_preflight_confirms_an_exit_whose_poll_was_not_yet_observed(tmp_path_factory, monkeypatch, composition):
    runtime, process, app = _member(tmp_path_factory, composition)
    try:
        _unobserved_exit(runtime, process, monkeypatch)
        check_member(app, AGENT, SPEC, [])
        assert not _running(runtime)
    finally:
        _stop(runtime)


def test_preflight_rereads_a_projection_published_before_the_answer(tmp_path_factory, monkeypatch, composition):
    runtime, process, app = _member(tmp_path_factory, composition)
    actor = _actor(runtime)
    emit = actor._emit_event
    answered = threading.Event()
    resumed = threading.Event()
    held: list[bool] = []

    def emit_then_hold(event):
        emit(event)
        if isinstance(event, HarnessMemberObservationConfirmed):
            held.append(answered.wait(5))
            resumed.set()

    confirming = threading.Event()
    polled = threading.Event()
    on_confirm = actor._on_confirm_member_observation
    publish = actor._publish

    def note_confirm(command):
        on_confirm(command)
        confirming.set()

    def publish_then_poll():
        publish()
        if confirming.is_set():
            polled.set()

    try:
        _park_observer(runtime, monkeypatch)
        process.hold = polled
        process.alive = False
        assert _running(runtime)
        monkeypatch.setattr(actor, "_on_confirm_member_observation", note_confirm)
        monkeypatch.setattr(actor, "_publish", publish_then_poll)
        monkeypatch.setattr(actor, "_emit_event", emit_then_hold)
        try:
            check_member(app, AGENT, SPEC, [])
        finally:
            answered.set()
        assert resumed.wait(5)
        assert held == [True]
        assert process.held.is_set()
    finally:
        process.hold = None
        polled.set()
        _stop(runtime)


def test_preflight_confirms_when_the_owner_observation_wins(tmp_path_factory, monkeypatch, composition):
    runtime, process, app = _member(tmp_path_factory, composition)
    record, = _actor(runtime)._records.values()
    owner = record.process
    observer = owner._observer
    try:
        _unobserved_exit(runtime, process, monkeypatch)
        monkeypatch.setattr(owner, "_observer", observer)
        observe_facts = owner.observe_facts
        published: list[bool] = []

        def observe_then_wait_for_exit():
            facts = observe_facts()
            deadline = time.monotonic() + 5
            while _running(runtime) and time.monotonic() < deadline:
                time.sleep(0.005)
            published.append(not _running(runtime))
            return facts

        monkeypatch.setattr(owner, "observe_facts", observe_then_wait_for_exit)
        check_member(app, AGENT, SPEC, [])
        assert published == [True]
        assert record.process is None
    finally:
        _stop(runtime)


def test_preflight_refuses_a_member_another_start_ran_during_confirmation(tmp_path_factory, monkeypatch, composition):
    runtime, process, app = _member(tmp_path_factory, composition)
    record, = _actor(runtime)._records.values()
    owner = record.process
    observer = owner._observer
    observed = threading.Event()
    restarted = threading.Event()
    waited: list[bool] = []
    confirmed: list[object] = []
    outcome: list[object] = []
    try:
        _unobserved_exit(runtime, process, monkeypatch)
        monkeypatch.setattr(owner, "_observer", observer)
        observe_facts = owner.observe_facts

        def observe_then_wait_for_restart():
            facts = observe_facts()
            observed.set()
            waited.append(restarted.wait(5))
            return facts

        monkeypatch.setattr(owner, "observe_facts", observe_then_wait_for_restart)
        confirm = runtime.confirm_member_observation

        def note_confirm(*args, **kwargs):
            try:
                confirm(*args, **kwargs)
            except BaseException as error:
                confirmed.append(type(error).__name__)
                raise
            confirmed.append("confirmed")

        monkeypatch.setattr(runtime, "confirm_member_observation", note_confirm)

        def preflight():
            try:
                check_member(app, AGENT, SPEC, [])
                outcome.append(None)
            except DaemonRequestError as error:
                outcome.append(error.code)

        caller = threading.Thread(target=preflight)
        caller.start()
        assert observed.wait(5)
        deadline = time.monotonic() + 5
        while _running(runtime) and time.monotonic() < deadline:
            time.sleep(0.005)
        assert not _running(runtime)
        exited_generation = record.generation
        runtime.start(SPEC)
        for _ in range(50):
            if _running(runtime):
                break
            runtime.reconcile()
        assert _running(runtime)
        assert record.process is not None and record.process is not owner
        assert record.generation > exited_generation
        restarted.set()
        caller.join(5)
        assert not caller.is_alive()
        assert waited == [True]
        assert confirmed == ["confirmed"]
        assert outcome == ["AGENT_ALREADY_RUNNING"]
    finally:
        restarted.set()
        _stop(runtime)


def test_confirming_a_member_whose_exit_was_handled_is_answered_at_once(tmp_path_factory, composition):
    runtime, process, _app = _member(tmp_path_factory, composition)
    try:
        process.alive = False
        record, = _actor(runtime)._records.values()
        deadline = time.monotonic() + 5
        while (record.process is not None or _running(runtime)) and time.monotonic() < deadline:
            runtime.reconcile()
            time.sleep(0.005)
        assert record.process is None
        assert not _running(runtime)
        began = time.monotonic()
        runtime.confirm_member_observation(SPEC.harness, SPEC.name, None, timeout=5.0)
        assert time.monotonic() - began < 2.0
    finally:
        _stop(runtime)


def test_preflight_refuses_when_the_confirmation_poll_fails(tmp_path_factory, monkeypatch, composition):
    runtime, process, app = _member(tmp_path_factory, composition)
    record, = _actor(runtime)._records.values()
    owner = record.process
    try:
        _unobserved_exit(runtime, process, monkeypatch)
        assert owner.running is False

        def closed():
            raise RuntimeError("process owner closed or overloaded")

        monkeypatch.setattr(owner, "observe_facts", closed)
        with pytest.raises(DaemonRequestError) as raised:
            check_member(app, AGENT, SPEC, [])
        assert raised.value.code == "AGENT_ALREADY_RUNNING"
    finally:
        _stop(runtime)


def test_confirming_an_unknown_member_is_answered_at_once(tmp_path_factory, composition):
    runtime, _process, _app = _member(tmp_path_factory, composition)
    try:
        began = time.monotonic()
        runtime.confirm_member_observation("pi", "nobody", None, timeout=5.0)
        assert time.monotonic() - began < 2.0
        assert _running(runtime)
    finally:
        _stop(runtime)


def test_preflight_still_refuses_a_member_that_is_running(tmp_path_factory, monkeypatch, composition):
    runtime, _process, app = _member(tmp_path_factory, composition)
    try:
        _park_observer(runtime, monkeypatch)
        with pytest.raises(DaemonRequestError) as raised:
            check_member(app, AGENT, SPEC, [])
        assert raised.value.code == "AGENT_ALREADY_RUNNING"
        assert _running(runtime)
    finally:
        _stop(runtime)


def test_preflight_refuses_when_the_confirmation_misses_its_deadline(tmp_path_factory, monkeypatch, composition):
    runtime, process, app = _member(tmp_path_factory, composition)
    release = threading.Event()
    wait_for_release = release.wait
    monkeypatch.setattr(release, "wait", lambda _timeout: wait_for_release())
    confirm = runtime.confirm_member_observation
    confirmations = []

    def confirm_until_deadline(*args, timeout):
        started = time.monotonic()
        try:
            confirm(*args, timeout=timeout)
        except (DomainCommandError, TimeoutError) as error:
            elapsed = time.monotonic() - started
            confirmations.append((timeout, elapsed, error))
            raise

    def preflight():
        with pytest.raises(DaemonRequestError) as refused:
            check_member(app, AGENT, SPEC, [], confirm_deadline=time.monotonic() + 1.0)
        assert refused.value.code == "AGENT_ALREADY_RUNNING"

    failure = None
    try:
        _park_observer(runtime, monkeypatch)
        monkeypatch.setattr(runtime, "confirm_member_observation", confirm_until_deadline)
        process.hold = release
        process.alive = False
        checked = _daemon_call(preflight)
        assert process.held.wait(10), "confirmation never reached the raw probe"
        refreshed = _daemon_call(runtime.session_refs)
        refreshed.result(timeout=10)
        checked.result(timeout=10)
        (budget, elapsed, error), = confirmations
        assert 0 < budget <= 1.0
        if composition == "port":
            assert isinstance(error, DomainCommandError)
            assert error.code == "DOMAIN_COMMAND_TIMEOUT"
        else:
            assert isinstance(error, TimeoutError)
        assert elapsed < 3.0, f"confirmation took {elapsed:.3f}s with a {budget:.3f}s budget"
    except BaseException as error:
        failure = error
        raise
    finally:
        process.hold = None
        release.set()
        try:
            _daemon_call(_stop, runtime).result(timeout=15)
        except BaseException as cleanup_error:
            if failure is None:
                raise
            failure.add_note(f"Harness cleanup failed: {cleanup_error!r}")


def test_preflight_does_not_confirm_a_member_that_is_not_running(tmp_path_factory, monkeypatch, composition):
    runtime, process, app = _member(tmp_path_factory, composition)
    try:
        process.alive = False
        deadline = time.monotonic() + 5
        while _running(runtime) and time.monotonic() < deadline:
            runtime.reconcile()
            time.sleep(0.005)
        assert not _running(runtime)
        calls: list[object] = []
        monkeypatch.setattr(
            runtime, "confirm_member_observation",
            lambda *args, **kwargs: calls.append(args), raising=False,
        )
        check_member(app, AGENT, SPEC, [])
        assert calls == []
    finally:
        _stop(runtime)
