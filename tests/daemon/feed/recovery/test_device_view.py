"""The same owner can recover live references without copying chats or broadening read rights."""

from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.runtime.ports.interface import HandoffError
from mobe.kernel import DaemonRequestError

from tests.daemon.feed.support import (
    DIRECT_ID, DIRECT_RECAP_ID, GROUP_ID, HIDDEN_RECAP_ID, ORG_DEV, OWNER_ID,
    RECAP_DRAFT_ID, RECAP_PUB_ID, WORKER_ID, build_demo_app, call,
)
from tests.support.actor_hosts import module_actor_host_registry


def home(*, empty=False):
    app, _, _ = build_demo_app()
    app._bound_inbox_uid = lambda: app.owner
    if empty:
        app.conversations.clear()
        app._conversation_placement = type(app._conversation_placement)(app, fs=type(app._conversation_placement.read_fs())(author=OWNER_ID, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
        app._conversation_placement.write_space(OWNER_ID)
        app._conversation_placement.read_fs().create_space(ORG_DEV)
    return app


class Sources:
    def __init__(self, a):
        self.a = a
        self.offline = False

    def stamp(self):
        return 'paired'

    def peers(self):
        return ("source",)

    def pull(self, peer):
        from mobe.core.app.application.messaging.feed.recovery import export_pages

        if self.offline:
            raise HandoffError("offline")
        return export_pages(self.a, "destination", allowed=lambda org, peer: True)


def connect(a, b, allow=True):
    from mobe.core.app.application.messaging.feed.recovery import FeedReads

    sources = Sources(a)
    reads = FeedReads(b, sources, allowed=lambda org, peer: allow, submit=lambda work: work())
    b._owner_device_endpoint = SimpleNamespace(feed_reads=reads)
    return sources


def done(app, **kwargs):
    page = call(app, "recover", **kwargs)
    if page["state"] == "syncing":
        return call(app, "recover", ticket=page["ticket"], **kwargs)
    return page


def test_old_local_zero_recovers_both_live_references_and_no_chat_or_unpublished_blocks():
    a, b = home(), home(empty=True)
    assert call(b, "list")["items"] == []
    sources = connect(a, b)
    result = done(b)
    assert result["state"] == "complete" and result["total"] == 2
    assert [item["blockId"] for item in result["items"]] == [DIRECT_RECAP_ID, RECAP_PUB_ID]
    assert all(item["remoteOnly"] and not item["canReply"] and not item["canUnpublish"] for item in result["items"])
    assert all("liked" not in item and "replyCount" not in item for item in result["items"])
    assert RECAP_DRAFT_ID not in str(result) and HIDDEN_RECAP_ID not in str(result)
    assert call(b, "list")["items"] == []
    assert done(b, org=ORG_DEV)["total"] == 1
    assert done(b, tag="design")["total"] == 1
    detail = done(b, conversationId=GROUP_ID, blockId=RECAP_PUB_ID)
    assert detail["items"][0]["ref"] == f"mobe://feed/{GROUP_ID}/{RECAP_PUB_ID}"
    a.conversations[DIRECT_ID].entries[0]["message"] = "revised"
    assert done(b)["items"][0]["message"] == "revised"
    a.conversations[GROUP_ID].members.pop(0)
    assert done(b)["total"] == 1
    a.conversations[DIRECT_ID].entries[0]["published"] = False
    assert done(b)["total"] == 0
    sources.offline = True
    result = done(b)
    assert result["state"] == "partial" and result["total"] is None and result["items"] == []


def test_deduplication_filters_and_cursor_scope():
    a, b = home(), home()
    connect(a, b)
    first = done(b, limit=1)
    assert first["total"] == 2 and len(first["items"]) == 1 and not first["items"][0]["remoteOnly"]
    after = call(b, "recover", ticket=first["ticket"], cursor=first["nextCursor"])
    assert after["items"][0]["blockId"] == RECAP_PUB_ID
    with pytest.raises(DaemonRequestError):
        call(b, "recover", ticket=first["ticket"], cursor=first["nextCursor"], tag="other")
    b.conversations[GROUP_ID].entries[1]["published"] = False
    assert done(b)["total"] == 1
    b.conversations[DIRECT_ID].entries[0]["message"] = "divergent"
    conflict = done(b)
    assert conflict["state"] == "partial" and conflict["items"] == []


def test_receiving_device_without_org_membership_can_only_read_private_recap():
    a, b = home(), home(empty=True)
    connect(a, b, allow=False)
    assert [r["blockId"] for r in done(b)["items"]] == [DIRECT_RECAP_ID]


def test_no_elevation_for_agent_or_delegated_call():
    app = home()
    for claims in ({"who": WORKER_ID}, {"actor": WORKER_ID}, {"onBehalfOf": OWNER_ID}, {"sessionRef": "x"}):
        with pytest.raises(DaemonRequestError):
            call(app, "recover", **claims)


def test_while_syncing_show_local_then_discard_late_results_after_close():
    from mobe.core.app.application.messaging.feed.recovery import FeedReads

    a, b = home(), home(empty=True)
    work = []
    reads = FeedReads(b, Sources(a), allowed=lambda org, peer: True, submit=work.append)
    b._owner_device_endpoint = SimpleNamespace(feed_reads=reads)
    page = call(b, "recover")
    assert page["state"] == "syncing" and page["total"] is None
    assert call(b, "recover", ticket=page["ticket"])["state"] == "syncing"
    assert len(work) == 1
    reads.close()
    work[0]()
    assert call(b, "recover", ticket=page["ticket"])["items"] == []


def test_existing_conversation_with_a_different_block_does_not_hide_history():
    a, b = home(), home()
    connect(a, b)
    b.conversations[DIRECT_ID].entries[0].update(messageId="newer", blockId="newer")
    assert {row["blockId"] for row in done(b)["items"]} == {"newer", DIRECT_RECAP_ID, RECAP_PUB_ID}


def test_unpaired_device_shows_local_only_and_never_claims_complete():
    result = done(home())
    assert result["state"] == "unpaired" and result["total"] is None and len(result["items"]) == 2


def test_local_membership_loss_beats_old_remote_copy():
    a, b = home(), home()
    connect(a, b)
    b.conversations[GROUP_ID].members.pop(0)
    assert {row["blockId"] for row in done(b)["items"]} == {DIRECT_RECAP_ID}
