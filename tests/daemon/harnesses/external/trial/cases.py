"""Read results from a separate operator connection after exercising the private channel."""

import json
import time
from .driver import OPERATOR, until


def ask(host, action, op="look", **params):
    raw = host.ask(action, op, **params)
    assert raw["kind"] == "result", (action, raw.get("kind"), raw.get("code"))
    return raw["result"]


def pending(host):
    return ask(host, "list")["deliveries"]


def pair(t):
    va = t.enroll("alpha", "lab-one")
    vb = t.enroll("beta", "lab-two")

    def person(method, **kw):
        return t.rpc(method, **{"from": OPERATOR}, **kw)

    def inbox(agent):
        return t.rpc("message.query", view="inbox", **{"from": agent})["entries"]

    with t.connect("alpha") as a, t.connect("beta") as b:
        assert not pending(a) and not pending(b)
        ra, rb = [bot.challenges[0]["agent"] for bot in [a, b]]
        assert ra != rb
        aid = ra.split(":")[-1]
        assert a.ask("renew")["checkInbox"] is False
        assert b.ask("renew")["checkInbox"] is False
        first = ask(b, "send", "private", to=ra, message="synthetic 一")
        assert first["status"] == "accepted"
        assert ask(b, "result", operation="private") == first

        def hint():
            time.sleep(0.25)
            return a.ask("renew")["checkInbox"]

        until(hint, timeout=8)
        print("received prompt from hc")
        (received,) = pending(a)
        mid = received["deliveryId"]
        assert (
            mid == first["messageId"]
            and received["to"] == ra
            and "from" not in received
        )
        before = inbox(ra)
        preview = ask(a, "preview", deliveryId=mid)
        assert preview["message"] == "synthetic 一" and preview["from"] == rb
        assert before == inbox(ra) and [received] == pending(a)
        assert not pending(b)
        print("private delivery once and own read only")
        wake = ask(a, "wake", "wake-private", deliveryId=mid)
        assert wake["status"] == "submit" and wake["prompt"] == "Check your Mobe inbox."
        held = ask(
            a,
            "acceptance",
            "wake-private",
            deliveryId=mid,
            status="accepted",
            receipt="test-ack",
        )
        assert held["status"] == "accepted" and len(pending(a)) == 1
        assert ask(a, "wake", "other", deliveryId=mid) == held
        answer = ask(
            a, "reply", "private-answer", deliveryId=mid, message="synthetic two"
        )
        assert answer["status"] == "replied"
        rx = [row for row in inbox(rb) if row["messageId"] == answer["replyMessageId"]]
        assert len(rx) == 1 and rx[0]["from"] == ra and rx[0]["to"] == rb
        assert not pending(a)
        until(lambda: b.ask("renew")["checkInbox"] or time.sleep(0.25), timeout=8)
        assert (
            ask(b, "ack", "ack-answer", deliveryId=answer["replyMessageId"])["status"]
            == "acknowledged"
        )
        print(
            "agent reply, acceptance independent from settlement, exact author checked"
        )
        assert not b.ask("renew")["checkInbox"]
        group = person(
            "conversations.create",
            title="controlled",
            members=["alpha", "beta"],
            idempotencyKey="create-group",
        )["conversationId"]
        for key, opts in [("plain", {}), ("selected", {"mentions": [aid]})]:
            post = person(
                "message.send",
                conversationId=group,
                message="@alpha synthetic",
                summary="stage",
                idempotencyKey=key,
                **opts,
            )
            if opts:
                until(hint, timeout=8)
            else:
                time.sleep(0.7)
                assert not hint()
            assert not b.ask("renew")["checkInbox"]
            assert len(pending(a)) == bool(opts) and not pending(b)
        (mention,) = pending(a)
        d = mention["deliveryId"]
        assert d != post["messageId"] and mention["groupMessageId"] == post["messageId"]
        text = ask(a, "preview", deliveryId=d)
        assert (
            text["message"] == "@alpha synthetic"
            and text["untrusted"]
            and text["kind"] == "mention"
        )
        assert [mention] == pending(a)
        print("structured mention once, typed text zero, unrelated member zero")
        ack = ask(a, "reply", "mention-answer", deliveryId=d, message="answer")
        assert ack["status"] == "replied" and not pending(a)
        found = person("conversations.history", conversationId=group, mode="tail")[
            "entries"
        ]
        match = [x for x in found if x["messageId"] == ack["replyMessageId"]]
        assert (
            len(match) == 1
            and match[0]["from"] in (ra, aid)
            and match[0]["replyTo"]["messageId"] == post["messageId"]
        )
        print("group author and original post verified")
        hello = ask(a, "send", "user-send", to=OPERATOR, message="a greeting")
        assert hello["status"] == "accepted"
        rows = []
        for chat in person("conversations.list")["conversations"]:
            if chat["conversationId"].startswith("c."):
                rows.extend(
                    person(
                        "conversations.history",
                        conversationId=chat["conversationId"],
                        mode="tail",
                    )["entries"]
                )
        matches = [x for x in rows if x["messageId"] == hello["messageId"]]
        assert len(matches) == 1 and matches[0]["from"] in (ra, aid)
        print("synthetic local UID history verified original author")
    until(lambda: t.status("alpha")["state"] == "offline")
    with t.connect("beta") as b:
        later = ask(b, "send", "offline", to=ra, message="offline")
        assert later["status"] == "accepted"
    with t.connect("alpha") as a:
        (delivery,) = pending(a)
        d = delivery["deliveryId"]
        assert (
            d == later["messageId"]
            and ask(a, "wake", "lost-receipt", deliveryId=d)["status"] == "submit"
        )
    until(lambda: t.status("alpha")["state"] == "offline")
    t.stop()
    t.start()
    for who, v in (("alpha", va), ("beta", vb)):
        until(lambda: t.status(who)["state"] == "offline")
        state = t.cli("connector", "status", who)
        print("restart", who, state.get("state"))
        assert state["state"] == "offline" and state["version"] == v
        if not state.get("endpoint"):
            t.cli(
                "start",
                "external",
                "--name",
                who,
                "--connector-stdin",
                body={"version": v, "resume": True},
            )
    with t.connect("alpha") as a:
        assert pending(a)[0]["deliveryId"] == d
        assert ask(a, "wake", "lost-receipt", deliveryId=d)["status"] == "unknown"
        assert ask(a, "wake", "new-op", deliveryId=d)["status"] == "unknown"
        assert (
            ask(
                a,
                "acceptance",
                "lost-receipt",
                deliveryId=d,
                status="accepted",
                receipt="proved",
            )["status"]
            == "accepted"
        )
        assert ask(a, "ack", "confirm", deliveryId=d)["status"] == "acknowledged"
        assert not pending(a)
    print("offline, reconnect, missing receipt held until positive lookup")
    for name, v in (("alpha", va), ("beta", vb)):
        assert (
            t.cli(
                "connector",
                "release",
                name,
                "--operation",
                "end",
                "--binding-version",
                v,
            )["state"]
            == "revoked"
        )
    print("released both")


def _configure_native(t):
    agent = t.rpc("agent.create", name="alpha", harness="claude")["agent"]

    def binding():
        return t.rpc("agent.model.status", name="alpha")

    row = binding()
    t.rpc(
        "agent.model.configure",
        name="alpha",
        operationId="select-native",
        expectedBindingRevision=0,
        expectedCellRevision=row["cell"]["revision"],
        configuration={
            "harness": "claude",
            "model": "group/work",
        },
    )
    return agent["uri"], binding


def interrupted(t):
    _interrupt(t, rotate=False)


def reselect(t):
    _interrupt(t, rotate=True)


def _interrupt(t, *, rotate):
    from .driver import NODE
    from .host import Installation

    target, _ = _configure_native(t)
    t.enroll("beta", "lab-two")

    def send(op):
        with t.connect("beta") as bot:
            return ask(bot, "send", op, to=target, message=op)["messageId"]

    pilot = send("pilot")
    (t.d / "permit").write_text(pilot)
    t.cli("start", "claude", "--name", "alpha", "--model", "group/work")
    started = t.d / "claude.started"
    lines = t.d / "claude.lines"
    (t.d / "read-once").touch()
    until(lambda: "ack-ok" in started.read_text().splitlines())
    assert pilot in lines.read_text()
    host = t.hosts["alpha"]
    offer = t.cli("connector", "prepare", "alpha", "--operation", "first", body=host.proposal())
    assert offer["stopsMember"] and offer["currentHarness"] == "claude"
    proof = host.confirm(offer, "first", OPERATOR.removeprefix("user:"), NODE)
    assert target == offer["agent"]

    def inbox():
        return {r["messageId"] for r in t.rpc("message.query", view="inbox", **{"from": target})["entries"]}

    def stopped(ids):
        status = t.status("alpha")
        assert status["state"] == "stopping" and not status.get("endpoint")
        assert started.read_text().splitlines().count("started") == 1
        assert inbox() == ids

    assert not inbox()
    request = dict(name="alpha", harness="external")
    try:
        t.rpc("agent.start", **request, connector=proof)
    except AssertionError as error:
        assert error.args[0] == ("agent.start", "SERVICE_UNAVAILABLE")
    else:
        raise AssertionError("inventory interruption was ignored")
    assert not (t.d / "interrupt-inventory").exists()
    original = send("first-pending")
    during = send("during")
    (t.d / "read-once").touch()
    until(lambda: "read-refused" in started.read_text().splitlines())
    stopped({original, during})
    assert original not in lines.read_text() and during not in lines.read_text()
    t.stop()
    if rotate:
        successor = Installation("alpha", "lab-one")
        successor.route.update(context="other-entry", authorization="2")
        (t.d / "verified").write_bytes(successor.public + t.hosts["beta"].public)
    t.start()
    after = send("after")
    (t.d / "read-once").touch()
    until(lambda: started.read_text().splitlines().count("read-refused") == 2)
    stopped({original, during, after})
    assert not any(item in lines.read_text() for item in (original, during, after))
    print("old member fenced, three pending across daemon restart")
    command = {"resume": True, "version": proof["version"]}
    if rotate:
        try:
            t.rpc("agent.start", **request, connector=command)
        except AssertionError as error:
            assert error.args[0] == ("agent.start", "SERVICE_UNAVAILABLE")
        else:
            raise AssertionError("Retired installation retained its approval")
        recovery = t.status("alpha")
        assert recovery["state"] == "needs-recovery" and "endpoint" not in recovery
        t.stop()
        t.start()
        assert t.status("alpha") == recovery
        try:
            t.rpc("agent.start", **request, connector=command)
        except AssertionError as error:
            assert error.args[0] == ("agent.start", "CALLER_NOT_AUTHORIZED")
        else:
            raise AssertionError("Restart resurrected the old approval")
        assert started.read_text().splitlines().count("started") == 1
        assert inbox() == {original, during, after}
        offer = t.cli("connector", "prepare", "alpha", "--operation", "choose-again",
                      "--binding-version", proof["version"], body=successor.proposal())
        assert not offer["stopsMember"] and offer["agent"] == target
        command = successor.confirm(offer, "choose-again", OPERATOR.removeprefix("user:"), NODE,
                                    previous=proof["version"])
        t.hosts["alpha"] = successor
        print("changed target refused after stop, recovery survived restart, new target authorized")
    ack = t.rpc("agent.start", **request, connector=command)
    assert ack["accepted"]
    with t.connect("alpha") as bot:
        assert {item["deliveryId"] for item in pending(bot)} == {original, during, after}
    print("verified stop, new member sees all pending")


def handover(t):
    _, binding = _configure_native(t)
    saved = binding()["binding"]
    va = t.enroll("alpha", "lab-one")
    vb = t.enroll("beta", "lab-two")
    assert binding()["binding"] == saved
    payload = {
        "version": va,
        "operation": "transfer",
        "bindingRevision": 1,
        "replace": True,
    }

    def switch():
        return t.cli(
            "start",
            "claude",
            "--name",
            "alpha",
            "--model",
            "group/work",
            "--connector-stdin",
            body=payload,
        )

    with t.connect("alpha") as a, t.connect("beta") as b:
        ra = a.challenges[0]["agent"]
        (t.d / "gone").touch()
        try:
            switch()
        except AssertionError as err:
            assert "TARGET_NOT_FOUND" in str(err), str(err)[:100]
            print("model unavailable refused with correct error")
        else:
            raise RuntimeError("missing model not rejected")
        (t.d / "gone").unlink()
        assert t.status("alpha")["state"] == "online" and not pending(a)
        r = ask(b, "send", "first", to=ra, message="uncertain first")
        old = r["messageId"]
        assert ask(a, "wake", "unknown-wake", deliveryId=old)["status"] == "submit"
    until(lambda: t.status("alpha")["state"] == "offline")
    with t.connect("beta") as b:
        other = ask(b, "send", "second", to=ra, message="fresh second")["messageId"]
    (t.d / "permit").write_text(other)
    assert switch()["accepted"]
    assert t.status("alpha")["state"] == "native"
    assert saved == binding()["binding"]
    lines = t.d / "claude.lines"

    def notifications():
        return (
            [json.loads(raw) for raw in lines.read_text().splitlines()]
            if lines.is_file()
            else []
        )

    def counts():
        return [
            sum(1 for frame in notifications() if item in json.dumps(frame))
            for item in (old, other)
        ]

    def pending_ids():
        return {
            r["messageId"]
            for r in t.rpc("message.query", view="inbox", **{"from": ra})["entries"]
        }

    (t.d / "read-once").touch()
    until(lambda: counts()[1] >= 1)
    print("before restart", counts())
    assert counts() == [0, 1]
    try:
        until(lambda: "ack-ok" in (t.d / "claude.started").read_text(), timeout=5)
    except TimeoutError:
        print((t.d / "claude.started").read_text()[-100:])
        raise
    assert pending_ids() == {old}
    t.stop()
    t.start()
    assert t.status("alpha")["state"] == "native"
    with t.connect("beta") as b:
        third = ask(b, "send", "after", to=ra, message="after restart")["messageId"]
        (t.d / "read-once").touch()
        until(
            lambda: any(third in json.dumps(frame) for frame in notifications()),
            timeout=24,
        )
    time.sleep(1)
    print(
        "after restart",
        counts(),
        "third",
        sum(third in json.dumps(frame) for frame in notifications()),
    )
    assert (
        counts() == [0, 1]
        and sum(third in json.dumps(frame) for frame in notifications()) == 1
    )
    assert pending_ids() == {old, third}
    assert saved == binding()["binding"]
    assert t.rpc("agent.stop", name="alpha")["ok"]
    assert (
        t.rpc("agent.connector.release", operation="end", version=vb, name="beta")[
            "state"
        ]
        == "revoked"
    )


def expiry(t):
    from tests.daemon.harnesses.external.link.test_wire import Host as SignatureProbe

    def require_closed(bot):
        try:
            reply = bot.ask("renew", "old")
        except (ConnectionError, EOFError):
            return
        assert reply["kind"] == "error" and "result" not in reply

    v = t.enroll("alpha", "lab-one")
    other = t.enroll("beta", "lab-two")
    with t.stream("alpha") as stream:
        wrong = SignatureProbe(stream, t.hosts["beta"].key)
        reply = wrong.ask("open")
        assert reply == {"kind": "error", "code": "DENIED"}
    assert t.status("alpha")["state"] == "offline"
    print("separate installation refused")
    with t.connect("alpha") as a, t.connect("beta") as b:
        address = a.challenges[0]["agent"]
        letter = ask(b, "send", "only-a", to=address, message="for A")
        mid = letter["messageId"]
        denied = b.ask("preview", "wrong-mailbox", deliveryId=mid)
        assert denied["kind"] == "error" and "result" not in denied
        assert ask(a, "preview", deliveryId=mid)["message"] == "for A"
        assert a.ask(
            "send", "proxy", message="blocked", to=address, onBehalfOf=OPERATOR
        ) == {"kind": "error", "code": "DENIED"}
    print("other inbox and delegated send refused")
    until(lambda: t.status("alpha")["state"] == "offline")
    with t.connect("alpha") as a:
        start = time.monotonic()
        endpoint = t.status("alpha")["endpoint"]
        until(lambda: t.status("alpha")["state"] == "offline", timeout=36)
        assert 28 <= time.monotonic() - start <= 36
        assert t.status("alpha")["endpoint"] == endpoint
        require_closed(a)
    print("expiry while hc still running")
    with t.connect("alpha") as a:
        assert [r["deliveryId"] for r in pending(a)] == [mid]
        assert ask(a, "close", "done") == {"connected": False}
    until(lambda: t.status("alpha")["state"] == "offline")
    with t.connect("alpha") as a, t.connect("beta") as b:
        assert (
            t.rpc(
                "agent.connector.release", name="alpha", operation="revoke", version=v
            )["state"]
            == "revoked"
        )
        require_closed(a)
        assert not pending(b)
        assert t.status("beta")["state"] == "online"
        assert "endpoint" not in t.status("alpha")
    assert (
        t.rpc("agent.connector.release", name="beta", operation="done", version=other)[
            "state"
        ]
        == "revoked"
    )
    print("graceful close and revocation checked independently")
