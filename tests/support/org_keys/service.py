"""Construct a real organization service for tests using the standard peer attachment."""

from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.edge.services.forwarding.membership import attach


class OrgNetworkApp:
    _attach_org_peers = staticmethod(attach)


def make_org_network_service(**options) -> OrgNetworkService:
    return OrgNetworkService(attach=attach, **options)
