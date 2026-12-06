"""Classify legacy grant metadata before a logical model launch opens any values."""

from typing import Literal

from ..runtime.secrets import SecretGrant, SecretSource


_MODEL_SERVICES = frozenset({
    'claude', 'anthropic', 'codex', 'openai', 'openai-codex', 'deepseek', 'google', 'gemini',
    'kimi-coding', 'moonshotai', 'zai-coding-cn',
})
_MODEL_FIELDS = frozenset({
    'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_OAUTH_REFRESH_TOKEN',
    'OPENAI_API_KEY', 'CODEX_API_KEY', 'DEEPSEEK_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY',
    'KIMI_API_KEY', 'MOONSHOT_API_KEY', 'ZAI_CODING_CN_API_KEY',
})
SERVICE_FIELDS = {
    'forgejo': ('FORGEJO_BASE_URL', 'FORGEJO_TOKEN'),
    'cloudflare-r2': ('CLOUDFLARE_ACCOUNT_ID', 'CLOUDFLARE_API_TOKEN'),
}


def logical_launch_purpose(grant: SecretGrant) -> Literal['model', 'service', 'unknown']:
    if (grant.route_required or grant.entry_id.lower() in _MODEL_SERVICES or grant.field_name in _MODEL_FIELDS
            or _MODEL_FIELDS.intersection(grant.environment_names)):
        return 'model'
    if grant.source is SecretSource.USER_PROVIDER:
        fields = SERVICE_FIELDS.get(grant.entry_id, ())
        if grant.field_name not in fields or grant.environment_names != (grant.field_name,):
            return 'unknown'
    return 'service'
