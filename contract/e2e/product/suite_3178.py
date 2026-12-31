"""Multi-account conversation setup and membership changes."""

import json
import subprocess
from uuid import NAMESPACE_URL, uuid5

from participants import daemon_request, environment, main, membership, paired_group, serve_gui
from _fake_provider import _MESSAGE_ID
from _org_network_membership_topology import remove_preview_and_confirm


def turns(model, group, entry, member):
    """Match the recipient's group-row ID, while browser replies reference the entry."""
    delivery = str(uuid5(NAMESPACE_URL, f"mobe:group-row:{group}:{entry}:{member}"))
    seen = []
    for body in model.request_bodies.copy():
        current, _ = model.turn(body)
        content = json.dumps([row["content"] for row in current["messages"]
                              if row.get("role") in ("user", "tool")], ensure_ascii=False)
        match = _MESSAGE_ID.search(content)
        if match and match[1] == delivery:
            seen.append({"id": entry, "reverse": "倒序" in content})
    return seen


def history(peer, info):
    query = {"from": "user:" + info["uidA"], "limit": 100}
    listing = daemon_request(peer, "conversations.list", query)
    assert listing["ok"] and listing["nextCursor"] is None
    matches = [head["conversationId"] for head in listing["conversations"]
               if head.get("peer") == "user:" + info["uidB"]]
    assert len(matches) == 1
    direct = matches[0]
    assert direct and direct != info["group"]
    result = {}
    for key, document in (("group", info["group"]), ("direct", direct)):
        page = daemon_request(peer, "conversations.history", {**query, "conversationId": document})
        assert page["ok"] and page["nextCursor"] is None and page["conversationId"] == document
        assert page.get("recordAvailable") is True and page.get("pageCompleteness") == "complete"
        assert page.get("nextOlderCursor") is None and page.get("mode") is None
        result[key + "Id"] = page["conversationId"]
        result[key] = sorted(row["messageId"] for row in page["entries"] if row.get("messageClass") != "system")
    return result


def denied_to_observer(observer, uid, document):
    from mobe.kernel import RequestPortError

    query = {"from": "user:" + uid, "limit": 100}
    listing = daemon_request(observer, "conversations.list", query)
    if not listing["ok"] or listing["nextCursor"] or any(
        row["conversationId"] == document for row in listing["conversations"]
    ):
        return False
    try:
        daemon_request(observer, "conversations.history", {**query, "conversationId": document})
    except RequestPortError as exc:
        return not exc.response_missing and exc.code in {"CONVERSATION_NOT_FOUND", "CONVERSATION_NOT_MEMBER"}
    return False


def read_progress(reader, info):
    document = info["group"]
    result = daemon_request(reader, "conversations.unread.list", {
        "from": "user:" + info["uidB"], "conversationIds": [document],
    })
    rows = result["items"]
    assert len(rows) <= 1
    if not rows:
        return None
    row, = rows
    assert row["conversationId"] == document
    return {"last": row["lastReadMessageId"], "unread": row["unreadCount"],
            "latest": (row.get("preview") or {}).get("messageId")}


def receiver_control(reader, stack):
    offline = False

    def control(op):
        nonlocal offline
        try:
            if op == "receiver-offline" and not offline:
                if not all(callable(getattr(reader, name, None)) for name in ("stop", "wait_stopped", "start")):
                    return None
                try:
                    reader.stop()
                except TimeoutError:
                    return {"failed": True}
                except OSError:
                    return None
                reader.wait_stopped(60)
                offline = True
                return True
            if op == "receiver-online" and offline:
                reader.start()
                offline = False
                return serve_gui(reader, stack)
        except (OSError, subprocess.SubprocessError, AssertionError):
            return {"failed": True}
        raise ValueError("invalid receiver transition")

    return control


def setup(mode, root, stack):
    assert mode in {"offline", "direct", "private", "questions", "membership"}
    running = mode in {"questions", "membership"}
    binary, tools, model = environment(stack, needs_harness=running)
    peers, info = paired_group(root, stack, binary, tools, model, running=running, namesake=mode == "private")
    peer = peers[0]
    if mode == "questions":
        membership(peer, info, True)
    receiver = receiver_control(peers[1], stack)
    visible = peers[:1] if mode == "offline" else peers[:2]
    info["urls"] = [serve_gui(p, stack) for p in visible]

    def control(op):
        if op == "parking" and mode == "questions":
            other = peer.command("message", "group", "create", "--title", "临时对照群", "--member", "Code",
                                 "--json")["conversationId"]
            assert other != info["group"]
            membership(peer, {**info, "group": other}, True)
            return other
        if op == "read-progress" and mode == "questions":
            return read_progress(peers[1], info)
        if op.startswith("denied:") and mode == "private":
            return denied_to_observer(peers[2], info["uidC"], op.removeprefix("denied:"))
        if mode == "offline" and op.startswith("receiver-"):
            return receiver(op)
        if op == "history" and mode in {"direct", "offline"}:
            try:
                return history(peer, info)
            except (OSError, subprocess.SubprocessError):
                return None
            except AssertionError:
                return {"invalid": True}
        if op.startswith("turns:") and mode in {"questions", "membership"}:
            group, entry = json.loads(op.removeprefix("turns:"))
            return turns(model, group, entry, info["agent"])
        if op == "revoke" and mode == "direct":
            remove_preview_and_confirm(peer, info["org"], info["nameB"], step="direct", retry_on_timeout=False)
            return True
        if op in ("remove", "add") and mode in {"questions", "membership"}:
            membership(peer, info, op == "add")
            return True
        if op == "member-denied" and mode == "questions":
            return denied_to_observer(peers[1], info["uidB"], info["group"])
        if op == "requests":
            return len(model.requests)
        raise ValueError("unknown fixture command")

    return info, control


if __name__ == "__main__":
    main(setup)
