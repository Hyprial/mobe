# Decisions:
# - #1675: v0.5.6.2 is a supported stable release and refuses a content document
#   that has a root it does not know (``extra-roots``).  Its root set is frozen
#   here on purpose: it must not follow the current code.  The same behaviour was
#   measured with the released wheel; CI has no such wheel.
"""Device rows must stay readable for v0.5.6.2 devices in the same organization."""

from __future__ import annotations

import base64
from dataclasses import replace
import json

import pytest
from pycrdt import Doc

from mobe.core.domain.cells.kinds.org.org_directory.models import encryption_key_digest
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted, Rejected
from mobe.identity import directory_device_path
from tests.daemon.orgfs.membership.support import Frame
from tests.daemon.orgfs.mesh.device_rows.support import ALICE, BOB, ORG, Org, device, record_text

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


def _enc_pair(seed: int) -> dict[str, str]:
    pub = base64.b64encode(bytes(range(seed, seed + 32))).decode("ascii")
    return {"encryption_key_id": encryption_key_digest(pub), "encryption_public_key": pub}


def test_put_device_recovers_stale_create_only_for_same_device_and_public_keys(
    org: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = org.directory(ALICE)
    uid = "5b0be8865e8f4411bcb02bbf8491b8fd"
    base = replace(
        device(ALICE, "raced-same", address="tcp://10.0.0.1:7447#tick"),
        device_uid=uid,
        updated_at="2026-12-24T08:55:57.515000+00:00",
        first_published_at="2026-12-24T08:55:57.515000+00:00",
        **_enc_pair(1),
    )
    later = replace(
        base,
        address="tcp://10.0.0.2:7447#create",
        updated_at="2026-12-24T08:55:57.572000+00:00",
        first_published_at="2026-12-24T08:55:57.570000+00:00",
    )
    fs = org.fs(ALICE)
    orig_write = store._write_device_row
    raced = {"fired": False}

    def interleave_on_first_create(
        space_id: str, path: str, value: str, version: str | None, *, atomic: bool
    ) -> None:
        if not raced["fired"] and version is None:
            raced["fired"] = True
            orig_write(
                space_id,
                path,
                json.dumps(base.as_record(), ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                None,
                atomic=False,
            )
        return orig_write(space_id, path, value, version, atomic=atomic)

    monkeypatch.setattr(store, "_write_device_row", interleave_on_first_create)
    frames = org.capture(ALICE, lambda: store.put_device(ORG, later))
    assert raced["fired"] is True
    outcomes = [_apply_as_v0_5_6_2(org, BOB, frame) for frame in sorted(frames, key=lambda f: f.doc_id != "tree")]
    assert frames and all(isinstance(outcome, Accepted) for outcome in outcomes), outcomes
    path = directory_device_path(ALICE, "raced-same")
    assert json.loads(fs.read_text(org.space_id, path)[0]) == later.as_record()
    assert _seen(org, BOB) == {"raced-same": "tcp://10.0.0.2:7447#create"}


@pytest.mark.parametrize("already_atomic", [False, True])
def test_put_device_recovers_stale_expect_version_for_same_device_and_public_keys(
    org: Org, monkeypatch: pytest.MonkeyPatch, already_atomic: bool
) -> None:
    store = org.directory(ALICE)
    fs = org.fs(ALICE)
    initial = replace(device(ALICE, "raced-update", address="tcp://10.0.0.1:7447#v1"), **_enc_pair(1))
    path = directory_device_path(ALICE, initial.device_id)
    fs.mkdir(org.space_id, f"directory/devices/{ALICE}")
    fs.write_text(org.space_id, path, record_text(initial), create_only=True, atomic_json=already_atomic)

    concurrent = replace(initial, address="tcp://10.0.0.2:7447#v2", updated_at="2026-12-24T09:00:01+00:00")
    incoming = replace(initial, address="tcp://10.0.0.3:7447#v3", updated_at="2026-12-24T09:00:02+00:00")
    orig_write = store._write_device_row
    raced = {"fired": False}

    def advance_before_write(
        space_id: str, target: str, value: str, version: str | None, *, atomic: bool
    ) -> None:
        if not raced["fired"] and version is not None:
            raced["fired"] = True
            orig_write(space_id, target, record_text(concurrent), version, atomic=already_atomic)
        return orig_write(space_id, target, value, version, atomic=atomic)

    monkeypatch.setattr(store, "_write_device_row", advance_before_write)
    store.put_device(ORG, incoming)
    assert raced["fired"] is True
    assert json.loads(fs.read_text(org.space_id, path)[0]) == incoming.as_record()


@pytest.mark.parametrize("create_only_race", [True, False])
@pytest.mark.parametrize(
    "mutation",
    [
        {"server_public": "nodekey:different-server-public"},
        {"client_public": "nodekey:different-client-public"},
        {"client_public_by_server": {"nodekey:srv-x": "nodekey:different-derived-client"}},
        _enc_pair(2),
        {"device_uid": "22222222222242228222222222222222"},
    ],
)
def test_put_device_refuses_same_device_id_with_different_public_key_byte_for_byte(
    org: Org,
    monkeypatch: pytest.MonkeyPatch,
    create_only_race: bool,
    mutation: dict[str, object],
) -> None:
    store = org.directory(ALICE)
    fs = org.fs(ALICE)
    other = device(ALICE, "untouched-sibling", address="tcp://10.0.0.99:7447#sibling")
    store.put_device(ORG, other)
    other_path = directory_device_path(ALICE, other.device_id)
    other_before = fs.read_text(org.space_id, other_path)

    stored_row = replace(
        device(ALICE, "contested", address="tcp://10.0.0.1:7447#stored"),
        device_uid="11111111111141118111111111111111",
        **_enc_pair(1),
    )
    path = directory_device_path(ALICE, stored_row.device_id)
    if not create_only_race:
        store.put_device(ORG, stored_row)

    conflicting = replace(
        stored_row,
        address="tcp://10.0.0.2:7447#incoming",
        updated_at="2026-12-24T09:10:00+00:00",
        **mutation,
    )
    orig_write = store._write_device_row
    captured_before: dict[str, tuple[str, str]] = {}

    def race_before_write(
        space_id: str, target: str, value: str, version: str | None, *, atomic: bool
    ) -> None:
        if "stored" not in captured_before:
            if create_only_race:
                orig_write(space_id, target, record_text(stored_row), None, atomic=False)
            else:
                bumped = replace(stored_row, updated_at="2026-12-24T09:05:00+00:00")
                orig_write(space_id, target, record_text(bumped), version, atomic=False)
            captured_before["stored"] = fs.read_text(space_id, target)
        return orig_write(space_id, target, value, version, atomic=atomic)

    monkeypatch.setattr(store, "_write_device_row", race_before_write)
    with pytest.raises(OrgFsError) as refused:
        store.put_device(ORG, conflicting)
    assert refused.value.code == "stale-write"
    assert "stored" in captured_before
    assert fs.read_text(org.space_id, path) == captured_before["stored"]
    assert fs.read_text(org.space_id, other_path) == other_before
