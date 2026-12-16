"""Explicit registry composition for isolated daemon fixtures."""

from unittest.mock import patch

from .backend import FakeOrgRegistryBackend


class _RegistryFixtureApp:
    network_isolated = False

    def __init__(self, app):
        self._app = app

    def __getattr__(self, name):
        return getattr(self._app, name)


def registry_claim_fixture():
    """Supply the fake to the claim coordinator while keeping service isolation."""
    from mobe.core.domain.cells.kinds.org.network.create import handler

    registry = FakeOrgRegistryBackend()
    run_claim = handler.run_off_turn_create_claim

    def run_with_registry(app, actors, org, *, explicit_port=None, **options):
        if explicit_port is not None:
            return run_claim(app, actors, org, explicit_port=explicit_port, **options)
        claim_app = _RegistryFixtureApp(app) if app.network_isolated else app
        return run_claim(claim_app, actors, org, explicit_port=registry, **options)

    return patch.object(handler, "run_off_turn_create_claim", run_with_registry)
