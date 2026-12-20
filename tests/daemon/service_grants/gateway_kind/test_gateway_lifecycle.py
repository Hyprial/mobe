"""The lifecycle of a model-gateway grant's provider on the recipient (D4 slice 5).

A revoked, expired or otherwise ended grant withdraws the provider. A grant
that cannot be read right now (a restart with an unreadable org, a pending
grantor device) keeps it: "could not read" is not "no grant".
"""

from __future__ import annotations

from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from copy import deepcopy
from pathlib import Path
from typing import Any

from mobe.core.app.application.netendpoints import services
from mobe.core.app.application.netendpoints.gateway_pass import GatewayPass
from mobe.core.app.composition import build_grant_gateways
from mobe.core.domain.cells.service_grants.consumer import GrantConsumer
from mobe.core.domain.cells.service_grants.consumer.maintenance import GatewayView
from mobe.core.edge.adapters.provider.magpie.grants import MagpieGrantGateways, MagpieMutationPolicy, provider_id
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.services.service_connect import ServiceManager
from mobe.core.runtime.agent.desired_state import ServiceGrantOrigin
from tests.daemon.service_connect.support import ManualScheduler
from tests.daemon.service_grants.consumer.support import ORG, OTHER_PORT
from tests.daemon.service_grants.gateway_kind.test_recipient_gateway import (
    alice,
    consumer,
    gateway_grant,
)


class Management:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def request(self, path: str, body: dict | None = None) -> dict:
        if path == "provider/save":
            row = {"id": body["id"], "name": body["name"], "preset": "", "chat": body["chat"], "keyList": []}
            self.rows = [r for r in self.rows if r["id"] != body["id"]] + [row]
        elif path == "provider/delete":
            self.rows = [r for r in self.rows if r["id"] != body["id"]]
        return {"providers": deepcopy(self.rows)}


def test_no_view_before_the_first_complete_refresh(world: dict[str, Any]) -> None:
    gateway_grant(world)
    source = consumer(world)
    assert source.gateway_view() is None
    source.refresh()
    assert source.gateway_view() is not None


def test_a_home_that_cannot_prove_who_it_is_has_no_view(world: dict[str, Any]) -> None:
    source = GrantConsumer(
        orgfs=world["runtime"].facade, home=world["bob_home"], state_dir=world["bob_state"],
        owner="bob", device_id=None,
    )
    source.refresh()
    assert source.gateway_view() is None


def test_the_view_lists_only_gateway_grants(world: dict[str, Any]) -> None:
    origin = gateway_grant(world)
    alice(world).grant(org=ORG, port=OTHER_PORT, device="bob/device-b", name="api")
    source = consumer(world)
    source.refresh()
    view = source.gateway_view()
    assert view.origins == frozenset({origin})
    assert not view.held(origin)


def test_a_revoked_grant_leaves_the_view_and_is_not_held(world: dict[str, Any]) -> None:
    origin = gateway_grant(world)
    source = consumer(world)
    source.refresh()
    alice(world).revoke(org=ORG, grant_id=origin.grant_id)
    source.refresh()
    view = source.gateway_view()
    assert view.origins == frozenset()
    assert not view.held(origin)


def test_an_expired_grant_leaves_the_view_on_time(world: dict[str, Any]) -> None:
    origin = gateway_grant(world, expires_at_ms=world["clock"].value + 60_000)
    source = consumer(world)
    source.refresh()
    assert source.gateway_view().origins == frozenset({origin})
    world["clock"].value += 60_000
    source.refresh()
    assert source.gateway_view().origins == frozenset()
    assert not source.gateway_view().held(origin)


def test_after_a_restart_an_unreadable_org_holds_its_grants(world: dict[str, Any]) -> None:
    origin = gateway_grant(world)
    facade = world["runtime"].facade
    original = facade.listdir

    def unreadable(*args: Any, **kwargs: Any) -> Any:
        raise OrgFsError("io-error")

    object.__setattr__(facade, "listdir", unreadable)
    try:
        source = consumer(world)
        source.refresh()
    finally:
        object.__setattr__(facade, "listdir", original)
    view = source.gateway_view()
    assert view.origins == frozenset()
    assert view.held(origin)
    assert not view.held(ServiceGrantOrigin("other-org", "alice", origin.grant_id))


def test_held_covers_pending_grants_and_unknown_grantors() -> None:
    pending = ServiceGrantOrigin("org", "carol", "g1")
    view = GatewayView(frozenset(), frozenset({pending}), frozenset({("org", "dave")}), frozenset({"lost"}))
    assert view.held(pending)
    assert view.held(ServiceGrantOrigin("org", "dave", "g2"))
    assert view.held(ServiceGrantOrigin("lost", "erin", "g3"))
    assert not view.held(ServiceGrantOrigin("org", "carol", "g4"))
    assert not view.held(ServiceGrantOrigin("org", "erin", "g1"))


def test_connect_creates_the_provider_and_revoke_withdraws_it(world: dict[str, Any], tmp_path: Path) -> None:
    origin = gateway_grant(world)
    source = consumer(world)
    source.refresh()
    management = Management()
    events: list[tuple[Any, ...]] = []
    ledger = tmp_path / "gateway-ledger.json"
    gateways = MagpieGrantGateways(management, ledger, policy=MagpieMutationPolicy(ledger))
    scheduler = ManualScheduler()
    service = ServiceManager(
        orgfs=world["runtime"].facade, state=world["state"], persistence_late_result=None,
        controller_factory=lambda: world["controller"], access_path=world["access"], scheduler=scheduler,
        actor_host=world["actor_host"], derived_source=source,
        after_reconcile=GatewayPass(source, gateways, lambda *args, **fields: events.append((*args, fields))),
    desired_state_io_factory=DesiredStateIoPort)
    world["managers"].append(service)

    scheduler.callback()
    assert management.rows == []

    port = service.handle("service.connect", {"name": "models"})["service"]["localPort"]
    scheduler.callback()
    assert [(row["id"], row["chat"]) for row in management.rows] == [
        (provider_id(origin), f"http://127.0.0.1:{port}/v1"),
    ]
    scheduler.callback()

    alice(world).revoke(org=ORG, grant_id=origin.grant_id)
    scheduler.callback()
    assert management.rows == []

    states = [(fields["grantId"], fields["state"]) for *_, fields in events]
    assert states == [(origin.grant_id, "pending"), (origin.grant_id, "ready"), (origin.grant_id, "removed")]
    assert {tuple(args) for *args, _ in events} == {("info", "service", "service.grant.gateway.state")}


def test_the_daemon_runs_a_gateway_pass_after_each_scheduled_reconcile(
    startup_world: Any, monkeypatch: Any,
) -> None:
    calls: list[tuple[Any, ...]] = []

    class Recorder:
        def __init__(self, state_dir: Path) -> None:
            calls.append(("built", state_dir))

        def reconcile(self, wanted: dict, held: Any, *, diagnostics: dict) -> dict:
            calls.append(("reconcile", wanted, held.__self__))
            return {}

    monkeypatch.setattr(services, "build_grant_gateways", Recorder)
    app = startup_world.new_app()
    app._start_service_connect(force=True)
    assert calls == [("built", app.state_dir)]

    startup_world.schedulers[-1].callback()

    [_built, (kind, wanted, view)] = calls
    assert (kind, wanted, view.origins) == ("reconcile", {}, frozenset())
    assert app._service_manager._derived.gateway_view() == view
    assert not (app.state_dir / "service-grants" / "gateway-ledger.json").exists()


def test_no_pass_before_the_consumer_has_a_view() -> None:
    class Unsettled:
        def gateway_view(self) -> None:
            return None

    class Refuse:
        def reconcile(self, wanted: dict, held: Any, *, diagnostics: dict) -> dict:
            raise AssertionError("reconciled without a view")

    GatewayPass(Unsettled(), Refuse(), lambda *args, **fields: None)(lambda origin: "pending")


def test_a_state_that_needs_attention_is_a_warning() -> None:
    view = GatewayView(frozenset(), frozenset(), frozenset(), frozenset())
    events: list[tuple[Any, ...]] = []
    states = iter([{("o", "g", "i"): "conflict"}, {("o", "g", "i"): "held"}])

    class Source:
        def gateway_view(self) -> GatewayView:
            return view

    class Gateways:
        def reconcile(self, wanted: dict, held: Any, *, diagnostics: dict) -> dict:
            return next(states)

    run = GatewayPass(Source(), Gateways(), lambda *args, **fields: events.append((*args, fields)))
    run(lambda origin: "pending")
    run(lambda origin: "pending")
    assert [(args[0], fields["state"]) for *args, fields in events] == [("warn", "conflict"), ("info", "held")]


def test_the_daemon_ledger_lives_with_the_grant_state(tmp_path: Path) -> None:
    ledger = tmp_path / "service-grants" / "gateway-ledger.json"
    ledger.parent.mkdir(mode=0o700)
    ledger.write_text('{"version": 1, "owned": [["org", "alice", "g1"]]}')
    ledger.chmod(0o600)
    held = build_grant_gateways(tmp_path).reconcile({}, lambda origin: True)
    assert held == {("org", "alice", "g1"): "held"}
