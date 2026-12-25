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
  crates/mobe-transport/tests/recovery/real/closed.rs.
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
  marked expected to fail with ``raises=MissingRebuildHooks``. That exception
  is raised only when both counters are still zero after every other assertion
  passed; a partial, duplicated or reordered hook run is an ordinary failure,
  so the expected failure cannot hide a different defect. The hooks record
  their order, which is printed either way. Measured on both implementations:
  a reopening the authority did not ask for replays the declarations but runs
  neither ``on_rebuild`` nor ``on_rebuild_complete``, while the same reopening
  asked through ``authority.reconfigure_connect`` runs both. The presence
  consequence is measured in the task's report: LivelinessDirectory is
  corrected by those hooks, so a peer that leaves across such a reopening
  stays online in the projection. Follow-up issue #2374; this task writes no
  fix.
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
- That redial test watches three peers: one the transport dials (staying), and
  two that dial the transport's own unix listen endpoint, of which one leaves
  (departed) and one stays (inbound). All three are direct peers of the
  transport rather than neighbours through a third session, and all three are
  seen online before the fault. The redial asks for a connect target that
  differs from the old one. The failure message must carry the bind error of
  the requested open and of the fallback open, and the recovered session must
  hold the restored (old) configuration. The departing peer closes before the
  socket directory is recreated.
- After the background recovery the order of the assertions matters. First a
  living peer that dials the transport must be online, in the projection and
  answering a liveliness query, waited for with a deadline: only then is the
  inbound side live, so an absence on that same link means something. Then the
  staying peer on the dialled link gets the same three assertions. Only then
  must the departed peer be absent from all three, and "never present" is
  polled for a fixed window of two maximum redial periods
  (``2 * CONNECT_RETRY_MAX_MS``), one sighting failing the test, with both
  living peers required to stay present through the window. A first true poll
  alone would pass before a living peer had time to redial.
- The unix socket path is kept short (a socket path is limited to about 108
  bytes), and the test is skipped on Windows, where a unix socket listen
  endpoint does not exist.
- Every wait has a deadline. Cleanup goes through an ExitStack, so sessions,
  tokens, the directory and the socket directory are released however a test
  ends.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.edge.adapters.transport.transport import LivelinessDirectory
from mobe.core.edge.adapters.transport.transport.session_recovery import session_closed
from mobe.core.runtime.ports import KeySpace

from .conftest import CONNECT_RETRY_MAX_MS, open_session
from .relay import endpoint, free_port
from .support import ANSWER_SECONDS, POLL_SECONDS, Collector, Pair, closing, unique, unique_name, wait_until

CONCURRENT = 8
HOOK_SECONDS = 5.0
RECOVERY_SECONDS = 60.0
HOOK_ISSUE = "#2374"
HOOK_REASON = (
    "#2374: the authority does not run its rebuild hooks after a reopening it did not ask for; "
    "declarations are replayed but on_rebuild and on_rebuild_complete stay at zero."
)
SOCKET_PATH_LIMIT = 100


class MissingRebuildHooks(AssertionError):
    """Both rebuild hook counters stayed at zero; the only expected failure."""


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
    with ExitStack() as cleanup:
        pair = cleanup.enter_context(closing(a_pair_that_works()))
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


def test_a_declaration_on_the_closed_real_session_also_reopens_once() -> None:
    with ExitStack() as cleanup:
        pair = cleanup.enter_context(closing(a_pair_that_works()))
        generation_before = pair.health()["generation"]
        closed_session = close_and_prove(pair)

        keys = KeySpace()
        actor = keys.encode_identity(f"other.{time.time_ns():x}")
        inbox_all = keys.inbox_all(actor)
        inbox = keys.inbox(actor, "message")
        seen = Collector()
        started = time.monotonic()
        registration = pair.transport.subscribe(inbox_all, seen)
        cleanup.callback(registration.close)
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


def test_eight_threads_meeting_the_closed_real_session_cause_one_reopening() -> None:
    with ExitStack() as cleanup:
        pair = cleanup.enter_context(closing(a_pair_that_works()))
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


def test_a_native_reopening_behind_the_rust_authority_replays_every_declaration() -> None:
    with ExitStack() as cleanup:
        pair = cleanup.enter_context(closing(a_pair_that_works("rust")))
        reopen_native_directly(pair, "after the native reopening")

        assert all(pair.every_proof("after the native reopening")), (
            "a declaration did not work after the native reopening"
        )
        assert all(pair.messages_both_ways("after the native reopening")), (
            "a message did not arrive after the native reopening"
        )


@pytest.mark.xfail(strict=True, raises=MissingRebuildHooks, reason=HOOK_REASON)
@pytest.mark.parametrize("mechanism", ["python-real-close", "rust-native-reconfigure"])
def test_the_authority_runs_its_rebuild_hooks_after_a_reopening_it_did_not_ask_for(
    mechanism: str,
) -> None:
    with ExitStack() as cleanup:
        pair = cleanup.enter_context(
            closing(a_pair_that_works("python" if mechanism == "python-real-close" else "rust"))
        )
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
        wait_until(lambda: pair.hooks.counts() == (1, 1), timeout=HOOK_SECONDS)
        counts = pair.hooks.counts()
        order = pair.hooks.order()
        print(f"  hook counters after {HOOK_SECONDS:.0f}s: {counts}, order: {order}", flush=True)
        if counts == (0, 0):
            raise MissingRebuildHooks(
                f"neither rebuild hook ran within {HOOK_SECONDS:.0f}s of a reopening the authority "
                f"did not ask for: {counts}"
            )
        assert counts == (1, 1), f"the rebuild hooks ran partially or twice: {counts}, order {order}"
        assert order == ["before", "after"], f"the rebuild hooks ran out of order: {order}"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the failing listen endpoint is a unix socket, which Windows does not have",
)
def test_a_redial_that_fails_on_both_configurations_recovers_and_forgets_a_departed_peer(
    impl: str,
) -> None:
    with ExitStack() as cleanup:
        socket_dir = Path(tempfile.mkdtemp(prefix="zr-"))
        cleanup.callback(shutil.rmtree, socket_dir, True)
        socket_file = socket_dir / "s.sock"
        assert len(os.fsencode(socket_file)) < SOCKET_PATH_LIMIT, (
            f"the unix socket path is too long to bind: {len(os.fsencode(socket_file))} bytes"
        )
        listen = (f"unixsock-stream/{socket_file}",)
        old_target = free_port()
        new_target = free_port()
        while new_target == old_target:
            new_target = free_port()
        pair = cleanup.enter_context(
            closing(Pair(impl, dial=endpoint(old_target), target=old_target, listen=listen))
        )
        directory = cleanup.enter_context(
            closing(LivelinessDirectory(pair.transport, actor_host_fallback=standalone_actor_host_registry))
        )
        staying = unique_name("staying")
        departed = unique_name("departed")
        staying_key = pair.keys.actor_liveliness(staying)
        departed_key = pair.keys.actor_liveliness(departed)
        departing = open_session(impl, connect=listen)
        departing_closed = False

        def close_departing() -> None:
            nonlocal departing_closed
            if not departing_closed:
                departing_closed = True
                departing.close()

        cleanup.callback(close_departing)
        departed_token = departing.declare_liveliness(departed_key)

        def close_departed_token() -> None:
            if not departing_closed:
                departed_token.close()

        cleanup.callback(close_departed_token)
        cleanup.enter_context(closing(pair.peer.declare_liveliness(staying_key)))
        inbound = cleanup.enter_context(closing(open_session(impl, connect=listen)))
        inbound_actor = unique_name("inbound")
        inbound_key = pair.keys.actor_liveliness(inbound_actor)
        cleanup.enter_context(closing(inbound.declare_liveliness(inbound_key)))

        def present(actor: str, key: str) -> bool:
            return (
                directory.actor_online(actor)
                and actor in directory.presence_projection().actors
                and [sample.key for sample in pair.transport.get_liveliness(key, timeout=ANSWER_SECONDS)]
                == [key]
            )

        def absent(actor: str, key: str) -> bool:
            return (
                not directory.actor_online(actor)
                and actor not in directory.presence_projection().actors
                and pair.transport.get_liveliness(key, timeout=ANSWER_SECONDS) == []
            )

        assert all(pair.every_proof("before the redial")), "the pair does not work before the redial"
        assert socket_file.exists(), "the transport is not listening on its unix socket"
        for stage, actor in (("staying", staying), ("departed", departed), ("inbound", inbound_actor)):
            assert pair.proof(
                f"before the redial: the directory sees the {stage} peer online",
                lambda actor=actor: directory.actor_online(actor),
            ), f"the directory never saw the {stage} peer; the case cannot be measured"
        generation_before = pair.health()["generation"]
        pair.report("before the redial")

        shutil.rmtree(socket_dir)
        assert not socket_dir.exists(), "the socket's parent directory is still there"
        print(f"  the listen socket's parent directory was removed: {socket_dir.name}", flush=True)
        started = time.monotonic()
        with pytest.raises(Exception) as failure:
            pair.transport.reconfigure_connect((endpoint(new_target),))
        message = str(failure.value)
        print(
            f"  the redial failed after {(time.monotonic() - started):.2f}s: "
            f"{type(failure.value).__name__}: {message}",
            flush=True,
        )
        bind_error = f"Can not create a new UnixSocketStream listener on {socket_file}"
        assert "requested open" in message, "the requested configuration's failure is not reported"
        assert "fallback open" in message, "the old configuration's failure is not reported"
        requested, _, fallback = message.partition("fallback open")
        assert bind_error in requested, "the requested open did not fail with the real bind error"
        assert bind_error in fallback, "the fallback open did not fail with the real bind error"
        health = pair.health()
        print(f"  after the failed redial: {health}", flush=True)
        assert health["state"] == "degraded", "both opens failed, so the session must be degraded"
        pair.report("after the failed redial")
        assert pair.hooks.counts()[0] >= 1, "a failed reconfigure must run the before hooks"

        close_departing()
        print("  the departing peer closed its session during the outage", flush=True)
        socket_dir.mkdir(mode=0o700)
        print("  the listen socket's parent directory exists again", flush=True)

        def recovered() -> bool:
            projection = pair.transport.projection()
            return (
                pair.health()["state"] == "open"
                and pair.hooks.counts()[1] >= 1
                and not projection.closed
                and projection.callbacks_complete
            )

        assert wait_until(recovered, timeout=RECOVERY_SECONDS), (
            f"no background recovery with current callbacks within {RECOVERY_SECONDS:.0f}s: "
            f"health={pair.health()} hooks={pair.hooks.counts()} projection={pair.transport.projection()}"
        )
        pair.report("after the background recovery")
        assert pair.health()["generation"] > generation_before, "the recovery did not reopen the session"
        restored = tuple(pair.transport._native.config.connect)
        print(f"  the recovered session's connect configuration: {restored}", flush=True)
        assert restored == (endpoint(old_target),), (
            f"the recovery did not restore the old configuration: {restored}"
        )
        assert pair.proof(
            "after the recovery: the transport listens on its unix socket again",
            socket_file.exists,
        ), "the recovered session did not bind its listen endpoint"
        assert all(pair.every_proof("after the recovery")), "a declaration does not work after the recovery"

        assert pair.proof(
            "after the recovery: a living peer that dials the transport is online, projected and answering",
            lambda: present(inbound_actor, inbound_key),
        ), (
            "the inbound peer never became visible again, so the inbound side is not live; "
            "an absent peer on that same link would prove nothing"
        )

        assert pair.proof(
            "after the recovery: the staying peer is online in the directory",
            lambda: directory.actor_online(staying),
        ), "the peer that stayed is not online after the recovery"
        assert staying in directory.presence_projection().actors, "the staying peer is not in the projection"
        assert [sample.key for sample in pair.transport.get_liveliness(staying_key, timeout=ANSWER_SECONDS)] == [
            staying_key
        ], "the staying peer does not answer a liveliness query"

        assert pair.proof(
            "after the recovery: the departed peer is absent everywhere",
            lambda: absent(departed, departed_key),
        ), "a peer that left during the outage is still present after the recovery"

        window = 2 * CONNECT_RETRY_MAX_MS / 1000
        deadline = time.monotonic() + window
        seen_again = False
        living: dict[str, bool] = {"inbound": True, "staying": True}
        while time.monotonic() < deadline and not seen_again and all(living.values()):
            seen_again = not absent(departed, departed_key)
            living = {
                "inbound": present(inbound_actor, inbound_key),
                "staying": present(staying, staying_key),
            }
            if not seen_again and all(living.values()):
                time.sleep(POLL_SECONDS)
        assert not seen_again, (
            "the departed peer was seen again during the never-present watch that followed the first "
            "absence check"
        )
        assert all(living.values()), f"a living peer went away during the never-present watch: {living}"
        print(
            f"  the departed peer was watched for {window:.2f}s, two maximum redial periods of "
            f"{CONNECT_RETRY_MAX_MS} ms, and both living peers were present at every poll: {living}",
            flush=True,
        )
        assert all(pair.messages_both_ways("after the recovery")), "messages do not flow after the recovery"
        assert absent(departed, departed_key), "the departed peer came back while other traffic flowed"
        assert present(staying, staying_key), "the staying peer went away while traffic flowed"
        assert present(inbound_actor, inbound_key), "the inbound peer went away while traffic flowed"
        print(f"  the directory at the end: {directory.presence_projection().actors}", flush=True)
