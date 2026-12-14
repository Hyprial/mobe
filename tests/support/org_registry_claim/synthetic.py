"""Shared registry rows for synthetic identities in separate loopback daemons."""

from contextlib import contextmanager
import json
from pathlib import Path
from typing import Any, Iterator

from mobe.kernel import ProcessFileLock, atomic_json_write

from .backend import FakeOrgRegistryBackend


class _SubprocessRegistryPort:
    """A claim and human-index double shared by the two isolated CLI children."""

    def __init__(self, root: Path, uid: str) -> None:
        self.path = root / "org-registry-fixture.json"
        self.uid = uid

    @contextmanager
    def _transaction(self) -> Iterator[FakeOrgRegistryBackend]:
        with ProcessFileLock(self.path.with_suffix(".lock")) as lock:
            lock.acquire(timeout=5.0)
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                state = {}
            backend = FakeOrgRegistryBackend(
                creator_uid=self.uid,
                orgs=state.get("orgs", {}),
                personal_winner=state.get("personal", {}),
                human_members={tuple(pair) for pair in state.get("members", [])},
                default_join_address=None,
            )
            yield backend
            atomic_json_write(self.path, {
                "orgs": backend.orgs,
                "personal": backend.personal_winner,
                "members": sorted(backend.human_members),
            })

    def claim_org(self, org_id: str, *, org_type: str, timeout: float | None = None) -> Any:
        with self._transaction() as backend:
            return backend.claim_org(org_id, org_type=org_type, timeout=timeout)

    def upsert_self(self, org_id: str) -> None:
        with self._transaction() as backend:
            backend.upsert_member(org_id, self.uid)


def install_synthetic_registry(home: Path, root: Path, issuer: str) -> None:
    """Wire the same fake into claim and post-commit indexing."""
    from mobe.core.app import daemon_wiring
    from mobe.core.app.configuration.identity import bound_user_uid

    original_dependencies = daemon_wiring.daemon_dependencies

    def dependencies():
        values = original_dependencies()
        factory = values["org_request_admission_factory"]

        def admission(app):
            assert app.mobe_home.resolve() == home
            assert app.user_issuer == issuer
            assert bound_user_uid(home, app.owner, app.user_id, issuer) == f"u.{app.user_id}"
            port = _SubprocessRegistryPort(root, app.user_id)
            app._org_registry_claim_port = port
            instance = factory(app)
            instance.org_registry_claim = lambda: port
            return instance

        values["org_request_admission_factory"] = admission
        return values

    daemon_wiring.daemon_dependencies = dependencies
