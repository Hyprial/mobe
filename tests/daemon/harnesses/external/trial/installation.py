"""Disposable publisher and two independent subjects. Never install test policy into a running service."""

from base64 import b64decode, b64encode
from hashlib import sha256
import json
from pathlib import Path
from time import time_ns

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .cases import ask, pending
from .driver import NODE, OPERATOR, OWNER, Trial, run, until
from .host import PROTOCOL, canonical

METHODS = (
    "agent.connector.prepare",
    "agent.connector.release",
    "agent.connector.status",
    "agent.start",
    "agent.connector.installation",
    "agent.connector.assignment",
)
ISSUER = "https://issuer.example.test"
HOST = {"publisher": "host-fixture", "package": "runner", "version": "1", "digest": "c" * 64}
PLUGIN = {"publisher": "bridge-fixture", "package": "connector", "version": "2", "digest": "d" * 64}


def trust_test_publisher(key):
    from mobe.core.app.application.actors.communications import installations

    assert len(key) == 32 and not installations.PUBLISHERS
    policy = installations.Publisher(
        key,
        ("host-fixture", "runner"),
        ("bridge-fixture", "connector"),
        frozenset({("1", "c" * 64, "2", "d" * 64)}),
    )
    installations.PUBLISHERS = {("trial", "primary"): policy}


class SignedTrial(Trial):
    worker = "--signed-worker"

    def __init__(self, d, archive):
        super().__init__(d, archive)
        self.publisher = Ed25519PrivateKey.generate()
        (self.d / "verified").write_bytes(self.publisher.public_key().public_bytes_raw())

    def statement(self, installation, sequence=1, state="active"):
        now = time_ns() // 1_000_000
        row = dict(
            purpose="mobe.external.installation.v1",
            protocol=PROTOCOL,
            host=installation.route["host"],
            signer="trial",
            keyId="primary",
            issuer=ISSUER,
            account=OPERATOR.split(":", 1)[1],
            device=NODE,
            hostRelease=HOST,
            pluginRelease=PLUGIN,
            publicKey=b64encode(installation.public).decode(),
            sequence=sequence,
            issuedAtMs=now - 1000,
            expiresAtMs=now + 600000,
            state=state,
        )
        return {"statement": row, "signature": b64encode(self.publisher.sign(canonical(row))).decode()}

    def enroll_assigned(self, name):
        host = self.hosts[name]
        operation = "first-" + name
        offer = self.rpc("agent.connector.prepare", name=name, operation=operation, host=host.proposal())
        assert offer["create"] and offer["agent"] is None
        claims = json.loads(b64decode(offer["challenge"], validate=True))
        proof = host.confirm(offer, operation, OPERATOR.split(":", 1)[1], NODE)
        args = dict(name=name, operation=operation, version=offer["version"])
        assert self.rpc("agent.start", name=name, harness="external", connector=proof)["accepted"]
        before = until(lambda: self.status(name).get("endpoint"))
        assigned = self.rpc("agent.connector.assignment", **args)
        assert set(assigned) == {
            "ok",
            "issuer",
            "account",
            "owner",
            "device",
            "agent",
            "entity",
            "member",
            "source",
            "host",
            "subject",
            "context",
            "authorization",
            "operation",
            "version",
            "fingerprint",
        }
        for k in (
            "issuer",
            "account",
            "owner",
            "device",
            "member",
            "source",
            "host",
            "subject",
            "context",
            "authorization",
            "operation",
        ):
            assert assigned[k] == claims[k]
        assert assigned["owner"] == OWNER and assigned["device"] == NODE
        assert assigned["fingerprint"] == offer["fingerprint"] == sha256(host.public).hexdigest()
        assert assigned["version"] == host.binding and assigned["ok"] is True
        assert assigned["agent"] != "new" and assigned["entity"] != "unassigned"
        assert self.rpc("agent.connector.assignment", **args) == assigned
        assert self.status(name)["state"] == "offline" and self.status(name)["endpoint"] == before
        matches = [a for a in self.rpc("agent.list")["agents"] if a["actor"] == name]
        assert len(matches) == 1 and matches[0]["uri"] == assigned["agent"]
        host.agent, host.entity = assigned["agent"], assigned["entity"]
        return args, assigned


def catalog(trial):
    before = trial.rpc("ping")
    page = trial.rpc("daemon.catalog")
    after = trial.rpc("ping")
    assert before["epoch"] == page["epoch"] == after["epoch"]
    assert all(
        s["running"] and not s.get("restorePending") and s["zenoh"]["isolated"] for s in (before, after)
    )
    by_name = {row["name"]: row for row in page["methods"]}
    assert len(page["methods"]) == len(by_name)
    result = [by_name[name] for name in METHODS]
    for row in result:
        if row["name"] == "agent.start":
            continue
        assert (row["declared"], row["state"], row["callable"], row["reason"]) == (
            True,
            "disabled",
            False,
            None,
        )
        assert not row["httpExposed"] and row["audience"] == ["local-operator"]
    return result


def refusal(t, method, **params):
    try:
        t.rpc(method, **params)
    except AssertionError as exc:
        assert exc.args[0] == (method, "CALLER_NOT_AUTHORIZED"), exc.args[0]
        return
    raise AssertionError(f"{method} unexpectedly succeeded")


def verify(t):
    alpha, beta = t.hosts["alpha"], t.hosts["beta"]
    beta.route["host"] = alpha.route["host"]
    beta.key, beta.public = alpha.key, alpha.public
    proof = t.statement(alpha)
    unknown = {**proof, "signature": b64encode(alpha.key.sign(canonical(proof["statement"]))).decode()}
    refusal(t, "agent.connector.installation", **unknown)
    refusal(t, "agent.connector.prepare", name="alpha", operation="unapproved", host=alpha.proposal())
    assert not any(a["actor"] == "alpha" for a in t.rpc("agent.list")["agents"])
    receipt = t.rpc("agent.connector.installation", **proof)
    assert receipt == t.rpc("agent.connector.installation", **proof)
    assert receipt["state"] == "active" and receipt["fingerprint"] == sha256(alpha.public).hexdigest()
    first, assigned = t.enroll_assigned("alpha")
    other, _ = t.enroll_assigned("beta")
    assert first["version"] != other["version"] and alpha.agent != beta.agent
    refusal(t, "agent.connector.assignment", **{**first, "operation": other["operation"]})
    print(
        "PASS one attested installation, two assignments read before first open, independent member identities"
    )
    with t.connect("beta") as b:
        with t.connect("alpha") as a:
            assert ask(a, "close") == {"connected": False}
        until(lambda: t.status("alpha")["state"] == "offline")
        assert t.rpc("agent.connector.assignment", **first) == assigned
        request = ask(b, "send", "offline", to=alpha.agent, message="synthetic delivery")
        with t.connect("alpha") as a:
            (item,) = pending(a)
            assert item["deliveryId"] == request["messageId"]
            assert ask(a, "preview", deliveryId=item["deliveryId"])["untrusted"]
            assert pending(a) == [item]
            sent = ask(a, "reply", "reply-once", deliveryId=item["deliveryId"], message="synthetic response")
            assert ask(a, "result", operation="reply-once") == sent
            (reply,) = pending(b)
            assert reply["deliveryId"] == sent["replyMessageId"]
            assert ask(b, "preview", deliveryId=reply["deliveryId"])["from"] == alpha.agent
            assert (
                t.rpc("agent.connector.release", **{**first, "operation": "remove-one"})["state"] == "revoked"
            )
            refusal(t, "agent.connector.assignment", **first)
        assert t.status("beta")["state"] == "online" and ask(b, "renew")["connected"]
        print("PASS close and open with original binding, one offline reply, release independent of sibling")
        withdrawn = t.statement(beta, 2, "revoked")
        assert t.rpc("agent.connector.installation", **withdrawn)["state"] == "revoked"
        refusal(t, "agent.connector.assignment", **other)
        assert t.status("beta")["state"] != "online"
        try:
            response = b.ask("renew")
        except (EOFError, ConnectionError):
            pass
        else:
            assert response["kind"] == "error"
    t.stop()
    t.start()
    refusal(t, "agent.connector.installation", **proof)
    refusal(t, "agent.connector.assignment", **other)
    assert t.status("beta")["version"] == other["version"]
    assert t.rpc("agent.connector.release", **{**other, "operation": "remove-two"})["state"] == "revoked"
    print(
        "PASS issuer withdrawal persisted through restart, stale authorization refused, operator can still release"
    )


def exercise(archive: Path, out: Path | None = None):
    def installation(t):
        rows = catalog(t)
        verify(t)
        if out:
            raw = (json.dumps(rows, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()
            with out.open("xb") as dest:
                dest.write(raw)
            print("Six catalog rows from one ready daemon, SHA-256", sha256(raw).hexdigest())

    run(installation, archive, trial_type=SignedTrial)
