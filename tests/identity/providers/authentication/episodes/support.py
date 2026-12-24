import threading
import time

from mobe.core.edge.adapters.provider.provider_auth.actor._authority import ProviderAuthAuthority
from mobe.core.edge.adapters.provider.provider_auth.coordinator._base import (
    REASON_PROVIDER_AUTH_INVALID,
)
from mobe.identity import RuntimeCapability, RuntimeCapabilityStore
from tests.support.actor_hosts import new_actor_host

FAILURE = "OAuth refresh failed for kimi-coding: Kimi Code token refresh unauthorized (status 400): The provided authorization grant is invalid"
ACCOUNT_FAILURE = (
    "Codex error: The 'gpt-6-astra' model is not supported when using "
    "Codex with a ChatGPT account."
)

EVENT_WAIT_SECONDS = 30.0

STATUS_READ_SECONDS = 5.0


def _await_event(actor, event, what):
    """Wait for an event that should happen, printing the actor's state on timeout.

    Every such wait shares ``EVENT_WAIT_SECONDS`` (#1975).

    These waits allowed one second, which a busy CI worker can exceed with
    nothing wrong (#1975, #1988, #1991), and the failure then said no more than
    "assert False".  The limit is shared and far above the normal case, and a
    timeout prints the actor's own status so the next occurrence shows which
    part of the episode never arrived.  That status read is bounded too
    (:func:`_state`), because it takes the actor's locks: an actor that is
    really stuck must still produce this failure rather than hang the test.
    Waits that are meant to run out, such as close(0.02), keep their own short
    timeout.  The observed object is
    usually the authority; a harness process has no status(), and a diagnostic
    must never replace the real failure with its own error, so that case is
    reported as such.
    """

    assert event.wait(EVENT_WAIT_SECONDS), (
        f"{what} did not happen within {EVENT_WAIT_SECONDS:g}s: {_state(actor)}"
    )


def _state(actor):
    """Read the actor's status for a failure message, within its own bound.

    status() takes the actor's own locks, so an actor stuck holding them would
    hang the test inside the diagnostic instead of failing (#1975 review).
    The read runs on a daemon thread joined for ``STATUS_READ_SECONDS``; when
    it does not answer, the message says that and carries no status.  A status
    that could not be read is reported by the exception's type only, never its
    text, which can carry credentials.  A reader that outlives its bound is
    left as a daemon: it can only be blocked on the stuck actor, and joining
    it would be the hang this bound exists to avoid.
    """

    status = getattr(actor, "status", None)
    if not callable(status):
        return f"{type(actor).__name__} has no status()"
    outcome = {}

    def read():
        try:
            outcome["value"] = status()
        except Exception as error:  # noqa: BLE001 - a diagnostic reports, never raises
            outcome["error"] = type(error).__name__

    reader = threading.Thread(target=read, name="episode-status-diagnostic", daemon=True)
    reader.start()
    reader.join(STATUS_READ_SECONDS)
    if reader.is_alive():
        return (
            f"status() did not return within {STATUS_READ_SECONDS:g}s "
            "(the actor may be holding its own lock)"
        )
    if "error" in outcome:
        return f"status() raised {outcome['error']}"
    return outcome["value"]


def _wait(predicate, *, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert predicate()


def _status_with_retry_heap_count(actor):
    """Read both independent retry counters under status's existing lock."""
    condition = actor._retry_condition
    caller = threading.get_ident()
    heap_counts = []

    class ObservedCondition:
        def __getattr__(self, name):
            return getattr(condition, name)

        def __enter__(self):
            return condition.__enter__()

        def __exit__(self, *args):
            try:
                if threading.get_ident() == caller:
                    heap_counts.append(len(actor._retry_heap))
            finally:
                condition.__exit__(*args)

    # All actors keep using the same underlying condition. The hook only
    # observes this caller, before status releases its retry-count lock.
    actor._retry_condition = ObservedCondition()
    try:
        status = actor.status()
    finally:
        actor._retry_condition = condition
    assert len(heap_counts) == 1
    return status, heap_counts[0]


def _authority(
    tmp_path,
    runner,
    notifier=lambda *args, **kwargs: None,
    **options,
):
    store = RuntimeCapabilityStore(tmp_path / "state" / "runtime-capabilities.json")
    return ProviderAuthAuthority(
        capability_store=store,
        owner_key="alice-key",
        notifier=notifier,
        helper_runner=runner,
        auth_path=tmp_path / "auth.json",
        host="node",
        stop=threading.Event(),
        **options, actor_host=new_actor_host(),
    )


def _fail(actor, worker="worker"):
    return actor.handle_turn_failure(
        FAILURE,
        harness="pi",
        provider="kimi-coding",
        model="kimi-for-coding",
        worker=worker,
    )


def _mark_provider(actor, provider, model):
    combos = actor._core._combos_for_provider(provider)
    assert combos, (provider, model)
    for harness, marked_provider, marked_model in combos:
        actor._core._store.set(
            "alice-key",
            RuntimeCapability(
                harness=harness,
                provider=marked_provider,
                model=marked_model,
                status="unavailable",
                reason=REASON_PROVIDER_AUTH_INVALID,
                probed_at="2026-09-28T00:00:00Z",
            ),
        )
