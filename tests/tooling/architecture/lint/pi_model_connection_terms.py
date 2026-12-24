"""Exact Pi SDK model-registration terms for the connection adapter.

Provider here is the external SDK registration/model vendor identifier or the
existing model-provider launch field. It never names a mobe harness. The
term lint applies exact path/line matching and negative mutation tests to each
entry; this is not an allowance for the directory or future source lines.
The import in the member launch names the package that already reads the version
of an installed program.
"""

PI_MODEL_CONNECTION_LINES = (
    ('core/app/application/model_binding/admission.py', '    if config.harness != spec.harness or spec.model_provider is not None:'),
    ('core/app/application/model_binding/admission.py', '        model_provider=None,'),
    ('core/app/application/model_binding/facts.py', '        model_provider=None,'),
    ('core/runtime/harness/runtime/launcher.py', '            and launch.model_execution.model_id == spec.model and spec.model_provider is None'),
    ('core/runtime/harness/runtime/launcher.py', '        if spec.model_binding is not None and (spec.model_provider is not None or spec.model is None):'),
    ('core/edge/adapters/harness/codex/launch/gateway.py', '''        f'model = {json.dumps(model, ensure_ascii=False)}', 'model_provider = "magpie"','''),
    ('core/edge/adapters/harness/codex/launch/gateway.py', '''        '[model_providers.magpie]', 'name = "magpie"', f'base_url = "{endpoint}/v1"','''),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "_VALUES = frozenset({'--provider', '--model', '--skill'})"),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "        vendors = {**present.get('providers', {}), **own}"),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "    write_settings(native, 'models.json', {**present, 'providers': vendors})"),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "    requests = retry.get('provider')"),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "    write_settings(native, 'settings.json', {**configured, **defaults, 'retry': {**retry, **_NO_RETRY, 'provider': requests}})"),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "        ('--provider', spec.model_provider), ('--model', spec.model)))"),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "        raise ValueError('Pi model provider and model must be supplied together')"),
    ('core/edge/adapters/harness/pi/interface/__init__.py', "        *(() if vendor is None else ('--provider', vendor, '--model', str(model))),"),
    ('core/app/terminals/connector/prepare.py', 'from mobe.core.edge.adapters.provider.magpie.interface import read_tool_version'),
    ('core/edge/adapters/harness/pi/interface/gateway.py', "    write_settings(native, 'models.json', {'providers': {'magpie': {"),
    ('core/app/application/actors/agent_start/__init__.py', '                       model=requested_model, model_provider=requested_provider))'),
    ('core/app/application/actors/agent_start/__init__.py', '        if binding is None and requested_provider is not None:'),
    ('core/app/composition/cells/own_member/effects.py', '            target = replace(found, model=spec.model, model_provider=spec.model_vendor,'),
    ('core/app/composition/cells/reconcile.py', '            model_provider=spec.model_vendor,'),
    ('core/domain/cells/reconcile/effects.py', '            model_provider=self.model_vendor,'),
)
