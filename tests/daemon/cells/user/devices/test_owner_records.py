"""Owner device records over real isolated owner-home OrgFS spaces."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import json

import pytest

from mobe.core.app.composition.cell_delivery.records import OwnerDeviceRecords
from mobe.core.app.composition.cells.spaces import CellSpaces, OWNER_HOME_KIND, OWNER_HOME_NAME
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from tests.daemon.orgfs.mesh.replication.state_support import open_state_peers

OWNER = CellIdentity("user:u.12345678-1234-4321-8123-123456789abc", "https://id.example", "user:alice", True)
PHONE = "d." + "1" * 32
LAPTOP = "d." + "2" * 32


def event(device=PHONE, generation=1, state="active", keys=None):
    return DeviceEvent.sign(OWNER, device, generation, state, *(keys or crypto.generate()))


class OwnerOperations:
    def __init__(self):
        self.authorized = set()
        self.required = set()
        self.identity = OWNER

    @contextmanager
    def write(self, record):
        if record not in self.authorized:
            raise CellError("not-authority", "owner did not approve this device operation")
        yield self.identity

    def verify(self, identity, records):
        return identity == self.identity and self.required <= records <= self.authorized

    def store(self, fs):
        return OwnerDeviceRecords(fs, OWNER, authorize_write=self.write, verify_history=self.verify)


def test_reads_union_and_writes_only_the_lowest_private_space():
    fs = LocalOrgFs(author=OWNER.writer)
    operations = OwnerOperations()
    records = operations.store(fs)
    assert records.registry().members() == ()
    assert fs.spaces() == ()
    shared = fs.create_space(OWNER_HOME_NAME)
    fs.invite(shared.space_id, "user:bob", "ro")
    first = fs.create_space(OWNER_HOME_NAME, space_id="f" * 32)
    fs.update_space_meta(first.space_id, {"kind": OWNER_HOME_KIND})
    phone, laptop = event(), event(LAPTOP)
    operations.authorized.update([phone, laptop])
    assert records.append(phone.wire()) is True
    second = fs.create_space(OWNER_HOME_NAME, space_id="1" * 32)
    fs.update_space_meta(second.space_id, {"kind": OWNER_HOME_KIND})
    assert records.append(laptop.wire()) is True
    assert operations.store(fs).registry().members() == (phone.member, laptop.member)
    for home, record in [(first, phone), (second, laptop)]:
        doc, = fs.listdir(home.space_id, "")
        assert json.loads(fs.read_text(home.space_id, doc.path)[0]) == record.wire()
    assert fs.listdir(shared.space_id, "") == ()
    private_doc, = fs.listdir(first.space_id, "")
    fs.write_text(shared.space_id, private_doc.path, json.dumps(event().wire()), create_only=True)
    assert operations.store(fs).registry().members() == (phone.member, laptop.member)


def test_concurrent_retry_and_stale_replay_do_not_revive_revoked_key():
    fs = LocalOrgFs(author=OWNER.writer)
    operations = OwnerOperations()
    records = operations.store(fs)
    keys = crypto.generate()
    active, revoked = event(keys=keys), event(state="revoked", keys=keys)
    operations.authorized.update([active, revoked])
    assert records.append(active.wire())
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(records.append, [revoked.wire()] * 4)) == [False, False, False, True]
    operations.required.add(revoked)
    assert records.append(active.wire()) is False
    fresh = operations.store(fs)
    assert fresh.registry().state(PHONE) == "revoked"
    assert fresh.registry().signing_key(PHONE, active.key_id) is None
    home, = CellSpaces(fs).home_spaces()
    docs = fs.listdir(home.space_id, "")
    assert len(docs) == 2
    revoke_doc = next(doc for doc in docs if json.loads(fs.read_text(home.space_id, doc.path)[0])["state"] == "revoked")
    fs.remove(home.space_id, revoke_doc.path)
    with pytest.raises(CellError, match="verified"):
        fresh.registry()


@pytest.mark.parametrize("state", ["active", "revoked"])
def test_signed_other_device_operation_needs_target_owner_approval_on_write_and_replica(state):
    fs = LocalOrgFs(author=OWNER.writer)
    operations = OwnerOperations()
    records = operations.store(fs)
    other_keys = crypto.generate()
    laptop = event(LAPTOP, keys=other_keys)
    stolen_target = event(PHONE, generation=2, state=state, keys=other_keys)
    operations.authorized.add(laptop)
    with pytest.raises(CellError, match="approve"):
        records.append(stolen_target.wire())
    assert fs.spaces() == ()
    operations.identity = replace(OWNER, writer="user:bob")
    with pytest.raises(CellError):
        records.append(laptop.wire())
    assert fs.spaces() == ()
    operations.identity = OWNER
    remote = LocalOrgFs(author=OWNER.writer)
    remote_operations = OwnerOperations()
    remote_operations.authorized.add(stolen_target)
    assert remote_operations.store(remote).append(stolen_target.wire())
    remote_home, = CellSpaces(remote).home_spaces()
    doc, = remote.listdir(remote_home.space_id, "")
    home = CellSpaces(fs).private_space(OWNER.writer)
    fs.write_text(home.space_id, doc.path, remote.read_text(remote_home.space_id, doc.path)[0], create_only=True)
    with pytest.raises(CellError, match="verified"):
        records.registry()


def test_retries_and_replica_reads_check_snapshot_authors_path_and_content(monkeypatch):
    fs = LocalOrgFs(author=OWNER.writer)
    operations = OwnerOperations()
    records = operations.store(fs)
    phone = event()
    operations.authorized.add(phone)
    assert records.append(phone.wire())
    read = fs.read_text_snapshot

    def wrong_authors(*args, **kwargs):
        return replace(read(*args, **kwargs), recorded_authors=(OWNER.writer, "user:bob"))

    with monkeypatch.context() as patch:
        patch.setattr(fs, "read_text_snapshot", wrong_authors)
        with pytest.raises(CellError, match="writer"):
            records.registry()
        with pytest.raises(CellError, match="writer"):
            records.append(phone.wire())
    home, = CellSpaces(fs).home_spaces()
    doc, = fs.listdir(home.space_id, "")
    fs.write_text(home.space_id, doc.path, json.dumps(event(LAPTOP).wire()), expect_version=doc.version)
    with pytest.raises(CellError, match="path"):
        records.registry()
    with pytest.raises(CellError, match="path"):
        records.append(phone.wire())


@pytest.fixture
def storage_peers(tmp_path, monkeypatch):
    yield from open_state_peers(tmp_path, monkeypatch)


def test_peer_reopens_committed_history_and_refuses_an_incomplete_revocation(storage_peers):
    storage_peers.network.drop_updates = True
    first = storage_peers.add("node-a", OWNER.writer)
    second = storage_peers.add("node-b", OWNER.writer)
    operations = OwnerOperations()
    keys = crypto.generate()
    active, revoked = event(keys=keys), event(state="revoked", keys=keys)
    operations.authorized.update([active, revoked])
    sender = operations.store(first.fs)
    assert sender.append(active.wire())
    home, = CellSpaces(first.fs).home_spaces()
    first.sync(home.space_id)
    second.fs.join(home.space_id)
    for _ in range(3):
        storage_peers.pull_all(home.space_id)
    assert operations.store(second.fs).registry().signing_key(PHONE, active.key_id) == active.public_key

    storage_peers.disconnect(second)
    assert sender.append(revoked.wire())
    operations.required.add(revoked)
    with pytest.raises(CellError, match="verified"):
        operations.store(second.fs).registry()
    storage_peers.reconnect(second)
    for _ in range(3):
        storage_peers.pull_all(home.space_id)
    second.reopen()
    restarted = operations.store(second.fs)
    assert restarted.registry().state(PHONE) == "revoked"
    assert restarted.append(active.wire()) is False
    assert restarted.registry().signing_key(PHONE, active.key_id) is None
