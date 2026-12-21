# Decisions (slice #1550 G3):
# - Nothing is injected: the application builds its own ``OrgFsRuntime`` and
#   the conversation placement resolves its facade exactly as in production.
#   Other conversation harnesses wrap the facade (``FlakyOrgFs``) and so only
#   exercise the read-back fallback; without this test a wrapper added to the
#   composition would silently turn the stored reply off.
# - ``_commit_blocks`` is the one funnel of every block write, so the object
#   really passed is captured there.  A read-back is a ``read_blocks`` call
#   made by the commit outside the change callback (the callback's own root
#   reads are guards, not read-backs).
"""The daemon's own composition hands ``update_blocks`` a store with stored writes."""

from __future__ import annotations

from mobe.core.app.composition.conversations import compose_conversation_recorder
from mobe.core.domain.messaging.conversations.record import blocks
from mobe.core.runtime.ports import StoredWrites
from tests.daemon.conversations.group_requests.group_request_support import OWNER, GroupDaemon
from tests.support.golden.app import golden_daemon as golden_daemon


def test_a_group_post_through_the_real_composition_does_no_read_back(
    golden_daemon, monkeypatch,
) -> None:
    daemon = golden_daemon(id_form=True, user_agent=True)
    app = daemon.app
    runtime = app._require_orgfs_runtime()
    try:
        compose_conversation_recorder(app, start=False, clock_ms=daemon.clock.ms)
        booted = GroupDaemon(daemon, runtime.facade)

        def handle(method, **params):
            return app.handle(method, {**booted.caller(OWNER), **params}, _trusted_message_origin="ipc")

        group = handle(
            "conversations.create", title="release", members=["alpha"], idempotencyKey="stored-reply-create-0000",
        )["conversationId"]
        passed, stored_writes, read_backs = [], [], []
        commit, read = blocks._commit_blocks, blocks.read_blocks
        write = runtime.facade.write_text_stored

        def observed_commit(fs, *args, **kwargs):
            passed.append(fs)
            return commit(fs, *args, **kwargs)

        def observed_read(fs, space, conversation_id):
            if not blocks._scopes():
                read_backs.append(conversation_id)
            return read(fs, space, conversation_id)

        def observed_write(*args, **kwargs):
            reply = write(*args, **kwargs)
            stored_writes.append(reply.text)
            return reply

        monkeypatch.setattr(blocks, "_commit_blocks", observed_commit)
        monkeypatch.setattr(blocks, "read_blocks", observed_read)
        monkeypatch.setattr(runtime.facade, "write_text_stored", observed_write)
        daemon.clock.advance(10)
        handle("conversations.post", conversationId=group, message="hello", summary="hello", idempotencyKey="stored-reply-post-000000")

        assert passed and all(fs is runtime.facade for fs in passed)
        assert isinstance(passed[0], StoredWrites) and passed[0].stored_writes_available()
        assert any(text is not None and "hello" in text for text in stored_writes)
        assert None not in stored_writes
        assert read_backs == []
    finally:
        runtime.close()
