"""Project a pinned logical model for a managed Claude process."""

from mobe.core.edge.adapters.harness.gateway.interface import execution_directory, write_settings
from mobe.kernel import secure_private_directory


def gateway_environment(spec, launch, base):
    root = execution_directory(spec, launch)
    model = launch.model_execution.model_id
    config = secure_private_directory(root / 'claude', create=True)
    model_env = {
        'ANTHROPIC_BASE_URL': launch.model_execution.gateway_url,
        'ANTHROPIC_AUTH_TOKEN': 'magpie',
        'ANTHROPIC_SMALL_FAST_MODEL': model,
        'CLAUDE_CODE_SUBAGENT_MODEL': model,
        **{f'ANTHROPIC_DEFAULT_{family}_MODEL': model for family in ('FABLE', 'OPUS', 'SONNET', 'HAIKU')},
    }
    base = {key: value for key, value in base.items() if not key.startswith(('ANTHROPIC_', 'CLAUDE_CODE_USE_'))
            and key not in ('CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_OAUTH_REFRESH_TOKEN')}
    base.update(CLAUDE_CONFIG_DIR=str(config), CLAUDE_CODE_DISABLE_AUTO_MEMORY='1')
    if launch.runtime_context is None:
        base['HOME'] = str(root)
    write_settings(config, 'settings.json', {'model': model, 'env': model_env})
    return base, model_env
