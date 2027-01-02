"""Compare the exact source ID on two independent participants before changing any right."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from uuid import uuid4

from _local_members import ORG, ROOT, members
from _service_grant_scenario import ScenarioFailure
from mobe.kernel import RequestPortError, canonical_user_uri, daemon_request_once


def browser_check(scenario, group, message_id, *, comment=False, access=None):
    args = [str(scenario.a.root), str(scenario.b.root), group, message_id]
    entry = "comment-scope.mjs" if comment else "draft-scope.mjs"
    if access:
        entry = "reader-access.mjs"
        args.extend([ORG, access])
    elif comment:
        args.append(ORG)
    result = subprocess.run(
        ["node", f"gui/tests/acceptance/product/{entry}", *args],
        cwd=ROOT, env={key: value for key, value in os.environ.items() if key in {
            "PATH", "LANG", "TMPDIR", "HOME", "MOBE_BROWSER_EXECUTABLE", "MOBE_BIN", "MOBE_NETWORK_ISOLATED",
            "MOBE_SERVICE_AUTOINSTALL", "MOBE_DAEMON_AUTOSTART", "PYTHONDONTWRITEBYTECODE"}},
        capture_output=True, text=True, timeout=270 if access else 190, stdin=subprocess.DEVNULL, check=True,
    )
    verdict = json.loads(result.stdout.strip().splitlines()[-1])
    if access:
        if verdict.get("mode") != access:
            return {"stage": "waiting-for-shared-post"}
        observations = {k: verdict[k] if type(verdict.get(k)) is bool else None
                        for k in ("sent", "before", "removed", "hidden")}
        return {"stage": "reader-access", "mode": access, **observations}
    if comment:
        if type(verdict.get("verified")) is not bool:
            return {"stage": "waiting-for-comment-scope"}
        return {"stage": "comment-scope", "verified": verdict["verified"]}
    if type(verdict.get("verified")) is not bool or type(verdict.get("direct")) is not bool:
        raise ScenarioFailure("group draft check incomplete")
    return {"stage": "group-draft", "verified": verdict["verified"], "direct": verdict["direct"]}


def reader_check(scenario, group, message_id, access, samples):
    if samples[-1][1] is not True or samples[-1][2] is not True:
        return {"stage": "waiting-for-shared-post", "samples": samples}
    result = browser_check(scenario, group, message_id, access=access)
    return {**result, "samples": samples}


def visible_publication(daemon, user, mid, body, published):
    group = user["conversationId"]
    listing = daemon.request("feed.blocks.list", {"from": user["from"], "list": "all"})
    rows = [row for row in listing["items"] if row["blockId"] == mid and row["conversationId"] == group]
    try:
        found = daemon.request("feed.blocks.get", {**user, "blockId": mid})["item"]
    except ScenarioFailure as exc:
        if str(exc) == "feed.blocks.get: BLOCK_NOT_FOUND":
            return False
        if (str(exc) == "feed.blocks.get: DAEMON_UNAVAILABLE" and listing.get("partial") is True
                and not rows and published is False):
            return False
        raise
    return (found["conversationId"] == group and found["blockId"] == mid and found["message"] == body
            and len(rows) == 1 and rows[0]["message"] == body)


def exercise(scenario, leave=False, *, quotes=False, draft=False, comment=False, access=None):
    owner = canonical_user_uri(scenario.devices["a"].owner)
    viewer = canonical_user_uri(scenario.devices["b"].owner)
    assert owner != viewer
    writer, reader = scenario.a, scenario.b
    if draft or comment or access:
        for device in (writer, reader):
            if device.request("org.use", {"org": ORG}).get("current") != ORG:
                raise ScenarioFailure("test organization unavailable")
            if [row["org"] for row in device.request("org.list", {})["orgs"] if row.get("current")] != [ORG]:
                raise ScenarioFailure("test organization not selected")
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
    if draft:
        return browser_check(scenario, group, mid)
    assert writer.request("feed.blocks.publish", {**sender, "blockId": mid, "published": True})["published"]
    assert visible_publication(writer, sender, mid, body, True)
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
        seen = visible_publication(reader, recipient, mid, body, replica[0].get("published"))
        samples.append([offset, replica[0].get("published"), seen])
        if seen and (not access or samples[-1][1] is True) and (
            not quotes or (samples[-1][1] is True and has_quotes(reader, recipient, chain))
        ):
            break
    if access:
        return reader_check(scenario, group, mid, access, samples)
    if comment:
        if not seen:
            return {"stage": "waiting-for-comment-scope", "samples": samples}
        result = browser_check(scenario, group, mid, comment=True)
        return {**result, "samples": samples}
    if quotes:
        peer_quotes = has_quotes(reader, recipient, chain)
        if not seen or not peer_quotes or samples[-1][1] is not True:
            return {"stage": "waiting-for-shared-quote", "samples": samples, "chatQuotes": peer_quotes}
        return quote_access(scenario, sender, recipient, chain, samples)
    if not seen:
        return {"stage": "shared-post-unavailable", "samples": samples}
    return check_access(scenario, sender, recipient, mid, body, samples, leave)


def has_quotes(daemon, user, chain):
    rows = daemon.request("conversations.history", {**user, "mode": "tail", "limit": 20})["entries"]
    return retained(rows, chain)


def retained(rows, chain):
    for index, (key, message) in enumerate(chain):
        matches = [row for row in rows if row["messageId"] == key and row.get("message") == message]
        if len(matches) != 1:
            return False
        if index and matches[0].get("replyTo", {}).get("messageId") != chain[index - 1][0]:
            return False
    return True


def withdrawn_history(reader, recipient, mid):
    """Wait for the original reader to observe this exact withdrawal before checking quote retention."""
    ref = {"conversationId": recipient["conversationId"], "blockId": mid}
    until = time.monotonic() + 65
    while time.monotonic() < until:
        try:
            daemon_request_once("feed.blocks.get", {**recipient, "blockId": mid},
                                socket_path=reader.root / "state" / "daemon.sock", timeout=20)
        except RequestPortError as error:
            if error.response_missing:
                raise
            if error.code != "BLOCK_NOT_FOUND" or error.data != ref:
                return None
            listing = reader.request("feed.blocks.list", {"from": recipient["from"], "list": "all"})
            if listing.get("nextCursor"):
                return None
            if not any(all(item.get(key) == value for key, value in ref.items()) for item in listing["items"]):
                rows = reader.request("conversations.history", {**recipient, "mode": "tail", "limit": 20})["entries"]
                originals = [row for row in rows if row["messageId"] == mid]
                if not originals or (len(originals) == 1 and originals[0].get("published") is False):
                    return rows
        time.sleep(1)
    return None


def quote_access(scenario, sender, recipient, chain, samples):
    writer, reader = scenario.a, scenario.b
    mid = chain[0][0]
    receipt = writer.request("feed.blocks.publish", {**sender, "blockId": mid, "published": False})
    if (receipt.get("published") is not False or receipt.get("conversationId") != sender["conversationId"]
            or receipt.get("blockId") != mid or sender["conversationId"] != recipient["conversationId"]):
        return {"stage": "withdrawn-quote-lost", "samples": samples}
    rows = withdrawn_history(reader, recipient, mid)
    if rows is None:
        return {"stage": "waiting-for-withdrawal", "samples": samples, "chatQuotes": True}
    if not retained(rows, chain):
        return {"stage": "withdrawn-quote-lost", "samples": samples}
    if not end_access(scenario, sender, recipient, leave=False):
        return {"stage": "quote-still-readable", "samples": samples}
    hidden = denied(reader, "feed.blocks.get", {**recipient, "blockId": mid}, removed=True)
    listed = reader.request("feed.blocks.list", {"from": recipient["from"], "list": "all"})["items"]
    refused, _ = check_write(writer, reader, sender, recipient, mid, removed=True)
    return {
        "stage": "quote-removed", "samples": samples, "authorRetained": has_quotes(writer, sender, chain),
        "denied": hidden and refused and all(row["blockId"] != mid for row in listed),
    }


def denied(daemon, method, params, *, removed):
    try:
        daemon_request_once(method, params, socket_path=daemon.root / "state" / "daemon.sock", timeout=20)
    except RequestPortError as error:
        if error.response_missing:
            raise
        if error.code == "CONVERSATION_NOT_MEMBER":
            return removed and error.data == {"reason": "removed", "conversationId": params["conversationId"]}
        if error.code == "CONVERSATION_NOT_FOUND":
            return not removed and error.data == {"conversationId": params["conversationId"]}
        if error.code in {"BLOCK_NOT_FOUND", "PERMISSION_DENIED"}:
            return False
        raise
    return False


def matches_admission(items, recipient, join_id, phase):
    return (
        len(items) == 1 and bool(join_id) and items[0].get("joinId") == join_id
        and items[0].get("account") == recipient["from"] and items[0].get("organization") == ORG
        and items[0].get("conversationId") == recipient["conversationId"] and items[0].get("phase") == phase
        and items[0].get("available") is (phase in ("member", "rejoined"))
    )


def roster(result, sender, *, receipt=False):
    if result.get("ok") is not True or result.get("conversationId") != sender["conversationId"]:
        return None
    if receipt:
        if not isinstance(result.get("entryId"), str) or not result["entryId"].strip():
            return None
    elif result.get("createdBy") != sender["from"]:
        return None
    people = [row.get("memberId") for row in result.get("members", [])]
    if not all(isinstance(key, str) and key for key in people) or len(people) != len(set(people)):
        return None
    return set(people)


def end_access(scenario, sender, recipient, *, leave, rejoined_id=None):
    def latest():
        return scenario.b.request("conversations.members.leave.status", recipient)["items"]

    before = roster(scenario.a.request("conversations.get", sender), sender)
    if not before or not {sender["from"], recipient["from"]} <= before:
        raise ScenarioFailure("original group roster unavailable")
    expected = before - {recipient["from"]}
    current, = latest()
    join_id = current["joinId"]
    expected_join = rejoined_id if rejoined_id is not None else join_id
    phase = "rejoined" if rejoined_id is not None else "member"
    if not matches_admission([current], recipient, expected_join, phase):
        raise ScenarioFailure("original membership not available")
    if leave:
        item = scenario.b.request("conversations.members.leave", {
            **recipient, "joinId": join_id, "version": current["version"],
        }).get("item", {})
        if not matches_admission([item], recipient, join_id, "waiting"):
            return False
    else:
        receipt = scenario.a.request("conversations.members.remove", {
            **sender, "memberId": recipient["from"], "idempotencyKey": uuid4().hex,
        })
        if roster(receipt, sender, receipt=True) != expected:
            return False
    history = {**recipient, "mode": "tail", "limit": 20}
    deadline = time.monotonic() + 80
    while time.monotonic() < deadline:
        items = latest()
        if len(items) != 1 or items[0].get("joinId") != join_id:
            return False
        if items[0].get("phase") in {"removed", "left"}:
            if not matches_admission(items, recipient, join_id, "left" if leave else "removed"):
                return False
            after = roster(scenario.a.request("conversations.get", sender), sender)
            return after == expected and denied(scenario.b, "conversations.history", history, removed=not leave)
        time.sleep(1)
    return False


def check_write(writer, reader, sender, recipient, mid, *, removed):
    message = "denied-" + uuid4().hex
    reply = {
        **recipient, "replyTo": mid, "feedBlockId": mid, "message": message,
        "summary": message, "idempotencyKey": uuid4().hex,
    }
    refused = denied(reader, "conversations.post", reply, removed=removed)
    rows = writer.request("conversations.history", {**sender, "mode": "tail", "limit": 40})["entries"]
    return refused and not any(row.get("message") == message for row in rows), rows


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
    if not end_access(scenario, sender, recipient, leave=leave):
        return {"stage": "visible", "samples": samples, "restored": True, "denied": False}
    blocked = denied(reader, "feed.blocks.get", post, removed=not leave)
    listed = reader.request("feed.blocks.list", {"from": recipient["from"], "list": "all"})["items"]
    refused_post, root = check_write(writer, reader, sender, recipient, mid, removed=not leave)
    single = [r["message"] for r in root if r.get("messageId") == mid] == [body]
    return {
        "stage": "visible", "samples": samples, "restored": True, "left": leave,
        "denied": blocked and all(r["blockId"] != mid for r in listed),
        "writeDenied": refused_post and single,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    for flag in ("draft", "quotes", "comment"):
        modes.add_argument("--" + flag, action="store_true")
    modes.add_argument("--access", choices=["comment", "reply", "link", "locate", "retry"])
    options = parser.parse_args()
    try:
        with members() as lab:
            result = exercise(lab, **vars(options))
            if result.get("restored") and result.get("denied"):
                result["departure"] = exercise(lab, leave=True)
    except Exception as error:
        print("shared post prerequisite", type(error).__name__, file=sys.stderr)
        raise
    print(json.dumps(result), flush=True)
