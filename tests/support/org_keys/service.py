"""Construct a real organization service for tests using the standard peer attachment."""

from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.edge.services.forwarding.membership import attach
from mobe.core.edge.services.tailnet import RemovalJournal


class OrgNetworkApp:
    _attach_org_peers = staticmethod(attach)
    _removal_journal = RemovalJournal

    @property
    def _orgfs_runtime(self):
        """The attached runtime: the saved-create answer reads it instead of building another."""
        return getattr(self, "_runtime", None)

    @_orgfs_runtime.setter
    def _orgfs_runtime(self, runtime):
        self._runtime = runtime


def make_org_network_service(**options) -> OrgNetworkService:
    network = options.get("tailnet")
    log = RemovalJournal(options["home"], network) if network is not None else None
    return OrgNetworkService(attach=attach, removals=log, **options)
