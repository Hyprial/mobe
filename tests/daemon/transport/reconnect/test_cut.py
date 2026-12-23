"""Part 1 of #2271 at the transport level: the connection between two real
zenoh sessions is cut for a while and then restored, and nothing is restarted.

Decision record (file header; no inline comments by repository rule):
- The fault is real. The dialing transport connects to a relay written in the
  test (``relay.py``) and the relay connects to the listening peer. No firewall
  and no network setting is touched. The cut is silent: the relay goes on
  reading from both sockets and drops every byte, so neither session is told
  that the connection is gone and the link ends only when the lease runs out.
- The sessions use a lease of two seconds. The cut lasts the lease, one
  keep-alive interval (a quarter of the lease) and a margin.
- The lease is measured from the last byte the relay forwarded, not from the
  cut, and with no timing margin: each session closes its side no earlier than
  one lease after the last byte it received, and the relay's write guard makes
  the last forwarded byte the last byte either session could have received.
  How long the cut itself lasted is asserted separately.
- The output is the evidence that the cut happened, in this order:
  1. before the cut, the relay carried bytes in both directions and every
     declaration worked;
  2. right after the cut, the relay refuses connections and a message from each
     side reached neither side, each given a bounded wait;
  3. the lease ran out: both sessions closed their side of the connection,
     which the relay sees as an end of stream, and the relay forwarded nothing
     and dropped something;
  4. still cut, a second message from each side reached neither side;
  5. after the restore exactly one new connection reached the relay, the relay
     carried bytes in both directions again, and every declaration worked
     again: subscriptions, a queryable, a query handler, a liveliness token and
     two liveliness observers.
- A test that did not prove the cut happened counts as not run, so every step
  is asserted, not only printed. The implementation, the generation, the
  recovery attempts and the rebuild hooks are printed: they say which transport
  really ran and which mechanism healed the link, zenoh's own redial or a
  reopen of the session, and the test does not assume one.
- Every wait has a deadline. No sleep is used to wait for a condition.
- Cleanup goes through an ExitStack, so the relay and both sessions are closed
  however the test ends.

The companion redial path, where the authority asks for a redial and both the
new and the old configuration fail to open, lives in
``test_closed_session.py``: it needs a listen endpoint whose failure the test
controls, not a cut.
"""

from __future__ import annotations

from contextlib import ExitStack

from .conftest import LEASE_MS
from .relay import Relay, free_port, nothing_listens
from .support import Pair, closing, snapshot_text

KEEP_ALIVE_MS = LEASE_MS // 4
CUT_MARGIN_MS = 2_000
CUT_MS = LEASE_MS + KEEP_ALIVE_MS + CUT_MARGIN_MS
CLOSE_MARGIN_SECONDS = 5.0


def _cut_for_longer_than_the_lease(relay: Relay) -> None:
    """The cut lasts longer than the lease; the sessions must close the connection."""

    cut_seconds = CUT_MS / 1000
    closed = relay.wait_until(
        "the lease ran out on both sides: both sessions closed their side of the connection",
        lambda snapshot: snapshot.open == 0,
        timeout=cut_seconds + CLOSE_MARGIN_SECONDS,
    )
    idle = relay.idle_at_close()
    print(
        f"  both sessions closed their side of the connection {idle}s after the last "
        f"forwarded byte (the lease is {LEASE_MS} ms), {relay.seconds_closed_after_cut()}s after the cut",
        flush=True,
    )
    assert closed is not None, "a session kept its side of the connection open"
    assert idle is not None and idle >= LEASE_MS / 1000, (
        "the connection closed less than a lease after the last forwarded byte: was the cut silent?"
    )
    assert relay.wait_until(
        f"the cut has lasted {cut_seconds}s",
        lambda _snapshot: relay.seconds_since_cut() >= cut_seconds,
        timeout=CLOSE_MARGIN_SECONDS,
    ) is not None, "the cut did not last long enough"


def test_a_cut_between_two_real_sessions_that_outlasts_the_lease_heals_without_a_restart(
    impl: str,
) -> None:
    target = free_port()
    with ExitStack() as cleanup:
        relay = cleanup.enter_context(closing(Relay(target)))
        pair = cleanup.enter_context(closing(Pair(impl, dial=relay.endpoint(), target=target)))
        print(
            f"the transport ({impl}) dials the relay on port {relay.port} and the relay dials the peer "
            f"on port {relay.target_port}",
            flush=True,
        )
        assert relay.wait_until(
            "the dialing session is connected",
            lambda snapshot: snapshot.open == 1,
            timeout=10.0,
        ) is not None, "the transport never connected to the relay"
        before = relay.snapshot()
        print(snapshot_text("before the cut", before), flush=True)
        assert before.connections == 1, "exactly one connection before the cut"
        assert before.open == 1, "that connection is open"
        assert before.to_listening > 0 and before.from_listening > 0, (
            "the relay carried traffic in both directions"
        )
        pair.report("before the cut")
        assert all(pair.every_proof("before the cut")), "the pair does not work before the cut"

        relay.cut()
        at_cut = relay.at_cut
        print("the relay is cut: it does not listen and drops every byte", flush=True)
        print(snapshot_text("at the cut", at_cut), flush=True)
        assert at_cut.open == 1, "the connection that was black-holed is open"
        assert nothing_listens(relay.port), "the relay still listens after the cut"

        right_after = pair.silent_both_ways("right after the cut")
        assert all(right_after), "a message passed during the cut, right after it"

        _cut_for_longer_than_the_lease(relay)
        during = relay.snapshot()
        print(snapshot_text("during the cut", during), flush=True)
        print(f"  the cut has lasted {relay.seconds_since_cut():.1f}s when it is restored", flush=True)
        assert during.connections == at_cut.connections, "no new connection during the cut"
        assert during.forwarded == at_cut.forwarded, "the relay forwarded nothing during the cut"
        assert during.discarded > at_cut.discarded, (
            "the relay dropped nothing, so nothing was sent during the cut"
        )

        still_cut = pair.silent_both_ways("after the lease ran out, still cut")
        assert all(still_cut), "a message passed during the cut, after the lease ran out"
        pair.report("during the cut")

        relay.restore()
        print(f"the relay listens again on port {relay.port}", flush=True)
        assert relay.wait_until(
            "the dialing session connects to the relay again",
            lambda snapshot: snapshot.connections > during.connections,
            timeout=30.0,
        ) is not None, "no new connection after the restore"
        print(f"  a new connection reached the relay {relay.seconds_since_restore():.3f}s after the restore", flush=True)
        pair.report("after the restore")
        assert all(pair.every_proof("after the restore")), (
            "a declaration does not work after the restore"
        )
        carried = relay.wait_until(
            "the relay carries bytes in both directions again",
            lambda snapshot: snapshot.to_listening > during.to_listening
            and snapshot.from_listening > during.from_listening,
            timeout=30.0,
        )
        after = relay.snapshot()
        print(snapshot_text("after the restore", after), flush=True)
        assert after.connections == at_cut.connections + 1, "exactly one new connection"
        assert after.open == 1, "one connection is open again"
        assert carried is not None, (
            f"the new connection carried nothing: {after} against {during} during the cut"
        )
        assert after.discarded == during.discarded, "the black-holed connection came back to life"
        end = relay.snapshot()
        print(snapshot_text("at the end", end), flush=True)
        assert end.open == 1, "one connection is open at the end"
        assert end.connections == after.connections, "no second reconnect"
