"""A home that is still being joined is not an empty one (#2790)."""

from __future__ import annotations

import pytest

from mobe.core.domain.messaging.conversations.interface import Unavailable
from tests.daemon.conversations.shared.shared_support import ANN, BOB, Device, texts


def test_until_the_join_is_confirmed_nothing_looks_absent_and_no_message_is_dropped(tmp_path) -> None:
    mac = Device(tmp_path, "mac")
    try:
        sent = mac.talk.send(ANN, BOB, "before", operation="1")
        mac.restart()
        joining = mac.node.fs._joining  # noqa: SLF001 - the set the join itself keeps
        joining.add(mac.space)
        files = mac.talk._files  # noqa: SLF001 - each read on its own, without the first one refusing for all
        asked = (
            lambda: files.names(), lambda: files.keys(sent.conversation),
            lambda: files.read(sent.conversation, (sent.id,)),
            lambda: files.put(sent.conversation, "m.added", "{}"),
        )
        for ask in asked:
            with pytest.raises(Exception) as refused:
                ask()
            assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "joining")
        for ask in (
            lambda: mac.talk.history(ANN, BOB), lambda: mac.talk.updates(BOB),
            lambda: mac.talk.send(ANN, BOB, "during", operation="2"),
        ):
            with pytest.raises(Unavailable):
                ask()

        joining.discard(mac.space)
        assert texts(mac.talk.history(ANN, BOB)) == ["before"]
        assert mac.talk.send(ANN, BOB, "during", operation="2").state == "saved"
        assert texts(mac.talk.history(ANN, BOB)) == texts(mac.talk.updates(BOB)) == ["before", "during"]
    finally:
        mac.close()
