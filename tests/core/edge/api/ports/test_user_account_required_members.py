"""User key and owner profile bindings require their application operations, preauthorize first."""

from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.application_port.user_account import FakeUserAccountPort

USER_KEY_METHODS = ("userKey.sign", "userKey.status", "userKey.rotate", "userKey.revoke", "userKey.renew")
PROFILE_METHODS = ("user.profile.get", "user.profile.set")
_REQUIRED = (
    *((method, "preauthorize_user_key") for method in USER_KEY_METHODS),
    *((method, "dispatch_user_key") for method in USER_KEY_METHODS),
    *((method, "owner_user_profile") for method in PROFILE_METHODS),
)
_PARAMS = {
    "userKey.sign": {"purpose": "org.join", "payload": {}},
    "userKey.revoke": {"deviceUid": "synthetic"},
    "user.profile.set": {"displayName": "Alice C.", "expectedRevision": 2},
}
_PROFILE_RESULT = {"user.profile.get": {"displayName": "Alice Chen", "revision": 2},
                   "user.profile.set": {"displayName": "Alice C.", "revision": 3}}
_KEY_RESULT = {
    "userKey.status": {"keyId": None, "publicKey": None, "state": "unavailable", "bindingExp": None, "revocationSeq": None},
    **{method: {"envelope": {"signed": True}} for method in ("userKey.sign", "userKey.rotate", "userKey.revoke", "userKey.renew")},
}


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    return binding


def _call(method: str, member: str, app: Any) -> Any:
    """Reach ``member`` through its production binding, with every other required member left out."""
    binding = _binding(method)
    if member == "preauthorize_user_key":
        return binding.preauthorize(app, {}, trusted_message_origin="worker")
    if member == "dispatch_user_key":
        return binding.handler(app, {}, trusted_message_origin="ipc")
    return binding.handler(app, {}, trusted_message_origin="ipc")


@pytest.mark.parametrize(("method", "member"), _REQUIRED)
def test_binding_without_required_member_raises_attribute_error(method, member):
    app = SimpleNamespace()
    with pytest.raises(AttributeError) as raised:
        _call(method, member, app)
    assert raised.value.obj is app
    assert raised.value.name == member


@pytest.mark.parametrize(("method", "member"), _REQUIRED)
def test_binding_with_none_required_member_raises_type_error(method, member):
    app = SimpleNamespace(**{member: None})
    with pytest.raises(TypeError, match="'NoneType' object is not callable"):
        _call(method, member, app)


class _Recording(FakeUserAccountPort):
    """Port double that records every member reached; it refuses in preauthorize when asked to."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.refuse = refuse
        self.profile_result: dict[str, Any] = {}

    def preauthorize_user_key(self, method, params, *, trusted_message_origin=None):
        self.calls.append(("preauthorize", method, dict(params), trusted_message_origin))
        if self.refuse:
            raise DaemonRequestError(ipc_errors.LOCAL_OPERATOR_REQUIRED, "refused before the handler")

    def dispatch_user_key(self, method, params, *, trusted_message_origin=None):
        self.calls.append(("dispatch", method, dict(params), trusted_message_origin))
        return _KEY_RESULT[method]

    def owner_user_profile(self, params, trusted_message_origin) -> dict[str, Any]:
        """The origin is positional; naming it differently makes a keyword pass fail."""
        self.calls.append(("profile", dict(params), trusted_message_origin))
        return self.profile_result


_REFUSED_ORIGINS = ("worker", "mobile", "http")
_ADMITTED_ORIGINS = ("ipc", "daemon", None)


@pytest.mark.parametrize("method", USER_KEY_METHODS)
@pytest.mark.parametrize("origin", _REFUSED_ORIGINS)
def test_preauthorize_refusal_never_reaches_the_handler(method, origin):
    app = _Recording(refuse=True)
    params = dict(_PARAMS.get(method, {}))
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin=origin)
    assert raised.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert raised.value.data is None
    assert app.calls == [("preauthorize", method, params, origin)]


@pytest.mark.parametrize("method", USER_KEY_METHODS)
@pytest.mark.parametrize("origin", _ADMITTED_ORIGINS)
def test_passing_preauthorize_reaches_the_handler_with_the_same_params_and_origin(method, origin):
    app = _Recording()
    params = dict(_PARAMS.get(method, {}))
    assert METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin=origin) == _KEY_RESULT[method]
    assert app.calls == [("preauthorize", method, params, origin), ("dispatch", method, params, origin)]


@pytest.mark.parametrize("method", PROFILE_METHODS)
@pytest.mark.parametrize("origin", ("ipc", "worker", None))
def test_owner_profile_receives_params_and_the_origin_positionally(method, origin):
    app = _Recording()
    app.profile_result = _PROFILE_RESULT[method]
    params = dict(_PARAMS.get(method, {}))
    assert METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin=origin) == _PROFILE_RESULT[method]
    assert app.calls == [("profile", params, origin)]
