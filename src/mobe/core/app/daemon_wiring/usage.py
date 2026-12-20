"""Compose the optional business usage collector above the daemon."""

from mobe.core.app.usage.collection import usage_collection_disabled

from mobe.core.app.usage.actor import UsageAuthority
from mobe.core.app.application.netendpoints.endpoints import network_isolated_from_environment


def usage_factory():
    """Do not allocate collectors for disabled or network-isolated startup."""
    if network_isolated_from_environment() or usage_collection_disabled():
        return None
    return UsageAuthority()
