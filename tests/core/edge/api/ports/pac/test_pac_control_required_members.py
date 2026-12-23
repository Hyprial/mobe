"""PAC control bindings require their corresponding application operations."""

from types import SimpleNamespace

import pytest

from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY

_REQUIRED = [
    ("pac.flag.set", "dispatch_pac_write"),
    ("pac.flag.reset", "dispatch_pac_write"),
    ("pac.graph.activate", "dispatch_pac_write"),
    ("pac.graph.close", "dispatch_pac_write"),
    ("pac.actor.stop", "dispatch_pac_write"),
    ("pac.gc.preview", "preview_pac_gc"),
]


@pytest.mark.parametrize(("method", "member"), _REQUIRED)
def test_binding_without_required_member_raises_attribute_error(method, member):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    app = SimpleNamespace()
    with pytest.raises(AttributeError) as raised:
        binding.handler(app, {})
    assert raised.value.obj is app
    assert raised.value.name == member


@pytest.mark.parametrize(("method", "member"), _REQUIRED)
def test_binding_with_none_required_member_raises_type_error(method, member):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    with pytest.raises(TypeError, match="'NoneType' object is not callable"):
        binding.handler(SimpleNamespace(**{member: None}), {})
