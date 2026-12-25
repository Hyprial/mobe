"""The peripheral daemon fixture retains explicit init and failure semantics."""
from __future__ import annotations

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.domain.cells.kinds.org.network import ipc
from mobe.kernel import DaemonRequestError
from mobe.core.app.daemon_wiring import daemon_dependencies
from tests.support.tailnet_daemon import membership_services
from tests.support.org_keys import create_params, org_key


@pytest.fixture
def app(tmp_path, own_daemon_application):
    return own_daemon_application(DaemonApplication(
        state_dir=tmp_path / "state", socket_path=tmp_path / "daemon.sock",
        mobe_home=tmp_path / "home", node_id="fixture-node", owner="fixture-owner",
        **daemon_dependencies(),
    ))


def test_membership_fixture_initializes_and_restores_authority_without_directory_import(app):
    with membership_services() as peers:
        created = ipc.ipc_org_create(app, create_params(org_key("fixture")))
        fake, store = next(iter(peers.values()))
        assert [op for op, _ in fake.calls] == [
            "membership-status", "membership-init", "member-announce",
        ]
        init = fake.calls[1][1]
        assert init["migration"] == {"source": "new", "sourceDigest": "", "completed": True}
        assert init["members"] == [fake.local]
        receipts = fake.receipts.copy()
        assert store.stat().st_mode & 0o777 == 0o600

    with membership_services() as peers:
        repeated = ipc.ipc_org_create(app, create_params(org_key("fixture")))
        restored, _ = next(iter(peers.values()))
        assert repeated["spaceId"] == created["spaceId"]
        assert [op for op, _ in restored.calls] == ["membership-status"]
        assert dict(restored.receipts) == {key: list(value) for key, value in receipts.items()}
        assert restored.leases == {}
        status = restored.membership_request("membership-status", {})
        assert status["readiness"]["member"] is True
        assert status["tailnets"][0]["role"] == "authority"


def test_real_service_requires_and_uses_original_attach(app):
    from inspect import Parameter, signature
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
    from mobe.core.edge.services.forwarding.membership.impl.network import attach

    assert signature(OrgNetworkService).parameters['attach'].default is Parameter.empty
    assert signature(OrgNetworkService).parameters['removals'].default is Parameter.empty
    service = ipc._build_service(app)
    assert service._attach is attach
    journal = service._removal_log()
    assert journal.network is app._tailnet_service and journal.home == app.mobe_home


def test_membership_fixture_preserves_status_failure(app):
    with membership_services() as peers:
        service = ipc._build_service(app)
        assert service._removal_log().network is service._tailnet_port()
        fake, _ = next(iter(peers.values()))
        fake.failures["membership-status"] = "MEMBERSHIP_STORE_INVALID"
        with pytest.raises(DaemonRequestError) as refused:
            ipc.ipc_org_create(app, create_params(org_key("refused")))
        assert refused.value.code == "SUBMIT_OUTCOME_UNKNOWN"
        assert refused.value.data == {"commitState": "saved"}
        assert "was saved, but creation did not finish (MEMBERSHIP_STORE_INVALID: " in str(refused.value)
        assert fake.tailnets == {}
        assert fake.receipts == {}
        assert [op for op, _ in fake.calls] == ["membership-status"]
