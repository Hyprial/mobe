"""Check required names and write permissions in changed PR workflows."""

from __future__ import annotations

import re
import unicodedata

import yaml
from yaml.composer import ComposerError

from scripts.ci import gate_workflow_scope as scope

WORKFLOW_PATH = re.compile(r'\.github/workflows/[^/\x00]+\.ya?ml')
REQUIRED_NAMES = frozenset({'gate', 'no-new-blocking-waits', 'contributing-rules'})
HYGIENE_WORKFLOW = '.github/workflows/contributing-rules.yml'
MAX_DEPTH = 100
MAX_TOKENS = 100_000
MAX_NODES = 20_000
MAX_TEXT = 1_000_000
JOB_FIELDS = frozenset({'permissions', 'name', 'strategy'})
COLLECTION_START = (yaml.BlockMappingStartToken, yaml.BlockSequenceStartToken,
                    yaml.FlowMappingStartToken, yaml.FlowSequenceStartToken)
COLLECTION_END = (yaml.BlockEndToken, yaml.FlowMappingEndToken, yaml.FlowSequenceEndToken)


def scan_yaml(text: str) -> None:
    if len(text) > MAX_TEXT:
        raise ValueError(f'YAML is too large (more than {MAX_TEXT} characters)')
    scope._unambiguous(text, 'workflow')
    depth = 0
    for count, token in enumerate(yaml.scan(text, Loader=yaml.SafeLoader), start=1):
        if count > MAX_TOKENS:
            raise ValueError(f'YAML is too large (more than {MAX_TOKENS} tokens)')
        if isinstance(token, yaml.TagToken):
            raise ValueError('explicit tag')
        if isinstance(token, yaml.DirectiveToken):
            raise ValueError('YAML directive')
        if isinstance(token, COLLECTION_START):
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError(f'YAML is too deep (more than {MAX_DEPTH} levels)')
        elif isinstance(token, COLLECTION_END):
            depth -= 1


def validate_nodes(root: yaml.Node) -> None:
    """Check the document graph, charging each alias use against the expansion budget."""
    remaining = MAX_NODES
    characters = MAX_TEXT
    active = set()

    def visit(node: yaml.Node, depth: int) -> None:
        nonlocal remaining, characters
        remaining -= 1
        if remaining < 0:
            raise ValueError(f'YAML is too large (more than {MAX_NODES} expanded nodes)')
        if node in active:
            raise ValueError('recursive alias')
        if depth > MAX_DEPTH:
            raise ValueError(f'YAML is too deep (more than {MAX_DEPTH} resolved levels)')
        if isinstance(node, yaml.ScalarNode):
            characters -= len(node.value)
            if characters < 0:
                raise ValueError(f'YAML is too large (more than {MAX_TEXT} expanded characters)')
            scope._unambiguous(node.value, 'workflow scalar')
            return
        active.add(node)
        if isinstance(node, yaml.MappingNode):
            keys = set()
            for key, value in node.value:
                if not isinstance(key, yaml.ScalarNode):
                    raise ValueError('expected a scalar mapping key')
                if key.value == '<<':
                    raise ValueError('merge key (<<)')
                if key.value in keys:
                    raise ValueError('duplicate key')
                keys.add(key.value)
                visit(key, depth + 1)
                visit(value, depth + 1)
        else:
            for item in node.value:
                visit(item, depth + 1)
        active.remove(node)

    visit(root, 1)


def yaml_mapping(node: yaml.Node | None, where: str) -> dict[str, yaml.Node]:
    if not isinstance(node, yaml.MappingNode):
        raise ValueError(f'expected a {where} mapping')
    return {key.value: value for key, value in node.value}


def load(text: str) -> dict:
    try:
        scan_yaml(text)
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except ComposerError as error:
        if error.context == 'expected a single document in the stream':
            raise ValueError('multiple YAML documents') from None
        problem = error.problem or ''
        if problem.startswith('found undefined alias'):
            raise ValueError('undefined alias') from None
        if (error.context or '').startswith('found duplicate anchor'):
            raise ValueError('duplicate anchor') from None
        raise ValueError('invalid YAML') from None
    except yaml.YAMLError:
        raise ValueError('invalid YAML') from None
    except RecursionError:
        raise ValueError('YAML is too deep to compose') from None
    if root is None:
        raise ValueError('empty workflow')
    validate_nodes(root)
    workflow = policy_keys(yaml_mapping(root, 'workflow'), {'permissions', 'jobs'})
    jobs = {}
    for key, node in yaml_mapping(workflow.get('jobs'), 'jobs').items():
        job = policy_keys(yaml_mapping(node, 'job'), JOB_FIELDS)
        jobs[key] = {field: scope.plain(value) for field, value in job.items() if field in JOB_FIELDS}
    permissions = scope.plain(workflow['permissions']) if 'permissions' in workflow else None
    return {'jobs': jobs, 'permissions': permissions}


def visible(value: str) -> str:
    """Fold case, width, outer whitespace and invisible format characters."""
    return scope._normalise_name(''.join(char for char in value if unicodedata.category(char) != 'Cf'))


def permission_writes(node: object) -> set[str]:
    if isinstance(node, dict):
        return {visible(name) for name, value in node.items() if visible(name) in {'checks', 'statuses'}
                and visible(scope.text(value) or '') == 'write'}
    return {'write-all'} if visible(scope.text(node) or '') == 'write-all' else set()


def reserved_names(path: str, key: str, job: dict, *, same_path: bool) -> set[tuple[str, str]]:
    names = {'job ID': scope._normalise_name(key), 'display name': scope._normalise_name(scope.text(job.get('name')) or '')}
    reserved = REQUIRED_NAMES
    if same_path and path == HYGIENE_WORKFLOW and key == 'contributing-rules':
        reserved = reserved - {'contributing-rules'}
    return {(field, name) for field, name in names.items() if name in reserved}


def policy_keys(mapping: dict, names: frozenset[str] | set[str]) -> dict:
    if any(visible(key) in names and key not in names for key in mapping):
        raise ValueError('noncanonical workflow key')
    return mapping


def problems(path: str, before_path: str, before: str | None, after: str) -> list[str]:
    try:
        same_path = path == before_path
        old = load(before) if before is not None and same_path else {'jobs': {}}
        new = load(after)
        old_jobs, new_jobs = old['jobs'], new['jobs']
        findings = []
        if permission_writes(new.get('permissions')) - permission_writes(old.get('permissions')):
            findings.append('new workflow status or check write permission')
        for key, job in new_jobs.items():
            prior = old_jobs.get(key, {})
            name = scope.text(job.get('name'))
            if 'name' in job and name is None:
                raise ValueError('expected a scalar job name')
            if any(unicodedata.category(char) == 'Cf' for label in (key, name or '') for char in label):
                findings.append(f'job {key!r} has a Unicode format character in its name')
            collisions = reserved_names(path, key, job, same_path=same_path)
            if key in old_jobs:
                collisions -= reserved_names(path, key, prior, same_path=True)
            for field, required in sorted(collisions):
                findings.append(f'job {key!r} uses required check name {required} in its {field}')
            name_inputs = ('name', 'strategy')
            if name and '${{' in name and any(job.get(field) != prior.get(field) for field in name_inputs):
                findings.append(f'job {key!r} has a new or changed display-name expression')
            if permission_writes(job.get('permissions')) - permission_writes(prior.get('permissions')):
                findings.append(f'job {key!r} adds a status or check write permission')
        return [f'{path!r}: {finding}' for finding in findings]
    except ValueError as error:
        return [f'{path!r}: cannot read workflow for required check policy: {error}. '
                'Please write it plainly or ask the owner to merge.']
