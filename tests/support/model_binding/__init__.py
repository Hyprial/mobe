"""Give a test agent member a real logical model binding.

Decision: a harness member starts only with a logical model binding (owner
2026-12-08). Tests that launch harnesses obtain one through the public
``agent.model.configure`` path with a deterministic gateway port; they never
write binding records by hand.
"""

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.ports import ModelExecution, ModelProviderError

TEST_MODEL = "group/test"


class FakeGateway:
    """Lists fixed model ids and prepares a loopback endpoint; never reaches a network."""

    def __init__(self, models=(TEST_MODEL,)):
        self.models = tuple(models)

    def list_models(self):
        return self.models

    def prepare_model(self, model_id):
        if model_id not in self.models:
            raise ModelProviderError("model_not_found")
        return ModelExecution(model_id, "http://127.0.0.1:9")


def _invoke(app, method, values):
    return METHOD_REGISTRY.invoke(app, method, values, trusted_message_origin="ipc")


def bind_model(app, name, *, member=None, harness="pi", mode="headless", model=TEST_MODEL):
    """Configure ``name`` (or one ``member``) through the daemon method and return its result."""
    gateway = getattr(app, "model_provider", None)
    if not isinstance(gateway, FakeGateway):
        gateway = app.model_provider = FakeGateway()
    if model not in gateway.models:
        gateway.models = (*gateway.models, model)
    target = {"name": name, **({} if member is None else {"member": member})}
    status = _invoke(app, "agent.model.status", target)
    binding = status["binding"]
    result = _invoke(app, "agent.model.configure", {
        **target,
        "operationId": f"test-bind:{name}:{member or ''}:{harness}:{mode}:{model}",
        "expectedBindingRevision": 0 if binding is None else binding["bindingRevision"],
        "expectedCellRevision": status["cell"]["revision"],
        "configuration": {"harness": harness, "mode": mode, "model": model},
    })
    if result["operation"]["phase"] != "finalized":
        raise AssertionError(f"binding was not finalized: {result}")
    return result
