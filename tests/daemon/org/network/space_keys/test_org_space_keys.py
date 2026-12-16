"""Organization directory lookup must honor the space UUID even with duplicate paths."""

from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network.binding import resolve_org_directory_space
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError, SpaceInfo

SPACE_ID = "36498a88-39ca-4fa6-92ae-f11934c22d01"
OTHER_ID = "36498a88-39ca-4fa6-92ae-f11934c22d02"
KEY = f"group-{SPACE_ID}"


def _directory(space_id: str) -> SpaceInfo:
    return SpaceInfo(space_id, KEY, "user:owner", "2026-01-01T00:00:00Z")


def test_only_id_bound_directory_is_discovered() -> None:
    facade = SimpleNamespace(spaces=lambda: (_directory(OTHER_ID),))
    store = OrgFsDirectoryStore(facade)
    assert store.orgs() == []
    assert resolve_org_directory_space(facade, KEY) == (None, "missing-directory-space")
    with pytest.raises(OrgFsError, match="unknown-space"):
        store._space_id(KEY)


@pytest.mark.parametrize("reverse", [False, True])
def test_same_path_cannot_shadow_directory_identity(reverse: bool) -> None:
    actual = _directory(SPACE_ID)
    rows = (actual, _directory(OTHER_ID))
    facade = SimpleNamespace(spaces=lambda: rows[::-1] if reverse else rows)
    assert resolve_org_directory_space(facade, KEY) == (actual, None)
    store = OrgFsDirectoryStore(facade)
    assert store.orgs() == [KEY]
    assert store._space_id(KEY) == SPACE_ID
