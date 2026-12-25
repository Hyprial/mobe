# Decision record (KP-404, 2026-12-09):
# - Owner-side background sync pulls (such as requester-ahead pull-back when
#   the member syncs from the owner, or maintain/rerun background sweeps) run
#   through the same sync pull path as an explicit owner.sync_from("node-member").
# - When a background pull already imported the birth records before the
#   explicit sync_from call, sync_from returns 0; both paths therefore verify
#   convergence with one _eventually(lambda: _assert_true(... == BIRTH_TEXT))
#   check (retrying on OrgFsError / AssertionError) instead of asserting
#   imported > 0, while keeping every atomic-birth projection and follow-up
#   mutation assertion unchanged.
# - S6 slice A4 (2026-12-22): the three cross-node atomic-birth tests run on
#   python and rust through ``open_transport_session``;
#   ``test_live_push_birth_is_one_created_version_with_content`` also covers
#   both mixed python/rust directions. ``test_owner_local_birth_stays_atomic``
#   never opens a transport session.
"""Cross-node document births must project as one atomic ``created`` version.

Defect archive: hq notes/defect-work-item-birth-2026-10-09.md.  A member's
``org work add`` commits creation atomically on the origin, but the owner-side
projection could split it into ``created``(empty) + ``content`` whenever the
birth tree envelope was projected before the sibling content envelope -- which
the sync pull path does by construction, because sync pages flatten documents
in ``document_ids()`` order (meta, tree, then content).  The strict work-items
chain validation then rejects the whole entry permanently.

These tests pin the materialization seam: whatever envelope order the owner
sees, the projected change events (the ``orgfs.watch`` projection) must carry
the birth content in the single ``created`` event.  OrgFS keeps no public
history (orgfs-minimal-plan Q5), so the change events are the observable.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)

from ..support import (
    _assert_true,
    _eventually,
    isolated_orgfs_environment as isolated_orgfs_environment,
)

BIRTH_TEXT = "member-authored birth content\nsecond line\n"
REVISED_TEXT = "member-authored birth content\nsecond line\nedited later\n"


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


def _change_sizes(runtime: OrgFsRuntime, space_id: str, node_id: str):
    return [
        (event.node.size, event.kind)
        for event in runtime.facade.changes_since(space_id)
        if event.node.node_id == node_id
    ]


def _bind_pair(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    owner_impl: str,
    member_impl: str,
):
    del monkeypatch
    endpoint = free_endpoint()
    owner_transport = open_transport_session(owner_impl, listen=(endpoint,))
    try:
        member_transport = open_transport_session(member_impl, connect=(endpoint,))
    except BaseException:
        owner_transport.close()
        raise
    wait_pair_connected(owner_transport, member_transport)
    device_owners = {"node-owner": "user:owner", "node-member": "user:member"}
    owner = OrgFsRuntime(tmp_path / "owner", node_id="node-owner", author="user:owner", device_owner_hint=device_owners.get, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    member = OrgFsRuntime(
        tmp_path / "member", node_id="node-member", author="user:member",
        device_owner_hint=device_owners.get,
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    online = {"node-owner", "node-member"}.__contains__
    owner.bind_transport(owner_transport, supplier_online=online)
    member.bind_transport(
        member_transport,
        supplier_online=online,
        holder_candidates=lambda: ("node-owner",),
    )
    return owner, member, owner_transport, member_transport


def _run_sync_pull_birth(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    impl: str,
    trigger_background_pull: bool = False,
) -> int:
    """Exercise sync-pull atomic birth and return explicit sync_from import count."""

    owner, member, owner_transport, member_transport = _bind_pair(
        tmp_path, monkeypatch, owner_impl=impl, member_impl=impl
    )
    try:
        space = owner.facade.create_space("work")
        owner.facade.invite(space.space_id, "user:member", "rw")
        owner._mesh(space.space_id).announce()
        _eventually(lambda: member.facade.join(space.space_id))

        # Hold the member's live pushes so the owner catches up exactly the
        # way a reconnecting peer does: through the sync pull, whose pages
        # flatten documents in meta/tree/content order.
        member_mesh = member._meshes[space.space_id]
        member_mesh.broadcast_records = lambda records: 0  # type: ignore[method-assign]

        member.facade.mkdir(space.space_id, "work")
        created = member.facade.write_text(space.space_id, "work/item.md", BIRTH_TEXT)
        node_ref = f"id:{created.node_id}"

        assert _change_sizes(member, space.space_id, created.node_id) == [
            (len(BIRTH_TEXT.encode()), "created")
        ], "origin-side birth must stay one atomic created version"

        if trigger_background_pull:
            member._meshes[space.space_id].sync_from("node-owner")
            _eventually(
                lambda: _assert_true(
                    owner.facade.read_text(space.space_id, node_ref)[0] == BIRTH_TEXT
                )
            )

        imported = owner._meshes[space.space_id].sync_from("node-member")
        _eventually(
            lambda: _assert_true(
                owner.facade.read_text(space.space_id, node_ref)[0] == BIRTH_TEXT
            )
        )
        assert _change_sizes(owner, space.space_id, created.node_id) == [
            (len(BIRTH_TEXT.encode()), "created")
        ], "owner-side birth must materialize as a single created-with-content version"
        birth_version = [
            event.node.version
            for event in owner.facade.changes_since(space.space_id)
            if event.node.node_id == created.node_id
        ][0]
        assert owner.facade.read_text(space.space_id, node_ref) == (
            BIRTH_TEXT,
            birth_version,
        )

        # Follow-up mutations stay ordinary content versions on top of the
        # atomic birth, so a strict chain consumer can validate them.
        member.facade.write_text(space.space_id, node_ref, REVISED_TEXT)
        owner._meshes[space.space_id].sync_from("node-member")
        _eventually(
            lambda: owner.facade.read_text(space.space_id, node_ref)[0] == REVISED_TEXT
        )
        assert _change_sizes(owner, space.space_id, created.node_id) == [
            (len(BIRTH_TEXT.encode()), "created"),
            (len(REVISED_TEXT.encode()), "modified"),
        ]
        return imported
    finally:
        member.close()
        owner.close()
        member_transport.close()
        owner_transport.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_sync_pull_birth_is_one_created_version_with_content(
    tmp_path, monkeypatch: pytest.MonkeyPatch, impl: str
) -> None:
    """The production trigger: anti-entropy pages deliver tree before content."""

    _run_sync_pull_birth(tmp_path, monkeypatch, impl=impl)


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_sync_pull_birth_after_background_pull_is_one_created_version_with_content(
    tmp_path, monkeypatch: pytest.MonkeyPatch, impl: str
) -> None:
    """KP-404: requester-ahead background sync pull before explicit sync_from."""

    imported = _run_sync_pull_birth(
        tmp_path, monkeypatch, impl=impl, trigger_background_pull=True
    )
    assert imported == 0


@pytest.mark.parametrize(
    ("owner_impl", "member_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_live_push_birth_is_one_created_version_with_content(
    tmp_path, monkeypatch: pytest.MonkeyPatch, owner_impl: str, member_impl: str
) -> None:
    """Live broadcast order (content envelope first) must stay atomic too."""

    owner, member, owner_transport, member_transport = _bind_pair(
        tmp_path, monkeypatch, owner_impl=owner_impl, member_impl=member_impl
    )
    try:
        space = owner.facade.create_space("work")
        owner.facade.invite(space.space_id, "user:member", "rw")
        owner._mesh(space.space_id).announce()
        _eventually(lambda: member.facade.join(space.space_id))

        member.facade.mkdir(space.space_id, "work")
        created = member.facade.write_text(space.space_id, "work/item.md", BIRTH_TEXT)
        node_ref = f"id:{created.node_id}"

        _eventually(
            lambda: owner.facade.read_text(space.space_id, node_ref)[0] == BIRTH_TEXT
        )
        assert _change_sizes(owner, space.space_id, created.node_id) == [
            (len(BIRTH_TEXT.encode()), "created")
        ]
    finally:
        member.close()
        owner.close()
        member_transport.close()
        owner_transport.close()


def test_owner_local_birth_stays_atomic(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the owner's own writes never split their birth entry."""

    owner = OrgFsRuntime(tmp_path / "owner", node_id="node-owner", author="user:owner", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        space = owner.facade.create_space("work")
        owner.facade.mkdir(space.space_id, "work")
        created = owner.facade.write_text(space.space_id, "work/item.md", BIRTH_TEXT)
        assert _change_sizes(owner, space.space_id, created.node_id) == [
            (len(BIRTH_TEXT.encode()), "created")
        ]
    finally:
        owner.close()
