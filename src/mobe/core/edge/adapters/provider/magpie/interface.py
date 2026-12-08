"""Public construction interface for the application composition root."""

from .accounts import MagpieAccounts
from .admin import MagpieManagement
from .grants import MagpieGrantProviders
from .service import MagpieProvider

__all__ = ["MagpieAccounts", "MagpieGrantProviders", "MagpieManagement", "MagpieProvider"]
