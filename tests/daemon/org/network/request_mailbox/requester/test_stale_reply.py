"""An ordinary organization request can recover from an expired saved approval."""

from datetime import UTC, datetime
import hashlib
import json
import sys
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
from mobe.core.domain.cells.kinds.org.network.request import requester
from mobe.core.domain.cells.kinds.org.org_directory.bootstrap import bootstrap_yaml, default_bootstrap
from mobe.core.domain.cells.kinds.org.org_directory.invite import InviteLink, encode_invite
from mobe.core.edge.services.forwarding import (
    ForwardingControllerAuthority,
    ForwardingSidecarController,
    ForwardingSidecarError,
    ForwardingSidecarSupervisor,
    SidecarMailboxAdapter,
)
from mobe.core.edge.services.forwarding.policy import FORWARD_PROTOCOL_VERSION
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.forwarding.mailbox.test_sidecar_mailbox_adapter import _make_up
from tests.daemon.org.network.request_mailbox.test_requester import ADDRESS, ORG_ID, PIN, Mailbox, rig


FIRST_REQUEST = "request-1"
NEW_REQUEST = "request-2"
JOINED = {"org": "group-acme", "spaceId": ORG_ID}


class ApprovedMailbox(Mailbox):
    def __init__(self):
        super().__init__()
        self.request_ids = []

    def post_request(self, mailbox_id, **fields):
        self.posts.append(fields)
        request_id = f"request-{len(self.posts)}"
        self.request_ids.append(request_id)
        return SimpleNamespace(mailbox_id=mailbox_id, request_id=request_id)

    def read_request(self, mailbox_id, request_id, **options):
        view = super().read_request(mailbox_id, request_id, **options)
        view.status = "replied"
        view.decision = "approved"
        view.reply_ciphertext = f"sealed-{request_id}"
        return view


def _credential(request_id, expires_at_ms):
    workflow = bootstrap_yaml(default_bootstrap())
    return encode_invite(InviteLink(
        org=JOINED["org"], space_id=ORG_ID, acl_space_id=f"{ORG_ID}-acl", inviter="alice", inviter_device="node-b",
        inviter_address="tcp://192.0.2.1:7447#psk", token="t" * 32, workflow_yaml=workflow,
        workflow_sha256=hashlib.sha256(workflow.encode()).hexdigest(),
        expires_at=datetime.fromtimestamp(expires_at_ms / 1000, UTC).isoformat(), tailnet={
            "version": 3, "tailnetId": ORG_ID, "inviteId": request_id, "token": "t" * 43, "expiresAtMs": expires_at_ms,
            "authority": {"owner": "alice", "deviceId": "node-b", "masterPublic": "nodekey:" + "a" * 64,
                          "serverPublic": PIN, "address": "tcp://192.0.2.1:7447#psk", "controlPort": 7448},
        },
    ))


@pytest.fixture
def failed_join(tmp_path, monkeypatch):
    """Persist the first approval and fail its join, with time controlled at requester validation."""
    start = int(time.time())
    clock = SimpleNamespace(now=start, time=lambda: clock.now, monotonic=time.monotonic)
    monkeypatch.setattr(requester, "time", clock)
    mailbox = ApprovedMailbox()
    first = _credential(FIRST_REQUEST, (start + 600) * 1000)
    fresh = _credential(NEW_REQUEST, (start + 1800) * 1000)
    replies = {
        (FIRST_REQUEST, f"sealed-{FIRST_REQUEST}"): {"payload": first, "expiresAtMs": (start + 1200) * 1000},
        (NEW_REQUEST, f"sealed-{NEW_REQUEST}"): {"payload": fresh, "expiresAtMs": (start + 1800) * 1000},
    }
    joins = []

    def open_reply(*, authority_server_public, binding, ciphertext, timeout=None, cancel=None):
        assert authority_server_public == PIN
        reply = replies[(binding["requestId"], ciphertext)]
        if clock.now * 1000 >= reply["expiresAtMs"]:
            raise ForwardingSidecarError("Mailbox reply expired.", code="MAILBOX_BOX_EXPIRED")
        return reply

    def join(payload):
        joins.append(payload)
        if len(joins) == 1:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "temporarily offline")
        return JOINED

    def request(*, opener=open_reply):
        return rig(tmp_path, mailbox, open_reply=opener, join=join).request(ADDRESS)

    with pytest.raises(DaemonRequestError, match="^temporarily offline$") as caught:
        request()
    assert joins == [first]
    assert caught.value.code == ipc_errors.SERVICE_UNAVAILABLE
    [path] = (tmp_path / "state" / "org" / "request-mailbox" / "outgoing").glob("*.json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert (saved["requestId"], saved["reply"]) == (FIRST_REQUEST, f"sealed-{FIRST_REQUEST}")
    return SimpleNamespace(request=request, mailbox=mailbox, clock=clock, joins=joins, first=first, fresh=fresh, path=path)


@pytest.mark.parametrize("elapsed", [1201, 601], ids=["sealed-reply-expired", "inner-credential-expired"])
def test_expired_saved_reply_posts_again_and_joins_with_the_new_approval(failed_join, elapsed):
    """Expected red for both expiry paths at the assertion that a second request ID was posted."""
    failed_join.clock.now += elapsed
    outcomes = []
    for _ in range(2):
        try:
            outcomes.append(failed_join.request())
        except DaemonRequestError as error:
            outcomes.append(error.code)
        else:
            break
    assert failed_join.mailbox.request_ids == [FIRST_REQUEST, NEW_REQUEST], outcomes
    assert outcomes in ([JOINED], [ipc_errors.REQUEST_EXPIRED, JOINED])
    assert failed_join.mailbox.reads == [FIRST_REQUEST, NEW_REQUEST]
    assert failed_join.joins == [failed_join.first, failed_join.fresh]


def test_join_retry_reuses_a_valid_saved_reply(failed_join):
    """Expected green: a transient join failure leaves one post and one read across both calls."""
    assert failed_join.request() == JOINED
    assert failed_join.mailbox.request_ids == [FIRST_REQUEST]
    assert failed_join.mailbox.reads == [FIRST_REQUEST]
    assert failed_join.joins == [failed_join.first, failed_join.first]


@pytest.mark.parametrize(("code", "reason"), [("AUTHORITY_UNREACHABLE", "refused"), ("SIDECAR_TIMEOUT", "timeout")])
def test_transient_open_failure_keeps_the_valid_saved_reply(failed_join, code, reason):
    """Expected green: a temporary open failure preserves the reply for the next join."""
    def unavailable(**_params):
        raise ForwardingSidecarError("Mailbox reply could not be opened yet.", code=code)

    with pytest.raises(DaemonRequestError) as caught:
        failed_join.request(opener=unavailable)
    assert (caught.value.code, caught.value.data) == (
        ipc_errors.SERVICE_UNAVAILABLE, {"phase": "open-reply", "reason": reason},
    )
    saved = json.loads(failed_join.path.read_text(encoding="utf-8"))
    assert (saved["requestId"], saved["reply"]) == (FIRST_REQUEST, f"sealed-{FIRST_REQUEST}")
    assert failed_join.joins == [failed_join.first]
    assert failed_join.request() == JOINED
    assert failed_join.mailbox.request_ids == [FIRST_REQUEST]
    assert failed_join.mailbox.reads == [FIRST_REQUEST]
    assert failed_join.joins == [failed_join.first, failed_join.first]


def _write_expired_reply_sidecar(path, fresh_reply):
    script = """
def emit(event, **fields):
    print(json.dumps({"v": version, "event": event, **fields}), flush=True)

emit("hello", sidecar="fake-mailbox", capabilities=[
    "tailnet-membership-v1", "tailnet-control-v2", "unix-inbound-v1", "forwarding-request-id-v1",
])
for line in sys.stdin:
    cmd = json.loads(line)
    request_id = cmd.get("requestId")
    if cmd["op"] == "up":
        emit("state", state="Running", requestId=request_id, serverPublic=pin, clientPublic=pin,
             peers=[], readiness={"sidecar": True, "control": True, "member": True})
    elif cmd["op"] == "mailbox-open":
        if cmd["binding"]["requestId"] == first_request:
            emit("error", requestId=request_id, code="MAILBOX_BOX_EXPIRED")
        elif cmd["binding"]["requestId"] == new_request:
            emit("mailbox-opened", requestId=request_id, **fresh_reply)
    elif cmd["op"] == "down":
        emit("exited")
        break
"""
    path.write_text(
        f"import json\nimport sys\nversion = {FORWARD_PROTOCOL_VERSION}\npin = {PIN!r}\n"
        f"first_request = {FIRST_REQUEST!r}\nnew_request = {NEW_REQUEST!r}\nfresh_reply = {fresh_reply!r}\n"
        + script,
        encoding="utf-8",
    )


def test_wire_expiry_clears_saved_reply_and_allows_a_new_request(tmp_path, actor_host, generation_scheduler, failed_join):
    """Expected green: the real mailbox wire raises the sidecar error that clears the saved reply."""
    script = tmp_path / "fake_mailbox_sidecar.py"
    _write_expired_reply_sidecar(
        script, {"payload": failed_join.fresh, "expiresAtMs": (failed_join.clock.now + 1800) * 1000},
    )
    failed_join.clock.now += 1201
    supervisor = ForwardingSidecarSupervisor(
        {}, event_log=lambda *_args, **_kwargs: None,
        controller_factory=lambda _env, on_exit: ForwardingSidecarController(
            [sys.executable, "-u", str(script)], _make_up(tmp_path), on_exit=on_exit,
        ),
        scheduler=generation_scheduler, actor_host=actor_host, own_io=True,
        endpoints_factory=lambda controller, **options: ForwardingEndpoints(controller, **options),
    )
    adapter = SidecarMailboxAdapter.from_supervisor(supervisor)
    sidecar_codes = []

    def open_reply(**params):
        try:
            return adapter.mailbox_open(**params)
        except ForwardingSidecarError as error:
            sidecar_codes.append(error.code)
            raise

    try:
        assert supervisor.ensure_started() is None
        endpoints = supervisor.endpoints()
        assert endpoints is not None
        assert isinstance(endpoints.controller, ForwardingControllerAuthority)

        with pytest.raises(DaemonRequestError) as caught:
            failed_join.request(opener=open_reply)
        assert sidecar_codes == ["MAILBOX_BOX_EXPIRED"]
        assert caught.value.code == ipc_errors.REQUEST_EXPIRED
        assert not failed_join.path.exists()
        assert failed_join.mailbox.request_ids == [FIRST_REQUEST]

        assert failed_join.request(opener=open_reply) == JOINED
        assert failed_join.mailbox.request_ids == [FIRST_REQUEST, NEW_REQUEST]
        assert failed_join.mailbox.reads == [FIRST_REQUEST, NEW_REQUEST]
        assert failed_join.joins == [failed_join.first, failed_join.fresh]
    finally:
        supervisor.close()
