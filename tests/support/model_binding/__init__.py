"""Give a test agent member a real logical model binding.

Decision: a harness member starts only with a logical model binding (owner
2026-12-08). Tests that launch harnesses obtain one through the public
``agent.model.configure`` path with a deterministic gateway port; they never
write binding records by hand.

``save_session`` writes the stopped desired row that a bound run leaves behind
(2026-12-09): a resume of a bound member is admitted only when such a row names
the session with the member's current binding, and the row is launch state, not
a binding record.  ``session_root`` names where that resume looks for the
transcript: the binding's private directory, not the harness's own home.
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
    install_gateway(app, model)
    target = {"name": name, **({} if member is None else {"member": member})}
    status = _invoke(app, "agent.model.status", target)
    binding = status["binding"]
    revision = 0 if binding is None else binding["bindingRevision"]
    result = _invoke(app, "agent.model.configure", {
        **target,
        "operationId": f"test-bind:{name}:{member or ''}:{harness}:{mode}:{model}:{revision}",
        "expectedBindingRevision": revision,
        "expectedCellRevision": status["cell"]["revision"],
        "configuration": {"harness": harness, "mode": mode, "model": model},
    })
    if result["operation"]["phase"] != "finalized":
        raise AssertionError(f"binding was not finalized: {result}")
    return result


def install_gateway(app, model=TEST_MODEL):
    """Give ``app`` the deterministic gateway port, keeping one already installed."""
    gateway = getattr(app, "model_provider", None)
    if not isinstance(gateway, FakeGateway):
        gateway = app.model_provider = FakeGateway()
    if model not in gateway.models:
        gateway.models = (*gateway.models, model)
    return gateway


def create_bound(app, name, *, harness="pi", mode="headless", model=TEST_MODEL, **params):
    """Create ``name`` through ``agent.create`` with a logical model; return the agent record.

    ``params`` are further ``agent.create`` request fields in their wire spelling.
    """
    install_gateway(app, model)
    result = _invoke(app, "agent.create", {
        "name": name, **params,
        "modelConfiguration": {"harness": harness, "mode": mode, "model": model},
    })
    if result["modelConfiguration"]["state"] != "configured":
        raise AssertionError(f"agent was created without a binding: {result['modelConfiguration']}")
    return app.agents.require(name)


def save_session(app, name, session_ref, *, harness="pi", member=None, headless=True, **fields):
    """Leave the stopped desired row a bound run of ``name`` leaves for ``session_ref``."""
    from mobe.kernel import HarnessLaunchSpec

    target = {"name": name, **({} if member is None else {"member": member})}
    binding = _invoke(app, "agent.model.status", target)["binding"]
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        harness, name, headless, member=member, session_ref=session_ref,
        model=binding["configuration"]["model"], status="stopped",
        model_binding={"bindingRef": binding["bindingRef"],
                       "bindingRevision": binding["bindingRevision"]},
        **fields,
    ))


def session_root(app, name, *, harness="pi", member=None):
    """Return the private directory where a bound resume of ``name`` looks for its transcript."""
    from mobe.core.runtime.ports.interface import binding_directory

    row = next(item for item in app.desired_state.load().harnesses
               if item.name == name and (item.member or name) == (member or name)
               and item.harness == harness and item.status == "stopped")
    return binding_directory(row, app._agent_registry.home_receipt(name).path)
