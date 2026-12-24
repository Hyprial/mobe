# Decision record (file header; no inline comments by repository rule):
# - Covers the real _pac_bound_caller fence, handler-owned validation order,
#   and the exact error.code/error.data differences between authority, direct,
#   and remote paths (local paths preserve PacError.data for PAC_FLAG_NOT_OWNER
#   and PAC_EXPANSION_INVALID; remote forwarding drops error.data; session
#   fence attaches {"cause": ...} on CALLER_NOT_AUTHORIZED while missing keys
#   leave data=None).
# - Producer-control tests use app.handle and pass pre-impl; declaration and
#   METHOD_REGISTRY.invoke tests fail RED strictly for missing registrations.
"""B5b PAC write errors, caller/session fences, validation order, and folding."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.domain.pac.graphs.authority.commands import (
    PacGraphOverloaded,
    PacGraphTimeout,
)
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.error.pac import (
    PAC_EXPANSION_INVALID,
    PAC_FLAG_ALREADY_SET,
    PAC_FLAG_NOT_OWNER,
    PAC_FLAG_NOT_SET,
    PAC_GRAPH_CLOSED,
    PAC_GRAPH_NOT_ACTIVE,
    PAC_GRAPH_NOT_FOUND,
    PAC_GRAPH_NOT_OWNER,
    PAC_NODE_NOT_FOUND,
    PacError,
)
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, gateway_options
from tests.support.runtime._owned_applications import (
    owned_applications as owned_applications,
)

from .support import (
    EXPECTED_ERRORS,
    OWNER,
    PAC_CONTROL_METHODS,
    ProxyApp,
    open_pac_world,
    open_remote_pac_pair,
    params_for,
)

ERROR_PAYLOADS: dict[str, dict[str, Any]] = {
    ipc_errors.CALLER_NOT_AUTHORIZED: {"cause": ipc_errors.STALE_SESSION},
    PAC_FLAG_NOT_OWNER: {
        "nodeId": "downstream",
        "owner": "agent:acme:pac-node:other-bot",
        "actor": "agent:acme:pac-node:kanban",
    },
    PAC_EXPANSION_INVALID: {
        "field": "expansion",
        "reason": "required",
    },
    "PAC_GRAPH_PENDING": {"correlationId": "pac-set-1"},
}


def _proxy_error(
    method: str, code: str, data: dict[str, Any] | None = None
) -> DaemonRequestError:
    app = ProxyApp(error=DaemonRequestError(code, "pac producer refusal", data))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    return caught.value


def _patch_short_wire_timeout(pair, monkeypatch: pytest.MonkeyPatch) -> None:
    wire = pair.executor._remote_workflow.wire
    original_call = wire.call

    def fast_call(target, method, data, *, timeout=0.05):
        return original_call(target, method, data, timeout=min(timeout, 0.05))

    monkeypatch.setattr(wire, "call", fast_call)


@pytest.mark.parametrize("method", PAC_CONTROL_METHODS)
def test_known_pac_errors_are_declared_for_each_method(method: str) -> None:
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    declared = {error.code for error in binding.spec.errors}
    assert EXPECTED_ERRORS[method] <= declared
    if method == "pac.flag.set":
        assert PAC_FLAG_NOT_SET not in declared
    if method == "pac.flag.reset":
        assert PAC_FLAG_ALREADY_SET not in declared
        assert PAC_EXPANSION_INVALID not in declared
    if method in ("pac.graph.activate", "pac.graph.close"):
        assert PAC_FLAG_NOT_OWNER not in declared
        assert PAC_NODE_NOT_FOUND not in declared
    if method == "pac.actor.stop":
        assert PAC_FLAG_NOT_OWNER not in declared


@pytest.mark.parametrize("method", PAC_CONTROL_METHODS)
def test_declared_pac_error_stubs_preserve_code_and_data(method: str) -> None:
    for code in sorted(EXPECTED_ERRORS[method]):
        caught = _proxy_error(method, code, None)
        assert (caught.code, caught.data) == (code, None)
        assert str(caught) == "pac producer refusal"
        if code in ERROR_PAYLOADS:
            with_data = _proxy_error(method, code, ERROR_PAYLOADS[code])
            assert (with_data.code, with_data.data) == (code, ERROR_PAYLOADS[code])


@pytest.mark.parametrize("method", PAC_CONTROL_METHODS)
@pytest.mark.parametrize(
    "cause",
    [
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.STALE_SESSION,
        ipc_errors.SESSION_SUPERSEDED,
    ],
)
def test_caller_not_authorized_cause_variants_survive(
    method: str, cause: str
) -> None:
    caught = _proxy_error(method, ipc_errors.CALLER_NOT_AUTHORIZED, {"cause": cause})
    assert caught.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert caught.data == {"cause": cause}


@pytest.mark.parametrize(
    ("method", "code", "data"),
    [
        ("pac.flag.set", "UNDECLARED_PAC_ERROR", None),
        (
            "pac.flag.set",
            ipc_errors.CALLER_NOT_AUTHORIZED,
            {"cause": "secret-marker", "extra": True},
        ),
        (
            "pac.flag.set",
            PAC_FLAG_NOT_OWNER,
            {"nodeId": "secret-marker"},
        ),
        (
            "pac.flag.reset",
            PAC_FLAG_NOT_OWNER,
            {
                "nodeId": "own",
                "owner": "a",
                "actor": "b",
                "extra": "secret-marker",
            },
        ),
        (
            "pac.flag.set",
            PAC_EXPANSION_INVALID,
            {"field": "secret-marker"},
        ),
        (
            "pac.graph.activate",
            PAC_GRAPH_NOT_OWNER,
            {"secret": "secret-marker"},
        ),
        (
            "pac.graph.close",
            PAC_GRAPH_NOT_FOUND,
            {"secret": "secret-marker"},
        ),
        (
            "pac.actor.stop",
            PAC_NODE_NOT_FOUND,
            {"secret": "secret-marker"},
        ),
        (
            "pac.graph.activate",
            "PAC_GRAPH_PENDING",
            {"correlationId": "secret-marker", "extra": True},
        ),
    ],
)
def test_malformed_or_undeclared_error_data_folds_without_marker_leak(
    method: str, code: str, data: dict[str, Any] | None
) -> None:
    caught = _proxy_error(method, code, data)
    assert caught.code == ipc_errors.DAEMON_ERROR
    assert "secret-marker" not in str(caught)


def test_producer_control_caller_and_session_fence_order_and_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode="direct") as world:
        for method in PAC_CONTROL_METHODS:
            for missing_params in (
                {},
                {"actor": f"user:{OWNER}"},
                {"actor": world.owner_claims["actor"]},
                {"sessionRef": world.owner_claims["sessionRef"]},
            ):
                with pytest.raises(DaemonRequestError) as denied:
                    world.app.handle(method, missing_params)
                assert denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
                assert denied.value.data is None

        for bad_actor in ("", 123, f"user:{OWNER}"):
            with pytest.raises(DaemonRequestError) as invalid_actor:
                world.app.handle(
                    "pac.flag.set",
                    {"actor": bad_actor, "sessionRef": "session-kanban"},
                )
            assert invalid_actor.value.code == ipc_errors.INVALID_ARGUMENT
            assert invalid_actor.value.data is None

        with pytest.raises(DaemonRequestError) as bad_ref:
            world.app.handle(
                "pac.flag.set",
                {"actor": world.owner_claims["actor"], "sessionRef": ""},
            )
        assert bad_ref.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
        assert bad_ref.value.data == {"cause": ipc_errors.INVALID_ARGUMENT}

        with pytest.raises(DaemonRequestError) as stale_ref:
            world.app.handle(
                "pac.flag.set",
                {"actor": world.owner_claims["actor"], "sessionRef": "unknown-ref"},
            )
        assert stale_ref.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
        assert stale_ref.value.data == {"cause": ipc_errors.STALE_SESSION}

        agent = world.app.agents.get(world.owner_actor)
        assert agent is not None
        world.app.agents.retire_session_refs(
            world.owner_actor,
            agent.entity_token,
            ("retired-ref",),
            reason="member-relaunched",
            destroy_attempt="test-retire-1",
        )
        with pytest.raises(DaemonRequestError) as superseded:
            world.app.handle(
                "pac.flag.set",
                {"actor": world.owner_claims["actor"], "sessionRef": "retired-ref"},
            )
        assert superseded.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
        assert superseded.value.data == {"cause": ipc_errors.SESSION_SUPERSEDED}


@pytest.mark.parametrize("mode", ["direct", "authority"])
def test_producer_control_direct_and_authority_error_codes_and_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode=mode) as world:
        with pytest.raises(DaemonRequestError) as not_owner:
            world.app.handle(
                "pac.flag.set",
                {
                    **world.owner_claims,
                    "graphId": world.active_graph_id,
                    "nodeId": "downstream",
                },
            )
        assert not_owner.value.code == PAC_FLAG_NOT_OWNER
        assert not_owner.value.data == {
            "nodeId": "downstream",
            "owner": world.sibling_actor,
            "actor": world.owner_actor,
        }

        with pytest.raises(DaemonRequestError) as actor_flag:
            world.app.handle(
                "pac.flag.set",
                {
                    **world.owner_claims,
                    "graphId": world.active_graph_id,
                    "nodeId": "worker",
                },
            )
        assert actor_flag.value.code == PAC_FLAG_NOT_OWNER
        assert actor_flag.value.data == {
            "nodeId": "worker",
            "owner": world.owner_actor,
            "actor": world.owner_actor,
        }

        with pytest.raises(DaemonRequestError) as inactive:
            world.app.handle(
                "pac.flag.set",
                {
                    **world.owner_claims,
                    "graphId": world.inactive_graph_id,
                    "nodeId": "own",
                },
            )
        assert (inactive.value.code, inactive.value.data) == (
            PAC_GRAPH_NOT_ACTIVE,
            None,
        )

        with pytest.raises(DaemonRequestError) as not_set:
            world.app.handle(
                "pac.flag.reset",
                {
                    **world.owner_claims,
                    "graphId": world.active_graph_id,
                    "nodeId": "solo",
                },
            )
        assert (not_set.value.code, not_set.value.data) == (PAC_FLAG_NOT_SET, None)

        world.app.handle(
            "pac.flag.set",
            {
                **world.owner_claims,
                "graphId": world.active_graph_id,
                "nodeId": "solo",
            },
        )
        with pytest.raises(DaemonRequestError) as already_set:
            world.app.handle(
                "pac.flag.set",
                {
                    **world.owner_claims,
                    "graphId": world.active_graph_id,
                    "nodeId": "solo",
                },
            )
        assert (already_set.value.code, already_set.value.data) == (
            PAC_FLAG_ALREADY_SET,
            None,
        )

        with pytest.raises(DaemonRequestError) as non_owner_activate:
            world.app.handle(
                "pac.graph.activate",
                {**world.sibling_claims, "graphId": world.inactive_graph_id},
            )
        assert (non_owner_activate.value.code, non_owner_activate.value.data) == (
            PAC_GRAPH_NOT_OWNER,
            None,
        )

        with pytest.raises(DaemonRequestError) as non_owner_close:
            world.app.handle(
                "pac.graph.close",
                {**world.sibling_claims, "graphId": world.active_graph_id},
            )
        assert (non_owner_close.value.code, non_owner_close.value.data) == (
            PAC_GRAPH_NOT_OWNER,
            None,
        )

        with pytest.raises(DaemonRequestError) as non_owner_stop:
            world.app.handle(
                "pac.actor.stop",
                {
                    **world.sibling_claims,
                    "graphId": world.active_graph_id,
                    "actorName": world.actor_name,
                },
            )
        assert (non_owner_stop.value.code, non_owner_stop.value.data) == (
            PAC_GRAPH_NOT_OWNER,
            None,
        )

        with pytest.raises(DaemonRequestError) as missing_actor:
            world.app.handle(
                "pac.actor.stop",
                {
                    **world.owner_claims,
                    "graphId": world.active_graph_id,
                    "actorName": "no-such-worker",
                },
            )
        assert (missing_actor.value.code, missing_actor.value.data) == (
            PAC_NODE_NOT_FOUND,
            None,
        )

        with pytest.raises(DaemonRequestError) as missing_actor_param:
            world.app.handle(
                "pac.actor.stop",
                {**world.owner_claims, "graphId": world.active_graph_id},
            )
        assert (missing_actor_param.value.code, missing_actor_param.value.data) == (
            ipc_errors.INVALID_ARGUMENT,
            None,
        )

        world.app.handle(
            "pac.graph.close",
            {**world.owner_claims, "graphId": world.inactive_graph_id},
        )
        with pytest.raises(DaemonRequestError) as closed_activate:
            world.app.handle(
                "pac.graph.activate",
                {**world.owner_claims, "graphId": world.inactive_graph_id},
            )
        assert (closed_activate.value.code, closed_activate.value.data) == (
            PAC_GRAPH_CLOSED,
            None,
        )


def test_producer_control_authority_overload_timeout_and_missing_authority_with_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode="authority") as world:
        for failure, expected in (
            (PacGraphOverloaded("mailbox full"), ("PAC_GRAPH_OVERLOADED", None)),
            (
                PacGraphTimeout("pac-set-1"),
                ("PAC_GRAPH_PENDING", {"correlationId": "pac-set-1"}),
            ),
        ):
            monkeypatch.setattr(
                world.app._pac_graph_authority,
                "set_flag",
                lambda *_a, _f=failure, **_kw: (_ for _ in ()).throw(_f),
            )
            with pytest.raises(DaemonRequestError) as caught:
                world.app.handle(
                    "pac.flag.set",
                    {
                        **world.owner_claims,
                        "graphId": world.active_graph_id,
                        "nodeId": "own",
                    },
                )
            assert (caught.value.code, caught.value.data) == expected

    with open_pac_world(tmp_path / "transport", monkeypatch, mode="direct") as world:
        world.app._transport = object()
        try:
            with pytest.raises(DaemonRequestError) as unavailable:
                world.app.handle(
                    "pac.graph.activate",
                    {**world.owner_claims, "graphId": world.inactive_graph_id},
                )
            assert (unavailable.value.code, unavailable.value.data) == (
                ipc_errors.WORKFLOW_UNAVAILABLE,
                None,
            )
            assert str(unavailable.value) == "PAC graph authority is not running"
        finally:
            world.app._transport = None


def test_producer_control_remote_validation_conflict_unavailable_and_data_drop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_remote_pac_pair(tmp_path / "errors", monkeypatch) as pair:
        with pytest.raises(DaemonRequestError) as missing_request:
            pair.executor.handle(
                "pac.flag.set",
                {
                    **pair.executor_claims,
                    "graphId": pair.graph_id,
                    "nodeId": "work",
                    "reasonRef": "remote:missing-req",
                },
            )
        assert (missing_request.value.code, missing_request.value.data) == (
            ipc_errors.INVALID_ARGUMENT,
            None,
        )

        with pytest.raises(DaemonRequestError) as missing_reason:
            pair.executor.handle(
                "pac.flag.set",
                {
                    **pair.executor_claims,
                    "graphId": pair.graph_id,
                    "nodeId": "work",
                    "expectedRequest": pair.grant["requestId"],
                },
            )
        assert (missing_reason.value.code, missing_reason.value.data) == (
            ipc_errors.INVALID_ARGUMENT,
            None,
        )

        pair.executor.handle(
            "pac.flag.set",
            {
                **pair.executor_claims,
                "graphId": pair.graph_id,
                "nodeId": "work",
                "expectedRequest": pair.grant["requestId"],
                "reasonRef": "remote:first",
            },
        )
        with pytest.raises(DaemonRequestError) as conflict:
            pair.executor.handle(
                "pac.flag.set",
                {
                    **pair.executor_claims,
                    "graphId": pair.graph_id,
                    "nodeId": "work",
                    "expectedRequest": pair.grant["requestId"],
                    "reasonRef": "remote:different",
                },
            )
        assert (conflict.value.code, conflict.value.data) == (
            "WORKFLOW_OUTCOME_CONFLICT",
            None,
        )

        _patch_short_wire_timeout(pair, monkeypatch)
        pair.mesh.drop = True
        with pytest.raises(DaemonRequestError) as remote_down:
            pair.executor.handle(
                "pac.flag.reset",
                {
                    **pair.executor_claims,
                    "graphId": pair.graph_id,
                    "nodeId": "work",
                    "reasonRef": "remote:rework",
                },
            )
        assert (remote_down.value.code, remote_down.value.data) == (
            "WORKFLOW_REMOTE_UNAVAILABLE",
            None,
        )

    with open_remote_pac_pair(tmp_path / "drop-data", monkeypatch) as pair:
        monkeypatch.setattr(
            pair.executor._remote_workflow,
            "forward",
            lambda *_a, **_kw: (_ for _ in ()).throw(
                PacError(
                    PAC_EXPANSION_INVALID,
                    "remote expansion invalid",
                    {"field": "expansion", "reason": "unsupported-peer"},
                )
            ),
        )
        with pytest.raises(DaemonRequestError) as stripped:
            pair.executor.handle(
                "pac.flag.set",
                {
                    **pair.executor_claims,
                    "graphId": pair.graph_id,
                    "nodeId": "work",
                    "expectedRequest": pair.grant["requestId"],
                    "reasonRef": "remote:expansion",
                },
            )
        assert stripped.value.code == PAC_EXPANSION_INVALID
        assert stripped.value.data is None


class _BootstrapApp(_OnboardingAssemblyMixin):
    pass


def test_producer_control_restore_gate_unknown_pac_and_bootstrap_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode="direct") as world:
        world.app._restore_done.clear()
        try:
            for method in PAC_CONTROL_METHODS:
                with pytest.raises(DaemonRequestError) as restoring:
                    world.app.handle(method, {})
                assert restoring.value.code == ipc_errors.DAEMON_RESTORING
        finally:
            world.app._restore_done.set()

        with pytest.raises(DaemonRequestError) as unknown:
            world.app.handle("pac.bogus", {})
        assert (unknown.value.code, str(unknown.value), unknown.value.data) == (
            ipc_errors.METHOD_NOT_FOUND,
            "unknown daemon method pac.bogus",
            None,
        )

    home = OwnerlessHome()
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("MOBE_HOME", str(home.home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home.state))
    admitted = BootstrapDispatcher.admit(
        app=_BootstrapApp(),
        home=home.home,
        state_dir=home.state,
        socket_path=home.socket,
        policy=WIRE_POLICY,
        gateway_options=gateway_options(),
    )
    try:
        for method in PAC_CONTROL_METHODS:
            with pytest.raises(DaemonRequestError) as bootstrap_refused:
                admitted.call(method, {})
            assert bootstrap_refused.value.code == ACCOUNT_REQUIRED
            assert bootstrap_refused.value.data == {
                "reason": ACCOUNT_REQUIRED,
                "phase": "bootstrap",
                "method": method,
            }
        with pytest.raises(DaemonRequestError) as unknown_bootstrap:
            admitted.call("pac.bogus", {})
        assert unknown_bootstrap.value.code == ipc_errors.METHOD_NOT_FOUND
        assert unknown_bootstrap.value.data is None
    finally:
        admitted.close()
        home.cleanup()


@pytest.mark.parametrize("method", PAC_CONTROL_METHODS)
def test_registered_caller_fence_precedes_missing_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode="direct") as world:
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(world.app, method, {})
        assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
        assert caught.value.data is None


def test_registered_session_fence_causes_survive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode="direct") as world:
        agent = world.app.agents.get(world.owner_actor)
        assert agent is not None
        world.app.agents.retire_session_refs(
            world.owner_actor,
            agent.entity_token,
            ("retired-ref",),
            reason="member-relaunched",
            destroy_attempt="test-retire-1",
        )
        for session_ref, expected_cause in (
            ("", ipc_errors.INVALID_ARGUMENT),
            ("unknown-ref", ipc_errors.STALE_SESSION),
            ("retired-ref", ipc_errors.SESSION_SUPERSEDED),
        ):
            with pytest.raises(DaemonRequestError) as caught:
                METHOD_REGISTRY.invoke(
                    world.app,
                    "pac.flag.set",
                    {
                        "actor": world.owner_claims["actor"],
                        "sessionRef": session_ref,
                        "graphId": world.active_graph_id,
                        "nodeId": "own",
                    },
                )
            assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
            assert caught.value.data == {"cause": expected_cause}


@pytest.mark.parametrize("mode", ["direct", "authority"])
def test_registered_real_producer_errors_preserve_code_and_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with open_pac_world(tmp_path, monkeypatch, mode=mode) as world:
        with pytest.raises(DaemonRequestError) as not_owner:
            METHOD_REGISTRY.invoke(
                world.app,
                "pac.flag.set",
                {
                    **world.owner_claims,
                    "graphId": world.active_graph_id,
                    "nodeId": "downstream",
                },
            )
        assert not_owner.value.code == PAC_FLAG_NOT_OWNER
        assert not_owner.value.data == {
            "nodeId": "downstream",
            "owner": world.sibling_actor,
            "actor": world.owner_actor,
        }

        with pytest.raises(DaemonRequestError) as non_owner_close:
            METHOD_REGISTRY.invoke(
                world.app,
                "pac.graph.close",
                {**world.sibling_claims, "graphId": world.active_graph_id},
            )
        assert (non_owner_close.value.code, non_owner_close.value.data) == (
            PAC_GRAPH_NOT_OWNER,
            None,
        )

        with pytest.raises(DaemonRequestError) as missing_actor:
            METHOD_REGISTRY.invoke(
                world.app,
                "pac.actor.stop",
                {
                    **world.owner_claims,
                    "graphId": world.active_graph_id,
                    "actorName": "no-such-worker",
                },
            )
        assert (missing_actor.value.code, missing_actor.value.data) == (
            PAC_NODE_NOT_FOUND,
            None,
        )

        if mode == "authority":
            monkeypatch.setattr(
                world.app._pac_graph_authority,
                "activate_graph",
                lambda *_a, **_kw: (_ for _ in ()).throw(PacGraphTimeout("pac-act-1")),
            )
            with pytest.raises(DaemonRequestError) as pending:
                METHOD_REGISTRY.invoke(
                    world.app,
                    "pac.graph.activate",
                    {**world.owner_claims, "graphId": world.inactive_graph_id},
                )
            assert (pending.value.code, pending.value.data) == (
                "PAC_GRAPH_PENDING",
                {"correlationId": "pac-act-1"},
            )


def test_registered_remote_errors_survive_without_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_remote_pac_pair(tmp_path, monkeypatch) as pair:
        with pytest.raises(DaemonRequestError) as missing_request:
            METHOD_REGISTRY.invoke(
                pair.executor,
                "pac.flag.set",
                {
                    **pair.executor_claims,
                    "graphId": pair.graph_id,
                    "nodeId": "work",
                    "reasonRef": "remote:missing-req",
                },
            )
        assert (missing_request.value.code, missing_request.value.data) == (
            ipc_errors.INVALID_ARGUMENT,
            None,
        )

        _patch_short_wire_timeout(pair, monkeypatch)
        pair.mesh.drop = True
        with pytest.raises(DaemonRequestError) as remote_down:
            METHOD_REGISTRY.invoke(
                pair.executor,
                "pac.flag.reset",
                {
                    **pair.executor_claims,
                    "graphId": pair.graph_id,
                    "nodeId": "work",
                    "reasonRef": "remote:rework",
                },
            )
        assert (remote_down.value.code, remote_down.value.data) == (
            "WORKFLOW_REMOTE_UNAVAILABLE",
            None,
        )
