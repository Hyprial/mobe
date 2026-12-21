# Decisions (slice #1550 G1, design gui-polls-and-write-locks §B.7 跨副本收敛):
# - The owner's lane worker is parked in a write (``Gate``) while three local
#   writes and the member's replicated write queue up behind it, so the next
#   turn drains the local writes into one batch while the remote update waits
#   in the same lane (remote updates keep their own turn, space_state.py
#   header).  A spy on ``_run_batch`` records each batch's operation types;
#   the test requires one batch of several local writes, so it cannot pass
#   unbatched, and the remote update must still be applied exactly once.
# - Convergence is checked on the live nodes and again after both reopen from
#   disk: same tree, same text for every file on both sides.
"""A batched commit of several files with a remote update queued alongside converges."""

from __future__ import annotations

from tests.daemon.orgfs.batch_commit.support import Gate, start, wait_until

from ..support import eventually
from .test_convergence import _assert_same_tree, _pair, _text


FILES = ("f0.md", "f1.md", "f2.md")


def _replicated(member_fs, space_id: str) -> None:
    assert [_text(member_fs, space_id, name) for name in (*FILES, "gate.md")] == ["old"] * 4


def _same_everywhere(owner_fs, member_fs, space_id: str) -> None:
    _assert_same_tree(owner_fs, member_fs, space_id)
    for name in (*FILES, "remote.md", "gate.md"):
        assert _text(owner_fs, space_id, name) == _text(member_fs, space_id, name)


def test_a_batch_with_local_files_and_a_remote_update_converges_after_reopen(
    orgfs_impl, tmp_path,
) -> None:
    owner, member, _connection, space_id = _pair(orgfs_impl, tmp_path)
    for name in (*FILES, "gate.md"):
        owner.facade.write_text(space_id, name, "old")
    eventually(lambda: _replicated(member.facade, space_id))
    batches: list[list[str]] = []
    facade = owner.facade
    real_run_batch = facade._run_batch

    def spy(space, members, answers):
        batches.append([type(command.operation).__name__ for command in members])
        return real_run_batch(space, members, answers)

    facade._run_batch = spy
    gate = Gate(facade, space_id)
    outcomes = gate.queue(
        [lambda name=name: facade.write_text(space_id, name, f"new {name}") for name in FILES]
    )
    remote = start(lambda: member.facade.write_text(space_id, "remote.md", "from member"))
    wait_until(lambda: gate.submitted() >= len(FILES) + 2)
    gate.open(outcomes)
    assert remote.done.wait(20) and remote.error is None, remote.error
    assert [outcome.error for outcome in outcomes] == [None] * len(FILES)
    assert any(kinds.count("_WriteText") >= 2 for kinds in batches), batches
    eventually(lambda: _same_everywhere(owner.facade, member.facade, space_id))
    assert [_text(owner.facade, space_id, name) for name in FILES] == [f"new {name}" for name in FILES]
    owner_fs = owner.reopen()
    member_fs = member.reopen()
    eventually(lambda: _same_everywhere(owner_fs, member_fs, space_id))
    assert _text(owner_fs, space_id, "remote.md") == "from member"
