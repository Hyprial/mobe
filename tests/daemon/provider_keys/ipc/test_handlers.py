"""Handlers map contract params to the service seam; schemas and errors stay closed."""
from __future__ import annotations

import pytest

from mobe.core.edge.adapters.provider.provider_key_management import api
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors

from .conftest import SECRET
from tests.daemon.ipc.owner_topology.support import local_operator_admitted as local_operator_admitted


def _invoke(app, method, params):
    return METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="ipc")


def _error(app, method, params):
    with pytest.raises(DaemonRequestError) as caught:
        _invoke(app, method, params)
    assert SECRET not in str(caught.value)
    assert SECRET not in repr(caught.value.data)
    return caught.value

BAD_PARAMS = [
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key", "secret": SECRET,
                               "extra": 1}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key",
                               "secret": SECRET + "\nnext"}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key",
                               "secret": SECRET + "\r"}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key", "secret": ""}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key",
                               "secret": "x" * 16385}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "oauth", "secret": SECRET}),
    (api.USER_PROVIDER_LOGIN, {"provider": "../etc", "kind": "api-key", "secret": SECRET}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key", "secret": SECRET,
                               "label": "x" * 129}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key", "secret": SECRET,
                               "environmentNames": []}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key", "secret": SECRET,
                               "environmentNames": ["lower"]}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key", "secret": SECRET,
                               "environmentNames": ["A", "A"]}),
    (api.USER_PROVIDER_LOGIN, {"provider": "anthropic", "kind": "api-key", "secret": SECRET,
                               "environmentNames": [f"N{i}" for i in range(9)]}),
    (api.USER_PROVIDER_LIST, {"includeDeleted": "yes"}),
    (api.USER_PROVIDER_LOGOUT, {}),
    (api.USER_PROVIDER_LOGOUT, {"keyId": "pk.short"}),
]


@pytest.mark.parametrize(("method", "params"), BAD_PARAMS)
def test_schema_rejections_are_invalid_argument_without_values(app, service, resolver,
                                                               method, params):
    error = _error(app, method, params)
    assert error.code == ipc_errors.INVALID_ARGUMENT
    assert service.calls == [] and resolver.calls == []


def test_undeclared_user_method_is_not_found(app):
    with pytest.raises(DaemonRequestError) as caught:
        app.handle("user.provider.import", {}, _trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND


WRITE_ONLY = [(api.USER_PROVIDER_LOGIN, "secret")]


def _with_value(method, field, value):
    return {"kind": "api-key", "provider": "sample", field: value}


@pytest.mark.parametrize(("method", "field"), WRITE_ONLY)
@pytest.mark.parametrize("value", ["é" * 16384, "\ud800", "\ud800abc", "\udfff" * 3],
                         ids=["over-16384-bytes", "lone-surrogate", "surrogate-prefix",
                              "low-surrogates"])
def test_write_only_value_outside_utf8_byte_bounds_is_invalid_argument(app, service, method,
                                                                        field, value):
    with pytest.raises(DaemonRequestError) as caught:
        _invoke(app, method, _with_value(method, field, value))
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert value not in str(caught.value) and value not in repr(caught.value.data)
    assert service.calls == []


@pytest.mark.parametrize(("method", "field"), WRITE_ONLY)
@pytest.mark.parametrize("value", ["é" * 8192, "\U0001f600" * 4096, "x" * 16384, "é"],
                         ids=["2-byte-16384", "4-byte-16384", "ascii-16384", "one-char"])
def test_write_only_value_inside_utf8_byte_bounds_reaches_the_service(app, service, method,
                                                                       field, value):
    assert len(value.encode("utf-8")) <= 16384
    _invoke(app, method, _with_value(method, field, value))
    assert len(service.calls) == 1
    assert value in service.calls[0][1].values()


@pytest.mark.parametrize("char", ["​", "‮", "", "\ud800", "\u0085", "͸"],
                         ids=["Cf-zero-width", "Cf-bidi-override", "Co-private-use",
                              "Cs-surrogate", "Cc-next-line", "Cn-unassigned"])
def test_label_with_any_unicode_other_category_is_invalid_argument(app, service, char):
    params = {**_with_value(api.USER_PROVIDER_LOGIN, "secret", "example"), "label": f"a{char}b"}
    with pytest.raises(DaemonRequestError) as caught:
        _invoke(app, api.USER_PROVIDER_LOGIN, params)
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert char not in str(caught.value)
    assert service.calls == []
