"""Private local gateway configuration scoped to an agent's member and harness.

A bound member keeps one folder per harness, ``harness/<member digest>/<harness>``.
It does not depend on the model or the binding, so changing either, or moving the
agent to another machine, needs no rename. The member key is a fixed value for the
agent's own member, whose launch name is the agent's name; any other member uses
its full name or address. An address is not shortened: a Cell may list two that
differ only in owner or machine, and they must not share a folder. A move to
another machine changes such an address, so it renames that folder.

Older versions kept the data under ``model-launch``, in a folder named after the
member, harness, model and binding. ``binding_directory`` only looks: it answers
that old folder until it has been moved. The move is one atomic rename, made by
``execution_directory`` when a program is about to start, so after the checks that
no earlier program of the member runs. The launch can ask for the old folder instead
(``keep_folder``): when that is not certain, or when both folders have content and
the conversation to resume lies in the old one (``older_directory``). An empty new
folder holds nothing and does not count. A folder that cannot be read is never taken
for a missing or empty one: the ``OSError`` stops the start. A resumable launch has been admitted against
its saved row before that, with the same member, harness, model and binding, so its
own fields name the saved row's folder. A program that is already running is adopted
through ``adopted_directory`` in the folder recorded when it started. Without a
record an older version started it, and older versions knew only the old folder;
after a return to an older version both folders can exist.
"""

import hashlib
import ipaddress
import json
import os
import stat
from pathlib import Path
from urllib.parse import urlsplit

from mobe.kernel import secure_private_directory, write_private_file_atomic


def execution_directory(spec, launch) -> Path:
    """The folder for a program about to start, moved from the old place if needed."""
    current, old = _directories(spec, _agent_home(spec, launch))
    if launch.model_execution.keep_folder:
        return secure_private_directory(old)
    if _waits_for_move(current, old):
        try:
            secure_private_directory(current.parent, create=True)
            if current.exists():
                current.rmdir()
            old.rename(current)
        except OSError as error:
            raise RuntimeError(f'Cannot move the harness data of {spec.name} from {old} to {current}: {error}. '
                               'The old folder is unchanged; fix the cause and start again.') from error
    return secure_private_directory(current, create=True)


def adopted_directory(spec, launch, recorded: str | None) -> Path:
    """The folder a program that is already running was started with."""
    current, old = _directories(spec, _agent_home(spec, launch))
    if recorded is None:
        return old
    if recorded not in (str(current), str(old)):
        raise RuntimeError('The running member uses another harness folder')
    return Path(recorded)


def binding_directory(spec, agent_home) -> Path:
    """The folder that holds the member's data now; creates and moves nothing."""
    current, old = _directories(spec, agent_home)
    return old if _waits_for_move(current, old) else current


def older_directory(spec, agent_home) -> Path | None:
    """The old folder, if it was left behind because the new one already had content."""
    current, old = _directories(spec, agent_home)
    return old if _is_folder(old) and not _waits_for_move(current, old) else None


def takeover_pending(spec, agent_home) -> bool:
    return takeover(spec, agent_home) is not None


def takeover(spec, agent_home) -> tuple[Path, Path] | None:
    """The old folder and the present one, while the data is still in the old one."""
    current, old = _directories(spec, agent_home)
    return (old, current) if _waits_for_move(current, old) else None


def _waits_for_move(current, old):
    return _is_folder(old) and not _content(current)


def _is_folder(path):
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except FileNotFoundError:
        return False


def _content(folder):
    try:
        return os.listdir(folder)
    except FileNotFoundError:
        return []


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
    name = _digest(['own']) if member == spec.name else member_folder_name(member)
    current = agent_home / 'harness' / name / spec.harness
    old = agent_home / 'model-launch' / _digest([member, spec.harness, spec.model, spec.model_binding['bindingRef']])
    if current.resolve() != current or old.resolve() != old:
        raise ValueError('Model execution directory must reside in the private agent home')
    return current, old


def member_folder_name(member: str) -> str:
    """The folder below ``harness`` of a member other than the agent's own."""
    return _digest(['member', member])


def _digest(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def write_settings(directory: Path, name: str, values: dict) -> Path:
    path = directory / name
    write_private_file_atomic(path, json.dumps(values, ensure_ascii=False).encode())
    return path
