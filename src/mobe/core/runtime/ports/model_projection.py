"""Private local gateway configuration scoped to an agent's member and harness.

A bound member keeps one folder per harness, ``harness/<member digest>/<harness>``.
It does not depend on the model or the binding, so changing either, or moving the
agent to another machine, needs no rename. The member key is a fixed value for the
agent's own member, whose launch name is the agent's name; an address loses its
owner and machine segments; any other member uses its name, which has no rename.

Older versions kept the data under ``model-launch``, in a folder named after the
member, harness, model and binding. ``binding_directory`` only looks: it answers
that old folder until it has been moved. The move is one atomic rename, made by
``execution_directory`` when a program is about to start, so after the checks that
no earlier program of the member runs. A resumable launch has been admitted against
its saved row before that, with the same member, harness, model and binding, so its
own fields name the saved row's folder. A program that is already running is adopted
through ``adopted_directory``, which moves nothing.
"""

import hashlib
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlsplit

from mobe.kernel import parse_agent_uri, secure_private_directory, write_private_file_atomic


def execution_directory(spec, launch) -> Path:
    """The folder for a program about to start, moved from the old place if needed."""
    current, old = _directories(spec, _agent_home(spec, launch))
    if _waits_for_move(current, old):
        try:
            secure_private_directory(current.parent, create=True)
            old.rename(current)
        except OSError as error:
            raise RuntimeError(f'Cannot move the harness data of {spec.name} from {old} to {current}: {error}. '
                               'The old folder is unchanged; fix the cause and start again.') from error
    return secure_private_directory(current, create=True)


def adopted_directory(spec, launch) -> Path:
    """The folder a program that is already running was started with."""
    return binding_directory(spec, _agent_home(spec, launch))


def binding_directory(spec, agent_home) -> Path:
    """The folder that holds the member's data now; creates and moves nothing."""
    current, old = _directories(spec, agent_home)
    return old if _waits_for_move(current, old) else current


def takeover_pending(spec, agent_home) -> bool:
    return _waits_for_move(*_directories(spec, agent_home))


def _waits_for_move(current, old):
    return not current.exists() and old.is_dir()


def _agent_home(spec, launch):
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
    return agent_home


def _directories(spec, agent_home):
    agent_home = secure_private_directory(agent_home)
    if spec.model_binding is None:
        raise ValueError('Model execution requires a pinned binding')
    member = spec.member or spec.name
    address = parse_agent_uri(member)
    key = ['own'] if member == spec.name else ['member', member] if address is None else ['address', address[2]]
    current = agent_home / 'harness' / _digest(key) / spec.harness
    old = agent_home / 'model-launch' / _digest([member, spec.harness, spec.model, spec.model_binding['bindingRef']])
    if current.resolve() != current or old.resolve() != old:
        raise ValueError('Model execution directory must reside in the private agent home')
    return current, old


def _digest(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def write_settings(directory: Path, name: str, values: dict) -> Path:
    path = directory / name
    write_private_file_atomic(path, json.dumps(values, ensure_ascii=False).encode())
    return path
