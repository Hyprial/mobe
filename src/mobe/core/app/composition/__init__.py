"""AgentSessionDomains: the agent/session actor domain facade composed at daemon startup."""

from __future__ import annotations

from pathlib import Path
from threading import Lock
from weakref import WeakValueDictionary

from mobe.core.edge.adapters.provider.magpie.interface import MagpieAccounts, MagpieGrantGateways, MagpieManagement, MagpieMutationPolicy, MagpieProvider
from mobe.core.runtime.ports import ModelProviderPort

from .events import (  # noqa: F401
    CorrelatedDomainEvents,
    DomainCommandError,
    _AGENT_RECEIPT_NAMESPACE,
    _EventT,
    _check_domain_receipt,
)
from .domains import (  # noqa: F401
    AgentSessionDomains,
)
from .ports import (  # noqa: F401
    LarkDesiredStatePort,
    LarkPortClient,
    lark_human_alarm_legs,
)
from .harness_ports import (  # noqa: F401
    HarnessPortClient,
)
from .views import (  # noqa: F401
    AgentDirectoryFacade,
    AgentIdentityProjectionView,
    AgentLivenessProjectionFacade,
    _agent,
    _binding,
    _capability_pairs,
    _harness_pairs,
    harness_launch_projection,
)

_MUTATION_POLICIES_GUARD = Lock()
_MUTATION_POLICIES: WeakValueDictionary[Path, MagpieMutationPolicy] = WeakValueDictionary()


def _grant_ledger(state_dir: Path) -> Path:
    return Path(state_dir) / "service-grants" / "gateway-ledger.json"


def _magpie_service(state_dir: Path) -> MagpieProvider:
    return MagpieProvider(state_dir / "model-provider")


def _mutation_policy(state_dir: Path) -> MagpieMutationPolicy:
    key = Path(state_dir).resolve(strict=False)
    ledger = _grant_ledger(state_dir)
    with _MUTATION_POLICIES_GUARD:
        policy = _MUTATION_POLICIES.get(key)
        if policy is None:
            policy = MagpieMutationPolicy(ledger)
            _MUTATION_POLICIES[key] = policy
        return policy


def build_model_provider(state_dir: Path) -> ModelProviderPort:
    """Create the runtime port without starting a service or opening credentials."""
    return MagpieProvider(state_dir / "model-provider")


def build_provider_accounts(state_dir: Path) -> MagpieAccounts:
    return MagpieAccounts(
        MagpieManagement(_magpie_service(state_dir)),
        policy=_mutation_policy(state_dir),
    )


def build_model_gateway(state_dir: Path):
    """Create the runtime gateway handle for daemon-side model completions."""
    return _magpie_service(state_dir)


def build_grant_gateways(state_dir: Path) -> MagpieGrantGateways:
    ledger = _grant_ledger(state_dir)
    return MagpieGrantGateways(
        MagpieManagement(_magpie_service(state_dir)),
        ledger,
        policy=_mutation_policy(state_dir),
    )


__all__ = [
    "build_grant_gateways",
    "build_model_gateway",
    "build_provider_accounts",
    "build_model_provider",
    "AgentSessionDomains", "AgentDirectoryFacade", "AgentIdentityProjectionView",
    "AgentLivenessProjectionFacade", "CorrelatedDomainEvents", "DomainCommandError",
    "HarnessPortClient", "LarkDesiredStatePort", "LarkPortClient", "harness_launch_projection",
    "lark_human_alarm_legs",
]
