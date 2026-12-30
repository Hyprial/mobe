"""A second host with no chat tree. Owns its route, execution and installation key."""

from base64 import b64decode, b64encode
import hashlib
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tests.daemon.harnesses.external.link.test_wire import packet, read

PROTOCOL = "mobe.external.v1"
REQUIRED = sorted(
    ["route", "call", "accept", "lookup", "untrusted-content", "invalidate"]
)


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()


class Installation:
    def __init__(self, name, host):
        self.name = name
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes_raw()
        self.route = dict(
            host=host,
            subject=name,
            authorization="1",
            execution="run",
            context=name + "-entry",
        )
        self.binding = None
        self.agent = None
        self.entity = None
        self.active = True

    def proposal(self):
        return {**self.route, "protocol": PROTOCOL, "capabilities": REQUIRED}

    def confirm(self, offer, operation, owner, node, *, previous=None):
        challenge = b64decode(offer["challenge"], validate=True)
        row = json.loads(challenge)
        assert canonical(row) == challenge
        expected = {
            **self.route,
            "purpose": "confirm",
            "requires": REQUIRED,
            "protocol": PROTOCOL,
            "operation": operation,
            "member": self.name,
            "device": node,
            "account": owner,
            "nonce": offer["approval"],
            "binding": offer["version"],
            "expectedVersion": previous,
            "issuer": "https://issuer.example.test",
        }
        assert self.active and all(row[k] == v for k, v in expected.items())
        assert offer["fingerprint"] == hashlib.sha256(self.public).hexdigest()
        assert offer["member"] == self.name and offer["operation"] == operation
        assert row["agent"] == (offer["agent"] or "new")
        assert row["owner"] == "connector-test"
        assert bool(offer["create"]) == (row["entity"] == "unassigned")
        self.agent = offer["agent"]
        self.entity = None if offer["create"] else row["entity"]
        self.binding = offer["version"]
        params = {k: offer[k] for k in ("approval", "operation", "version")}
        return dict(
            params, signature=b64encode(self.key.sign(challenge)).decode(), confirm=True
        )


class Host:
    def __init__(self, stream, installation):
        self.stream = stream
        self.installation = installation
        self.challenges = []
        self.stream.settimeout(10)

    def ask(self, action, op="look", **params):
        inst = self.installation
        request = {"action": action, "operation": op, "params": params}
        if action == "open":
            request.update(
                protocol=PROTOCOL,
                capabilities=REQUIRED,
                execution=inst.route["execution"],
            )
        self.stream.sendall(packet(request))
        challenge = read(self.stream)
        if challenge["kind"] != "challenge":
            return challenge
        wire = b64decode(challenge["data"], validate=True)
        row = json.loads(wire)
        assert canonical(row) == wire and inst.active
        expected = {
            **inst.route,
            "protocol": PROTOCOL,
            "requires": REQUIRED,
            "binding": inst.binding,
            "member": inst.name,
            "owner": "connector-test",
            "device": "local-a",
            "operation": op,
            "action": action,
            "digest": hashlib.sha256(canonical(params)).hexdigest(),
        }
        assert all(row[k] == v for k, v in expected.items())
        if self.challenges:
            first = self.challenges[0]
            assert all(
                row[k] == first[k]
                for k in ("epoch", "launch", "connection", "entity", "agent")
            )
        else:
            assert action == "open" and all(
                row[k] for k in ("epoch", "launch", "connection", "entity", "agent")
            )
            assert row["agent"].startswith("agent:")
            if inst.agent is None:
                inst.agent, inst.entity = row["agent"], row["entity"]
            assert inst.agent == row["agent"] and inst.entity == row["entity"]
        assert not any(p["nonce"] == row["nonce"] for p in self.challenges)
        self.challenges.append(row)
        signature = b64encode(inst.key.sign(wire)).decode()
        self.stream.sendall(packet({"signature": signature}))
        return read(self.stream)
