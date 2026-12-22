"""Conversation keys stay on the OrgFS writer after the uid authority (contract OC0 §1.6, I-1, I-9)."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
import re
from pathlib import Path
from types import SimpleNamespace

from mobe.core.app.application.messaging.inbox_surface.history import (
    conversation_authority,
)
from mobe.core.domain.cells.runtime import CellRuntime
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs

from tests.support.actor_hosts import module_actor_host_registry
from tests.daemon.cells.runtime.cell_runtime_support import ALICE, identity_for

SRC = Path(__file__).resolve().parents[4] / "src" / "mobe"


def test_the_history_key_is_the_composed_runtime_writer_never_the_uid() -> None:
    composed = SimpleNamespace(owner="alice", _cell_runtime=SimpleNamespace(
        identity=identity_for("user:alice")))
    assert conversation_authority(composed) == "user:alice"
    assert conversation_authority(composed) != ALICE


def test_a_facade_author_other_than_the_owner_keeps_the_facade_key() -> None:
    composed = SimpleNamespace(owner="alice", _cell_runtime=SimpleNamespace(
        identity=identity_for("user:alice-device")))
    assert conversation_authority(composed) == "user:alice-device"


def test_without_a_composed_runtime_the_history_key_is_the_owner() -> None:
    assert conversation_authority(SimpleNamespace(owner="alice", _cell_runtime=None)) == (
        "user:alice"
    )
    assert conversation_authority(SimpleNamespace(owner="user:alice")) == "user:alice"


def test_the_runtime_has_no_author_and_nothing_reads_one() -> None:
    assert not hasattr(CellRuntime, "author")
    reads = re.compile(r"getattr\([^)]*_cell_runtime[^)]*\)[^\n]*[\"']author[\"']"
                       r"|getattr\(runtime, [\"']author[\"']")
    paths = sorted(SRC.rglob("*.py"))
    assert paths, SRC
    hits = [
        f"{path.relative_to(SRC)}:{number}"
        for path in paths
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if reads.search(line)
    ]
    assert hits == []


def test_conversation_placement_never_needs_the_cell_authority() -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    app = SimpleNamespace(owner="alice", user_id=None)
    assert OwnerHomePlacement(app, fs=fs).authority() == "user:alice"
    placement = (SRC / "core/app/composition/conversations/placement.py").read_text(
        encoding="utf-8"
    )
    assert placement.strip()
    assert "local_cell_authority" not in placement


def test_chat_space_lookup_requires_exact_members_and_preserves_private_history() -> None:
    alice, bob, carol = "user:alice", "user:bob", "user:carol"
    fs = LocalOrgFs(author=alice, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    placement = OwnerHomePlacement(SimpleNamespace(owner="alice"), fs=fs)
    private = placement.write_space(alice)
    assert private is not None
    assert placement.participant_spaces(fs, (alice, bob)) == ()
    shared = fs.create_space("mobe-chat")
    fs.invite(shared.space_id, bob)
    fs.update_space_meta(shared.space_id, {"kind": "mobe-chat", "owners": [alice, bob]})
    assert placement.participant_spaces(fs, (bob, alice, bob)) == (shared.space_id,)
    assert placement.participant_spaces(fs, (alice, carol)) == ()
    assert placement.read_spaces(fs, alice) == (private,)
    assert [member.user for member in fs.members(private)] == [alice]
    fs.invite(shared.space_id, carol)
    assert placement.participant_spaces(fs, (alice, bob)) == ()
    assert placement.participant_spaces(fs, (alice, bob, carol)) == ()
