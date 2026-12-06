"""Generate wheel data from the recorded CLI help and the provider preset directory.

NATIVE_COMPATIBILITY retains historical grant spellings not advertised in CLI
help. New harness capabilities come from the declarations, not this fallback.
Only help text and preset names are inputs; no runtime installation is required.
"""

import json
import re
from runpy import run_path
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / 'tests/fixtures/agent_home_evidence/agent-home-p2-p20-20260921/probe-snapshot.json'
PRESETS = ROOT / 'gui/src/features/connections/impl/secret-entries/index.ts'
OUTPUT = ROOT / 'src/mobe/core/domain/cells/kinds/agent/secret_store/harness-credentials.json'


NATIVE_COMPATIBILITY = {
    'claude': ['CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_OAUTH_REFRESH_TOKEN'],
    'codex': ['CODEX_API_KEY'],
    'google': ['GOOGLE_API_KEY'],
}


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
    fields = set().union(*credentials.values())
    services = set(credentials) | set(presets) | {c.provider for tier in tiers.values() for c in tier if c.provider}
    services.update(f.removesuffix('_API_KEY').lower().replace('_', '-') for f in fields if f.endswith('_API_KEY'))
    return {'harnesses': credentials, 'services': sorted(services)}


if __name__ == '__main__':
    OUTPUT.write_text(json.dumps(declared_catalog(), indent=2, sort_keys=True) + '\n')
