"""Part 2 of #2271 at the transport level: a session is reopened while the
transport keeps being used, and every declaration works again afterwards.

Decision record (file header; no inline comments by repository rule):
- No stand-in session and no error text of this file's own. The session that
  is closed is the one zenoh opened for the transport, reached as the object
  behind the authority (``_native``, then ``_session``), and it is closed
  through its own ``close``. The text printed is what zenoh 1.9.0 returned
  from a put on it; the test asserts that it is the text the product
  recognises, by calling the product's own predicate on the real error.
- The path that recognises it: ``session_recovery.session_closed`` (the text
  holds "session closed"), reached from ``_with_session`` for an operation and
  from ``_register`` for a declaration. It calls ``reopen_native_once``, which
  runs ``reconfigure_connect`` once: close the old session, open a new one,
  raise the generation and replay every declaration.
- The real close is driven on the python implementation only. The Rust
  adapter has no seam that closes its real session while the transport object
  stays in use; the Rust half of the real close is proven with the real
  session and the real error text in
  crates/mobe-transport/tests/recovery/real_closed.rs.
- The Rust case in this file calls ``reconfigure_connect`` on the authority's
  native object, not on the authority. That is a real reopening of the real
  session underneath a live authority, but it is NOT one caused by a closed
  session: the test asks for it. It exists so that the authority above the
  Rust adapter is observed through the same reopening the python case gets
  from a real close.
- One reopening is read from places that must agree: the generation is up by
  exactly one, the object behind the transport is another session where that
  object is reachable, and no recovery attempt was scheduled.
- Every declaration is proved again with something that crosses the link now.
  The registrations are the ones made before the fault, so they work only if
  they were replayed on the new session.
- The rebuild hooks of the authority are asserted in one test of their own,
  marked expected to fail. Measured on both implementations: a reopening the
  authority did not ask for replays the declarations but runs neither
  ``on_rebuild`` nor ``on_rebuild_complete``, while the same reopening asked
  through ``authority.reconfigure_connect`` runs both. The passing tests print
  the hook counters so the gap stays visible, and assert everything else, so
  the expected failure is about the hooks alone. The presence consequence is
  measured in the task's report: LivelinessDirectory is corrected by those
  hooks, so a peer that leaves across such a reopening stays online in the
  projection. Follow-up issue #2374; this task writes no fix.
- The companion path, where the authority itself asks for a redial and both
  the new and the old configuration fail, is covered here too, on both
  transports. Measured before writing it: an unreachable or malformed connect
  endpoint does NOT fail ``zenoh.open`` (the session opens and keeps dialling),
  and the only real open failure available is the listen bind. The transport
  under test therefore listens on a ``unixsock-stream`` endpoint, a locator
  shape both validators accept, and the test removes the socket's parent
  directory. The old session closes for the redial, the candidate open cannot
  bind, the fallback open cannot bind either, and the session is degraded. Once
  the directory exists again the background recovery can open a session. The
  authority runs its before hooks on the failed Reconfigure and its completion
  hooks on the RefreshCallbacks that succeeds, so the real
  ``LivelinessDirectory`` must forget a peer that dropped its token during the
  outage. No stand-in session and no port-stealing race: the failing bind is a
  real operating-system error, identical on both implementations.
- Every wait has a deadline.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from pathlib import Path

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.edge.adapters.transport.transport import LivelinessDirectory
from mobe.core.edge.adapters.transport.transport.session_recovery import session_closed
from mobe.core.runtime.ports import KeySpace

from .relay import endpoint, free_port
from .support import ANSWER_SECONDS, Collector, Pair, unique, unique_name, wait_until

CONCURRENT = 8
HOOK_SECONDS = 5.0
RECOVERY_SECONDS = 60.0
HOOK_ISSUE = "#2374"
HOOK_REASON = (
    "#2374: the authority does not run its rebuild hooks after a reopening it did not ask for; "
    "declarations are replayed but on_rebuild and on_rebuild_complete stay at zero."
)


def _publishes(put, key: str, payload: bytes) -> bool:
    put(key, payload)
    return True


def a_pair_that_works(impl: str = "python") -> Pair:
    """A pair on one implementation, with every declaration proved before the fault."""

    target = free_port()
    pair = Pair(impl, dial=endpoint(target), target=target)
    try:
        assert pair.health()["generation"] == 0, "a fresh transport reports generation zero"
        assert all(pair.every_proof("before the fault")), (
            "the pair did not work before the fault; nothing after it can be judged"
        )
        pair.report("before the fault")
    except BaseException:
        pair.close()
        raise
    return pair


def real_session(pair: Pair):
    return pair.transport._native._session


def close_and_prove(pair: Pair) -> object:
    """Close the real session and check that zenoh really closed it.

    Returns the closed session, so the test can show that another one took
    its place.
    """

    session = real_session(pair)
    session.close()
    closed = session.is_closed()
    print(f"  zenoh 1.9.0 reports is_closed on the session that was closed: {closed}", flush=True)
    assert closed, "the real session must report itself closed"
    try:
        session.put("mobe/v1/inbox/actor/message", b"after the close")
    except Exception as error:  # noqa: BLE001 - the text of this error is under test
        text = str(error)
        print(
            f"  zenoh 1.9.0 returned from a put on the closed session: "
            f"{type(error).__name__}: {text!r}",
            flush=True,
        )
        assert session_closed(error), (
            f"the reopen path does not recognise what zenoh returned: {type(error).__name__}: {text!r}"
        )
    else:
        raise AssertionError("a closed session accepted a put; nothing was closed")
    state = pair.health()["state"]
    print(f"  while nothing uses it, the transport reports its session: {state}", flush=True)
    assert state == "closed", "while nothing uses it, the transport must report the session closed"
    return session


def assert_reopened_once(pair: Pair, closed_session: object, generation_before: int, stage: str) -> None:
    health = pair.health()
    assert health["state"] == "open", f"{stage}: the transport is not open"
    assert health["generation"] == generation_before + 1, f"{stage}: generation plus one"
    assert real_session(pair) is not closed_session, f"{stage}: the closed session is still in use"
    assert health["recoveryAttempts"] == 0, f"{stage}: no degraded recovery was scheduled"
    pair.report(stage)


def reopen_native_directly(pair: Pair, stage: str) -> None:
    """Ask the native object for a reopening, behind the authority's back."""

    generation_before = pair.health()["generation"]
    native = pair.transport._native
    started = time.monotonic()
    native.reconfigure_connect(tuple(native.config.connect))
    print(
        f"  the native reconfigure_connect returned after {(time.monotonic() - started) * 1000:.1f} ms",
        flush=True,
    )
    health = pair.health()
    assert health["state"] == "open", f"{stage}: the transport is not open"
    assert health["generation"] == generation_before + 1, f"{stage}: generation plus one"
    assert health["recoveryAttempts"] == 0, f"{stage}: no degraded recovery was scheduled"
    pair.report(stage)


def test_a_real_session_closed_behind_a_used_transport_is_reopened_once() -> None:
    pair = a_pair_that_works()
    try:
        generation_before = pair.health()["generation"]
        closed_session = close_and_prove(pair)

        payload = unique("first-put-after-the-close")
        started = time.monotonic()
        pair.transport.put(pair.peer_inbox, payload)
        print(
            f"  the first put after the close returned after {(time.monotonic() - started) * 1000:.1f} ms",
            flush=True,
        )
        assert_reopened_once(pair, closed_session, generation_before, "after the reopen")
        assert pair.to_peer.wait_for_payload(payload), "the message put right after the close reached the peer"

        assert all(pair.every_proof("after the reopen")), "a declaration did not work after the reopen"
    finally:
        pair.close()


def test_a_declaration_on_the_closed_real_session_also_reopens_once() -> None:
    pair = a_pair_that_works()
    try:
        generation_before = pair.health()["generation"]
        closed_session = close_and_prove(pair)

        keys = KeySpace()
        actor = keys.encode_identity(f"other.{time.time_ns():x}")
        inbox_all = keys.inbox_all(actor)
        inbox = keys.inbox(actor, "message")
        seen = Collector()
        started = time.monotonic()
        registration = pair.transport.subscribe(inbox_all, seen)
        print(
            f"  a subscribe on the closed session returned after {(time.monotonic() - started) * 1000:.1f} ms",
            flush=True,
        )
        assert_reopened_once(pair, closed_session, generation_before, "after the declaration")

        payload = unique("declared-after-the-close")
        assert pair.proof(
            "after the declaration: the subscription declared on the closed session receives",
            lambda: _publishes(pair.peer.put, inbox, payload) and seen.holds(payload),
        ), "the subscription declared on the closed session does not receive"

        assert all(pair.every_proof("after the declaration")), "a declaration did not work after the reopen"
        registration.close()
    finally:
        pair.close()


def test_eight_threads_meeting_the_closed_real_session_cause_one_reopening() -> None:
    pair = a_pair_that_works()
    try:
        generation_before = pair.health()["generation"]
        closed_session = close_and_prove(pair)

        payloads = [unique("concurrent") for _ in range(CONCURRENT)]
        failures: list[BaseException] = []
        started = threading.Barrier(CONCURRENT)

        def publish(payload: bytes) -> None:
            try:
                started.wait(timeout=10.0)
                pair.transport.put(pair.peer_inbox, payload)
            except BaseException as error:  # noqa: BLE001 - collected and reported below
                failures.append(error)

        threads = [threading.Thread(target=publish, args=(payload,)) for payload in payloads]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60.0)
        assert not any(thread.is_alive() for thread in threads), "a publisher did not finish"
        assert not failures, f"some concurrent puts failed: {failures!r}"
        for payload in payloads:
            assert pair.to_peer.wait_for_payload(payload), "a concurrent put did not reach the peer"
        assert_reopened_once(pair, closed_session, generation_before, "after the concurrent reopen")

        assert all(pair.every_proof("after the concurrent reopen")), (
            "a declaration did not work after the reopen"
        )
    finally:
        pair.close()


def test_a_native_reopening_behind_the_rust_authority_replays_every_declaration() -> None:
    pair = a_pair_that_works("rust")
    try:
        reopen_native_directly(pair, "after the native reopening")

        assert all(pair.every_proof("after the native reopening")), (
            "a declaration did not work after the native reopening"
        )
        assert all(pair.messages_both_ways("after the native reopening")), (
            "a message did not arrive after the native reopening"
        )
    finally:
        pair.close()


@pytest.mark.xfail(strict=True, reason=HOOK_REASON)
@pytest.mark.parametrize("mechanism", ["python-real-close", "rust-native-reconfigure"])
def test_the_authority_runs_its_rebuild_hooks_after_a_reopening_it_did_not_ask_for(
    mechanism: str,
) -> None:
    pair = a_pair_that_works("python" if mechanism == "python-real-close" else "rust")
    try:
        if mechanism == "python-real-close":
            generation_before = pair.health()["generation"]
            closed_session = close_and_prove(pair)
            pair.transport.put(pair.peer_inbox, unique("wake-the-reopen"))
            assert_reopened_once(pair, closed_session, generation_before, "before the hook check")
        else:
            reopen_native_directly(pair, "before the hook check")
        assert all(pair.every_proof("before the hook check")), (
            "a declaration did not work; this expected failure would not be about the hooks"
        )
        print(f"  hook counters right after the reopening: {pair.hooks.counts()}", flush=True)
        arrived = wait_until(lambda: pair.hooks.counts() == (1, 1), timeout=HOOK_SECONDS)
        print(
            f"  hook counters after {HOOK_SECONDS:.0f}s: {pair.hooks.counts()}",
            flush=True,
        )
        assert arrived, (
            f"neither rebuild hook ran within {HOOK_SECONDS:.0f}s of a reopening the authority "
            f"did not ask for: {pair.hooks.counts()}"
        )
    finally:
        pair.close()


def test_a_redial_that_fails_on_both_configurations_recovers_and_forgets_a_departed_peer(
    impl: str,
) -> None:
    socket_dir = Path(tempfile.mkdtemp(prefix="mobe-reopen-"))
    socket_file = socket_dir / "session.sock"
    listen = (f"unixsock-stream/{socket_file}",)
    target = free_port()
    pair = Pair(impl, dial=endpoint(target), target=target, listen=listen)
    directory = LivelinessDirectory(pair.transport, actor_host_fallback=standalone_actor_host_registry)
    departed = unique_name("departed")
    departed_key = pair.keys.actor_liveliness(departed)
    token = None
    try:
        assert all(pair.every_proof("before the redial")), "the pair does not work before the redial"
        assert socket_file.exists(), "the transport is not listening on its unix socket"
        token = pair.peer.declare_liveliness(departed_key)
        assert pair.proof(
            "before the redial: the directory sees the peer's actor online",
            lambda: directory.actor_online(departed),
        ), "the directory never saw the actor; the case cannot be measured"
        generation_before = pair.health()["generation"]
        pair.report("before the redial")

        shutil.rmtree(socket_dir)
        assert not socket_dir.exists(), "the socket's parent directory is still there"
        print(f"  the listen socket's parent directory was removed: {socket_dir.name}", flush=True)
        started = time.monotonic()
        with pytest.raises(Exception) as failure:
            pair.transport.reconfigure_connect((endpoint(target),))
        message = str(failure.value)
        print(
            f"  the redial failed after {(time.monotonic() - started):.2f}s: "
            f"{type(failure.value).__name__}: {message}",
            flush=True,
        )
        assert "requested open" in message, "the requested configuration's failure is not reported"
        assert "fallback open" in message, "the old configuration's failure is not reported"
        health = pair.health()
        print(f"  after the failed redial: {health}", flush=True)
        assert health["state"] == "degraded", "both opens failed, so the session must be degraded"
        pair.report("after the failed redial")
        assert pair.hooks.counts()[0] >= 1, "a failed reconfigure must run the before hooks"

        token.close()
        token = None
        print("  the peer dropped the watched actor's token during the outage", flush=True)
        socket_dir.mkdir()
        print("  the listen socket's parent directory exists again", flush=True)

        assert wait_until(
            lambda: pair.health()["state"] == "open" and pair.hooks.counts()[1] >= 1,
            timeout=RECOVERY_SECONDS,
        ), (
            f"no background recovery within {RECOVERY_SECONDS:.0f}s: "
            f"health={pair.health()} hooks={pair.hooks.counts()}"
        )
        pair.report("after the background recovery")
        assert pair.health()["generation"] > generation_before, "the recovery did not reopen the session"
        assert pair.proof(
            "after the recovery: the transport listens on its unix socket again",
            socket_file.exists,
        ), "the recovered session did not bind its listen endpoint"
        assert all(pair.every_proof("after the recovery")), "a declaration does not work after the recovery"

        def offline() -> bool:
            return (
                not directory.actor_online(departed)
                and departed not in directory.presence_projection().actors
            )

        assert pair.proof("after the recovery: the departed actor is offline in the directory", offline), (
            "a peer that left during the outage is still online after the recovery"
        )
        assert all(pair.messages_both_ways("after the recovery")), "messages do not flow after the recovery"
        assert offline(), "the departed actor came back online while other traffic flowed"
        assert pair.transport.get_liveliness(departed_key, timeout=ANSWER_SECONDS) == [], (
            "the departed actor still answers a liveliness query; it did not really leave"
        )
        print(f"  the directory at the end: {directory.presence_projection().actors}", flush=True)
    finally:
        if token is not None:
            token.close()
        directory.close()
        pair.close()
        shutil.rmtree(socket_dir, ignore_errors=True)
