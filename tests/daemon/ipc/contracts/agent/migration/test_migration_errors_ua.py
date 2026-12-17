"""Producer errors, user-agent admission, and rebind authorization ordering."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.composition.events import DomainCommandError
from mobe.core.domain.cells.kinds.agent.actor._base import AgentMigrationBusy
from mobe.core.domain.cells.kinds.agent.config_rebind import ConfigRebindError
from mobe.core.domain.cells.kinds.agent.config_rebind import service as rebind_service
from mobe.core.domain.cells.kinds.agent.migration._base import AgentHomeMigrationError
from mobe.core.domain.cells.kinds.agent.migration.actor import (
    bind_config_quiescent,
    config_rebind_quiescence,
)
from mobe.core.domain.cells.kinds.agent.registry import (
    Agent,
    AgentError,
    AgentNotFoundError,
)
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME, admin
from mobe.core.edge.api.ipc.server import _IpcServerMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.agent.home.config import AgentConfig
from mobe.core.runtime.agent.home.provisioner import AgentHomeError
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    HOME_MIGRATION_METHODS,
    LegacyApp,
    MIGRATION_METHODS,
    UserAgentRegistry,
    dry_run_rebind_result,
    home_migration_error,
    params_for,
    rebind_error,
    reconstructed,
)

REBIND_ERRORS = frozenset(
    {
        ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE,
        ipc_errors.AGENT_CONFIG_REBIND_INVALID_MAPPING,
        ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
        ipc_errors.AGENT_CONFIG_REBIND_OWNERSHIP,
        ipc_errors.AGENT_CONFIG_REBIND_MODE,
        ipc_errors.AGENT_CONFIG_REBIND_SECRET_CONTENT,
        ipc_errors.AGENT_CONFIG_REBIND_IN_PROGRESS,
        ipc_errors.AGENT_CONFIG_REBIND_NO_BINDING,
        ipc_errors.AGENT_CONFIG_REBIND_SOURCE_DRIFT,
        ipc_errors.AGENT_CONFIG_REBIND_RECEIPT_INVALID,
        ipc_errors.AGENT_CONFIG_REBIND_TARGET_DRIFT,
        ipc_errors.AGENT_CONFIG_REBIND_NOT_QUIESCENT,
        ipc_errors.AGENT_CONFIG_REBIND_CLEANUP_FAILED,
        ipc_errors.AGENT_CONFIG_CAS_MISMATCH,
        ipc_errors.AGENT_INCARNATION_MISMATCH,
    }
)
COMMON_ERRORS = frozenset(
    {
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.USER_AGENT_IMMUTABLE,
        ipc_errors.AGENT_NOT_FOUND,
        AgentError.code,
        ipc_errors.AGENT_MIGRATION_BUSY,
    }
)


def _binding(name: str):
    binding = METHOD_REGISTRY.get(name)
    assert binding is not None, name
    return binding


def _targeted_params(method: str) -> dict[str, Any]:
    params = params_for(method)
    params["name" if method == "agent.config.rebind" else "agent"] = USER_AGENT_NAME
    return params


def _ua_app(**kwargs: Any) -> LegacyApp:
    return LegacyApp(agents=UserAgentRegistry(), **kwargs)


@pytest.mark.parametrize("method", MIGRATION_METHODS)
def test_invalid_argument_is_declared_and_preserved(method: str) -> None:
    error = DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "legacy invalid argument")
    app = LegacyApp(error=error)
    params = params_for(method)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params)
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(caught.value) == "legacy invalid argument"
    assert caught.value.data is None
    assert app.calls == [(method, params)]


@pytest.mark.parametrize("method", MIGRATION_METHODS)
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (AgentNotFoundError("missing"), ipc_errors.AGENT_NOT_FOUND),
        (AgentError("registry failure"), AgentError.code),
        (AgentHomeError("io", "worker", "read-receipt"), AgentError.code),
        (AgentMigrationBusy("migration lease is held"), ipc_errors.AGENT_MIGRATION_BUSY),
        (DomainCommandError(AgentError.code, "domain command failed"), AgentError.code),
    ],
)
def test_real_legacy_agent_exceptions_keep_their_code(
    method: str, error: BaseException, code: str
) -> None:
    app = LegacyApp(error=error)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == code
    assert caught.value.data is None


@pytest.mark.parametrize("method", HOME_MIGRATION_METHODS)
def test_reconstructed_home_migration_error_preserves_the_legacy_wire_payload(
    method: str,
) -> None:
    producer_error = home_migration_error()
    assert type(producer_error).__name__ == "AgentHomeMigrationError"
    app = LegacyApp(error=producer_error)
    with pytest.raises(AgentHomeMigrationError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value is producer_error
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(caught.value) == str(producer_error)
    assert caught.value.data == {
        "category": "unsafe-source",
        "phase": "preflight-source",
        "actor": "worker",
    }
    declared = next(
        error
        for error in _binding(method).spec.errors
        if error.code == ipc_errors.INVALID_ARGUMENT
    )
    assert declared.data_schema is not None
    assert Draft202012Validator(declared.data_schema).is_valid(caught.value.data)

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise caught.value

    server = SimpleNamespace(_timed_handle=fail)
    line = json.dumps(
        {"version": 1, "id": "migration-error", "method": method, "params": {}}
    ).encode()
    response = _IpcServerMixin._response(cast(Any, server), line)
    assert response == {
        "version": 1,
        "id": "migration-error",
        "error": {
            "code": ipc_errors.INVALID_ARGUMENT,
            "message": str(producer_error),
            "data": caught.value.data,
        },
    }


@pytest.mark.parametrize("code", sorted(REBIND_ERRORS))
def test_rebind_vocabulary_survives_real_failure_reconstruction(code: str) -> None:
    producer_error = rebind_error(code, f"producer refused {code}")
    assert isinstance(producer_error, AgentError)
    app = LegacyApp(error=producer_error)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "agent.config.rebind", params_for("agent.config.rebind")
        )
    assert caught.value.code == code
    assert str(caught.value) == f"producer refused {code}"
    assert caught.value.data is None


def test_rebind_in_progress_dictionary_is_not_erased() -> None:
    data = {"receiptId": "a" * 32, "phase": "rolling-back"}
    app = LegacyApp(
        error=rebind_error(
            ipc_errors.AGENT_CONFIG_REBIND_IN_PROGRESS,
            "configuration rollback is incomplete; retry rollback with its receipt",
            data,
        )
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "agent.config.rebind", params_for("agent.config.rebind")
        )
    assert caught.value.code == ipc_errors.AGENT_CONFIG_REBIND_IN_PROGRESS
    assert caught.value.data == data


class _Liveness:
    def verdict(self, _uri: str, _state: object = None) -> None:
        return None

    def binding(self, _uri: str) -> None:
        return None


class _RuntimeLaunches:
    def active_for(self, _actor: str) -> bool:
        return False

    def destroy_reserved(self, _actor: str) -> bool:
        return False


def _agent() -> Agent:
    return Agent(
        uri="agent:owner:node:worker",
        actor="worker",
        owner="owner",
        machine="node",
        entity_token="entity-1",
    )


def _nonquiescent_rebind_error(_tmp_path: Path) -> BaseException:
    proof = config_rebind_quiescence(
        _agent(),
        desired_state=None,
        liveness=_Liveness(),
        runtime_launches=_RuntimeLaunches(),
    )
    with pytest.raises(ConfigRebindError) as producer:
        rebind_service._require_quiescent(
            cast(Any, SimpleNamespace(quiescence=lambda _actor: proof)), "worker"
        )
    assert producer.value.data == proof
    return reconstructed(producer.value)


def _unfenceable_rebind_error(tmp_path: Path) -> BaseException:
    with pytest.raises(ConfigRebindError) as producer:
        bind_config_quiescent(
            _agent(),
            desired_state=object(),
            liveness=_Liveness(),
            runtime_launches=_RuntimeLaunches(),
            registry=None,
            config=AgentConfig(str(tmp_path / "config")),
            expected_current_config_digest="a" * 64,
        )
    return reconstructed(producer.value)


@pytest.mark.parametrize(
    ("make_error", "expected_data"),
    [
        (
            _nonquiescent_rebind_error,
            {
                "quiescent": False,
                "desired": False,
                "runtime": False,
                "desiredStateReadable": False,
                "desiredRows": [],
                "supervisorRunning": None,
                "activeRuntimeLaunch": False,
                "destroyReserved": False,
                "binding": None,
                "proofSource": "identity-owner/durable-desired-state/supervisor",
            },
        ),
        (
            _unfenceable_rebind_error,
            {
                "proofSource": "identity-owner/durable-desired-state",
                "fenceAvailable": False,
            },
        ),
    ],
    ids=("nonquiescent", "unfenceable"),
)
def test_rebind_quiescence_dictionaries_are_not_erased(
    tmp_path: Path, make_error: Callable[[Path], BaseException], expected_data: dict[str, Any]
) -> None:
    app = LegacyApp(error=make_error(tmp_path))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "agent.config.rebind", params_for("agent.config.rebind")
        )
    assert caught.value.code == ipc_errors.AGENT_CONFIG_REBIND_NOT_QUIESCENT
    assert caught.value.data == expected_data


def test_out_of_contract_rebind_error_data_is_refused() -> None:
    app = LegacyApp(
        error=rebind_error(
            ipc_errors.AGENT_CONFIG_REBIND_IN_PROGRESS,
            data={"phase": "rolling-back"},
        )
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "agent.config.rebind", params_for("agent.config.rebind")
        )
    assert caught.value.code == ipc_errors.DAEMON_ERROR


@pytest.mark.parametrize("method", MIGRATION_METHODS)
def test_observed_error_vocabulary_is_declared(method: str) -> None:
    declared = {error.code for error in _binding(method).spec.errors}
    expected = set(COMMON_ERRORS)
    if method == "agent.config.rebind":
        expected |= REBIND_ERRORS | {ipc_errors.CALLER_NOT_AUTHORIZED}
    assert expected <= declared


@pytest.mark.parametrize("method", MIGRATION_METHODS)
def test_all_four_user_agent_writes_are_refused_before_the_handler(method: str) -> None:
    spec = _binding(method).spec
    target = "name" if method == "agent.config.rebind" else "agent"
    assert admin.refused_target_param(spec) == target
    app = _ua_app()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, _targeted_params(method))
    assert caught.value.code == ipc_errors.USER_AGENT_IMMUTABLE
    assert caught.value.data is None
    assert app.calls == []


def test_legacy_target_params_retain_only_restore_policy() -> None:
    assert dict(admin.LEGACY_TARGET_PARAMS) == {"agent.restore-policy": "name"}


def test_rebind_worker_refusal_precedes_user_agent_refusal_and_handler() -> None:
    binding = _binding("agent.config.rebind")
    assert binding.preauthorize is not None
    app = _ua_app()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "agent.config.rebind",
            _targeted_params("agent.config.rebind"),
            trusted_message_origin="worker",
        )
    assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert str(caught.value) == "config rebind requires local operator IPC"
    assert caught.value.data is None
    assert app.calls == []


def test_rebind_worker_refusal_precedes_handler_owned_param_validation() -> None:
    app = LegacyApp()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "agent.config.rebind", {}, trusted_message_origin="worker"
        )
    assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert str(caught.value) == "config rebind requires local operator IPC"
    assert app.calls == []


def test_rebind_local_operator_still_gets_the_generic_user_agent_refusal() -> None:
    app = _ua_app()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "agent.config.rebind",
            _targeted_params("agent.config.rebind"),
            trusted_message_origin="ipc",
        )
    assert caught.value.code == ipc_errors.USER_AGENT_IMMUTABLE
    assert app.calls == []


def test_rebind_local_operator_reaches_the_handler(tmp_path: Any) -> None:
    result = dry_run_rebind_result(tmp_path)
    params = params_for("agent.config.rebind")
    params["source"] = result["source"]
    app = LegacyApp(result=result)
    assert METHOD_REGISTRY.invoke(
        app, "agent.config.rebind", params, trusted_message_origin="ipc"
    ) == result
    assert app.calls == [("agent.config.rebind", params)]


@pytest.mark.parametrize(
    "method",
    [
        "agent",
        "agent.",
        "agent.config.rebind",
        "agent..migrate",
        "agent.migrate.execute",
        "agentx",
        "agentx.config.rebind",
        "routine.agent",
        ".agent",
        "",
    ],
)
def test_user_agent_family_classifier_matches_the_literal_prefix(method: str) -> None:
    spec = SimpleNamespace(
        name=method,
        mutates=True,
        params_schema={"properties": {"name": {"type": "string"}}},
    )
    expected = "name" if method.startswith("agent.") else None
    assert admin.refused_target_param(spec) == expected


def test_user_agent_refusal_message_does_not_gain_a_leading_dot() -> None:
    app = _ua_app()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "agent.config.rebind", _targeted_params("agent.config.rebind")
        )
    assert str(caught.value).startswith("cannot config.rebind 'mobe-user':")
