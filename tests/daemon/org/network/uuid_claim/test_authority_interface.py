"""Read and change root authorities through the daemon request registry."""

import pytest

from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_create
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.support.tailnet_membership import member

from .support import FakeOrgRegistryBackend, IsolatedOrgApp, canonical_uuid4


def test_owner_changes_the_set_and_network_status_shows_both_devices(tmp_path):
    app = IsolatedOrgApp(tmp_path, node_id="one", registry_claim=FakeOrgRegistryBackend())
    try:
        app._forwarding_status_json = lambda: None
        root = canonical_uuid4()
        org = ipc_org_create(app, {"name": "Lab", "spaceId": root})["org"]
        table = app._forwarding_supervisor.tailnets[root]
        table["members"]["two"] = member(app.owner, "two")
        result = METHOD_REGISTRY.invoke(app, "org.authority.configure", {"org": org, "add": "two"})
        assert result == {"org": org, "authorities": ["one", "two"], "policy": "owner-grant"}
        listed = METHOD_REGISTRY.invoke(app, "org.list", {})["orgs"][0]
        assert listed["authorityDevice"] is True
        assert listed["authority"]["authorities"] == ["one", "two"]
        net = METHOD_REGISTRY.invoke(app, "org.network", {"org": org})
        assert net["authorities"][org] == listed["authority"]
        assert net["authorities"][org]["syncState"] == "ready"
        METHOD_REGISTRY.invoke(app, "org.authority.configure", {"org": org, "remove": "two"})
        with pytest.raises(DaemonRequestError) as denied:
            METHOD_REGISTRY.invoke(app, "org.authority.configure", {"org": org, "remove": "one"})
        assert denied.value.code == "LAST_AUTHORITY_REFUSED"
    finally:
        app.close()


def test_authorized_without_replica_is_visible_but_not_an_active_seat(tmp_path):
    from mobe.core.domain.cells.kinds.org.network.authorities.login import WaitingAuthority
    from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2
    from mobe.identity import MailboxPrincipal
    from tests.support.tailnet_membership import key
    from .support import UID

    issuer = "https://issuer.example.invalid"
    app = IsolatedOrgApp(tmp_path, node_id="new", user_issuer=issuer)
    try:
        root = canonical_uuid4()
        org = "group-" + root
        app._org_waiting_authorities = {
            root: WaitingAuthority(org, OrgAddressV2(root, issuer, "box", key("server-new")),
                                   MailboxPrincipal(issuer, UID, app.owner, 1))
        }
        pending = METHOD_REGISTRY.invoke(app, "org.list", {})["orgs"][0]
        assert pending["state"] == pending["authority"]["syncState"] == "waiting-for-sync"
        assert pending["authorityDevice"] is True and not pending["current"]
        assert not app.space_ids()
    finally:
        app.close()
