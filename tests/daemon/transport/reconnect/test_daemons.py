"""Part 1 of #2271 with two real daemons on Linux: the link between them is cut
for longer than the lease and then restored, and neither daemon is restarted.

Decision record (file header; no inline comments by repository rule):
- The daemons are real processes, started by the repository's own isolated
  runner (``contract/e2e/_daemon_runner.IsolatedDaemon``): ``mobe init
  --no-service --json``, an isolated ``MOBE_HOME`` per daemon, a separate
  ``HOME`` per daemon, ``MOBE_NETWORK_ISOLATED=1`` and
  ``MOBE_SERVICE_AUTOINSTALL=0``. The runner refuses a daemon that does not
  report itself isolated, and it never touches a user service or a production
  home. The executable is the one of this checkout's virtual environment, so
  the daemons run the transport this task tests.
- Both daemons run the implementation the ``impl`` fixture names, on python
  and on rust. The fixture's value is put into each daemon's own environment,
  and after the start each daemon's live ``mobe ps`` output must report that
  implementation in ``zenoh.transport.impl``; the value is printed. Reading
  the test process's own environment would not prove anything: the package
  conftest deletes ``MOBE_TRANSPORT_IMPL`` before a daemon test could read it.
  Each daemon's process id is read from its own state file before the cut and
  compared after it, so "without a restart" is asserted, not assumed.
- The fault is the same real relay as the transport-level test
  (``relay.py``): the right daemon dials the relay, the relay dials the left
  daemon, and the cut silently drops every byte until the lease runs out. No
  firewall and no network setting is touched. The daemons get the same short
  lease as the transport tests through ``MOBE_ZENOH_LEASE_MS``, and fast
  redials through the retry variables the product reads.
- Messages are real product messages between actors registered with
  ``agent.create``: sent with ``mobe message send``, read from the receiver's
  durable inbox with ``message.pending.list`` and ``message.query``, and
  acknowledged with ``message.ack``. During the cut each receiver's pending
  list must stay empty, which does not depend on whether the sender accepted
  the message into its outbox. After the restore, the messages accepted during
  the cut must arrive, and new messages must arrive both ways. A send during
  the cut may be refused, which is reported separately; the backlog claim is
  made only for deliveries the send really accepted, and at least one such
  delivery is required, so the claim cannot be vacuously true.
- Online declarations are read the way an operator reads them: the remote
  actor appears in ``mobe message targets``. Queries are read through the
  delivery-status pull (``mobe message delivery status``), which asks the
  other holders over the mesh for the terminal record of one message. That
  answer echoes the asked message id even when nothing was found, so the
  assertion requires a ``fetched`` record for that id whose holder is one of
  the mesh holders the answer names and is NOT the asking daemon, with at
  least one mesh responder other than the asking daemon. An echoed id, or a
  record the asking daemon holds itself, does not pass.
- Both daemons are stopped at the end and the stop is printed, including the
  runner's full teardown boundary (the daemon lock is free). Cleanup goes
  through an ExitStack, so the daemons, the relay and the temporary root are
  dealt with however the test ends. If a stop fails, the ``sigterm`` fallback
  is guarded: it signals only while the daemon's lock is still held and the
  pid in its state file is the pid recorded right after that daemon's start,
  and it never signals a daemon that never started. The daemon's folder is
  kept for forensics instead of deleted, and the failure is raised.
- Linux only: the issue's acceptance asks for one run with two isolated
  daemons on Linux and an honest UNKNOWN for macOS and Windows. Skipping on
  another platform is that UNKNOWN, not a pass.
- Every wait has a deadline; the non-arrival windows are bounded.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from mobe.kernel import ProcessFileLock

from .conftest import CONNECT_RETRY_INITIAL_MS, CONNECT_RETRY_MAX_MS, LEASE_MS
from .relay import Relay, endpoint, free_port, nothing_listens
from .support import closing, snapshot_text
from .test_cut import _cut_for_longer_than_the_lease

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contract.e2e._daemon_runner import IsolatedDaemon, mobe_executable  # noqa: E402

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="the two-daemon acceptance run is proven on Linux; macOS and Windows are UNKNOWN",
)

OWNER = "reopen-owner"
SEND_SECONDS = 90.0
SILENCE_SECONDS = 3.0
RECOVER_SECONDS = 120.0


def label(prefix: str) -> str:
    return f"{prefix}-{time.time_ns():x}"


def pending_ids(daemon: IsolatedDaemon, actor: str) -> list[str]:
    value = daemon.request("message.pending.list", {"from": actor})
    return [
        str(item["messageId"])
        for item in value.get("messages", [])
        if isinstance(item, dict) and isinstance(item.get("messageId"), str)
    ]


def register(daemon: IsolatedDaemon, name: str) -> str:
    answer = daemon.request("agent.create", {"name": name})
    agent = answer.get("agent")
    if not isinstance(agent, dict) or answer.get("created") is not True or not isinstance(agent.get("uri"), str):
        raise AssertionError(f"agent.create failed: {answer}")
    return str(agent["uri"])


def send(daemon: IsolatedDaemon, sender: str, target: str, text: str, *, exits=(0,)) -> dict:
    return daemon.command(
        "message", "send", "--from", sender, "--to", target,
        "--summary", text, text, "--json",
        exits=exits, timeout=SEND_SECONDS,
    )


def visible(daemon: IsolatedDaemon, actor: str) -> None:
    daemon.wait(
        lambda: daemon.command("message", "targets", "--json"),
        lambda value: any(
            isinstance(item, dict) and item.get("actor") == actor
            for item in value.get("targets", [])
        ),
        timeout=RECOVER_SECONDS,
    )


def receive(daemon: IsolatedDaemon, actor: str, message_id: str, text: str) -> None:
    def arrived() -> bool:
        return message_id in pending_ids(daemon, actor)

    deadline = time.monotonic() + RECOVER_SECONDS
    while not arrived():
        if time.monotonic() >= deadline:
            raise AssertionError(f"message {message_id} did not reach {actor}: {pending_ids(daemon, actor)}")
        time.sleep(0.2)
    shown = daemon.request("message.query", {"actor": actor, "view": "inbox"})["entries"]
    body = next((item for item in shown if item.get("messageId") == message_id), None)
    if not isinstance(body, dict) or body.get("message") != text:
        raise AssertionError(f"delivered body mismatch: {body}")
    result = daemon.request("message.ack", {"from": actor, "messageId": message_id})
    if result.get("acknowledged") is not True:
        raise AssertionError(f"acknowledgement failed: {result}")
    print(f"  {actor} received and acknowledged {text}", flush=True)


def still_nothing(daemon: IsolatedDaemon, actor: str, stage: str) -> None:
    deadline = time.monotonic() + SILENCE_SECONDS
    while time.monotonic() < deadline:
        pending = pending_ids(daemon, actor)
        if pending:
            raise AssertionError(f"{stage}: a message reached {actor} during the cut: {pending}")
        time.sleep(0.2)
    print(f"  {stage}: nothing reached {actor} for {SILENCE_SECONDS:.0f}s", flush=True)


def delivery_query(daemon: IsolatedDaemon, sender: str, message_id: str) -> None:
    """Require a fetched record from another holder, not an echoed message id."""

    result = daemon.command(
        "message", "delivery", "status", "--from", sender, "--message-id", message_id,
        "--json", timeout=60.0,
    )
    diagnostics = result.get("diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    holders = {str(holder) for holder in diagnostics.get("meshHolders") or []}
    responders = {str(holder) for holder in diagnostics.get("meshResponders") or []}
    raw_records = result.get("records")
    records = [item for item in raw_records or [] if isinstance(item, dict)]
    fetched = [
        item
        for item in records
        if item.get("messageId") == message_id
        and item.get("state") == "fetched"
        and str(item.get("holder")) in holders
        and str(item.get("holder")) != daemon.node_id
    ]
    other_responders = responders - {daemon.node_id}
    if result.get("ok") is not True or not fetched or not other_responders:
        raise AssertionError(
            f"the delivery-status query did not fetch {message_id} from a holder other than "
            f"{daemon.node_id}: {json.dumps(result)[:2000]}"
        )
    print(
        f"  the delivery-status query on {sender} fetched {message_id} from holder "
        f"{fetched[0].get('holder')}; other mesh responders: {sorted(other_responders)}",
        flush=True,
    )


def isolated(root: Path, node: str, impl: str, *, listen: str | None, connect: str | None) -> IsolatedDaemon:
    daemon = IsolatedDaemon(mobe_executable(), root, node, listen=listen, connect=connect)
    home = root / "user-home"
    home.mkdir(parents=True, exist_ok=True)
    daemon.env["HOME"] = str(home)
    daemon.env["MOBE_OWNER"] = OWNER
    daemon.env["MOBE_ZENOH_LEASE_MS"] = str(LEASE_MS)
    daemon.env["MOBE_ZENOH_CONNECT_RETRY_INITIAL_MS"] = str(CONNECT_RETRY_INITIAL_MS)
    daemon.env["MOBE_ZENOH_CONNECT_RETRY_MAX_MS"] = str(CONNECT_RETRY_MAX_MS)
    daemon.env["MOBE_TRANSPORT_IMPL"] = impl
    return daemon


def daemon_pid(daemon: IsolatedDaemon) -> int:
    metadata = json.loads((daemon.root / "state" / "daemon.json").read_text(encoding="utf-8"))
    pid = metadata.get("pid")
    assert isinstance(pid, int) and pid > 0, f"the daemon's state file names no pid: {metadata}"
    return pid


def running_transport(daemon: IsolatedDaemon, impl: str) -> None:
    """Assert from the live daemon which transport implementation it runs."""

    status = daemon.ps()
    info = status.get("zenoh", {}).get("transport", {})
    print(f"  {daemon.node_id}: ps zenoh.transport={json.dumps(info)}", flush=True)
    assert info.get("impl") == impl, f"{daemon.node_id} runs {info.get('impl')}, not {impl}"


def stop_and_show(daemon: IsolatedDaemon) -> None:
    daemon.stop()
    daemon.wait_stopped(timeout=60.0)
    print(f"  {daemon.node_id}: daemon stopped and its lock is free", flush=True)


def guarded_sigterm(daemon: IsolatedDaemon, recorded_pids: dict[str, int]) -> None:
    """Signal only the process this test started, while it still holds its lock."""

    expected = recorded_pids.get(daemon.node_id)
    if expected is None:
        print(f"  {daemon.node_id}: no recorded pid (it never started), so nothing is signalled", flush=True)
        return
    lock = ProcessFileLock(daemon.root / "state" / "daemon.lock")
    state = lock.probe()
    print(f"  {daemon.node_id}: the fallback sees its daemon lock {state}", flush=True)
    if state != "held":
        print(f"  {daemon.node_id}: its lock is {state}, so no signal is sent", flush=True)
        return
    try:
        current = daemon_pid(daemon)
    except (OSError, ValueError, AssertionError) as error:
        print(f"  {daemon.node_id}: its pid cannot be confirmed ({error}), no signal", flush=True)
        return
    if current != expected:
        print(f"  {daemon.node_id}: pid {current} is not the started pid {expected}, no signal", flush=True)
        return
    daemon.sigterm()
    daemon.wait_stopped(timeout=60.0)
    print(f"  {daemon.node_id}: stopped through the guarded sigterm fallback", flush=True)


def test_two_isolated_daemons_recover_from_a_real_cut_without_a_restart(
    impl: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MOBE_E2E_EXPECT_SHA", raising=False)
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    executable = Path(sys.executable).with_name("mobe")
    assert executable.exists(), f"this checkout's mobe executable is missing: {executable}"
    monkeypatch.setenv("MOBE_BIN", str(executable))
    stop_failures: list[Exception] = []
    recorded_pids: dict[str, int] = {}
    keep_root = False
    with ExitStack() as cleanup:
        root = Path(tempfile.mkdtemp(prefix="mobe-reopen-daemons-"))

        def remove_root() -> None:
            if keep_root:
                print(f"  a daemon stop failed, so its folder was kept: {root}", flush=True)
            else:
                shutil.rmtree(root, ignore_errors=True)

        cleanup.callback(remove_root)
        target = free_port()
        relay = cleanup.enter_context(closing(Relay(target)))
        left = isolated(root / "left", "reopen-left", impl, listen=endpoint(target), connect=None)
        right = isolated(root / "right", "reopen-right", impl, listen=None, connect=relay.endpoint())

        def stop_daemons() -> None:
            nonlocal keep_root
            for daemon in (right, left):
                try:
                    stop_and_show(daemon)
                except Exception as error:  # noqa: BLE001 - both stops are attempted and reported
                    keep_root = True
                    stop_failures.append(error)
                    print(f"  {daemon.node_id}: stop failed: {error}", flush=True)
                    try:
                        guarded_sigterm(daemon, recorded_pids)
                    except Exception as fallback:  # noqa: BLE001 - reported, not hidden
                        print(f"  {daemon.node_id}: the sigterm fallback failed: {fallback}", flush=True)

        cleanup.callback(stop_daemons)
        print(
            f"the right daemon ({impl}) dials the relay on port {relay.port}; the relay dials the left "
            f"daemon ({impl}) on port {relay.target_port}",
            flush=True,
        )
        left.start()
        recorded_pids[left.node_id] = daemon_pid(left)
        right.start()
        recorded_pids[right.node_id] = daemon_pid(right)
        running_transport(left, impl)
        running_transport(right, impl)
        pids_before = dict(recorded_pids)
        print(f"  daemon process ids before the cut: {pids_before}", flush=True)
        left_name = label("left-actor")
        right_name = label("right-actor")
        left_actor = register(left, left_name)
        right_actor = register(right, right_name)
        visible(left, right_actor)
        visible(right, left_actor)
        print(f"  before the cut both daemons see the other's actor: {left_actor}, {right_actor}", flush=True)

        text = label("baseline-left-to-right")
        sent = send(left, left_name, right_actor, text)
        receive(right, right_actor, str(sent["messageId"]), text)
        text = label("baseline-right-to-left")
        sent = send(right, right_name, left_actor, text)
        receive(left, left_actor, str(sent["messageId"]), text)
        before = relay.snapshot()
        print(snapshot_text("before the cut", before), flush=True)
        assert before.open == 1, "exactly one open connection before the cut"
        assert before.to_listening > 0 and before.from_listening > 0, "the relay carried both directions"

        relay.cut()
        at_cut = relay.at_cut
        assert nothing_listens(relay.port), "the relay still listens after the cut"
        print("the relay is cut: it does not listen and drops every byte", flush=True)
        accepted: list[tuple[IsolatedDaemon, str, str, str]] = []
        for daemon, sender, receiver_daemon, receiver_actor, stage in (
            (left, left_name, right, right_actor, "during-left-to-right"),
            (right, right_name, left, left_actor, "during-right-to-left"),
        ):
            text = label(stage)
            result = send(daemon, sender, receiver_actor, text, exits=(0, 1))
            print(f"  a send during the cut returned: {json.dumps(result)[:400]}", flush=True)
            if result.get("ok") is True:
                deliveries = [item for item in result.get("deliveries") or [] if isinstance(item, dict)]
                accepted_ids = [
                    str(item["messageId"])
                    for item in deliveries
                    if item.get("accepted") is True and item.get("messageId")
                ]
                message_id = str(result.get("messageId"))
                assert accepted_ids, f"an accepted send named no accepted delivery: {result}"
                assert message_id in accepted_ids, f"the accepted message id is not accepted: {result}"
                accepted.append((receiver_daemon, receiver_actor, message_id, text))
            else:
                assert result.get("ok") is False, f"an unexpected send result: {result}"
                print("  the send was refused, which a cut may legitimately cause", flush=True)
        assert accepted, "no send was accepted during the cut, so the backlog claim would be empty"

        still_nothing(right, right_actor, "right after the cut")
        still_nothing(left, left_actor, "right after the cut")
        _cut_for_longer_than_the_lease(relay)
        during = relay.snapshot()
        print(snapshot_text("during the cut", during), flush=True)
        assert during.connections == at_cut.connections, "a new connection appeared during the cut"
        assert during.forwarded == at_cut.forwarded, "the relay forwarded bytes during the cut"
        assert during.discarded > at_cut.discarded, "nothing was sent during the cut"
        still_nothing(right, right_actor, "after the lease ran out, still cut")
        still_nothing(left, left_actor, "after the lease ran out, still cut")

        relay.restore()
        assert relay.wait_until(
            "a daemon connects through the relay again",
            lambda snapshot: snapshot.connections > during.connections,
            timeout=RECOVER_SECONDS,
        ) is not None, "no new connection after the restore"
        print(f"  a new connection reached the relay {relay.seconds_since_restore():.3f}s after the restore", flush=True)
        pids_after = {daemon.node_id: daemon_pid(daemon) for daemon in (left, right)}
        print(f"  daemon process ids after the cut: {pids_after}", flush=True)
        assert pids_after == pids_before, "a daemon was restarted"
        running_transport(left, impl)
        running_transport(right, impl)

        for receiver_daemon, receiver_actor, message_id, text in accepted:
            receive(receiver_daemon, receiver_actor, message_id, text)
        print(f"  all {len(accepted)} messages accepted during the cut arrived after the restore", flush=True)

        text = label("after-left-to-right")
        sent = send(left, left_name, right_actor, text)
        left_message = str(sent["messageId"])
        receive(right, right_actor, left_message, text)
        text = label("after-right-to-left")
        sent = send(right, right_name, left_actor, text)
        right_message = str(sent["messageId"])
        receive(left, left_actor, right_message, text)

        visible(left, right_actor)
        visible(right, left_actor)
        print("  after the restore both daemons see the other's actor again", flush=True)
        delivery_query(left, left_name, left_message)
        delivery_query(right, right_name, right_message)
        carried = relay.wait_until(
            "the relay carries bytes in both directions again",
            lambda snapshot: snapshot.to_listening > during.to_listening
            and snapshot.from_listening > during.from_listening,
            timeout=RECOVER_SECONDS,
        )
        after = relay.snapshot()
        print(snapshot_text("after the restore", after), flush=True)
        assert carried is not None, f"the new connection carried nothing: {after} against {during}"
    if stop_failures:
        raise stop_failures[0]
