"""Internal complete-child-environment value objects for P1a.

Nothing in this module starts a process.  The types make completeness explicit
so P1b consumers can replace, rather than merge with, an ambient environment.

Decision (2026-11-26): ``BASE_CHILD_ENVIRONMENT_NAMES`` includes ``SYSTEMROOT``
so Windows worker child processes (including Node 22/24 CSPRNG initialization
under KP-134) receive it when present in the parent environment, without adding
other Windows system variables or introducing platform branches.

Decision (#1584, t1rd 2026-12-21): a member's ``mobe`` is the daemon's own
build. The member used to inherit the daemon's PATH and run whichever ``mobe``
came first there, which on a developer or mixed install is another build with
other flags and wire version. ``compose_worker_child_launch``, the one
composition every harness launch uses, therefore puts the directory of the
daemon's ``mobe`` entry point (the console script, ``mobe`` or ``mobe.exe``,
beside ``sys.executable``) first on PATH and drops its later duplicates. An interpreter without a
``mobe`` beside it leaves PATH as the daemon has it.

Decision (#2827, 2026-12-25): no key goes into a terminal, because the terminal host
stores its environment on disk. ``terminal`` leaves granted service keys and keys of
unknown purpose out, unopened, and names their entries in ``withheld_services``. Model
keys of an unbound launch are still resolved, so that the launcher refuses the start.

Decision (2026-12-25): Claude does not start for an Agent without a home of its
own. ``CLAUDE_CONFIG_DIR`` would be missing, and Claude would then use the
sign-in, settings and sessions of the computer's user.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from mobe.core.runtime.ports.interface import (
    BASE_CHILD_ENVIRONMENT_NAMES,
    GENERATED_CHILD_ENVIRONMENT_NAMES,
    GIT_ONE_SHOT_TRIPLE,
    NO_PROXY_ENVIRONMENT_NAMES,
    P2_CONTROLLED_ENVIRONMENT_NAMES,
    PROXY_ENVIRONMENT_NAMES,
    ChildEnvironmentLaunch,
    CompleteChildEnvironment,
    apply_runtime_environment_profile,
    derived_proxy_environment,
    git_one_shot_is_valid,
    whitelist_replacement_environment,
)

_LOG = logging.getLogger(__name__)
_LOGGER = logging.getLogger(__name__)
_GIT_TRIPLE = GIT_ONE_SHOT_TRIPLE

OwnerSecrets = Callable[[str], "tuple[frozenset[str], tuple[Any, ...]] | None"]

if TYPE_CHECKING:
    from mobe.core.runtime.ports import ModelExecution
    from mobe.core.domain.cells.kinds.agent.runtime.secrets import ResolvedSecret

__all__ = [
    "BASE_CHILD_ENVIRONMENT_NAMES",
    "GENERATED_CHILD_ENVIRONMENT_NAMES",
    "GIT_ONE_SHOT_TRIPLE",
    "P2_CONTROLLED_ENVIRONMENT_NAMES",
    "CompleteChildEnvironment",
    "ChildEnvironmentLaunch",
    "apply_runtime_environment_profile",
    "build_complete_child_environment",
    "compose_worker_child_launch",
    "daemon_mobe_first",
    "resolve_agent_secrets",
    "whitelist_replacement_environment",
    "derived_proxy_environment",
    "PROXY_ENVIRONMENT_NAMES",
    "NO_PROXY_ENVIRONMENT_NAMES",
]


def resolve_agent_secrets(
    *,
    registry: Any,
    mobe_home: Path,
    agent_name: str,
    expected_grants: tuple[tuple[str, int], ...] | None = None,
    owner_secrets: OwnerSecrets | None = None,
    logical_model: bool = False,
    decision_worker: bool = False,
    terminal: bool = False,
) -> tuple[ResolvedSecret, ...]:
    """Resolve one exact inventory through the shared grant resolver.

    ``expected_grants`` binds an interactive launch token to the grant
    revisions present when its runtime context was minted. A revoke or
    replacement before acquire is a refusal, not a silent secretless launch.

    ``owner_secrets`` is the daemon's owner-key authority for this launch: it
    returns None when that authority is off, else the grant slots it holds and
    their values.  A held slot shadows the legacy grant of the same id (single
    authority); every other legacy grant resolves exactly as before.  Every
    held value is validated against the slots and the legacy inventory before
    any legacy value is read, so a malformed answer fails the launch first.
    """

    from mobe.core.domain.cells.kinds.agent.runtime.secrets import (
        SecretResolutionError,
        SecretResolver,
    )

    held = None if logical_model or owner_secrets is None else owner_secrets(agent_name)
    grants = tuple(registry.secret_inventory(agent_name))
    observed = tuple((grant.grant_id, grant.revision) for grant in grants)
    if expected_grants is not None and observed != expected_grants:
        raise SecretResolutionError("grant-changed", agent_name, "authorize")
    if terminal:
        grants = () if logical_model else tuple(
            grant for grant in grants if grant.logical_launch_purpose() == 'model')
    resolver = SecretResolver(Path(mobe_home), registry)
    if logical_model:
        service_secrets = []
        for grant in grants:
            if decision_worker and any(name.startswith("TYPESAFE_") or name == "MOBE_JEV_LAUNCH"
                                       for name in grant.environment_names):
                continue
            purpose = grant.logical_launch_purpose()
            if purpose == 'service':
                service_secrets.append(resolver.resolve(agent_name, grant.grant_id, expected_grant=grant))
            elif purpose == 'unknown':
                _LOG.warning('Skipping grant %s with unknown service purpose for logical model launch', grant.grant_id)
        return tuple(service_secrets)
    slots = frozenset() if held is None else held[0]
    kept = tuple(grant for grant in grants if grant.grant_id not in slots)
    owned = () if held is None else _owner_held(registry, agent_name, slots, held[1], kept)
    for grant in grants:
        if grant.grant_id in slots:
            _LOG.warning(
                "legacy secret grant shadowed by the owner-key authority: agent=%s grant=%s",
                agent_name, grant.grant_id,
            )
    return tuple(resolver.resolve(agent_name, grant.grant_id) for grant in kept) + owned


def _owner_held(
    registry: Any, agent_name: str, slots: frozenset[str], held: Iterable[Any], kept: Iterable[Any],
) -> tuple[ResolvedSecret, ...]:
    """Owner-key values as resolved secrets bound to the current incarnation.

    Each held value names the entity token it was unsealed for; a rebuilt agent
    is refused like a stale legacy grant.  Each grant id must be one of the
    reported slots and appear once, otherwise a legacy grant of that id would
    also be injected (two authorities for one slot).  The grant shape
    re-validates every environment name, so reserved names fail closed; a name
    from the base or generated child vocabulary, a name another held value or
    a remaining legacy grant maps, also fails closed, before the composition
    would find it.
    """

    from mobe.core.domain.cells.kinds.agent.runtime.secrets import SecretResolutionError

    entity_token = registry.require(agent_name).entity_token
    claimed = {name for grant in kept for name in grant.environment_names}
    claimed |= BASE_CHILD_ENVIRONMENT_NAMES | GENERATED_CHILD_ENVIRONMENT_NAMES
    seen: set[str] = set()
    resolved: list[ResolvedSecret] = []
    for secret in held:
        if secret.entity_token != entity_token:
            raise SecretResolutionError("grant-stale", agent_name, "owner-key")
        grant = _owner_grant(agent_name, entity_token, secret)
        names = set(grant.environment_names) if grant is not None else set()
        if (grant is None or grant.grant_id not in slots or grant.grant_id in seen
                or names & claimed):
            raise SecretResolutionError("invalid", agent_name, "owner-key")
        seen.add(grant.grant_id)
        claimed |= names
        resolved.append(grant.with_value(secret.value))
    return tuple(resolved)


def _owner_grant(agent_name: str, entity_token: str, secret: Any) -> Any:
    """The legacy grant shape of one held value, or None when it is malformed or empty."""

    from mobe.core.domain.cells.kinds.agent.runtime.secrets import SecretGrant, SecretSource

    if not isinstance(secret.value, str) or not secret.value:
        return None
    try:
        return SecretGrant(
            actor=agent_name,
            entity_token=entity_token,
            grant_id=secret.grant_id,
            source=SecretSource.USER_PROVIDER,
            entry_id=secret.entry_id,
            field_name=None,
            environment_names=tuple(secret.environment_names),
            revision=secret.revision,
        )
    except (TypeError, ValueError):
        return None


def build_complete_child_environment(
    *,
    base: Mapping[str, str],
    generated: Mapping[str, str],
    secrets: Iterable[ResolvedSecret] = (),
    model_service_environment: Mapping[str, str] | None = None,
) -> CompleteChildEnvironment:
    """Construct from approved base, daemon-generated, and granted values only.

    There is intentionally no default and no read of ``os.environ``.  The Git
    one-shot override is accepted only as the exact approved three-key group,
    with count one and an ``insteadOf`` key; broader ``GIT_CONFIG_*`` input is
    outside the vocabulary.
    """

    if any(name not in BASE_CHILD_ENVIRONMENT_NAMES for name in base):
        raise ValueError("base child environment contains an unapproved name")
    if any(name not in GENERATED_CHILD_ENVIRONMENT_NAMES for name in generated):
        raise ValueError("generated child environment contains an unapproved name")
    git_names = _GIT_TRIPLE.intersection(base)
    if git_names and git_names != _GIT_TRIPLE:
        raise ValueError("Git one-shot environment must contain the complete triple")
    if git_names:
        if base["GIT_CONFIG_COUNT"] != "1":
            raise ValueError("Git one-shot environment count must be one")
        key = base["GIT_CONFIG_KEY_0"]
        if not key.startswith("url.") or not key.endswith(".insteadOf"):
            raise ValueError("Git one-shot environment key is not approved")
        if not base["GIT_CONFIG_VALUE_0"]:
            raise ValueError("Git one-shot environment source must not be blank")

    secrets = tuple(secrets)
    route_admitted = bool(model_service_environment)
    if model_service_environment is not None and (
        not any(secret.route is not None for secret in secrets)
        or any(name != "MOBE_OPENAI_BASE_URL" for name in model_service_environment)
    ):
        raise ValueError("model service routing has no supported granted route")
    base = {**base, **(model_service_environment or {})}
    combined: dict[str, str] = {}
    for mapping in (base, generated):
        for name, value in mapping.items():
            if not isinstance(value, str):
                raise TypeError("child environment values must be strings")
            if name in combined:
                raise ValueError("child environment name is mapped twice")
            combined[name] = value
    for resolved in secrets:
        values = resolved.environment(route_admitted=True) if route_admitted else resolved.environment()
        for name, value in values.items():
            if name in combined:
                raise ValueError("secret environment name conflicts with another mapping")
            combined[name] = value
    git_names = _GIT_TRIPLE.intersection(combined)
    if git_names and git_names != _GIT_TRIPLE:
        raise ValueError("Git one-shot environment must contain the complete triple")
    if git_names and not git_one_shot_is_valid(combined):
        raise ValueError("Git one-shot environment is not approved")
    return CompleteChildEnvironment(tuple(sorted(combined.items())))


def daemon_mobe_directory() -> str | None:
    """The directory of the daemon's own ``mobe`` entry point, if it has one."""

    directory = Path(sys.executable).parent
    for name in ("mobe", "mobe.exe"):
        if os.access(directory / name, os.X_OK):
            return str(directory)
    return None


def daemon_mobe_first(path: str) -> str:
    """``path`` with the daemon's ``mobe`` directory first and only once."""

    directory = daemon_mobe_directory()
    if directory is None:
        return path
    rest = [entry for entry in path.split(os.pathsep) if entry != directory] if path else []
    return os.pathsep.join((directory, *rest))


def compose_worker_child_launch(
    *,
    registry: Any,
    mobe_home: Path,
    channel: Any,
    environ: Mapping[str, str],
    agent_name: str,
    harness: str | None = None,
    owner_secrets: OwnerSecrets | None = None,
    model_service_admission: Callable[[tuple[ResolvedSecret, ...]], Mapping[str, str]] | None = None,
    model_execution: ModelExecution | None = None,
    terminal: bool = False,
) -> ChildEnvironmentLaunch:
    """The daemon-side composition of one worker's complete environment (B1).

    One implementation shared by the daemon wiring and the tests that pin
    it: generated values from the worker channel's daemon-authority
    identity (now including node/owner) plus the agent's home directory;
    secret values only from the agent's explicit grants via the P1a
    resolver; BASE from the daemon's own current values for the approved
    names ("P1 保留现用真实 HOME/PATH", T16).  The Git one-shot triple
    passes only as a complete valid group; a partial group is dropped so
    the global gitconfig path stays available.  Any resolution failure
    propagates — the worker start fails loudly; there is no ambient
    fallback and no silent secretless continuation.

    Proxy names come from the daemon's own environment plus the
    ``all_proxy`` derivation; mobe has no proxy setting of its own for
    workers (owner 2026-11-27, design item 21).  A bound launch adds the
    gateway host and the loopback names to ``NO_PROXY``/``no_proxy``.

    ``owner_secrets`` is passed through to :func:`resolve_agent_secrets`.
    """

    from mobe.core.runtime.agent.home.provisioner  import AgentHomeError
    resolved = resolve_agent_secrets(registry=registry, mobe_home=mobe_home, agent_name=agent_name,
                                     owner_secrets=owner_secrets, logical_model=model_execution is not None,
                                     decision_worker=harness == "jev", terminal=terminal)
    withheld = ()
    if terminal:
        withheld = tuple(sorted({
            grant.entry_id for grant in (*registry.secret_inventory(agent_name), *(item.grant for item in resolved))
            if grant.logical_launch_purpose() != 'model'
        }))
        resolved = tuple(item for item in resolved if item.grant.logical_launch_purpose() == 'model')
    generated = dict(channel.identity_environment())
    claude_executable = shutil.which("claude")
    if claude_executable:
        generated["MOBE_CLAUDE_EXECUTABLE"] = claude_executable
        _LOGGER.info("系统 claude 路径: %s", claude_executable)
    selected_harness = harness or registry.require(agent_name).preferred_harness
    try:
        generated["MOBE_AGENT_DIR"] = str(
            registry.home_receipt(agent_name).path
        )
    except AgentHomeError as error:
        if selected_harness == "claude":
            raise ValueError("claude needs the private home of this agent, and it does not exist") from error
        # A home that has not been provisioned yet (a legacy agent whose
        # first start under P1a has not run the actor-path ensure_home) is
        # an honest ABSENCE of optional discovery info, not a start
        # failure: with no home there can be no grants (the write path
        # requires the receipt), so nothing is being silently skipped.
        # Every other home error still propagates loudly.
        if resolved:
            raise
    runtime_context = getattr(channel, "runtime_context", None)
    runtime_environment = (
        {} if runtime_context is None else runtime_context.environment()
    )
    base = {
        name: environ[name]
        for name in BASE_CHILD_ENVIRONMENT_NAMES
        if name in environ
        and name not in GIT_ONE_SHOT_TRIPLE
        and name not in runtime_environment
        and not (
            runtime_context is not None
            and name in P2_CONTROLLED_ENVIRONMENT_NAMES
        )
    }
    if model_execution is None and runtime_context is None and selected_harness == "claude":
        from mobe.core.runtime.agent.home.native_credential import prepare_legacy_claude_native_root

        # Never inherit an ambient selector, even when no native login exists.
        base.pop("CLAUDE_CONFIG_DIR", None)
        native, _ = prepare_legacy_claude_native_root(Path(generated["MOBE_AGENT_DIR"]))
        generated["CLAUDE_CONFIG_DIR"] = str(native)
    if (
        GIT_ONE_SHOT_TRIPLE.intersection(environ) == GIT_ONE_SHOT_TRIPLE
        and git_one_shot_is_valid(environ)
    ):
        for name in GIT_ONE_SHOT_TRIPLE:
            base[name] = environ[name]
    base["PATH"] = daemon_mobe_first(base.get("PATH", ""))
    for name, value in derived_proxy_environment(environ).items():
        base.setdefault(name, value)
    if model_execution is not None:
        host = urlsplit(model_execution.gateway_url).hostname
        if host is None:
            raise ValueError("model gateway has no host")
        exclusions = [
            entry.strip() for name in NO_PROXY_ENVIRONMENT_NAMES
            for entry in base.get(name, "").split(",") if entry.strip()
        ]
        exclusions.extend((host, "127.0.0.1", "localhost", "::1"))
        no_proxy = ",".join(dict.fromkeys(exclusions))
        base.update(dict.fromkeys(NO_PROXY_ENVIRONMENT_NAMES, no_proxy))
    generated.update(runtime_environment)
    complete = build_complete_child_environment(
        base=base, generated=generated, secrets=resolved,
        model_service_environment=(None if model_service_admission is None
                                   else model_service_admission(resolved) or None),
    )
    if runtime_context is not None and runtime_context.shared_credential is not None:
        from mobe.core.domain.cells.kinds.agent.runtime.context  import validate_shared_credential_environment

        validate_shared_credential_environment(
            runtime_context,
            (
                name
                for secret in resolved
                for name in secret.grant.environment_names
            ),
        )
    from .native_imports.launch import capture_native_auth_launch

    native_auth_launch = None
    if (model_execution is None and selected_harness in {"claude", "codex", "pi", "agy"}
            and "MOBE_AGENT_DIR" in generated):
        native_auth_launch = capture_native_auth_launch(
            Path(generated["MOBE_AGENT_DIR"]), selected_harness,
            import_record=registry.native_credential_import_record(agent_name),
        )
    return ChildEnvironmentLaunch(
        model_execution=model_execution,
        environment=complete,
        actor=channel.actor,
        withheld_services=withheld,
        managed_creation=(
            registry.require(agent_name).capabilities.get("creationOrigin")
            == "managed-launch"
        ),
        grants=tuple(
            (secret.grant.grant_id, secret.grant.revision)
            for secret in resolved
        ),
        runtime_context=runtime_context,
        agent_home_profile_applied=runtime_context is not None,
        native_auth_launch=native_auth_launch,
    )
