# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - CompleteChildEnvironment, ChildEnvironmentLaunch, the frozen child
#   environment vocabulary constants, and the pure replacement/profile helpers
#   moved from core/runtime/agent/home/environment into
#   core/runtime/ports/agent_runtime so harness adapters consume them via the
#   runtime.ports public face without importing runtime.agent.impl.
# - ChildEnvironmentLaunch types its optional native_auth_launch attribute via
#   NativeAuthLaunchPort so runtime.ports stays free of runtime.agent imports.
"""Complete child-environment value objects and pure replacement helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .context import AgentRuntimeContext

__all__ = [
    "BASE_CHILD_ENVIRONMENT_NAMES",
    "GENERATED_CHILD_ENVIRONMENT_NAMES",
    "GIT_ONE_SHOT_TRIPLE",
    "NO_PROXY_ENVIRONMENT_NAMES",
    "P2_CONTROLLED_ENVIRONMENT_NAMES",
    "PROXY_ENVIRONMENT_NAMES",
    "ChildEnvironmentLaunch",
    "CompleteChildEnvironment",
    "NativeAuthLaunchPort",
    "apply_runtime_environment_profile",
    "derived_proxy_environment",
    "git_one_shot_is_valid",
    "whitelist_replacement_environment",
]

BASE_CHILD_ENVIRONMENT_NAMES = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "HOME",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "PI_CODING_AGENT_DIR",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS",
        "MOBE_OPENAI_BASE_URL",
        "MOBE_ANTHROPIC_BASE_URL",
        "TERM",
        "COLORTERM",
        "TERM_PROGRAM",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "SSH_AUTH_SOCK",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_VALUE_0",
        "FAKE_PI_MODE",
        "FAKE_PI_LOG",
        "FAKE_PI_ARGV_LOG",
        "FAKE_CLAUDE_MODE",
    }
)

GENERATED_CHILD_ENVIRONMENT_NAMES = frozenset(
    {
        "MOBE_HOME",
        "HARNESS_STATE_DIR",
        "MOBE_AGENT_DIR",
        "MOBE_WORKER_ACTOR",
        "MOBE_WORKER_SESSION_REF",
        "MOBE_WORKER_SESSION_REF_FILE",
        "MOBE_AGENT_SESSION",
        "MOBE_CLAUDE_EXECUTABLE",
        "MOBE_NODE_ID",
        "MOBE_OWNER",
        "MOBE_MANAGED_WORKER",
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "PI_CODING_AGENT_DIR",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_VALUE_0",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_SSH_COMMAND",
        "SSH_AUTH_SOCK",
        "MOBE_TOOL_PROFILE_ID",
        "MOBE_TEA_LOGIN",
    }
)

P2_CONTROLLED_ENVIRONMENT_NAMES = frozenset(
    {
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "PI_CODING_AGENT_DIR",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_SSH_COMMAND",
        "SSH_AUTH_SOCK",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_VALUE_0",
        "MOBE_TOOL_PROFILE_ID",
        "MOBE_TEA_LOGIN",
    }
)

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_GIT_TRIPLE = frozenset(
    {"GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"}
)
GIT_ONE_SHOT_TRIPLE = _GIT_TRIPLE
_SCHEME_PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
PROXY_ENVIRONMENT_NAMES = ("ALL_PROXY", "all_proxy", *_SCHEME_PROXY_NAMES)
NO_PROXY_ENVIRONMENT_NAMES = ("NO_PROXY", "no_proxy")


class NativeAuthLaunchPort(Protocol):
    """Per-launch native authentication selection and confirmation seam."""

    @property
    def snapshot(self) -> Any: ...

    def select(self, native_root: Path | None) -> None: ...

    def confirm(self, at_ms: int) -> None: ...


def git_one_shot_is_valid(source: Mapping[str, str]) -> bool:
    """Whether ``source`` carries the exact approved one-shot Git group."""

    return (
        source.get("GIT_CONFIG_COUNT") == "1"
        and str(source.get("GIT_CONFIG_KEY_0", "")).startswith("url.")
        and str(source.get("GIT_CONFIG_KEY_0", "")).endswith(".insteadOf")
        and bool(source.get("GIT_CONFIG_VALUE_0"))
    )


@dataclass(frozen=True, slots=True)
class CompleteChildEnvironment:
    """A complete replacement mapping; values are deliberately not repr'd."""

    _items: tuple[tuple[str, str], ...] = field(repr=False)

    def __post_init__(self) -> None:
        names = [name for name, _value in self._items]
        if len(names) != len(set(names)):
            raise ValueError("complete child environment has duplicate names")
        if any(not _ENV_NAME.fullmatch(name) for name in names):
            raise ValueError("complete child environment has an invalid name")

    def for_exec(self) -> dict[str, str]:
        """Return a detached complete mapping for a future exec consumer."""

        return dict(self._items)

    @property
    def names(self) -> frozenset[str]:
        return frozenset(name for name, _value in self._items)


@dataclass(frozen=True, slots=True)
class ChildEnvironmentLaunch:
    """A complete child environment plus its completion-receipt provenance."""

    environment: CompleteChildEnvironment
    actor: str
    grants: tuple[tuple[str, int], ...] = ()
    runtime_context: AgentRuntimeContext | None = field(
        default=None, repr=False, compare=False
    )
    agent_home_profile_applied: bool = field(
        default=False, repr=False, compare=False
    )
    managed_creation: bool = False
    withheld_services: tuple[str, ...] = ()
    native_auth_launch: NativeAuthLaunchPort | None = field(
        default=None, repr=False, compare=False
    )
    model_execution: Any = field(
        default=None, repr=False, compare=False, kw_only=True
    )


def derived_proxy_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Per-scheme proxy names filled from ``ALL_PROXY``/``all_proxy`` when absent."""

    source = environ.get("ALL_PROXY") or environ.get("all_proxy")
    if not source or not source.lower().startswith(("http://", "https://")):
        return {}
    if any(environ.get(name) for name in _SCHEME_PROXY_NAMES):
        return {}
    return {name: source for name in _SCHEME_PROXY_NAMES}


def apply_runtime_environment_profile(
    environ: Mapping[str, str],
    runtime_environment: Mapping[str, str] | None,
    *deltas: Mapping[str, str],
) -> dict[str, str]:
    """Build a CLI/PTY environment with an optional P2 controlled profile."""

    if runtime_environment is None:
        return whitelist_replacement_environment(environ, *deltas)
    if any(
        name not in P2_CONTROLLED_ENVIRONMENT_NAMES
        for name in runtime_environment
    ):
        raise ValueError("runtime environment contains an unapproved profile name")
    runtime_git_names = GIT_ONE_SHOT_TRIPLE.intersection(runtime_environment)
    if runtime_git_names and (
        runtime_git_names != GIT_ONE_SHOT_TRIPLE
        or not git_one_shot_is_valid(runtime_environment)
    ):
        raise ValueError("runtime Git one-shot environment is not approved")
    filtered = {
        name: value
        for name, value in environ.items()
        if name not in P2_CONTROLLED_ENVIRONMENT_NAMES
    }
    return whitelist_replacement_environment(
        filtered, runtime_environment, *deltas
    )


def whitelist_replacement_environment(
    environ: Mapping[str, str],
    *deltas: Mapping[str, str],
) -> dict[str, str]:
    """The B2 spawn-site replacement for ``{**os.environ, **delta}``."""

    combined: dict[str, str] = {}
    for name in BASE_CHILD_ENVIRONMENT_NAMES:
        if name in environ and name not in GIT_ONE_SHOT_TRIPLE:
            combined[name] = environ[name]
    for name in GENERATED_CHILD_ENVIRONMENT_NAMES:
        if name in environ and name not in GIT_ONE_SHOT_TRIPLE:
            combined[name] = environ[name]
    for name, value in derived_proxy_environment(environ).items():
        combined.setdefault(name, value)
    if (
        GIT_ONE_SHOT_TRIPLE.intersection(environ) == GIT_ONE_SHOT_TRIPLE
        and git_one_shot_is_valid(environ)
    ):
        for name in GIT_ONE_SHOT_TRIPLE:
            combined[name] = environ[name]
    for delta in deltas:
        for name, value in delta.items():
            if not isinstance(value, str):
                raise TypeError("environment values must be strings")
            combined[name] = value
    return combined
