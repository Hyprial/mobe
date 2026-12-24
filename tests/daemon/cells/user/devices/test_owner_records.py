"""Owner device records over real isolated owner-home OrgFS spaces."""

from mobe.core.app.actor_custody import ActorHostCustody
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import errno
import json
from pathlib import Path

import pytest

from mobe.core.app.composition.cells.spaces import CellSpaces, OWNER_HOME_KIND, OWNER_HOME_NAME
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, OwnerDeviceRecords
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs, OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.interface import OrgFsDeviceRecordStore
from tests.support.actor_hosts import module_actor_host_registry
from tests.daemon.orgfs.mesh.replication.state_support import open_state_peers

OWNER = CellIdentity("user:u.12345678-1234-4321-8123-123456789abc", "https://id.example", "user:alice", True)
PHONE = "d." + "1" * 32
LAPTOP = "d." + "2" * 32


def event(device=PHONE, generation=1, state="active", keys=None):
    return DeviceEvent.sign(OWNER, device, generation, state, *(keys or crypto.generate()))


LEGACY_NAME = (
    "user-device.c.oy6rf2dbkbaoc66o2k2vupqroa.d.11111111111111111"
    "111111111111111.00c6ceb0a40aa1459909e93ba799ff6620ee07e2041dfc7d6ebea821ad99a803.json"
)
LEGACY_EVENT = (
    '{"authority":"user:u.12345678-1234-4321-8123-123456789abc",'
    '"device":"d.11111111111111111111111111111111",'
    '"generation":1,'
    '"issuer":"https://id.example",'
    '"keyId":"ed25519:33e9cddb6fffab144a54fc5118805b8b",'
    '"publicKey":"s0i1hVog/1ac/qZgsnx/doh50fcGsMQJ7MUYZGLnNBg=",'
    '"purpose":"mobe-user-device-membership-v1",'
    '"signature":"BcVOm6HEQbWXVejQOr+Hq0nRokQL38Y0hqDQy93U/KhxCBMPYfQuZ6uDYF6c33/Wp7K2k7RtHo7UUYfiCoXLBw==",'
    '"state":"active"}'
)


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
        return OwnerDeviceRecords(
            OrgFsDeviceRecordStore(fs),
            OWNER,
            spaces=CellSpaces(fs),
            authorize_write=self.write,
            verify_history=self.verify,
        )


def test_reads_union_and_writes_only_the_lowest_private_space():
    fs = LocalOrgFs(author=OWNER.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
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


@pytest.mark.parametrize("refuse_home", [True, False])
def test_device_append_requires_a_readable_home(tmp_path, monkeypatch, refuse_home):
    def open_orgfs():
        return OrgFsRuntime(
            tmp_path, node_id="node-a", author=OWNER.writer,
            actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
        )

    operations = OwnerOperations()
    phone, laptop = event(), event(LAPTOP)
    operations.authorized.update([phone, laptop])
    active = open_orgfs()
    try:
        assert operations.store(active.facade).append(phone.wire())
        home, = CellSpaces(active.facade).home_spaces(OWNER.writer)
        other = None if refuse_home else active.facade.create_space("other")
    finally:
        active.close()
    root = tmp_path / "orgfs" / "spaces"
    paths = sorted(root.iterdir())
    refused = home if refuse_home else other
    read_bytes = Path.read_bytes

    def fail_meta(path):
        if path == root / refused.space_id / "meta.delta":
            raise OSError(errno.EIO, "injected space read failure", path)
        return read_bytes(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", fail_meta)
        active = open_orgfs()
    try:
        records = operations.store(active.facade)
        if refuse_home:
            with pytest.raises(OrgFsError) as error:
                records.append(laptop.wire())
            assert error.value.code == "unavailable"
        else:
            assert records.append(laptop.wire())
        assert sorted(root.iterdir()) == paths
    finally:
        active.close()

    active = open_orgfs()
    try:
        records = operations.store(active.facade)
        assert records.append(laptop.wire()) is refuse_home
        assert records.registry().members() == (phone.member, laptop.member)
        assert CellSpaces(active.facade).home_spaces(OWNER.writer) == (home,)
        assert sorted(root.iterdir()) == paths
    finally:
        active.close()


def test_old_orgfs_device_file_reopens_and_new_writes_keep_its_bytes():
    fs = LocalOrgFs(author=OWNER.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    home = CellSpaces(fs).private_space(OWNER.writer)
    fs.write_text(home.space_id, LEGACY_NAME, LEGACY_EVENT, create_only=True)
    record = DeviceEvent.read(OWNER, json.loads(LEGACY_EVENT))
    operations = OwnerOperations()
    operations.authorized.add(record)
    assert operations.store(fs).registry().signing_key(record.device, record.key_id) == record.public_key
    assert operations.store(fs).append(record.wire()) is False

    new_fs = LocalOrgFs(author=OWNER.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    assert operations.store(new_fs).append(record.wire())
    first, = CellSpaces(new_fs).home_spaces(OWNER.writer)
    node, = new_fs.listdir(first.space_id, "")
    assert node.path == LEGACY_NAME
    assert new_fs.read_text(first.space_id, node.path)[0] == LEGACY_EVENT


def test_domain_rechecks_home_membership_before_approving_a_projection():
    from mobe.core.domain.cells.ports import SpaceRef

    first = SpaceRef("a", OWNER.writer, "owner-home")
    second = SpaceRef("b", OWNER.writer, "owner-home")
    homes = iter(((first,), (first, second)))

    class ChangedMembership:
        author = OWNER.writer

        def home_spaces(self, writer):
            assert writer == OWNER.writer
            return next(homes)

        def files(self, space_id, prefix):
            assert space_id == first.space_id and LEGACY_NAME.startswith(prefix)
            return ()

    operations = OwnerOperations()
    projection = ChangedMembership()
    records = OwnerDeviceRecords(projection, OWNER, spaces=projection, authorize_write=operations.write,
                            verify_history=lambda *_: pytest.fail("partial history was submitted"))
    with pytest.raises(CellError) as refused:
        records.registry()
    assert refused.value.code == "space-mismatch"


def test_concurrent_retry_and_stale_replay_do_not_revive_revoked_key():
    fs = LocalOrgFs(author=OWNER.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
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
    fs = LocalOrgFs(author=OWNER.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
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
    remote = LocalOrgFs(author=OWNER.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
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
    fs = LocalOrgFs(author=OWNER.writer, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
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
