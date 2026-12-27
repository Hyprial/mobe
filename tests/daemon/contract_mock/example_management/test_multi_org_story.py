"""The multi-org examples tell one story, observed from the real producers.

Decision notes (GUI rework C-P3-1, 2026-12-09):

- The story: alice owns the root ``group-mobe-dev`` and its sub-org
  ``group-mobe-design`` and is a member of carol's root ``group-acme-lab``.
  ``org.list``, ``org.create``, ``org.network``, ``orgfs.members`` and
  ``targets`` each carry one example of it; the identifiers they share must
  agree, so a preview built on the Contract Mock never meets an org, space or
  tailnet that another answer does not know.
- ``org.create`` with ``parent`` and the ``org.list`` rows are replayed in the
  real org application harness.  Only the space ids, creation times and the
  harness's owner address are bound to the example values; ``devices`` is left
  out because the harness publishes one device, not the story's two.
- ``org.network`` is replayed through the real ``network_view`` with the
  story's directories and sidecar peers, like ``configured-network``.
  Each directory's ``directory/org.json`` opens join requests only for the
  root ``group-mobe-dev``, so ``acceptRequests`` is read per org as the real
  view reads it (merge with the org request mailbox, 2026-12-09).
- Selection uses ``_select`` from the declared-only selection test, the
  Python statement of the JavaScript ``selectCase`` rule, on the generated
  table the mock loads.  ``BY_NAME_ONLY`` lists the cases of these five
  methods that params cannot reach, each with its reason; it only shrinks.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from tests.support.tailnet_membership import make_tailnet_service
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.membership.context import for_app
from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_create
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.org.network.status.view import network_view
from mobe.core.edge.api.request_catalog.message.directory import TARGETS_EXAMPLES
from mobe.core.edge.api.request_catalog.org.examples import ORG_REQUEST_EXAMPLES
from mobe.core.edge.api.request_catalog.org.management_examples import ORG_MANAGEMENT_EXAMPLES
from mobe.core.edge.api.request_catalog.org.orgfs.read_examples import ORGFS_READ_EXAMPLES
from mobe.identity import DirectoryDevice
from mobe.kernel import example_to_json
from tests.daemon.ipc.contracts.declared_only.test_mock_selection import SCENARIO_OF_KIND, TABLE, _select
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    _OrgApp,
)
from tests.support.tailnet_membership import FakeMembershipSidecar

ROOT = 'group-12345678-1234-4234-8234-123456789abc'
SUB_ORG = 'group-6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b'
STORY = {
    "org.list": "multi-org-with-sub-org",
    "org.create": "sub-org-created",
    "org.network": "sub-org-network",
    "orgfs.members": "sub-org-members",
    "targets": "multi-org-directory",
}
BY_NAME_ONLY: dict[tuple[str, str], str] = {
    ("org.list", "multi-org-with-sub-org"): "org.list takes no params, so params cannot tell "
    "the two organization lists apart",
    ("org.list", "ambiguous-space"): "org.list takes no params, so params cannot tell "
    "the two directory errors apart",
    ("org.create", "resumed-without-republishing"): "a resumed create repeats the first "
    "create's org, so its params are those of created-and-published",
    ("org.create", "device-record-missing"): "a refused create names the same org as "
    "ambiguous-directory-space",
    ("targets", "shared-organization-agent"): "the GUI asks for {kind: agent}, the params of "
    "deliverable-agent",
    ("targets", "multi-org-directory"): "the GUI asks for {kind: agent}, the params of "
    "deliverable-agent",
}


def _example(method: str, name: str) -> dict[str, Any]:
    for group in (*ORG_REQUEST_EXAMPLES, *ORG_MANAGEMENT_EXAMPLES, *ORGFS_READ_EXAMPLES, TARGETS_EXAMPLES):
        if group.method == method:
            for case in group.cases:
                if case.name == name:
                    return example_to_json(case)
    raise AssertionError(f"no example {method} {name}")


def _story(method: str) -> dict[str, Any]:
    return _example(method, STORY[method])


def _device(device_id: str, owner: str, digit: str) -> DirectoryDevice:
    return DirectoryDevice(
        device_id=device_id,
        owner=owner,
        server_public="nodekey:" + digit * 64,
        client_public="nodekey:" + str(int(digit) + 1) * 64,
        address=f"tcp://127.0.0.1:744{digit}#synthetic",
        key_generation=1,
        updated_at="2026-11-03T00:00:00+00:00",
    )


def test_the_identifiers_agree_across_the_story() -> None:
    rows = {row["org"]: row for row in _story("org.list")["result"]["orgs"]}
    created = _story("org.create")
    network = _story("org.network")
    members = _story("orgfs.members")
    targets = _story("targets")["result"]

    assert list(rows) == sorted(rows)
    assert rows[SUB_ORG]["parent"] == ROOT == created["params"]["parent"] == created["result"]["parent"]
    assert rows[SUB_ORG]["tailnetId"] == rows[ROOT]["spaceId"] == created["result"]["tailnetId"]
    assert created["result"]["parentSpaceId"] == rows[ROOT]["spaceId"]
    assert rows[SUB_ORG]["authorityDevice"] == rows[ROOT]["authorityDevice"]
    assert "parent" not in rows[ROOT] and "parent" not in rows['group-33345678-1234-4234-8234-123456789abc']
    assert [row["role"] for row in rows.values()].count("member") == 1
    assert rows[SUB_ORG]["spaceId"] == created["result"]["spaceId"] == members["params"]["spaceId"]
    assert created["params"]["spaceId"] == rows[SUB_ORG]["spaceId"] and created["result"]["org"] == SUB_ORG == network["params"]["org"]
    assert network["result"]["orgs"] == list(rows)
    assert {name: len(devices) for name, devices in network["result"]["directory"].items()} == {
        name: row["devices"] for name, row in rows.items()
    }
    owner = network["result"]["self"]["owner"]
    assert created["result"]["space"]["owner"] == f"user:{owner}"
    assert members["result"]["members"][0] == {
        "space_id": created["result"]["spaceId"],
        "user": f"user:{owner}",
        "mode": "rw",
        "added_by": f"user:{owner}",
        "added_at": created["result"]["space"]["createdAt"],
    }
    assert sorted(targets["orgDirectoryStatus"]) == list(rows)
    assert {org for target in targets["targets"] for org in target["orgs"]} == set(rows)


def test_the_parented_create_and_the_listed_rows_are_real_producer_output(tmp_path: Path) -> None:
    created_case = _story("org.create")
    listed_case = _story("org.list")["result"]
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id="node-a", now_ms=None)
    app = _OrgApp(
        tmp_path, owner=ALICE_OWNER, user_id=ALICE_UID, node_id="node-a",
        device_uid=ALICE_DEVICE_UID, sidecar=sidecar,
    )
    try:
        root = ipc_org_create(app, {"name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc'})
        created = ipc_org_create(app, created_case["params"])
        for_app(app).use(org=ROOT, clear=False)
        listed = for_app(app).listing()
    finally:
        app.close()

    expected = created_case["result"]
    bound = {
        root["spaceId"]: expected["parentSpaceId"],
        created["spaceId"]: expected["spaceId"],
        created["aclSpaceId"]: expected["aclSpaceId"],
        created["space"]["createdAt"]: expected["space"]["createdAt"],
        created["aclSpace"]["createdAt"]: expected["aclSpace"]["createdAt"],
        f"user:{ALICE_OWNER}": expected["space"]["owner"],
    }
    assert len(set(bound)) == len(bound)

    def normalized(value: Any) -> Any:
        text = json.dumps(value, sort_keys=True)
        for actual, fixed in sorted(bound.items(), key=lambda item: -len(item[0])):
            text = text.replace(actual, fixed)
        return json.loads(text)

    assert normalized(created) == expected
    actual_rows = [
        {key: value for key, value in row.items() if key != "devices"}
        for row in normalized(listed)["orgs"]
    ]
    expected_rows = [
        {key: value for key, value in row.items() if key != "devices"}
        for row in listed_case["orgs"]
        if row["org"] in (ROOT, SUB_ORG)
    ]
    assert actual_rows == expected_rows


def test_the_sub_org_network_example_is_the_real_projection(tmp_path) -> None:
    from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin

    case = _story("org.network")
    alice, bob, carol = _device("node-1", "alice", "1"), _device("node-2", "bob", "3"), _device("node-3", "carol", "5")
    spaces = {
        row["org"]: row["spaceId"] for row in _story("org.list")["result"]["orgs"]
    }
    devices = {'group-33345678-1234-4234-8234-123456789abc': [alice, carol], SUB_ORG: [alice, bob], ROOT: [alice, bob]}
    fs = SimpleNamespace(
        spaces=lambda: tuple(SimpleNamespace(name=name, space_id=space) for name, space in spaces.items()),
        read_text=lambda space_id, path: json.dumps({
            "acceptRequests": space_id == spaces[ROOT],
            "requestMailbox": {"issuer": "https://issuer.example.invalid", "mailboxId": "mbx-example"},
        }),
    )
    store = SimpleNamespace(
        org_state=lambda name: "active",
        scan_devices=lambda name: (list(devices[name]), {"contentPending": []}),
    )
    peers = {"node-2": "tcp/127.0.0.1:41002", "node-3": "tcp/127.0.0.1:41003"}
    backend = SimpleNamespace(
        last_poll={"atMs": 1762075800000, "ok": True, "error": None, "peersReported": True, "peers": peers}
    )
    app = SimpleNamespace(
        _forwarding_policy=SimpleNamespace(to_json=lambda: {"mode": "auto", "source": "default"}),
        _forwarding_supervisor=None,
        _require_tailnet_service=lambda: make_tailnet_service(tmp_path),
        _forwarding_discovery=backend,
        _forwarding_effective=tuple(peers.values()),
        _forwarding_dialed=(),
        _forwarding_backend=lambda: backend,
        _forwarding_diagnostic_counters=lambda: {},
    )
    forwarding = _ForwardingOpsMixin._forwarding_status_json(app)
    actual = network_view(
        fs=fs,
        store=store,
        node_id="node-1",
        owner="alice",
        orgs=sorted(spaces),
        org=case["params"]["org"],
        require_allows=lambda **kwargs: None,
        authorization_error=OrgNetworkError,
        forwarding_status=lambda: forwarding,
        own_address=lambda: alice.address,
        server_public=alice.server_public,
        logger=lambda *args, **kwargs: None,
    )
    assert actual == case["result"]


def _table() -> dict[str, Any]:
    return json.loads(TABLE.read_text(encoding="utf-8"))["methods"]


def _cases() -> list[tuple[str, str, str]]:
    methods = _table()
    return [
        (method, case["name"], SCENARIO_OF_KIND[case["kind"]])
        for method in sorted(STORY)
        for case in methods[method]["examples"]
        if case["kind"] in SCENARIO_OF_KIND
    ]


@pytest.mark.parametrize(("method", "case", "scenario"), _cases())
def test_each_story_method_example_is_chosen_by_its_params_or_listed(method: str, case: str, scenario: str) -> None:
    entry = _table()[method]
    params = next(example["params"] for example in entry["examples"] if example["name"] == case)
    chosen = _select(entry, scenario, params)
    if (method, case) in BY_NAME_ONLY:
        assert chosen != case, f"{method} {case} is reachable by params; drop it from BY_NAME_ONLY"
    else:
        assert chosen == case, f"{method}: params of {case} choose {chosen}"


def test_the_story_examples_are_in_the_generated_table() -> None:
    methods = _table()
    for method, name in STORY.items():
        assert name in {example["name"] for example in methods[method]["examples"]}
    for method, name in BY_NAME_ONLY:
        assert name in {example["name"] for example in methods[method]["examples"]}
