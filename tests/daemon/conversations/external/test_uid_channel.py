"""A pair of isolated homes, synthetic identities, in-memory direct transport."""

from types import SimpleNamespace

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.user_target.user_target_support import conversation_entries
from tests.daemon.transport.inbox.test_agent_direct import directory as directory, retry
from tests.daemon.transport.inbox.test_direct_peer import people as people
from tests.daemon.transport.inbox.test_user_direct import ALICE, BOB
from tests.support.golden.app import golden_daemon as golden_daemon
from .test_actions import call, service, result

pytestmark = pytest.mark.parametrize("people", [True], indirect=True)


@pytest.mark.parametrize("direction", [0, 1])
def test_both_directions_author_and_uid_in_another_inbox(people, directory, direction):
    first, second = people[direction], people[1 - direction]
    assert first.mobe_home != second.mobe_home
    actor = first.agents.require(first.agent_name).uri
    recipient = (BOB, ALICE)[direction]
    calls = service(SimpleNamespace(app=first), first.agent_name)
    params = {"to": recipient, "message": "a question"}
    sent = call(calls, "send", **params)
    assert sent["status"] == "accepted"
    queued, = first._inbox.outbox_items()
    assert queued.message.direct_user and queued.message.sender == actor
    assert not second._inbox.pending_messages(recipient)
    retry(first)
    for app, reader in ((second, recipient), (first, actor)):
        for _ in range(2):
            rows = conversation_entries(app, reader, sent["conversationId"], origin=None)
            assert [(i["messageId"], i["from"], i["to"], i["message"]) for i in rows] == [
                (sent["messageId"], actor, recipient, params["message"]),
            ]
            app._conversation_recorder.run_once()
    assert call(calls, "send", **params) == result(calls) == sent
    assert not first._inbox.outbox_items()
    assert not first._user_delivery.requests and not second._user_delivery.requests


@pytest.mark.parametrize("case", ["no-org", "unpublished", "foreign"])
def test_no_org_or_unpublished_cannot_send_even_with_the_address(people, directory, case):
    first, second = people
    if case == "no-org":
        first._test_routes = ()
    elif case == "unpublished":
        first.publications.remove(directory[0])
    else:
        directory[0]["orgs"] = ["elsewhere"]
    calls = service(SimpleNamespace(app=first))
    with pytest.raises(DaemonRequestError) as error:
        call(calls, "send", to=BOB, message="a question")
    assert error.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not first._inbox.outbox_items() and not second._inbox.pending_messages(BOB)
    assert not first._user_delivery.requests and not second._user_delivery.requests
