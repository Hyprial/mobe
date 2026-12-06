"""Exact Pi SDK model-registration terms for the connection adapter.

Provider here is the external SDK registration/model vendor identifier or the
existing model-provider launch field. It never names a mobe harness. The
term lint applies exact path/line matching and negative mutation tests to each
entry; this is not an allowance for the directory or future source lines.
"""

PI_MODEL_CONNECTION_LINES = (
    ('core/app/application/model_binding/admission.py', '        if config.harness != spec.harness or spec.model_provider is not None:'),
    ('core/edge/adapters/harness/gateway/interface.py', '    if execution.model_id != spec.model or spec.model_provider is not None:'),
    ('core/runtime/harness/runtime/launcher.py', '                and launch.model_execution.model_id == spec.model and spec.model_provider is None):'),
    ('core/runtime/harness/runtime/launcher.py', '        if spec.model_binding is not None and (spec.model_provider is not None or spec.model is None):'),
    ('core/edge/adapters/harness/codex/interface/__init__.py', "                       model_provider='magpie', gateway_execution=gateway_launch.model_execution)"),
    ('core/edge/adapters/harness/codex/interface/__init__.py', '                       model_provider=spec.model_provider)'),
    ('core/edge/adapters/harness/codex/launch/gateway.py', '''        f'model = {json.dumps(model, ensure_ascii=False)}', 'model_provider = "magpie"','''),
    ('core/edge/adapters/harness/codex/launch/gateway.py', '''        '[model_providers.magpie]', 'name = "magpie"', f'base_url = "{endpoint}/v1"','''),
    ('core/edge/adapters/harness/pi/interface/gateway.py', "    write_settings(native, 'models.json', {'providers': {'magpie': {"),
    ('core/edge/adapters/harness/pi/bindings/__init__.py', '    def provider_id(self) -> str:'),
    ('core/edge/adapters/harness/pi/bindings/__init__.py', '        return {self.provider_id: {'),
    ('core/edge/adapters/harness/pi/bindings/errors.py', '        return PiStartPreconditionError("configured Pi model is unavailable; check the selected provider and model")'),
    ('core/edge/adapters/harness/pi/bindings/launch.py', '                  provider_environment, trust_receipt, extension_path,'),
    ('core/edge/adapters/harness/pi/bindings/launch.py', '        command_name=spec.name, command_model_provider=spec.model_provider,'),
    ('core/edge/adapters/harness/pi/bindings/launch.py', '        model_provider=spec.model_provider, model=spec.model,'),
    ('core/edge/adapters/harness/pi/bindings/launch.py', '        model_environment={**environment, **provider_environment},'),
    ('core/edge/adapters/harness/pi/bindings/launch.py', '    payload.update(modelBinding=binding.snapshot(), modelProvider=binding.provider_id,'),
    ('core/edge/adapters/harness/pi/bindings/launch.py', '    if selection not in ((None, None), (binding.provider_id, binding.model)):'),
    ('core/edge/adapters/harness/pi/resources/pi_model_binding.mjs', '      const provider = "mobe-connection-" + createHash("sha256").update(JSON.stringify([binding.connectionRef, binding.configRevision])).digest("hex");'),
    ('core/edge/adapters/harness/pi/resources/pi_model_binding.mjs', '      if (options.modelProvider !== provider || options.model !== binding.model) refuse();'),
    ('core/edge/adapters/harness/pi/resources/pi_model_binding.mjs', '    if (model.provider !== selected.provider || model.id !== selected.id) refuse();'),
    ('core/edge/adapters/harness/pi/resources/pi_model_binding.mjs', 'export function boundModelRuntime(runtime, provider, modelId, definition) {'),
    ('core/edge/adapters/harness/pi/resources/pi_model_binding.mjs', '      if (model.provider !== provider || model.id !== modelId || model.baseUrl !== definition.baseUrl ||'),
    ('core/app/application/actors/agent_start/__init__.py', '                       model=requested_model, model_provider=requested_provider))'),
    ('core/app/application/actors/agent_start/__init__.py', '        if binding is None and requested_provider is not None and harness != "jev":'),
    ('core/app/application/model_binding/admission.py', 'def connection_provider(configuration):'),
    ('core/app/application/model_binding/admission.py', '    from mobe.core.edge.adapters.harness.pi.bindings import connection_provider_id'),
    ('core/app/application/model_binding/admission.py', '    return connection_provider_id('),
    ('core/app/application/model_binding/admission.py', '    if spec.model not in (None, config.model) or spec.model_provider not in ('),
    ('core/app/application/model_binding/admission.py', '        connection_provider(config),'),
    ('core/app/application/model_binding/admission.py', '        model_provider=connection_provider(binding.configuration),'),
    ('core/app/application/model_binding/facts.py', 'from .admission import connection_provider, snapshot, status, validate_cell'),
    ('core/app/application/model_binding/facts.py', '        model_provider=connection_provider(config),'),
    ('core/app/composition/cells/own_member/effects.py', '            target = replace(found, model=spec.model, model_provider=spec.model_vendor,'),
    ('core/app/composition/cells/reconcile.py', '            model_provider=spec.model_vendor,'),
    ('core/edge/adapters/harness/pi/bindings/__init__.py', 'from legacy provider arguments or environment.'),
    ('core/edge/adapters/harness/pi/bindings/__init__.py', 'def connection_provider_id(connection_ref: str, config_revision: int) -> str:'),
    ('core/edge/adapters/harness/pi/bindings/__init__.py', '        return connection_provider_id(self.connection.connection_ref, self.connection.config_revision)'),
)
