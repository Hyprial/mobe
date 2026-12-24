"""A terminal member that is not the entry answers its own mail (#2467).

The reply used to be refused for every named member unless a headless turn was
running, so mail at its own address could be read and never answered.
"""

from __future__ import annotations

import pytest

from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import Cells


@pytest.mark.parametrize("entry", ["router", None])
def test_a_member_answers_mail_at_its_own_address_as_itself(cells: Cells, entry) -> None:
    cells.publish("team", entry, "router", "coder")
    coder, asker = cells.start("team", "coder"), cells.agent("asker")
    asked = InboxMessage(
        message_id="m-coder", conversation_id="c-coder", sender=asker, recipient=coder,
        payload=b'{"message":"question"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        idempotency_key="m-coder", created_at_ms=1,
    )
    assert cells.app._inbox.receive(asked).accepted

    assert cells.reply(coder, "m-coder")["acknowledged"] is True

    (answer,) = cells.rows(asker)
    assert answer.sender == coder
    with pytest.raises(DaemonRequestError) as refused:
        cells.reply(coder, "m-unknown")
    assert refused.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
