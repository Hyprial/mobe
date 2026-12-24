"""Owner-only Codex Responses configuration for a daemon-prepared logical model."""

import json

from mobe.core.runtime.ports.interface import execution_directory, write_settings
from mobe.kernel import write_private_file_atomic

from .saved_paths import correct_saved_paths


def gateway_home(spec, launch):
    root = execution_directory(spec, launch)
    if not launch.model_execution.keep_folder:
        correct_saved_paths(root)
    model = launch.model_execution.model_id
    endpoint = launch.model_execution.gateway_url
    catalog = write_settings(root, 'models.json', {'models': [{
        'slug': model, 'display_name': model, 'description': model, 'priority': 1,
        'supported_reasoning_levels': [], 'supported_in_api': True, 'visibility': 'list',
        'base_instructions': '', 'shell_type': 'unified_exec', 'support_verbosity': False,
        'truncation_policy': {'mode': 'tokens', 'limit': 10000}, 'experimental_supported_tools': [],
    }]})
    config = '\n'.join((
        f'model = {json.dumps(model, ensure_ascii=False)}', 'model_provider = "magpie"',
        f'model_catalog_json = {json.dumps(str(catalog), ensure_ascii=False)}',
        f'openai_base_url = "{endpoint}/backend-api/codex"', 'cli_auth_credentials_store = "ephemeral"',
        '[model_providers.magpie]', 'name = "magpie"', f'base_url = "{endpoint}/v1"',
        'wire_api = "responses"', 'requires_openai_auth = false', 'experimental_bearer_token = "magpie"',
        'http_headers = { "x-openai-actor-authorization" = "magpie" }', '',
    ))
    write_private_file_atomic(root / 'config.toml', config.encode())
    return root
