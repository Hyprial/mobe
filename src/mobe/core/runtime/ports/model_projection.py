"""Private local gateway configuration scoped to an agent's member and logical model."""

import hashlib
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlsplit

from mobe.kernel import secure_private_directory, write_private_file_atomic


def execution_directory(spec, launch) -> Path:
    execution = launch.model_execution
    endpoint = urlsplit(execution.gateway_url)
    if (endpoint.scheme != 'http' or endpoint.username is not None or endpoint.password is not None
            or endpoint.path or endpoint.query or endpoint.fragment or not endpoint.port
            or not ipaddress.ip_address(endpoint.hostname).is_loopback):
        raise ValueError('Model execution requires a loopback gateway')
    if execution.model_id != spec.model or spec.model_provider is not None:
        raise ValueError('Model execution differs from the bound model')
    agent_home = Path(launch.environment.for_exec().get('MOBE_AGENT_DIR', ''))
    if not agent_home.is_absolute():
        raise ValueError('Model execution requires an agent home')
    return secure_private_directory(binding_directory(spec, agent_home), create=True)


def binding_directory(spec, agent_home):
    agent_home = secure_private_directory(agent_home)
    if spec.model_binding is None:
        raise ValueError('Model execution requires a pinned binding')
    identity = [spec.member or spec.name, spec.harness, spec.model, spec.model_binding['bindingRef']]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    directory = agent_home / 'model-launch' / digest
    if directory.resolve() != directory:
        raise ValueError('Model execution directory must reside in the private agent home')
    return directory


def write_settings(directory: Path, name: str, values: dict) -> Path:
    path = directory / name
    write_private_file_atomic(path, json.dumps(values, ensure_ascii=False).encode())
    return path
