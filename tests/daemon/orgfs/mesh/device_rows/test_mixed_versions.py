# Decisions:
# - #1675: v0.5.6.2 is a supported stable release and refuses a content document
#   that has a root it does not know (``extra-roots``).  Its root set is frozen
#   here on purpose: it must not follow the current code.  The same behaviour was
#   measured with the released wheel; CI has no such wheel.
"""Device rows must stay readable for v0.5.6.2 devices in the same organization."""

from __future__ import annotations

import pytest
from pycrdt import Doc

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted, Rejected
from tests.daemon.orgfs.membership.support import Frame
from tests.daemon.orgfs.mesh.device_rows.support import ALICE, BOB, ORG, Org, device

V0_5_6_2_CONTENT_ROOTS = frozenset({"text", "blocks", "__orgfs__", "__orgfs_authors__"})


@pytest.fixture
def org():
    value = Org(members=(ALICE, BOB))
    try:
        yield value
    finally:
        value.close()


def _apply_as_v0_5_6_2(org: Org, user: str, frame: Frame) -> Accepted | Rejected:
    """Deliver ``frame`` to ``user`` behind the v0.5.6.2 root rule."""

    if frame.doc_id not in ("meta", "tree"):
        doc = Doc()
        found = org.fs(user).sync_host(org.space_id).read_update(frame.doc_id, b"\x00")
        if found is not None:
            doc.apply_update(found[0])
        doc.apply_update(frame.update)
        extra = sorted(set(doc.keys()) - V0_5_6_2_CONTENT_ROOTS)
        if extra:
            return Rejected("invalid-argument", {"reason": "extra-roots", "roots": extra})
    return org.apply(user, frame, peer="node-alice")


def _seen(org: Org, user: str) -> dict[str, str]:
    return {row.device_id: row.address for row in org.directory(user).list_devices(ORG)}


def test_v0_5_6_2_sees_new_and_updated_rows(org: Org) -> None:
    for address in ("tcp://10.0.0.1:7447#new", "tcp://10.0.0.2:7447#updated"):
        row = device(ALICE, "upgraded", address=address)
        frames = org.capture(ALICE, lambda row=row: org.directory(ALICE).put_device(ORG, row))
        outcomes = [_apply_as_v0_5_6_2(org, BOB, frame) for frame in sorted(frames, key=lambda f: f.doc_id != "tree")]
        assert frames and all(isinstance(outcome, Accepted) for outcome in outcomes), outcomes
        assert _seen(org, BOB) == {"upgraded": address}


def test_v0_5_6_2_rule_refuses_an_atomic_row(org: Org) -> None:
    fs = org.fs(ALICE)
    fs.mkdir(org.space_id, f"directory/devices/{ALICE}")
    org.deliver()
    path = f"directory/devices/{ALICE}/converted.json"
    frames = org.capture(ALICE, lambda: fs.write_text(org.space_id, path, "{}", create_only=True, atomic_json=True))
    outcomes = [_apply_as_v0_5_6_2(org, BOB, frame) for frame in frames]
    assert [outcome.detail["roots"] for outcome in outcomes if isinstance(outcome, Rejected)] == [["atomic_json"]]


def test_a_row_that_appears_during_the_first_publish_is_not_merged(org: Org, monkeypatch: pytest.MonkeyPatch) -> None:
    store = org.directory(ALICE)
    store.put_device(ORG, device(ALICE, "raced", address="tcp://10.0.0.1:7447#first"))
    read = org.fs(ALICE).read_text

    def absent(space_id: str, node: str) -> tuple[str, str]:
        raise OrgFsError("unknown-doc")

    monkeypatch.setattr(org.fs(ALICE), "read_text", absent)
    with pytest.raises(OrgFsError) as refused:
        store.put_device(ORG, device(ALICE, "raced", address="tcp://10.0.0.2:7447#second"))
    assert refused.value.code == "stale-write"
    monkeypatch.setattr(org.fs(ALICE), "read_text", read)
    assert _seen(org, ALICE) == {"raced": "tcp://10.0.0.1:7447#first"}
