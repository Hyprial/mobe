"""Session turns use the real inbox and conversation block authority."""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError, HookEvent, ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER, deliver_row, group_daemon, handle, make_group, messages, send,
)
from tests.support.golden.app import golden_daemon as golden_daemon


def event(actor, delivery, group):
    return HookEvent(
        "turn.completed", "observe", 200, 1, "daemon.turns", actor=actor,
        payload={"status": "completed", "deliveryId": delivery, "turnId": f"t-{delivery}",
                 "sender": OWNER, "conversation": group},
    )


def test_only_confirmed_routes_are_eligible(golden_daemon, monkeypatch):
    from mobe.core.app.session_plugins import resolve_turn_bindings

    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    actor = boot.address("alpha")
    inbox = boot.app._inbox
    assert not resolve_turn_bindings(event(actor, "missing", group), inbox=inbox)
    deliver_row(boot, group, None, "alpha", row_id="confirmed")
    assert not inbox.turn_routes(boot.address("beta"), "confirmed", turn_id="t", member=None)
    [route] = inbox.turn_routes(actor, "confirmed", turn_id="t", member=None)
    assert (route.conversation_id, route.turn_id, route.message_ids, route.member) == (group, "t", ("confirmed",), None)
    [turn] = resolve_turn_bindings(event(actor, "confirmed", "wrong"), inbox=inbox)
    assert turn.conversation_id == group


@pytest.mark.parametrize("method", ["message.send", "conversations.post"])
@pytest.mark.parametrize("key", ["recorded_message_id", "recordedMessageId"])
def test_no_external_post_id_override(golden_daemon, monkeypatch, method, key):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    try:
        sent = handle(boot, method, conversationId=group, message="manual", summary="manual", **{key: "chosen"})
    except DaemonRequestError as error:
        assert error.code == ipc_errors.INVALID_ARGUMENT
    else:
        assert sent["messageId"] != "chosen"
    assert all(row["messageId"] != "chosen" for row in messages(boot, group))


def test_real_port_separates_same_authors_manual_recap(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import SessionPluginHost
    from mobe.core.domain.messaging.interface import stable_agent_block_id

    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    actor = boot.address("alpha")
    manual = send(boot, group, "by hand", "alpha", key="by-hand", kind="recap")["messageId"]
    expected = stable_agent_block_id(group, boot.agent_id("alpha"), "recap")
    assert expected == stable_agent_block_id(group, actor, "recap")
    assert expected != stable_agent_block_id(group, actor, "other")
    assert expected != stable_agent_block_id(group, boot.agent_id("beta"), "recap")
    assert manual != expected
    seen = []
    denied = []

    class Writer:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            previous = ctx.own_block("recap")
            seen.append(previous)
            if previous is None:
                ctx.write_block(kind="recap", body="automatic", covered_cursor="first")
                with pytest.raises(PermissionError):
                    ctx.edit_own_block(block_id=manual, body="wrong", covered_cursor="first")
                denied.append(manual)
            else:
                ctx.edit_own_block(block_id=previous.block_id, body="updated", covered_cursor="second")

    host = SessionPluginHost(plugins=(Writer(),), conversation_port=conversation_port(boot.app), inbox=boot.app._inbox)
    try:
        for seq, body in enumerate(("automatic", "updated")):
            did = f"delivery-{seq}"
            deliver_row(boot, group, None, "alpha", row_id=did)
            host.observe(event(actor, did, group))
            assert host.wait_idle(3)
            rows = messages(boot, group, "beta")
            assert {r["blockId"]: r["message"] for r in rows} == {manual: "by hand", expected: body}
        assert denied == [manual]
        assert seen[0] is None and seen[1].block_id == expected
        assert seen[1].plugin_name == "recap" and seen[1].covered_cursor == "first"
    finally:
        assert host.close()


def test_confirmed_member_delivery_has_typed_routes_and_rejects_a_wrong_turn(golden_daemon, monkeypatch):
    from mobe.core.domain.messaging.inbox.batch.service import capture_batch
    from mobe.core.domain.messaging.interface import TurnRoute

    boot = group_daemon(golden_daemon, monkeypatch)
    actor = boot.address("alpha")
    inbox = boot.app._inbox
    groups = [make_group(boot, key=f"group-{n}") for n in (1, 2)]
    ids = ("route-a", "route-b")
    for mid, group in zip(ids, groups, strict=True):
        deliver_row(boot, group, None, "alpha", row_id=mid)
    batch = capture_batch(inbox, actor, keys=(actor,))
    assert inbox.reserve_member_delivery(actor, "author", "launch", ids[0], ids, batch_cursor=batch.cursor)["reserved"]
    assert not inbox.turn_routes(actor, ids[0], turn_id=None, member="author")
    assert inbox.confirm_member_delivery(actor, "author", "launch", ids[0], 1, "confirmed")
    for member, turn in (("wrong", None), ("author", "unrelated")):
        assert not inbox.turn_routes(actor, ids[0], turn_id=turn, member=member)
    routes = inbox.turn_routes(actor, ids[0], turn_id=None, member="author")
    assert routes == tuple(TurnRoute(cid, "confirmed", (mid,), "author", OWNER) for cid, mid in zip(groups, ids, strict=True))


def test_host_seeds_only_the_named_block_before_first_read(golden_daemon, monkeypatch):
    from types import SimpleNamespace
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import close_app_session_plugins, wire_app_session_plugins

    boot = group_daemon(golden_daemon, monkeypatch)
    app, group, actor = boot.app, make_group(boot), boot.address("alpha")
    observed, registered = [], []

    class Writer:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            rows = ctx.new_visible_messages()
            prev = ctx.own_block("recap")
            observed.append([m.body for m in rows])
            if prev is None:
                ctx.write_block(kind="recap", body="first", covered_cursor=rows[0].effective_cursor)
            else:
                ctx.edit_own_block(block_id=prev.block_id, body="next", covered_cursor=rows[-1].effective_cursor)

    hooks = SimpleNamespace(register_consumer=lambda _, host, events: registered.append(host))
    for seq in range(2):
        wire_app_session_plugins(
            app, daemon_hooks=hooks, inbox=app._inbox, conversation_port=conversation_port(app), recap_generator=None, plugins=(Writer(),),
        )
        try:
            assert registered[-1] is app._session_plugins
            if seq == 0:
                send(boot, group, "one", key="one")
                boot.advance(100)
                send(boot, group, "two", key="two")
            did = f"m-{seq}"
            deliver_row(boot, group, None, "alpha", row_id=did)
            registered[-1].observe(event(actor, did, group))
            assert registered[-1].wait_idle()
        finally:
            close_app_session_plugins(app._session_plugins, timeout=3)
            app._session_plugins = None
    assert observed == [["one", "two"], ["two"]]


def test_close_cancels_queued_turn_within_bound(golden_daemon, monkeypatch):
    import threading
    import time
    from mobe.core.app.application.messaging.session_writes import conversation_port
    from mobe.core.app.session_plugins import SessionPluginHost, close_app_session_plugins

    boot = group_daemon(golden_daemon, monkeypatch)
    groups = [make_group(boot, key=f"queue-{n}") for n in (1, 2)]
    entered, release = threading.Event(), threading.Event()
    called = []

    class Busy:
        name = "busy"

        def on_turn_completed(self, turn, ctx):
            called.append(turn.conversation_id)
            entered.set()
            release.wait(5)

    host = SessionPluginHost(plugins=(Busy(),), conversation_port=conversation_port(boot.app),
                             inbox=boot.app._inbox, max_workers=1)
    try:
        for seq, group in enumerate(groups):
            did = f"queued-{seq}"
            deliver_row(boot, group, None, "alpha", row_id=did)
            host.observe(event(boot.address("alpha"), did, group))
            assert entered.wait(3)
        start = time.monotonic()
        with pytest.raises(RuntimeError, match="did not drain"):
            close_app_session_plugins(host, timeout=0)
        assert time.monotonic() - start < 1
    finally:
        release.set()
    assert host.wait_idle(3) and host.close(3)
    assert called == [groups[0]]


@pytest.mark.parametrize("direct", [False, True], ids=["group", "direct"])
def test_turn_repairs_coverage_after_send_without_posting_twice(golden_daemon, monkeypatch, direct):
    from mobe.core.app.application.messaging import session_writes
    from mobe.core.app.application.messaging.inbox_surface.blocks import read_block_edit
    from mobe.core.app.session_plugins import SessionPluginConfig, SessionPluginHost
    from mobe.core.domain.messaging.interface import stable_agent_block_id
    from tests.daemon.conversations.document.document_support import ALPHA, BETA, cell_of, record_daemon

    if direct:
        boot = record_daemon(golden_daemon, monkeypatch)
        actor, author = BETA, boot.app.agents.require("beta").agent_id
        cid = cell_of(ALPHA, BETA, "design")
    else:
        boot = group_daemon(golden_daemon, monkeypatch)
        actor, author = boot.address("alpha"), boot.agent_id("alpha")
        cid = make_group(boot)
    expected = stable_agent_block_id(cid, author, "recap")
    calls = []
    interrupted = []

    def crash(**kwargs):
        interrupted.append(kwargs["block_id"])
        raise RuntimeError("interrupted after send")

    class Writer:
        name = "recap"

        def on_turn_completed(self, turn, ctx):
            block = ctx.own_block("recap")
            rows = ctx.new_visible_messages()[:ctx.config.max_input_messages]
            cursor = rows[-1].effective_cursor
            calls.append((block, cursor))
            if block is None:
                ctx.write_block(kind="recap", body="initial", covered_cursor=cursor)
            else:
                ctx.edit_own_block(block_id=block.block_id, body="repaired", covered_cursor=cursor)

    for turn_index in range(2):
        did = f"turn-{turn_index}"
        if direct:
            did = boot.send(ALPHA, BETA, "design", did)
            boot.settle()
        else:
            speech = send(boot, cid, did, key=did)
            deliver_row(boot, cid, speech["messageId"], "alpha", row_id=did)
        with monkeypatch.context() as patch:
            if not turn_index:
                patch.setattr(session_writes, "mark_session_block", lambda app, **kwargs: crash(**kwargs))
            host = SessionPluginHost(
                plugins=(Writer(),), conversation_port=session_writes.conversation_port(boot.app),
                inbox=boot.app._inbox, max_retries=0, config_reader=lambda _: SessionPluginConfig(max_input_messages=1),
            )
            try:
                host.observe(event(actor, did, cid))
                assert host.wait_idle()
            finally:
                assert host.close()
        if direct:
            boot.settle()
            entries = boot.history(ALPHA, cid)["entries"]
        else:
            entries = messages(boot, cid)
        [recap] = [row for row in entries if row["kind"] == "recap"]
        assert recap["blockId"] == expected
        assert interrupted == [expected]
        assert recap["message"] == ("repaired" if turn_index else "initial")
    assert calls[0][0] is None and calls[1][0].covered_cursor is None
    edit = read_block_edit(boot.app, conversation_id=cid, block_id=expected)
    assert edit.plugin_name == "recap" and edit.covered_cursor == calls[0][1] == calls[1][1]
