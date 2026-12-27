"""Generate wheel data from the recorded CLI help and the provider preset directory.

NATIVE_COMPATIBILITY retains historical grant spellings not advertised in CLI
help. New harness capabilities come from the declarations, not this fallback.
Only help text and preset names are inputs; no runtime installation is required.

A second file lists the provider variables of an Agent terminal: the credentials
above and PROVIDER_SELECTION, which are further keys, addresses and switches that
choose a provider. USER_TOOL_FIELDS are credentials that a person's own tools read
too, so they stay. Sources of PROVIDER_SELECTION, read on 2026-12-25:
- claude: https://code.claude.com/docs/en/env-vars: every ANTHROPIC_ name, every
  CLAUDE_CODE_USE_ name of a provider, every CLAUDE_CODE_SKIP_..._AUTH name, and the
  names that hold a token, its scopes or a model (sub-agents, auto mode, web search).
- codex: the variables read in codex-rs/login, model-provider-info, connectors and
  protocol/src/shell_environment.rs of openai/codex 0.164.0, 0.178.0 and 0.180.0.
- google: https://antigravity.google/docs/cli/install and the SDK page beside it;
  AGY_LLM_GATEWAY_MODELS: CHANGELOG.md of google-antigravity/antigravity-cli.
- pi: packages/ai/src and packages/coding-agent/src of earendil-works/pi 1.11.0.
- mobe: the addresses that mobe itself gives to a program or to the hc core.
"""

import json
import re
from runpy import run_path
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / 'tests/fixtures/agent_home_evidence/agent-home-p2-p20-20260921/probe-snapshot.json'
PRESETS = ROOT / 'gui/src/features/connections/impl/secret-entries/index.ts'
OUTPUT = ROOT / 'src/mobe/core/domain/cells/kinds/agent/secret_store/harness-credentials.json'
TERMINAL_OUTPUT = ROOT / 'src/mobe/core/app/terminals/supervisor/provider-environment.json'


NATIVE_COMPATIBILITY = {
    'claude': ['CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_OAUTH_REFRESH_TOKEN'],
    'codex': ['CODEX_API_KEY'],
    'google': ['GOOGLE_API_KEY'],
}

PROVIDER_SELECTION = {
    'claude': [
        'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_AWS_API_KEY', 'ANTHROPIC_AWS_BASE_URL',
        'ANTHROPIC_AWS_WORKSPACE_ID', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_BEDROCK_BASE_URL',
        'ANTHROPIC_BEDROCK_MANTLE_BASE_URL', 'ANTHROPIC_BEDROCK_REGION_PREFIX', 'ANTHROPIC_BEDROCK_SERVICE_TIER',
        'ANTHROPIC_BETAS', 'ANTHROPIC_CONFIG_DIR', 'ANTHROPIC_CUSTOM_HEADERS', 'ANTHROPIC_CUSTOM_MODEL_OPTION',
        'ANTHROPIC_CUSTOM_MODEL_OPTION_DESCRIPTION', 'ANTHROPIC_CUSTOM_MODEL_OPTION_NAME',
        'ANTHROPIC_CUSTOM_MODEL_OPTION_SUPPORTED_CAPABILITIES', 'ANTHROPIC_DEFAULT_FABLE_MODEL',
        'ANTHROPIC_DEFAULT_FABLE_MODEL_DESCRIPTION', 'ANTHROPIC_DEFAULT_FABLE_MODEL_NAME',
        'ANTHROPIC_DEFAULT_FABLE_MODEL_SUPPORTED_CAPABILITIES', 'ANTHROPIC_DEFAULT_HAIKU_MODEL',
        'ANTHROPIC_DEFAULT_HAIKU_MODEL_DESCRIPTION', 'ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME',
        'ANTHROPIC_DEFAULT_HAIKU_MODEL_SUPPORTED_CAPABILITIES', 'ANTHROPIC_DEFAULT_MODEL',
        'ANTHROPIC_DEFAULT_OPUS_MODEL', 'ANTHROPIC_DEFAULT_OPUS_MODEL_DESCRIPTION',
        'ANTHROPIC_DEFAULT_OPUS_MODEL_NAME', 'ANTHROPIC_DEFAULT_OPUS_MODEL_SUPPORTED_CAPABILITIES',
        'ANTHROPIC_DEFAULT_SONNET_MODEL', 'ANTHROPIC_DEFAULT_SONNET_MODEL_DESCRIPTION',
        'ANTHROPIC_DEFAULT_SONNET_MODEL_NAME', 'ANTHROPIC_DEFAULT_SONNET_MODEL_SUPPORTED_CAPABILITIES',
        'ANTHROPIC_FEDERATION_RULE_ID', 'ANTHROPIC_FOUNDRY_API_KEY', 'ANTHROPIC_FOUNDRY_AUTH_TOKEN',
        'ANTHROPIC_FOUNDRY_BASE_URL', 'ANTHROPIC_FOUNDRY_RESOURCE', 'ANTHROPIC_GOOGLE_CLOUD_BASE_URL',
        'ANTHROPIC_GOOGLE_CLOUD_LOCATION', 'ANTHROPIC_GOOGLE_CLOUD_PROJECT', 'ANTHROPIC_GOOGLE_CLOUD_WORKSPACE_ID',
        'ANTHROPIC_MODEL', 'ANTHROPIC_ORGANIZATION_ID', 'ANTHROPIC_PROFILE', 'ANTHROPIC_SMALL_FAST_MODEL',
        'ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION', 'ANTHROPIC_VERTEX_BASE_URL', 'ANTHROPIC_VERTEX_PROJECT_ID',
        'ANTHROPIC_WORKSPACE_ID', 'AWS_BEARER_TOKEN_BEDROCK', 'CLAUDE_CODE_AUTO_MODE_MODEL', 'CLAUDE_CODE_OAUTH_SCOPES',
        'CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST', 'CLAUDE_CODE_SKIP_ANTHROPIC_AWS_AUTH',
        'CLAUDE_CODE_SKIP_ANTHROPIC_GOOGLE_CLOUD_AUTH', 'CLAUDE_CODE_SKIP_BEDROCK_AUTH',
        'CLAUDE_CODE_SKIP_FOUNDRY_AUTH', 'CLAUDE_CODE_SKIP_MANTLE_AUTH', 'CLAUDE_CODE_SKIP_VERTEX_AUTH',
        'CLAUDE_CODE_SUBAGENT_MODEL', 'CLAUDE_CODE_SUBAGENT_MODEL_FORCE', 'CLAUDE_CODE_USE_ANTHROPIC_AWS',
        'CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_FOUNDRY',
        'CLAUDE_CODE_USE_MANTLE', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_WEB_SEARCH_MODEL',
    ],
    'codex': [
        'CODEX_AGENT_IDENTITY_AUTHAPI_BASE_URL', 'CODEX_AGENT_IDENTITY_JWKS_BASE_URL',
        'CODEX_APP_SERVER_CHATGPT_BASE_URL', 'CODEX_APP_SERVER_LOGIN_CLIENT_ID', 'CODEX_APP_SERVER_LOGIN_ISSUER',
        'CODEX_AUTHAPI_BASE_URL', 'CODEX_CONNECTORS_TOKEN', 'CODEX_GUARDIAN_DECISIONS_API_KEY', 'CODEX_OSS_BASE_URL',
        'CODEX_OSS_PORT', 'CODEX_REFRESH_TOKEN_URL_OVERRIDE', 'CODEX_REVOKE_TOKEN_URL_OVERRIDE', 'OPENAI_BASE_URL',
        'OPENAI_FEDERATION_RULE_ID', 'OPENAI_IDENTITY_TOKEN_FILE', 'OPENAI_IDENTITY_TOKEN_SOURCE',
        'OPENAI_ORGANIZATION', 'OPENAI_PROJECT', 'OPENAI_SPIFFE_AUDIENCE', 'OPENAI_SPIFFE_ID',
        'OPENAI_WORKLOAD_IDENTITY_CONTEXT',
    ],
    'google': [
        'AGY_ADC_AUTH', 'AGY_LLM_GATEWAY_MODELS', 'GEMINI_API_KEY', 'GOOGLE_GEMINI_BASE_URL',
        'GOOGLE_GENAI_USE_ENTERPRISE', 'GOOGLE_GENAI_USE_VERTEXAI',
    ],
    'mobe': [
        'MAGPIE_BASE_URL', 'MAGPIE_GATEWAY_URL', 'MAGPIE_URL', 'MOBE_ANTHROPIC_BASE_URL', 'MOBE_OPENAI_BASE_URL',
    ],
    'pi': [
        'ANTHROPIC_IDENTITY_TOKEN_FILE', 'ANTHROPIC_SERVICE_ACCOUNT_ID', 'AWS_BEDROCK_SKIP_AUTH',
        'AZURE_OPENAI_API_VERSION', 'AZURE_OPENAI_BASE_URL', 'AZURE_OPENAI_DEPLOYMENT_NAME_MAP',
        'AZURE_OPENAI_RESOURCE_NAME', 'CLOUDFLARE_GATEWAY_ID', 'COPILOT_GITHUB_TOKEN', 'GOOGLE_CLOUD_API_KEY',
        'KIMI_CODE_OAUTH_HOST', 'KIMI_OAUTH_HOST', 'LLAMA_API_KEY', 'LLAMA_BASE_URL', 'META_API_KEY',
        'MINIMAX_CN_API_KEY', 'PI_RADIUS_GATEWAY', 'QWEN_TOKEN_PLAN_INDIVIDUAL_API_KEY',
        'QWEN_TOKEN_PLAN_INDIVIDUAL_CN_API_KEY', 'QWEN_TOKEN_PLAN_TEAM_API_KEY', 'QWEN_TOKEN_PLAN_TEAM_CN_API_KEY',
        'RADIUS_API_KEY', 'TYPESAFE_API_KEY',
    ],
}
USER_TOOL_FIELDS = ['AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'CLOUDFLARE_API_KEY']


def declared_catalog():
    snapshot = json.loads(SNAPSHOT.read_bytes())
    credentials = {}
    for harness in ('pi', 'claude', 'codex'):
        fields = set()
        for command in snapshot[harness]['commands']:
            if command['argv'][-1] != '--help' or command['returncode'] != 0:
                continue
            help_text = command['stdout']
            if command['argv'] == ['pi', '--help']:
                section = help_text.split('Environment Variables:\n', 1)[1].split('\n\n', 1)[0]
                for line in section.strip('\n').splitlines():
                    field, description = line.strip().split(' - ', 1)
                    name = field.strip()
                    if re.search(r'\b(key|token|credential|password|secret)\b', description, re.I):
                        fields.add(name)
                    elif not (name.startswith('PI_') or name.endswith((
                        '_BASE_URL', '_RESOURCE_NAME', '_API_VERSION', '_DEPLOYMENT_NAME_MAP',
                        '_ACCOUNT_ID', '_GATEWAY_ID', '_PROFILE', '_REGION',
                    ))):
                        raise ValueError(f'Unclassified Pi environment declaration: {name}')
            elif harness != 'pi':
                fields.update(re.findall(r'\b[A-Z][A-Z0-9_]+_(?:API_KEY|TOKEN)\b', help_text))
        if not fields:
            raise ValueError(f'No model credential declarations found for {harness}')
        credentials[harness] = sorted(fields)
    block = PRESETS.read_text().split('export const SECRET_PROVIDER_ENVIRONMENTS:', 1)[1].split('= {', 1)[1].split('};', 1)[0]
    presets = {}
    for item in block.strip().rstrip(',').split(','):
        match = re.fullmatch(r"'?([a-z][a-z0-9-]*)'?:\s*'([A-Z0-9_]+)'", item.strip())
        if match is None:
            raise ValueError('Unrecognized credential provider preset')
        presets[match[1]] = match[2]
    if not presets or set(presets.values()) - set(credentials['pi']):
        raise ValueError('Provider preset fields differ from the recorded harness declarations')
    for provider, aliases in NATIVE_COMPATIBILITY.items():
        credentials[provider] = sorted(set(credentials.get(provider, ())).union(aliases))
    tiers = run_path(str(ROOT / 'src/mobe/kernel/impl/facts/tier_vocab.py'))['TIERS']
    services = set(presets) | {c.provider for tier in tiers.values() for c in tier if c.provider}
    return {'harnesses': credentials, 'services': sorted(services)}


def terminal_names(catalog):
    names = set().union(*catalog['harnesses'].values(), *PROVIDER_SELECTION.values())
    return sorted(names - set(USER_TOOL_FIELDS))


if __name__ == '__main__':
    declared = declared_catalog()
    OUTPUT.write_text(json.dumps(declared, indent=2, sort_keys=True) + '\n')
    TERMINAL_OUTPUT.write_text(json.dumps(terminal_names(declared), indent=2) + '\n')
