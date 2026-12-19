"""Characterize device-scoped grants across two owners and three isolated homes."""

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.device_key import ensure_encryption_key
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.service_grants import ExposureRef, ServiceGrantService
from mobe.core.domain.cells.service_grants.consumer import GrantConsumer, entry_id_for_grant
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.identity import read_user_provider_value
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.service_grants.binding import bound_grantor
from tests.daemon.service_grants.consumer.support import (
    KEY_FIELD,
    ORG,
    PORT,
    SECRET,
    Clock,
    account_home,
    as_author,
    device_row,
    provider_ids,
    write_user_provider,
)


def test_registration_and_grant_lifecycle_are_specific_to_each_device(tmp_path: Path) -> None:
    clock = Clock()
    with closing(OrgFsRuntime(tmp_path / "org", node_id="device-a", author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))) as runtime:
        fs = runtime.facade
        space = fs.create_space(ORG)
        fs.invite(space.space_id, "user:bob", "rw")
        store = OrgFsDirectoryStore(fs)
        store.ensure_org_directory_roots(ORG)
        homes = {}
        rows = {}
        receivers = {}
        for node, owner in (("device-a", "alice"), ("device-b", "bob"), ("device-c", "bob")):
            home = account_home(tmp_path / node, owner=owner, device_id=node)
            state = tmp_path / f"{node}-state"
            keys = ensure_encryption_key(home, state)
            assert keys is not None
            homes[node] = home
            rows[node] = device_row(node, owner, keys=keys)
            if node != "device-c":
                with as_author(runtime, owner):
                    store.put_device(ORG, rows[node])
            if owner == "bob":
                receivers[node] = GrantConsumer(
                    orgfs=fs, home=home, state_dir=state, owner=owner, device_id=node, now_ms=clock,
                )

        write_user_provider(homes["device-a"], "cache", {"TOKEN": SECRET})
        service = ServiceGrantService(
            store=store, home=homes["device-a"], owner="alice", local_device_id="device-a",
            bound_grantor=bound_grantor(homes["device-a"], "alice"),
            lookup_exposure=lambda port: ExposureRef(port) if port == PORT else None,
            now_ms=clock,
        )

        def issue(node: str) -> dict[str, Any]:
            return service.grant(
                org=ORG, port=PORT, device=f"bob/{node}", name="build-cache",
                credential={"entryId": "cache", "fieldName": "TOKEN"},
            )

        def refresh() -> None:
            with as_author(runtime, "bob"):
                for receiver in receivers.values():
                    receiver.refresh()

        with pytest.raises(DaemonRequestError) as denied:
            issue("device-c")
        assert denied.value.code == ipc_errors.SERVICE_DEVICE_UNAVAILABLE
        assert store.list_service_grants(ORG) == []
        with as_author(runtime, "bob"):
            store.put_device(ORG, rows["device-c"])

        first = issue("device-b")["grant"]["grantId"]
        entry_b = entry_id_for_grant(ORG, "alice", first)
        refresh()
        assert read_user_provider_value(homes["device-b"], entry_b, KEY_FIELD) == SECRET
        assert receivers["device-c"].entries() == ()
        assert provider_ids(homes["device-c"]) == []

        second = issue("device-c")["grant"]["grantId"]
        assert second != first
        clock.value += 1
        renewed = issue("device-b")
        assert renewed["updated"] is True
        assert renewed["grant"]["grantId"] == first
        refresh()
        entry_c = entry_id_for_grant(ORG, "alice", second)
        assert provider_ids(homes["device-b"]) == [entry_b]
        assert provider_ids(homes["device-c"]) == [entry_c]
        service.revoke(org=ORG, grant_id=first)
        refresh()
        assert receivers["device-b"].entries() == ()
        assert provider_ids(homes["device-b"]) == []
        assert read_user_provider_value(homes["device-c"], entry_c, KEY_FIELD) == SECRET
        reissued = issue("device-b")
        assert reissued["updated"] is False
        assert reissued["grant"]["grantId"] not in {first, second}
