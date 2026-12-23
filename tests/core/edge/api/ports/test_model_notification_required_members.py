"""Model and notification bindings require their members and forward both arguments unchanged."""

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.application_port.messaging.notifications import FakeNotificationsPort
from tests.support.application_port.model import FakeModelConfigurationPort

_MODEL_METHODS = ("agent.model.configure", "agent.model.status", "agent.model.cancel")
_NOTIFICATION_METHODS = ("notifications.list", "notifications.seen", "notifications.status")
_REQUIRED = (
    *((method, "dispatch_model_action") for method in _MODEL_METHODS),
    *((method, "dispatch_notification") for method in _NOTIFICATION_METHODS),
)


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    return binding


def _call(method: str, app: Any, params: Any = None) -> Any:
    return _binding(method).handler(
        app, {} if params is None else params, trusted_message_origin="ipc"
    )


@pytest.mark.parametrize(("method", "member"), _REQUIRED)
def test_binding_without_required_member_raises_attribute_error(method, member):
    app = SimpleNamespace()
    with pytest.raises(AttributeError) as raised:
        _call(method, app)
    assert raised.value.obj is app
    assert raised.value.name == member


@pytest.mark.parametrize(("method", "member"), _REQUIRED)
def test_binding_with_none_required_member_raises_type_error(method, member):
    app = SimpleNamespace(**{member: None})
    with pytest.raises(TypeError, match="'NoneType' object is not callable"):
        _call(method, app)


class _Recording(FakeModelConfigurationPort, FakeNotificationsPort):
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.result: dict[str, Any] = {}

    def dispatch_model_action(self, action, params):
        self.calls.append(("model", action, params))
        return self.result

    def dispatch_notification(self, method, params):
        self.calls.append(("notification", method, params))
        return self.result


@pytest.mark.parametrize(("method", "member"), _REQUIRED)
def test_binding_forwards_the_action_or_method_and_the_same_params(method, member):
    app = _Recording()
    params = {"synthetic": {"method": method}}
    app.result = {"syntheticResult": member}
    assert _call(method, app, params) is app.result
    domain, selector = ("model", method.rsplit(".", 1)[-1]) if method.startswith("agent.model.") else (
        "notification", method
    )
    assert app.calls == [(domain, selector, params)]
    assert app.calls[0][2] is params


@pytest.mark.parametrize("method", _MODEL_METHODS)
@pytest.mark.parametrize("origin", ("worker", "mobile", "http", "daemon", None))
def test_model_handler_refuses_other_origins_without_the_registry(method, origin):
    """The producer checks no origin, so the handler's own admission must hold by itself."""
    app = _Recording()
    with pytest.raises(DaemonRequestError) as raised:
        _binding(method).handler(app, {}, trusted_message_origin=origin)
    assert raised.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert app.calls == []
