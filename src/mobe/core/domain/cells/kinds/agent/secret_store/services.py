"""Classify legacy grant metadata before a logical model launch opens any values."""

from importlib.resources import files
import json
from typing import Literal

from ..runtime.secrets import SecretGrant, SecretSource


_catalog = json.loads(files(__package__).joinpath('harness-credentials.json').read_bytes())
_MODEL_FIELDS = frozenset().union(*_catalog['harnesses'].values())
_MODEL_SERVICES = frozenset(_catalog['services'])
SERVICE_FIELDS = {
    'forgejo': ('FORGEJO_BASE_URL', 'FORGEJO_TOKEN'),
    'cloudflare-r2': ('CLOUDFLARE_ACCOUNT_ID', 'CLOUDFLARE_API_TOKEN'),
}


def logical_launch_purpose(grant: SecretGrant) -> Literal['model', 'service', 'unknown']:
    if grant.route_required or grant.field_name in _MODEL_FIELDS or _MODEL_FIELDS.intersection(grant.environment_names):
        return 'model'
    if grant.entry_id.lower() in _MODEL_SERVICES and (grant.field_name or '').lower() in {'key', 'apikey', 'api_key'}:
        return 'model'
    if grant.source is SecretSource.USER_PROVIDER:
        fields = SERVICE_FIELDS.get(grant.entry_id, ())
        if grant.field_name not in fields or grant.environment_names != (grant.field_name,):
            return 'unknown'
    return 'service'
