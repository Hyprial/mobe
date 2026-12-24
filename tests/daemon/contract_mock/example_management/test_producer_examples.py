"""Management examples must match real producers, beyond schema acceptance."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

from tests.support.tailnet_membership import make_tailnet_service

from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from tests.support.org_keys.service import make_org_network_service
from mobe.core.domain.cells.kinds.org.network.request import org_request_mailbox_open
from mobe.core.domain.cells.kinds.org.network.status.view import network_view
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.api.request_catalog.org.management_examples import (
    ORG_MANAGEMENT_EXAMPLES,
)
from mobe.identity import DirectoryDevice
from mobe.kernel import example_to_json


_LEAVE_SPACE = "5f0c7a3e-2b41-4c8e-9d6a-1e2f3a4b5c6d"
_LEAVE_ACL = "5f0c7a3e-2b41-4c8e-9d6a-1e2f3a4b5c6e"


def example(method, name):
    return next(
        case
        for group in ORG_MANAGEMENT_EXAMPLES
        if group.method == method
        for case in group.cases
        if case.name == name
    )


def test_network_example_matches_real_three_pane_producer(tmp_path):
    case = example("org.network", "configured-network")
    org = case.params["org"]
    device = DirectoryDevice(
        device_id="node-1",
        owner="alice",
        server_public="nodekey:" + "1" * 64,
        client_public="nodekey:" + "2" * 64,
        address="tcp://127.0.0.1:7447#synthetic",
        key_generation=1,
        updated_at="2026-11-03T00:00:00+00:00",
    )
    fs = SimpleNamespace(
        spaces=lambda: (SimpleNamespace(name=org, space_id='12345678-1234-4234-8234-123456789abc'),),
        read_text=lambda space_id, path: json.dumps({
            "acceptRequests": True,
            "requestMailbox": {"issuer": "https://issuer.example.invalid", "mailboxId": "mbx-example"},
        }),
    )
    store = SimpleNamespace(
        org_state=lambda name: "active",
        scan_devices=lambda name: (
            [device],
            {"contentPending": []},
        ),
    )
    from mobe.core.app.application.netendpoints.forwarding import (
        _ForwardingOpsMixin,
    )

    backend = SimpleNamespace(
        last_poll={
            "atMs": 1762075800000,
            "ok": True,
            "error": None,
            "peersReported": True,
            "peers": {"node-2": "tcp/127.0.0.1:41002"},
        }
    )
    app = SimpleNamespace(
        _forwarding_policy=SimpleNamespace(
            to_json=lambda: {"mode": "auto", "source": "default"}
        ),
        _forwarding_supervisor=None,
        _require_tailnet_service=lambda: make_tailnet_service(tmp_path),
        _forwarding_discovery=backend,
        _forwarding_effective=("tcp/127.0.0.1:41002",),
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
        orgs=[org],
        org=org,
        require_allows=lambda **kwargs: None,
        authorization_error=OrgNetworkError,
        forwarding_status=lambda: forwarding,
        own_address=lambda: device.address,
        server_public=device.server_public,
        logger=lambda *args, **kwargs: None,
    )
    assert example_to_json(case)["result"] == actual
    assert actual["mappedPeers"] == forwarding["peers"]
    assert actual["sidecar"] is not None
    assert actual["paneStatus"]["mappedPeers"] == actual["paneStatus"]["sidecar"]


@pytest.mark.parametrize(
    "meta, expected",
    [("{}", False), ('{"state":"deleted"}', None), ("not json", None)],
    ids=["no-mailbox", "not-active", "unreadable"],
)
def test_request_mailbox_open_is_unknown_when_the_directory_cannot_say(meta, expected):
    org = "group-12345678-1234-4234-8234-123456789abc"
    fs = SimpleNamespace(
        spaces=lambda: (SimpleNamespace(name=org, space_id="12345678-1234-4234-8234-123456789abc"),),
        read_text=lambda space_id, path: meta,
    )
    assert org_request_mailbox_open(fs, org) is expected


def test_removal_examples_match_real_journal(tmp_path, monkeypatch):
    import uuid

    monkeypatch.setattr(
        "mobe.core.edge.services.tailnet.lifecycle.departure.journal.uuid.uuid4",
        lambda: uuid.UUID(int=1),
    )
    case = example("org.remove", "pending-confirmation")
    table = {
        "tailnetId": "space-mobe-dev",
        "revision": 3,
        "authorityDeviceId": "node-authority",
        "role": "authority",
        "members": [
            {
                "owner": "alex",
                "deviceId": "node-alex",
                "state": "active",
                "masterPublic": "nodekey:" + "3" * 64,
                "serverPublic": "nodekey:" + "4" * 64,
            }
        ],
    }
    service = _removal_service(tmp_path, "node-authority", table)
    assert example_to_json(case)["result"] == service.remove(**case.params)


def test_leave_example_matches_real_local_departure(tmp_path, monkeypatch):
    import uuid

    case = example("org.leave", "pending-confirmation")
    table = {
        "tailnetId": _LEAVE_SPACE,
        "revision": 3,
        "authorityDeviceId": "node-authority",
        "role": "member",
        "members": [{"owner": "alice", "deviceId": "node-1", "state": "active"}],
    }
    with _leave_service(tmp_path, "node-1", table) as service:
        with monkeypatch.context() as patch:
            patch.setattr(
                "mobe.core.domain.cells.kinds.org.network.lifecycle.leave.uuid.uuid4",
                lambda: uuid.UUID(int=1),
            )
            actual = service.leave(**case.params)
    assert example_to_json(case)["result"] == actual


def test_network_empty_example_matches_real_forwarding_off_projection(tmp_path):
    from mobe.core.app.application.netendpoints.forwarding import (
        _ForwardingOpsMixin,
    )

    app = SimpleNamespace(
        _forwarding_policy=SimpleNamespace(
            to_json=lambda: {"mode": "auto", "source": "default"}
        ),
        _forwarding_supervisor=None,
        _require_tailnet_service=lambda: make_tailnet_service(tmp_path),
        _forwarding_discovery=None,
        _forwarding_unavailable=None,
        _forwarding_diagnostic_counters=lambda: {},
    )
    actual = network_view(
        fs=SimpleNamespace(),
        store=SimpleNamespace(),
        node_id="node-1",
        owner="alice",
        orgs=[],
        org=None,
        require_allows=lambda **kwargs: None,
        authorization_error=OrgNetworkError,
        forwarding_status=lambda: _ForwardingOpsMixin._forwarding_status_json(app),
        own_address=lambda: "tcp://127.0.0.1:7447#synthetic",
        server_public="nodekey:" + "1" * 64,
        logger=lambda *args, **kwargs: None,
    )
    assert (
        actual == example_to_json(example("org.network", "no-organizations"))["result"]
    )


def test_network_unknown_space_example_is_a_real_translated_error():
    import pytest
    from mobe.core.domain.cells.kinds.org.network.ipc import _translate
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

    case = example("org.network", "unknown-space")
    with pytest.raises(OrgFsError) as caught:
        network_view(
            fs=SimpleNamespace(spaces=lambda: ()),
            store=SimpleNamespace(org_state=lambda org: "partial"),
            node_id="node-1",
            owner="alice",
            orgs=[case.params["org"]],
            org=case.params["org"],
            require_allows=lambda **kwargs: None,
            authorization_error=OrgNetworkError,
            forwarding_status=None,
            own_address=lambda: None,
            server_public="nodekey:" + "1" * 64,
            logger=lambda *args, **kwargs: None,
        )
    error = _translate(caught.value)
    assert (error.code, str(error), error.data) == (
        case.error.code,
        case.error.message,
        dict(case.error.data),
    )


def test_removal_authority_refusal_is_real_journal_error(tmp_path):
    import pytest

    case = example("org.remove", "authority-refused")
    table = {
        "tailnetId": "space-mobe-dev",
        "authorityDeviceId": "node-authority",
        "revision": 0,
        "role": "member",
        "members": [{"owner": "alex", "deviceId": "node-authority", "state": "active"}],
    }
    service = _removal_service(tmp_path, "node-1", table)
    with pytest.raises(OrgNetworkError) as caught:
        service.remove(**case.params)
    assert (caught.value.code, str(caught.value)) == (case.error.code, case.error.message)


def test_leave_authority_refusal_is_real_local_departure_error(tmp_path):
    import pytest

    case = example("org.leave", "authority-refused")
    table = {
        "tailnetId": _LEAVE_SPACE,
        "authorityDeviceId": "node-authority",
        "members": [{"owner": "alice", "deviceId": "node-authority", "state": "active"}],
    }
    with _leave_service(tmp_path, "node-authority", table) as service:
        with pytest.raises(OrgNetworkError) as caught:
            service.leave(**case.params)
    assert (caught.value.code, str(caught.value)) == (case.error.code, case.error.message)


def _removal_service(home, local, table):
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    service = make_org_network_service(
        fs=fs, store=OrgFsDirectoryStore(fs), home=home, node_id=local, owner="alice",
        tailnet=make_tailnet_service(home, rpc=lambda op, params: {"tailnets": [table]}),
    )
    service._require_allows = lambda **kwargs: None
    service._require_space = lambda org: SimpleNamespace(space_id=table["tailnetId"])
    service._org_state = lambda org: "active"
    return service


@contextmanager
def _leave_service(tmp_path, local, table):
    runtime = OrgFsRuntime(tmp_path / "owner-state", node_id="node-owner", author="user:bob", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        fs = runtime.facade
        directory = fs.create_space("group-mobe-dev", space_id=_LEAVE_SPACE)
        acl = fs.create_space("group-mobe-dev-acl", space_id=_LEAVE_ACL)
        fs.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
        fs.invite(directory.space_id, "user:alice", "rw")
        fs.invite(acl.space_id, "user:alice", "ro")
        service = _removal_service(tmp_path / "home", local, table)
        service._fs = fs
        service._store = OrgFsDirectoryStore(fs)
        service._log = lambda *_args, **_fields: None
        service._detach_zenoh = None
        service._discard_member_replicas = None
        del service._require_space
        yield service
    finally:
        runtime.close()
