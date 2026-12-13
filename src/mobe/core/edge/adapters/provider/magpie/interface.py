"""Public construction interface for the application composition root."""

from .accounts import MagpieAccounts
from .admin import MagpieManagement
from .grants import MagpieGrantGateways, MagpieGrantProviders, MagpieMutationPolicy
from .service import MagpieProvider

__all__ = [
    "MagpieAccounts",
    "MagpieGrantGateways",
    "MagpieGrantProviders",
    "MagpieManagement",
    "MagpieMutationPolicy",
    "MagpieProvider",
]
