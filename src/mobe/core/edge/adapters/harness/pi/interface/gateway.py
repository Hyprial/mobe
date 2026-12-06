"""Pi's private model registry and settings for one pinned logical binding."""

from mobe.core.edge.adapters.harness.gateway.interface import execution_directory, write_settings
from mobe.kernel import secure_private_directory


def gateway_roots(spec, launch):
    root = execution_directory(spec, launch)
    model = launch.model_execution.model_id
    gateway = launch.model_execution.gateway_url
    native = secure_private_directory(root / 'agent', create=True)
    sessions = secure_private_directory(root / 'sessions', create=True)
    write_settings(native, 'models.json', {'providers': {'magpie': {
        'api': 'anthropic-messages', 'apiKey': 'magpie', 'baseUrl': gateway,
        'models': [{'id': model, 'name': model, 'baseUrl': gateway,
                    'compat': {'sendSessionAffinityHeaders': True}}],
    }}})
    write_settings(native, 'settings.json', {'defaultProvider': 'magpie', 'defaultModel': model})
    return native, sessions
