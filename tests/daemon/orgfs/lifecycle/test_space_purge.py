# Decisions (phase D, package T3, 2026-11-25):
# - The runtime is ``OrgFsRuntime`` (built directly, independent of
#   ``MOBE_ORGFS_IMPL``); a space's files are the design §2.1 layout, so the
#   "store files" whose descriptors must be released are every file under the
#   space directory plus the blob reference database, and the file that proves
#   a refused purge left the space alone is ``space.json``.
# - Package S (2026-11-25): the runtime has no replica registry any more, so
#   the residue checks no longer look for one.
from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import os
import threading

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition import space_purge as space_purge_module
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.kernel import link_directory
from tests.daemon.orgfs.runtime_state.support import pending_reclaims


OWNER = "user:owner"


def _runtime(tmp_path, *, binding=None):
    return OrgFsRuntime(
        tmp_path / "state",
        node_id="node-a",
        author=OWNER,
        space_binding_state=(lambda _space_id: binding),
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))


def test_startup_resumes_a_prepared_purge_when_the_target_has_join_pending(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        target = runtime.facade.create_space("cleanup").space_id
        other = runtime.facade.create_space("kept").space_id
        runtime.facade.write_text(other, "kept.md", "still readable")
        unused = runtime.blobs.put(other, b"unused bytes", reason="test")
        runtime.blobs.release(other, unused)
        runtime.blobs.queue_reclaims(None, (unused,))
        assert runtime.blobs.contains(unused)
        assert pending_reclaims(runtime.blobs) == (unused,)
        runtime._write_space_purge_intent(target, "prepared")
        intent = runtime._intent_path(target)
        marker = runtime._join_marker(target)
    finally:
        runtime.close()
    marker.write_text("{}")

    runtime = _runtime(tmp_path)
    try:
        assert not intent.exists()
        assert not marker.parent.exists()
        assert not runtime.facade.has_refused_space(target)
        assert runtime.facade.read_text(other, "kept.md")[0] == "still readable"
        assert not runtime.blobs.contains(unused)
        assert pending_reclaims(runtime.blobs) == ()
    finally:
        runtime.close()


def test_prepared_purge_waits_on_an_unavailable_target_without_a_refusal(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        facade = runtime.facade
        space = facade.create_space("cleanup").space_id
        digest = facade.write_bytes(space, "local.bin", b"retained bytes").blob_hash
        runtime._write_space_purge_intent(space, "prepared")
        directory = runtime.state_dir / "orgfs" / "spaces" / space
    finally:
        runtime.close()

    facade_type = type(facade)
    load = facade_type._load_space

    def unavailable(self, space_id):
        if space_id == space:
            raise OrgFsError("unavailable", {"spaceId": space_id, "message": "previous join cleanup is still in progress"})
        return load(self, space_id)

    with monkeypatch.context() as patch:
        patch.setattr(facade_type, "_load_space", unavailable)
        runtime = _runtime(tmp_path)
        try:
            assert not runtime.facade.has_refused_space(space)
            with pytest.raises(OrgFsError, match="previous join cleanup"):
                runtime.purge_space(space)
            assert directory.is_dir()
            assert runtime._read_space_purge_intent(space).state == "prepared"
            assert runtime.blobs.references(digest=digest) == ((space, digest, "own-write"),)
            assert runtime.blobs.contains(digest)
        finally:
            runtime.close()

    runtime = _runtime(tmp_path)
    try:
        assert not directory.exists()
        assert not runtime._intent_path(space).exists()
        assert not runtime.blobs.contains(digest)
    finally:
        runtime.close()


def _create_paired_spaces(runtime):
    main = runtime.facade.create_space("group-team")
    acl = runtime.facade.create_space("group-team-acl")
    runtime.facade.write_text(main.space_id, "main.txt", "main")
    runtime.facade.write_text(acl.space_id, "acl.txt", "acl")
    return main, acl


def _file_identity(path):
    value = os.stat(path)
    return value.st_dev, value.st_ino


def _open_fds_for(identities):
    matches = []
    for name in os.listdir("/dev/fd"):
        try:
            descriptor = int(name)
            value = os.fstat(descriptor)
        except (OSError, ValueError):
            continue
        if (value.st_dev, value.st_ino) in identities:
            matches.append(descriptor)
    return tuple(sorted(matches))


def _admit_delayed_broadcast(runtime, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    original = runtime.facade._execute_network_effect

    def delayed(space_id):
        entered.set()
        if not release.wait(10):
            raise TimeoutError("test broadcast remained delayed")
        return original(space_id)

    monkeypatch.setattr(runtime.facade, "_execute_network_effect", delayed)
    space = runtime.facade.create_space("group-team")
    assert entered.wait(2)
    space_dir = runtime.state_dir / "orgfs" / "spaces" / space.space_id
    space_files = [path for path in space_dir.rglob("*") if path.is_file()]
    assert space_dir / "space.json" in space_files
    identities = {
        _file_identity(path)
        for path in (runtime.state_dir / "orgfs" / "blob-refs.sqlite3", *space_files)
    }
    return space, release, identities


def test_close_joins_admitted_broadcast_before_closing_store_fds(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    _space, release, identities = _admit_delayed_broadcast(runtime, monkeypatch)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            closing = pool.submit(runtime.close)
            with pytest.raises(FutureTimeout):
                closing.result(timeout=0.1)
            release.set()
            closing.result(timeout=5)
        assert _open_fds_for(identities) == ()
    finally:
        release.set()
        runtime.close()


def test_space_purge_joins_admitted_broadcast_before_releasing_store_fds(
    tmp_path, monkeypatch
):
    runtime = _runtime(
        tmp_path, binding={"org": "group-team", "state": "deleted"}
    )
    space, release, identities = _admit_delayed_broadcast(runtime, monkeypatch)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            purging = pool.submit(runtime.purge_space, space.space_id)
            with pytest.raises(FutureTimeout):
                purging.result(timeout=0.1)
            release.set()
            assert purging.result(timeout=5)["purged"] is True
        runtime.close()
        assert _open_fds_for(identities) == ()
    finally:
        release.set()
        runtime.close()


@pytest.mark.parametrize("same_space", [False, True], ids=["other-space", "same-space"])
def test_detach_waits_only_for_its_own_callbacks(tmp_path, same_space):
    runtime = _runtime(tmp_path)
    facade = runtime.facade
    entered = threading.Event()
    release = threading.Event()

    def hold_callback(_event):
        entered.set()
        if not release.wait(10):
            raise TimeoutError("test callback remained delayed")

    try:
        main, acl = _create_paired_spaces(runtime)
        watched = acl.space_id if same_space else main.space_id
        facade.watch(watched, "*.txt", hold_callback)
        with ThreadPoolExecutor(max_workers=2) as pool:
            write = pool.submit(facade.write_text, watched, "callback.txt", "written")
            try:
                assert entered.wait(5)
                detached = pool.submit(facade.detach_space, acl.space_id, timeout=0.5)
                assert detached.result(timeout=2) is (not same_space)
                assert not write.done()
                assert facade._effect_waiters
                if same_space:
                    with pytest.raises(OrgFsError) as fenced:
                        with facade._post_commit_scope(acl.space_id):
                            pytest.fail("a post-commit scope entered after the detach fence")
                    assert fenced.value.code == "unknown-space"
            finally:
                release.set()
            write.result(timeout=5)
        assert not facade._effect_waiters
        assert facade.detach_space(acl.space_id)
    finally:
        runtime.close()


def test_space_purge_main_preserves_acl_across_restart(tmp_path):
    binding = {"org": "group-team", "state": "deleted"}
    runtime = _runtime(tmp_path, binding=binding)
    main, acl = _create_paired_spaces(runtime)
    runtime.checkout(main.space_id, True)

    assert runtime.purge_space(main.space_id)["purged"] is True
    assert [item.space_id for item in runtime.facade.spaces()] == [acl.space_id]
    assert main.space_id not in runtime.stores
    assert main.space_id not in runtime._meshes
    assert main.space_id not in runtime._checkouts
    runtime.close()

    restarted = _runtime(tmp_path, binding=binding)
    try:
        assert [item.space_id for item in restarted.facade.spaces()] == [acl.space_id]
        assert restarted.purge_space(acl.space_id)["purged"] is True
    finally:
        restarted.close()


def test_space_purge_acl_preserves_main(tmp_path):
    runtime = _runtime(
        tmp_path, binding={"org": "group-team", "state": "deleted"}
    )
    main, acl = _create_paired_spaces(runtime)
    try:
        assert runtime.purge_space(acl.space_id)["purged"] is True
        assert [item.space_id for item in runtime.facade.spaces()] == [main.space_id]
        assert (tmp_path / "state" / "orgfs" / "spaces" / main.space_id).is_dir()
    finally:
        runtime.close()


def test_space_purge_both_paired_spaces_survives_restart(tmp_path):
    binding = {"org": "group-team", "state": "deleted"}
    runtime = _runtime(tmp_path, binding=binding)
    main, acl = _create_paired_spaces(runtime)
    assert runtime.purge_space(main.space_id)["purged"] is True
    assert runtime.purge_space(acl.space_id)["purged"] is True
    assert runtime.facade.spaces() == ()
    runtime.close()

    restarted = _runtime(tmp_path, binding=binding)
    try:
        assert restarted.facade.spaces() == ()
    finally:
        restarted.close()


def test_space_purge_repeated_id_is_idempotent(tmp_path):
    runtime = _runtime(
        tmp_path, binding={"org": "group-team", "state": "deleted"}
    )
    main, acl = _create_paired_spaces(runtime)
    try:
        assert runtime.purge_space(main.space_id)["purged"] is True
        assert runtime.purge_space(main.space_id) == {
            "spaceId": main.space_id,
            "purged": False,
            "localOnly": True,
        }
        assert [item.space_id for item in runtime.facade.spaces()] == [acl.space_id]
    finally:
        runtime.close()


@pytest.mark.parametrize(
    ("first_id", "second_id", "restart_between"),
    (
        pytest.param("group-team", "group-team-acl", False, id="directory-acl-restart"),
        pytest.param("group-team-acl", "group-team", False, id="acl-directory-restart"),
        pytest.param("group-team", "group-team-acl", True, id="directory-restart-acl"),
        pytest.param("group-team-acl", "group-team", True, id="acl-restart-directory"),
    ),
)
def test_space_purge_preserves_paired_space_for_every_ordering(
    tmp_path, first_id, second_id, restart_between
):
    binding = {"org": "group-team", "state": "deleted"}
    runtime = _runtime(tmp_path, binding=binding)
    spaces = {
        name: runtime.facade.create_space(name)
        for name in ("group-team", "group-team-acl")
    }
    first_id = spaces[first_id].space_id
    second_id = spaces[second_id].space_id
    for name, space in spaces.items():
        runtime.facade.write_text(space.space_id, f"{name}.txt", name)
    runtime.checkout(first_id, True)

    assert runtime.purge_space(first_id) == {
        "spaceId": first_id,
        "purged": True,
        "localOnly": True,
    }
    assert [item.space_id for item in runtime.facade.spaces()] == [second_id]
    assert not (tmp_path / "state" / "orgfs" / "spaces" / first_id).exists()
    assert (tmp_path / "state" / "orgfs" / "spaces" / second_id).is_dir()
    assert first_id not in runtime.stores
    assert first_id not in runtime._meshes
    assert first_id not in runtime._checkouts

    if restart_between:
        runtime.close()
        runtime = _runtime(tmp_path, binding=binding)
        assert [item.space_id for item in runtime.facade.spaces()] == [second_id]
        assert runtime.purge_space(first_id) == {
            "spaceId": first_id,
            "purged": False,
            "localOnly": True,
        }
    assert runtime.purge_space(second_id)["purged"] is True
    assert runtime.facade.spaces() == ()
    runtime.close()

    final = _runtime(tmp_path, binding=binding)
    try:
        assert final.facade.spaces() == ()
    finally:
        final.close()


def test_space_purge_requires_local_owner_and_owner_only_members(tmp_path):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")
    runtime.facade.invite(space.space_id, "user:other")
    with pytest.raises(OrgFsError, match="space-purge-refused") as members:
        runtime.purge_space(space.space_id)
    assert members.value.details["reason"] == "other-members"
    runtime.facade.remove_member(space.space_id, "user:other")
    runtime.author = "user:other"
    with pytest.raises(OrgFsError, match="space-purge-refused") as owner:
        runtime.purge_space(space.space_id)
    assert owner.value.details["reason"] == "not-local-owner"
    runtime.close()


def test_space_purge_requires_bound_org_to_be_logically_deleted(tmp_path):
    runtime = _runtime(tmp_path, binding={"org": "team", "state": "active"})
    space = runtime.facade.create_space("group-team")
    with pytest.raises(OrgFsError, match="space-purge-refused") as rejected:
        runtime.purge_space(space.space_id)
    assert rejected.value.details == {
        "spaceId": space.space_id,
        "org": "team",
        "state": "active",
        "reason": "org-not-deleted",
    }
    runtime.close()

    deleted = _runtime(tmp_path, binding={"org": "team", "state": "deleted"})
    try:
        assert deleted.purge_space(space.space_id)["purged"] is True
    finally:
        deleted.close()


def test_space_purge_path_fence_refuses_symlink_without_touching_target(tmp_path):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")
    space_path = tmp_path / "state" / "orgfs" / "spaces" / space.space_id
    moved = tmp_path / "outside-space"
    os.rename(space_path, moved)
    space_path.symlink_to(moved, target_is_directory=True)

    try:
        with pytest.raises(OrgFsError, match="unsafe-space-path"):
            runtime.purge_space(space.space_id)

        assert moved.is_dir()
        assert (moved / "space.json").is_file()
    finally:
        runtime.close()


def test_space_purge_path_fence_refuses_ancestry_swap_without_touching_target(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")
    orgfs_root = tmp_path / "state" / "orgfs"
    parked_root = tmp_path / "parked-orgfs"
    outside_root = tmp_path / "outside-orgfs"
    outside_space = outside_root / "spaces" / space.space_id
    outside_space.mkdir(parents=True)
    (outside_root / "replica").mkdir()
    marker = outside_space / "must-survive.txt"
    marker.write_text("outside", encoding="utf-8")
    original_remove = runtime._remove_fenced_tree
    swapped = False

    def swap_ancestry_then_remove(path, target_space_id):
        nonlocal swapped
        if not swapped:
            os.rename(orgfs_root, parked_root)
            orgfs_root.symlink_to(outside_root, target_is_directory=True)
            swapped = True
        return original_remove(path, target_space_id)

    monkeypatch.setattr(runtime, "_remove_fenced_tree", swap_ancestry_then_remove)
    try:
        with pytest.raises(OrgFsError) as rejected:
            runtime.purge_space(space.space_id)

        assert rejected.value.code == "unsafe-space-path"
        assert outside_space.is_dir()
        assert marker.read_text("utf-8") == "outside"
    finally:
        runtime.close()


def test_space_purge_prepared_intent_resumes_before_detach(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")

    def interrupted(_space_id):
        raise OSError("simulated crash before detach")

    monkeypatch.setattr(runtime, "_detach_space", interrupted)
    with pytest.raises(OrgFsError, match="space-purge-incomplete"):
        runtime.purge_space(space.space_id)
    intent = tmp_path / "state" / "orgfs" / "purge-intents" / f"{space.space_id}.json"
    assert '"state":"prepared"' in intent.read_text("utf-8")
    runtime.close()

    resumed = _runtime(tmp_path)
    try:
        assert resumed.facade.spaces() == ()
        assert not intent.exists()
        assert not (tmp_path / "state" / "orgfs" / "spaces" / space.space_id).exists()
    finally:
        resumed.close()


def test_space_purge_resume_deletes_blob_after_release_interruption(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")
    digest = runtime.blobs.put(space.space_id, b"orphan-on-crash", reason="test")

    original = runtime.blobs.queue_reclaims

    def interrupted(space_id, digests):
        original(space_id, digests)
        raise OSError("simulated crash after the candidate and ref release commit")

    monkeypatch.setattr(runtime.blobs, "queue_reclaims", interrupted)
    with pytest.raises(OrgFsError, match="space-purge-incomplete"):
        runtime.purge_space(space.space_id)
    intent = tmp_path / "state" / "orgfs" / "purge-intents" / f"{space.space_id}.json"
    assert runtime.blobs.references(space.space_id) == ()
    assert runtime.blobs.contains(digest) is True
    assert intent.is_file()
    intent_payload = intent.read_text("utf-8")
    assert '"state":"detached"' in intent_payload
    assert '"cleanupDigests":[]' in intent_payload
    assert pending_reclaims(runtime.blobs) == (digest,)
    runtime.close()

    resumed = _runtime(tmp_path)
    try:
        assert resumed.blobs.contains(digest) is False
        assert not intent.exists()
    finally:
        resumed.close()


def test_space_purge_durable_intent_resumes_after_detach_failure(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")

    def interrupted(_space_id):
        raise OSError("simulated crash after detach")

    monkeypatch.setattr(runtime, "_delete_space_storage", interrupted)
    with pytest.raises(OrgFsError, match="space-purge-incomplete") as failed:
        runtime.purge_space(space.space_id)
    assert failed.value.details["resumable"] is True
    assert space.space_id not in {item.space_id for item in runtime.facade.spaces()}
    intent = tmp_path / "state" / "orgfs" / "purge-intents" / f"{space.space_id}.json"
    assert intent.is_file()
    runtime.close()

    resumed = _runtime(tmp_path)
    try:
        assert resumed.facade.spaces() == ()
        assert not intent.exists()
        assert not (tmp_path / "state" / "orgfs" / "spaces" / space.space_id).exists()
    finally:
        resumed.close()


def test_space_purge_internal_links_never_escape_to_delete_external_targets(
    tmp_path,
):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")
    runtime.facade.write_text(space.space_id, "inside.txt", "inside")
    (tmp_path / "state" / "orgfs" / "replica" / space.space_id).mkdir(parents=True)

    external_dir = tmp_path / "external-victim-dir"
    external_dir.mkdir()
    nested_victim = external_dir / "keep-nested.txt"
    nested_victim.write_text("must-survive-dir-link", encoding="utf-8")
    external_file = tmp_path / "external-victim-file.txt"
    external_file.write_text("must-survive-file-link", encoding="utf-8")

    space_tree = tmp_path / "state" / "orgfs" / "spaces" / space.space_id
    replica_tree = tmp_path / "state" / "orgfs" / "replica" / space.space_id
    link_directory(external_dir, space_tree / "dir-link")
    link_directory(external_dir, replica_tree / "replica-dir-link")
    if hasattr(os, "symlink"):
        try:
            (space_tree / "file-link.txt").symlink_to(external_file)
        except OSError:
            pass

    try:
        result = runtime.purge_space(space.space_id)
        assert result == {
            "spaceId": space.space_id,
            "purged": True,
            "localOnly": True,
        }
        assert not space_tree.exists()
        assert not replica_tree.exists()
        assert external_dir.is_dir()
        assert nested_victim.read_text("utf-8") == "must-survive-dir-link"
        assert external_file.read_text("utf-8") == "must-survive-file-link"
    finally:
        runtime.close()


def test_space_purge_refuses_reparse_point_root_without_deleting(
    tmp_path, monkeypatch
):
    runtime = _runtime(tmp_path)
    space = runtime.facade.create_space("scratch")
    space_path = tmp_path / "state" / "orgfs" / "spaces" / space.space_id
    space_ino = os.lstat(space_path).st_ino
    monkeypatch.setattr(
        space_purge_module, "path_is_reparse", lambda meta: meta.st_ino == space_ino
    )
    try:
        with pytest.raises(OrgFsError, match="unsafe-space-path"):
            runtime.purge_space(space.space_id)
        assert (space_path / "space.json").is_file()
    finally:
        runtime.close()
