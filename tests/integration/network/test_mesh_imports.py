"""Check imports in a fresh interpreter before daemon fixtures load any network code."""

from importlib.abc import MetaPathFinder
from pathlib import Path
import subprocess
import sys


class RejectProductionNetwork(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        for prefix in (
            'mobe.core.edge.adapters.transport.network.tailcat',
            'mobe.core.edge.services.forwarding',
            'mobe.core.edge.services.tailnet',
        ):
            if fullname == prefix or fullname.startswith(prefix + '.'):
                raise AssertionError(f'Organization service loaded a production adapter: {fullname}')
        return None


def test_org_services_import_without_network_adapters():
    subprocess.run([sys.executable, '-c', 'from tests.integration.network.test_mesh_imports import check; check()'],
                   cwd=Path(__file__).resolve().parents[3], check=True, timeout=30)


def check():
    guard = RejectProductionNetwork()
    for name in tuple(sys.modules):
        guard.find_spec(name)
    sys.meta_path.insert(0, guard)
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
    from tests.daemon.orgfs.presence.test_orgfs_rebuild_catchup import _Bus

    from mobe.core.app.composition.cells import cell_runtime

    for component in (OrgNetworkService, OrgFsRuntime, _Bus, cell_runtime):
        print(component.__name__, sys.modules[component.__module__].__file__)
