"""Environment fields admitted to a daemon-owned interactive harness.

A gateway URL must point at loopback; anything else refuses the start.

``NO_PROXY``/``no_proxy`` name hosts to reach directly, so other hosts are
normal there and never refuse a start.  A value that could carry a credential
(``_NO_PROXY_REFUSED``) is not passed on, and the start result says so without
quoting it.  A variable that is set always reaches the program with the three
local addresses, so local services are never sent to a proxy.
"""

import logging
from collections.abc import Mapping
from urllib.parse import urlsplit

_GATEWAY_URLS = frozenset({
    "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "MOBE_ANTHROPIC_BASE_URL",
    "MOBE_OPENAI_BASE_URL",
})
_NO_PROXY = ("NO_PROXY", "no_proxy")
_NO_PROXY_REFUSED = ("://", "@", "?", "#", "\r", "\n")
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
_LOOPBACK = frozenset(_LOCAL_HOSTS)
_LOG = logging.getLogger(__name__)
_RUNTIME_NAMES = frozenset({
    "PATH", "SYSTEMROOT", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
    "TERM", "COLORTERM", "TERM_PROGRAM", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
    "XDG_DATA_HOME", "XDG_STATE_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
    "PI_CODING_AGENT_DIR",
    "MOBE_HOME", "HARNESS_STATE_DIR", "MOBE_AGENT_DIR", "MOBE_AGENT_SESSION",
    "MOBE_WORKER_ACTOR", "MOBE_WORKER_SESSION_REF", "MOBE_WORKER_SESSION_REF_FILE",
    "MOBE_MANAGED_WORKER", "MOBE_OWNER", "MOBE_NODE_ID", "MOBE_CLAUDE_EXECUTABLE",
})


def safe_gateway_setting(name: str, value: str) -> bool:
    if name in _NO_PROXY:
        return not any(part in value for part in _NO_PROXY_REFUSED)
    if name not in _GATEWAY_URLS or any(
        char.isspace() or ord(char) < 32 or char in "\\?#" for char in value
    ):
        return False
    try:
        url = urlsplit(value)
        port = url.port
        return (
            url.scheme in {"http", "https"}
            and url.hostname in _LOOPBACK
            and url.username is None
            and url.password is None
            and url.path in {"", "/", "/v1", "/v1/"}
            and not url.netloc.endswith(":")
            and (port is None or port > 0)
        )
    except ValueError:
        return False


def project_interactive_environment(
    environment: Mapping[str, str], *, include_runtime: bool
) -> dict[str, str]:
    projected = {
        name: value for name, value in environment.items()
        if include_runtime and name in _RUNTIME_NAMES
    }
    for name in _GATEWAY_URLS:
        value = environment.get(name)
        if not value:
            continue
        if not safe_gateway_setting(name, value):
            raise ValueError("interactive gateway settings must refer to loopback without credentials")
        projected[name] = value
    for name in _NO_PROXY:
        value = environment.get(name)
        if not value:
            continue
        kept = value.split(",") if safe_gateway_setting(name, value) else []
        hosts = (host.strip() for host in (*kept, *_LOCAL_HOSTS))
        projected[name] = ",".join(dict.fromkeys(filter(None, hosts)))
    return projected


def no_proxy_warnings(environment: Mapping[str, str]) -> tuple[str, ...]:
    """Say which proxy variables were not passed on, never their values."""
    refused = tuple(
        name for name in _NO_PROXY
        if environment.get(name) and not safe_gateway_setting(name, environment[name])
    )
    for name in refused:
        _LOG.warning("%s was not passed to the Agent: it may carry a credential", name)
    return tuple(
        f"{name} was not passed to the Agent, because it contains ://, @, ?, # or a line break and may carry a password."
        for name in refused
    )
