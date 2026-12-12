# Decision record (file header; no inline comments by repository rule):
# - Preexisting producer-control tests invoke DaemonApplication.handle (serving
#   dispatch -> _ipc_pac_write) and pass before implementation to confirm every
#   fixture and real producer shape works without setup errors.
# - Registered invocation tests run the same real direct, PacGraphAuthority, and
#   RemoteWorkflow producers through METHOD_REGISTRY.invoke so they fail RED
#   before B5b registration solely for missing registrations and pass once B5b
#   registers schemas accepting every real receipt shape.
"""Real direct, authority, and remote _ipc_pac_write results for B5b."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.support.runtime._owned_applications import (
    owned_applications as owned_applications,
)

from .support import (
    make_delivery_io,
    open_pac_world,
    open_remote_pac_pair,
)


def _patch_short_wire_timeout(pair, monkeypatch: pytest.MonkeyPatch) -> None:
    wire = pair.executor._remote_workflow.wire
    original_call = wire.call

    def fast_call(target, method, data, *, timeout=0.05):
        return original_call(target, method, data, timeout=min(timeout, 0.05))

    monkeypatch.setattr(wire, "call", fast_call)


def test_producer_control_flag_direct_vs_authority_result_shapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_pac_world(tmp_path / "direct-err", monkeypatch, mode="direct") as world:
        set_err = world.app.handle(
            "pac.flag.set",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "own",
                "reasonRef": "evidence:direct",
            },
        )
        assert set_err["ok"] is True
        assert set_err["event"]["action"] == "set"
        assert set_err["event"]["actor"] == world.owner_actor
        assert len(set_err["notifications"]) == 1
        assert set_err["notifications"][0]["edge"] == "own -> downstream"
        assert set_err["delivered"] == 0
        assert set_err["undelivered"] == 1
        assert "deliveryError" in set_err
        assert "deliveryPending" not in set_err

        reset_err = world.app.handle(
            "pac.flag.reset",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "own",
                "reasonRef": "rework:direct",
            },
        )
        assert reset_err["ok"] is True
        assert reset_err["event"]["action"] == "reset"
        assert len(reset_err["notifications"]) == 1
        assert reset_err["notifications"][0]["kind"] == "withdraw"
        assert reset_err["delivered"] == 0
        assert reset_err["undelivered"] == 1
        assert "deliveryError" in reset_err
        assert "deliveryPending" not in reset_err

        set_solo_direct = world.app.handle(
            "pac.flag.set",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "solo",
            },
        )
        assert set_solo_direct["ok"] is True
        assert set_solo_direct["notifications"] == []
        assert set_solo_direct["delivered"] == 0
        assert set_solo_direct["undelivered"] == 0
        assert "deliveryError" not in set_solo_direct
        assert "deliveryPending" not in set_solo_direct

    with open_pac_world(
        tmp_path / "direct-ok",
        monkeypatch,
        mode="direct",
        notification_io=make_delivery_io(),
    ) as world:
        set_ok = world.app.handle(
            "pac.flag.set",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "own",
            },
        )
        assert set_ok["ok"] is True
        assert set_ok["delivered"] == 1
        assert set_ok["undelivered"] == 0
        assert "deliveryError" not in set_ok
        assert "deliveryPending" not in set_ok

        reset_ok = world.app.handle(
            "pac.flag.reset",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "own",
            },
        )
        assert reset_ok["ok"] is True
        assert reset_ok["event"]["action"] == "reset"
        assert reset_ok["delivered"] == 1
        assert reset_ok["undelivered"] == 0
        assert len(reset_ok["notifications"]) == 1
        assert reset_ok["notifications"][0]["kind"] == "withdraw"
        assert "deliveryError" not in reset_ok
        assert "deliveryPending" not in reset_ok

    with open_pac_world(tmp_path / "authority", monkeypatch, mode="authority") as world:
        set_planned = world.app.handle(
            "pac.flag.set",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "own",
            },
        )
        assert set_planned["ok"] is True
        assert set_planned["delivered"] == 0
        assert set_planned["undelivered"] == 1
        assert set_planned["deliveryPending"] is True
        assert "deliveryError" not in set_planned

        set_solo = world.app.handle(
            "pac.flag.set",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "solo",
            },
        )
        assert set_solo["ok"] is True
        assert set_solo["notifications"] == []
        assert set_solo["delivered"] == 0
        assert set_solo["undelivered"] == 0
        assert set_solo["deliveryPending"] is False
        assert "deliveryError" not in set_solo

        reset_solo = world.app.handle(
            "pac.flag.reset",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "solo",
            },
        )
        assert reset_solo["ok"] is True
        assert reset_solo["event"]["action"] == "reset"
        assert reset_solo["deliveryPending"] is False
        assert "deliveryError" not in reset_solo


@pytest.mark.parametrize("mode", ["direct", "authority"])
def test_producer_control_graph_activate_close_and_actor_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode=mode) as world:
        activated = world.app.handle(
            "pac.graph.activate",
            {**world.owner_claims, "graphId": world.inactive_graph_id},
        )
        assert activated["ok"] is True
        assert activated["graphId"] == world.inactive_graph_id
        assert activated["createdBy"] == world.owner_actor
        assert activated["active"]["by"] == world.owner_actor
        assert activated["closed"] is None
        assert len(activated["nodes"]) == 4
        assert activated["edges"] == [
            {"from": "own", "to": "downstream", "kind": "forward"}
        ]

        repeated = world.app.handle(
            "pac.graph.activate",
            {**world.owner_claims, "graphId": world.inactive_graph_id},
        )
        assert repeated["active"] == activated["active"]

        stopped = world.app.handle(
            "pac.actor.stop",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "actorName": world.actor_name,
            },
        )
        assert stopped == {
            "ok": True,
            "graphId": world.active_graph_id,
            "actorName": world.actor_name,
            "desired": "down",
        }
        activation = world.store._db.execute(
            "SELECT desired, op FROM actor_activations WHERE graph_id=? AND node_id='worker'",
            (world.active_graph_id,),
        ).fetchone()
        assert activation is not None
        assert (activation["desired"], activation["op"]) == ("down", "done")

        closed = world.app.handle(
            "pac.graph.close",
            {**world.owner_claims, "graphId": world.active_graph_id},
        )
        assert closed["ok"] is True
        assert closed["graphId"] == world.active_graph_id
        assert closed["operationKey"] == "op-active"
        assert closed["active"]["by"] == world.owner_actor
        assert closed["closed"]["by"] == world.owner_actor


def test_producer_control_remote_flag_set_and_reset_distinct_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_remote_pac_pair(tmp_path / "accepted", monkeypatch) as pair:
        set_result = pair.executor.handle(
            "pac.flag.set",
            {
                **pair.executor_claims,
                "graphId": pair.graph_id,
                "nodeId": "work",
                "expectedRequest": pair.grant["requestId"],
                "reasonRef": "remote:complete",
            },
        )
        assert set_result["ok"] is True
        assert set_result["returnState"] == "accepted"
        assert set_result["requestId"] == pair.grant["requestId"]
        assert set_result["eventId"] == set_result["event"]["eventId"]
        assert set_result["event"]["action"] == "set"
        assert set_result["event"]["actor"] == pair.executor_actor
        assert not (
            {"notifications", "delivered", "undelivered", "deliveryPending"}
            & set(set_result)
        )

        pair.origin._workflow_service._tick()

        reset_result = pair.executor.handle(
            "pac.flag.reset",
            {
                **pair.executor_claims,
                "graphId": pair.graph_id,
                "nodeId": "work",
                "reasonRef": "remote:rework",
            },
        )
        assert reset_result["ok"] is True
        assert reset_result["requestId"] == pair.grant["requestId"]
        assert reset_result["eventId"] == reset_result["event"]["eventId"]
        assert reset_result["event"]["action"] == "reset"
        assert reset_result["event"]["actor"] == pair.executor_actor
        assert "returnState" not in reset_result
        assert not (
            {"notifications", "delivered", "undelivered", "deliveryPending"}
            & set(reset_result)
        )

    with open_remote_pac_pair(tmp_path / "pending", monkeypatch) as pair:
        _patch_short_wire_timeout(pair, monkeypatch)
        pair.mesh.drop = True
        pending_result = pair.executor.handle(
            "pac.flag.set",
            {
                **pair.executor_claims,
                "graphId": pair.graph_id,
                "nodeId": "work",
                "expectedRequest": pair.grant["requestId"],
                "reasonRef": "remote:pending",
            },
        )
        assert pending_result == {
            "ok": True,
            "requestId": pair.grant["requestId"],
            "returnState": "pending",
        }


@pytest.mark.parametrize("mode", ["direct", "authority"])
def test_registered_flag_set_and_reset_direct_and_authority_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode=mode) as world:
        set_result = METHOD_REGISTRY.invoke(
            world.app,
            "pac.flag.set",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "own",
                "reasonRef": f"evidence:{mode}",
            },
        )
        assert set_result["ok"] is True
        assert set_result["event"]["action"] == "set"
        assert set_result["event"]["actor"] == world.owner_actor
        assert set_result["undelivered"] == 1
        if mode == "authority":
            assert set_result["deliveryPending"] is True
            assert "deliveryError" not in set_result
        else:
            assert "deliveryError" in set_result
            assert "deliveryPending" not in set_result

        reset_result = METHOD_REGISTRY.invoke(
            world.app,
            "pac.flag.reset",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "own",
                "reasonRef": f"rework:{mode}",
            },
        )
        assert reset_result["ok"] is True
        assert reset_result["event"]["action"] == "reset"
        assert ("deliveryPending" in reset_result) is (mode == "authority")


@pytest.mark.parametrize("mode", ["direct", "authority"])
def test_registered_graph_activate_close_and_actor_stop_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode=mode) as world:
        activated = METHOD_REGISTRY.invoke(
            world.app,
            "pac.graph.activate",
            {**world.owner_claims, "graphId": world.inactive_graph_id},
        )
        assert activated["ok"] is True
        assert activated["active"]["by"] == world.owner_actor
        assert activated["closed"] is None

        stopped = METHOD_REGISTRY.invoke(
            world.app,
            "pac.actor.stop",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "actorName": world.actor_name,
            },
        )
        assert stopped == {
            "ok": True,
            "graphId": world.active_graph_id,
            "actorName": world.actor_name,
            "desired": "down",
        }

        closed = METHOD_REGISTRY.invoke(
            world.app,
            "pac.graph.close",
            {**world.owner_claims, "graphId": world.active_graph_id},
        )
        assert closed["ok"] is True
        assert closed["closed"]["by"] == world.owner_actor


def test_registered_close_before_activation_accepts_null_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode="authority") as world:
        closed = METHOD_REGISTRY.invoke(
            world.app,
            "pac.graph.close",
            {**world.owner_claims, "graphId": world.inactive_graph_id},
        )
        assert closed["ok"] is True
        assert closed["active"] is None
        assert closed["closed"]["by"] == world.owner_actor


def test_registered_remote_flag_set_and_reset_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_remote_pac_pair(tmp_path / "accepted", monkeypatch) as pair:
        set_result = METHOD_REGISTRY.invoke(
            pair.executor,
            "pac.flag.set",
            {
                **pair.executor_claims,
                "graphId": pair.graph_id,
                "nodeId": "work",
                "expectedRequest": pair.grant["requestId"],
                "reasonRef": "remote:complete",
            },
        )
        assert set_result["ok"] is True
        assert set_result["returnState"] == "accepted"
        assert set_result["requestId"] == pair.grant["requestId"]

        pair.origin._workflow_service._tick()

        reset_result = METHOD_REGISTRY.invoke(
            pair.executor,
            "pac.flag.reset",
            {
                **pair.executor_claims,
                "graphId": pair.graph_id,
                "nodeId": "work",
                "reasonRef": "remote:rework",
            },
        )
        assert reset_result["ok"] is True
        assert reset_result["requestId"] == pair.grant["requestId"]
        assert reset_result["event"]["action"] == "reset"
        assert "returnState" not in reset_result

    with open_remote_pac_pair(tmp_path / "pending", monkeypatch) as pair:
        _patch_short_wire_timeout(pair, monkeypatch)
        pair.mesh.drop = True
        pending_result = METHOD_REGISTRY.invoke(
            pair.executor,
            "pac.flag.set",
            {
                **pair.executor_claims,
                "graphId": pair.graph_id,
                "nodeId": "work",
                "expectedRequest": pair.grant["requestId"],
                "reasonRef": "remote:pending",
            },
        )
        assert pending_result == {
            "ok": True,
            "requestId": pair.grant["requestId"],
            "returnState": "pending",
        }
