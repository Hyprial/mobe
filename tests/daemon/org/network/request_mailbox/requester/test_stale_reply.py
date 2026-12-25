"""An ordinary organization request can recover from an expired saved approval."""

from datetime import UTC, datetime
import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network.request import requester
from mobe.core.domain.cells.kinds.org.org_directory.bootstrap import bootstrap_yaml, default_bootstrap
from mobe.core.domain.cells.kinds.org.org_directory.invite import InviteLink, encode_invite
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.kernel import DaemonRequestError, ipc_errors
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

    def open_reply(*, binding, ciphertext, timeout):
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

    with pytest.raises(DaemonRequestError) as caught:
        request()
    assert caught.value.code == ipc_errors.SERVICE_UNAVAILABLE
    assert joins == [first]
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
