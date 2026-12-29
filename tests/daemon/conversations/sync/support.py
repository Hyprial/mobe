"""In-memory port substitutes. Seal tokens model an authenticated boundary without performing crypto."""

import json
from dataclasses import dataclass
from itertools import count


class Seals:
    def __init__(self):
        self.packets = {}
        self.serial = count()

    def for_device(self, org, device):
        return DeviceSeal(self, org, device)

    def rewrite(self, sample, change):
        org, sender, recipient, body = self.packets[sample.payload]
        frame = json.loads(body)
        change(frame)
        packet = self.for_device(org, sender).seal(recipient, json.dumps(frame).encode())
        return type(sample)(sample.key, packet)


class DeviceSeal:
    def __init__(self, bus, org, device):
        self.bus = bus
        self.org = org
        self.device = device

    def seal(self, recipient, content):
        packet = next(self.bus.serial).to_bytes(8, "big")
        self.bus.packets[packet] = self.org, self.device, recipient, content
        return packet

    def open(self, packet):
        record = self.bus.packets.get(packet)
        if record is None:
            return None
        org, sender, recipient, content = record
        if (org, recipient) == (self.org, self.device):
            return sender, content
        return None


class Network:
    def __init__(self):
        self.handlers = {}
        self.calls = []
        self.intercept = lambda key, samples, errors: samples

    def declare_query_handler(self, key, handler):
        handlers = self.handlers.setdefault(key, [])
        handlers.append(handler)
        return Registration(handlers, handler)

    def query(self, key, payload, *, timeout, errors, all_replies):
        from mobe.core.runtime.ports import TransportSample

        assert timeout > 0 and isinstance(errors, list) and all_replies is True
        self.calls.append((key, payload))
        samples = [
            TransportSample(reply_key, reply)
            for handler in tuple(self.handlers.get(key, ()))
            for reply_key, reply in handler(key, payload)
        ]
        return self.intercept(key, samples, errors)


@dataclass
class Registration:
    handlers: list
    handler: object

    def close(self):
        self.handlers.remove(self.handler)


class Admission:
    def __init__(self, device):
        self.device = device
        self.active = {"alice", "bob"}
        self.members = {"shared": {"alice", "bob"}, "private": {"bob"}}

    def device_active(self, device):
        return device in self.active

    def can_sync(self, peer, conversation):
        return {self.device, peer} <= self.members.get(conversation, set())


class Documents:
    """Model immutable entries with opaque values, a vector and a single merge call."""

    def __init__(self, rows=None):
        self.rows = rows or {}
        self.vectors = []
        self.deltas = []
        self.merges = []
        self.after_delta = lambda: None
        self.after_vector = lambda: None

    def list_conversations(self):
        return self.rows.keys()

    def state_vector(self, conversation):
        self.vectors.append(conversation)
        ids = sorted(self.rows.get(conversation, {}))
        self.after_vector()
        return json.dumps(ids).encode() if ids else b""

    def delta(self, conversation, vector):
        self.deltas.append((conversation, vector))
        mine = self.rows.get(conversation)
        self.after_delta()
        if mine is None:
            return None
        known = set(json.loads(vector)) if vector else set()
        missing = {key: value for key, value in mine.items() if key not in known}
        return json.dumps(missing).encode() if missing else b""

    def merge(self, conversation, delta):
        entries = json.loads(delta)
        self.merges.append((conversation, delta))
        self.rows[conversation] = {**self.rows.get(conversation, {}), **entries}


class Pair:
    def __init__(self, left=None, right=None):
        self.network = Network()
        self.seals = Seals()
        self.left = Documents(left)
        self.right = Documents(right)
        self.left_access = Admission("alice")
        self.right_access = Admission("bob")
        self.left_conflicts = []
        self.right_conflicts = []
        self.alice = self.channel("alice", self.left, self.left_access, self.left_conflicts)
        self.bob = self.channel("bob", self.right, self.right_access, self.right_conflicts)

    def channel(self, device, store, access, conflicts, *, org="org"):
        from mobe.core.domain.messaging.conversations.sync import ConversationSyncChannel

        return ConversationSyncChannel(
            session=self.network,
            org=org,
            device=device,
            seal=self.seals.for_device(org, device),
            documents=store,
            admission=access,
            on_conflict=conflicts.append,
        )
