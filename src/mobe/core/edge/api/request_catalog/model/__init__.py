"""One MethodSpec per operation; IPC and HTTP consume the same handler."""

from collections.abc import Mapping
from functools import partial
from typing import Any

from mobe.kernel import HttpBinding, IdentityBinding, IdempotencySpec, MethodSpec
from ...ports import ModelConfigurationPort
from .schemas import CANCEL_PARAMS, CONFIGURE_PARAMS, ERRORS, GATEWAY_ERROR, MISSING_MODEL, RESULT, STATUS_PARAMS

CONFIGURE = MethodSpec(
    name="agent.model.configure", owner="daemon.agent.model", mode="unary",
    mutates=True, retry="never", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none", idempotency=IdempotencySpec(mode="never", scope="model-operation-id"),
    call_timeout_seconds=60, params_schema=CONFIGURE_PARAMS, result_schema=RESULT, errors=(*ERRORS, GATEWAY_ERROR, MISSING_MODEL),
)
STATUS = MethodSpec(
    name="agent.model.status", owner="daemon.agent.model", mode="unary",
    mutates=False, retry="safe", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none", idempotency=IdempotencySpec(mode="safe", scope="model-binding-read"),
    params_schema=STATUS_PARAMS, result_schema=RESULT, errors=ERRORS,
)
CANCEL = MethodSpec(
    name="agent.model.cancel", owner="daemon.agent.model", mode="unary",
    mutates=True, retry="never", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none", idempotency=IdempotencySpec(mode="never", scope="model-operation-id"),
    params_schema=CANCEL_PARAMS, result_schema=RESULT, errors=ERRORS,
)


def admit(
    app: ModelConfigurationPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> None:
    from mobe.core.edge.adapters.provider.provider_key_management.interface import preauthorize

    preauthorize(CONFIGURE.name, app, params, trusted_message_origin=trusted_message_origin)


def handle(
    app: ModelConfigurationPort,
    params: Mapping[str, Any],
    *,
    action: str,
    trusted_message_origin: str | None = None,
) -> Any:
    admit(app, params, trusted_message_origin=trusted_message_origin)
    return app.dispatch_model_action(action, params)


def _configure_param_error(error: Any, params: Mapping[str, Any]) -> str:
    configuration = params.get("configuration")
    if isinstance(configuration, Mapping) and {"authKind", "connectionRef", "configRevision"} & configuration.keys():
        return "An Agent cannot use a model connection of its own. Select a model of Magpie instead."
    path = "/".join(str(part) for part in getattr(error, "absolute_path", ())) or "<root>"
    return f"{CONFIGURE.name} params do not match the declared schema at {path}"


BINDINGS = (
    (CONFIGURE, partial(handle, action="configure"), _configure_param_error),
    (STATUS, partial(handle, action="status")),
    (CANCEL, partial(handle, action="cancel")),
)
