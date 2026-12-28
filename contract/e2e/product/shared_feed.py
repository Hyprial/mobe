"""Compare the exact source ID on two independent participants before changing any right."""
from __future__ import annotations

import json
import sys
import time
from uuid import uuid4

from _local_members import ORG, members
from _service_grant_scenario import ScenarioFailure
from mobe.kernel import canonical_user_uri


def exercise(scenario, leave=False, *, quotes=False):
    owner = canonical_user_uri(scenario.devices["a"].owner)
    viewer = canonical_user_uri(scenario.devices["b"].owner)
    assert owner != viewer
    writer, reader = scenario.a, scenario.b
    agent = writer.request("agent.create", {"name": "assistant-left" if leave else "assistant-removed"})["agent"]["agentId"]
    group = writer.request("conversations.create", {
        "from": owner, "members": [agent], "title": "Shared publication", "idempotencyKey": uuid4().hex,
    })["conversationId"]
    sender = {"from": owner, "conversationId": group}
    recipient = {"from": viewer, "conversationId": group}
    target = "org/" + ORG + "/" + viewer
    writer.request("conversations.members.add", {**sender, "member": target, "idempotencyKey": uuid4().hex})
    body = "report-" + uuid4().hex
    mid = writer.request("conversations.post", {
        **sender, "kind": "recap", "message": body, "summary": body, "idempotencyKey": uuid4().hex,
    })["messageId"]

    def source(daemon, user):
        rows = daemon.request("conversations.history", {**user, "mode": "tail", "limit": 20})["entries"]
        return [row for row in rows if row["messageId"] == mid and row.get("message") == body]

    def visible(daemon, user):
        listing = daemon.request("feed.blocks.list", {"from": user["from"], "list": "all"})["items"]
        try:
            found = daemon.request("feed.blocks.get", {**user, "blockId": mid})["item"]
        except ScenarioFailure as exc:
            if "BLOCK_NOT_FOUND" not in str(exc):
                raise
            return False
        return found["blockId"] == mid and any(
            row["blockId"] == mid and row["conversationId"] == group for row in listing
        )

    started = time.monotonic()
    while time.monotonic() - started < 50:
        try:
            if source(reader, recipient):
                break
        except ScenarioFailure as error:
            if "CONVERSATION_NOT_FOUND" not in str(error):
                raise
        time.sleep(1)
    else:
        return {"stage": "waiting-for-replica"}
    assert len(source(writer, sender)) == 1
    assert writer.request("feed.blocks.publish", {**sender, "blockId": mid, "published": True})["published"]
    assert visible(writer, sender)
    if quotes:
        chain = [(mid, body)]
        for _ in range(2):
            message = "reply-" + uuid4().hex
            reply = writer.request("conversations.post", {
                **sender, "message": message, "summary": message, "replyTo": chain[-1][0],
                "feedBlockId": mid, "idempotencyKey": uuid4().hex,
            })
            chain.append((reply["messageId"], message))
        assert len({key for key, _ in chain}) == 3
        assert has_quotes(writer, sender, chain)
    samples = []
    start = time.monotonic()
    for offset in (0, 15, 40, 65):
        time.sleep(max(0, start + offset - time.monotonic()))
        replica = source(reader, recipient)
        assert len(replica) == 1
        seen = visible(reader, recipient)
        samples.append([offset, replica[0].get("published"), seen])
        if seen:
            break
    if quotes:
        peer_quotes = has_quotes(reader, recipient, chain)
        if not seen or not peer_quotes:
            return {"stage": "waiting-for-shared-quote", "samples": samples, "chatQuotes": peer_quotes}
        return quote_access(scenario, sender, recipient, chain, samples)
    if not seen:
        return {"stage": "shared-post-unavailable", "samples": samples}
    return check_access(scenario, sender, recipient, mid, body, samples, leave)


def has_quotes(daemon, user, chain):
    rows = daemon.request("conversations.history", {**user, "mode": "tail", "limit": 20})["entries"]
    for index, (key, message) in enumerate(chain):
        matches = [row for row in rows if row["messageId"] == key and row.get("message") == message]
        if len(matches) != 1:
            return False
        if index and matches[0].get("replyTo", {}).get("messageId") != chain[index - 1][0]:
            return False
    return True


def quote_access(scenario, sender, recipient, chain, samples):
    writer, reader = scenario.a, scenario.b
    mid = chain[0][0]
    published = writer.request("feed.blocks.publish", {**sender, "blockId": mid, "published": False})["published"]
    if published or not has_quotes(reader, recipient, chain):
        return {"stage": "withdrawn-quote-lost", "samples": samples}
    writer.request("conversations.members.remove", {
        **sender, "memberId": recipient["from"], "idempotencyKey": uuid4().hex,
    })
    until = time.monotonic() + 80
    history = {**recipient, "mode": "tail", "limit": 20}
    while time.monotonic() < until:
        if refused(reader, "conversations.history", history, {"CONVERSATION_NOT_FOUND"}):
            break
        time.sleep(1)
    else:
        return {"stage": "quote-still-readable", "samples": samples}
    denied = refused(reader, "feed.blocks.get", {**recipient, "blockId": mid},
                     {"BLOCK_NOT_FOUND", "CONVERSATION_NOT_FOUND"})
    listed = reader.request("feed.blocks.list", {"from": recipient["from"], "list": "all"})["items"]
    return {
        "stage": "quote-removed", "samples": samples, "authorRetained": has_quotes(writer, sender, chain),
        "denied": denied and all(row["blockId"] != mid for row in listed),
    }


def refused(daemon, method, params, codes):
    try:
        daemon.request(method, params)
    except ScenarioFailure as error:
        if str(error) not in {f"{method}: {code}" for code in codes}:
            raise
        return True
    return False


def check_access(scenario, sender, recipient, mid, body, samples, leave):
    writer = scenario.a
    scenario.b.stop()
    scenario.b.wait_stopped()
    scenario._start_role("b")
    reader = scenario.b
    post = {**recipient, "blockId": mid}
    query = {"from": recipient["from"], "limit": 50}
    deadline = time.monotonic() + 70
    restored = False
    while time.monotonic() < deadline:
        result = reader.request("feed.blocks.recover", query)
        if any(row["blockId"] == mid and row["conversationId"] == sender["conversationId"]
               for row in result["items"]):
            restored = True
            break
        if result.get("ticket"):
            query["ticket"] = result["ticket"]
        time.sleep(1)
    if not restored:
        return {"stage": "visible", "samples": samples, "restored": False}
    history = {**recipient, "mode": "tail", "limit": 20}
    assert any(row["messageId"] == mid and row["message"] == body
               for row in reader.request("conversations.history", history)["entries"])
    assert reader.request("feed.blocks.get", post)["item"]["blockId"] == mid
    reply = {
        **recipient, "replyTo": mid, "feedBlockId": mid, "message": "unchanged draft",
        "summary": "unchanged draft", "idempotencyKey": uuid4().hex,
    }
    if leave:
        current, = reader.request("conversations.members.leave.status", recipient)["items"]
        reader.request("conversations.members.leave", {
            **recipient, "joinId": current["joinId"], "version": current["version"],
        })
    else:
        writer.request("conversations.members.remove", {
            **sender, "memberId": recipient["from"], "idempotencyKey": uuid4().hex,
        })
    deadline = time.monotonic() + 80
    hidden = False
    while time.monotonic() < deadline:
        hidden = refused(reader, "conversations.history", history, {"CONVERSATION_NOT_FOUND"})
        if leave:
            rows = reader.request("conversations.members.leave.status", recipient)["items"]
            if not any(row["phase"] == "left" for row in rows):
                time.sleep(1)
                continue
        if hidden:
            break
        time.sleep(1)
    else:
        return {"stage": "visible", "samples": samples, "restored": True, "denied": False}
    denied = refused(reader, "feed.blocks.get", post, {"BLOCK_NOT_FOUND", "CONVERSATION_NOT_FOUND"})
    listed = reader.request("feed.blocks.list", {"from": recipient["from"], "list": "all"})["items"]
    refused_post = refused(reader, "conversations.post", reply, {"CONVERSATION_NOT_FOUND", "PERMISSION_DENIED"})
    root = writer.request("conversations.history", {**sender, "mode": "tail", "limit": 40})["entries"]
    single = [r["message"] for r in root if r.get("messageId") == mid] == [body]
    unchanged = single and not any(r.get("message") == reply["message"] for r in root)
    return {
        "stage": "visible", "samples": samples, "restored": True, "left": leave,
        "denied": denied and hidden and all(r["blockId"] != mid for r in listed),
        "writeDenied": refused_post and unchanged,
    }


if __name__ == "__main__":
    try:
        with members() as lab:
            result = exercise(lab, quotes=sys.argv[1:] == ["--quotes"])
            if result.get("restored") and result.get("denied"):
                result["departure"] = exercise(lab, leave=True)
    except Exception as error:
        print("shared post prerequisite", type(error).__name__, file=sys.stderr)
        raise
    print(json.dumps(result), flush=True)
