"""One account's key stores on two machines, and the same home as earlier versions left it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.kernel import MachineIdentity, ipc_errors
from tests.support.user_keys import OldFiles, forget_database, signing_rows

OWNER = "alice@test.invalid"
A = MachineIdentity("known", "test", "test-machine-a")
B = MachineIdentity("known", "test", "test-machine-b")


@pytest.fixture
def home(tmp_path):
    root = tmp_path / "state"

    def store(reading=A):
        return signing.Store(state_dir=root, owner=OWNER, subject="test-sub",
                             device_uid="test-device", identity=reading)

    def refused(call):
        with pytest.raises(signing.Error) as caught:
            call()
        assert caught.value.code == ipc_errors.USER_KEY_QUARANTINED
        return caught.value

    return SimpleNamespace(root=root, store=store, refused=refused, a=A, b=B, files=OldFiles(root, OWNER))


@pytest.fixture
def old(home):
    """Machine A's key was set aside four days ago when the home moved to machine B."""
    home.original = home.store().ensure()
    home.active = home.store(home.b).ensure()
    rows = {row["key_id"]: row for row in signing_rows(home.root)}
    home.saved, home.current = rows[home.original["keyId"]], rows[home.active["keyId"]]
    forget_database(home.root)
    home.files.write_current(home.current)
    home.copy = home.files.write_copy(home.saved, age=4)
    home.archive = home.files.write_archive(home.saved)
    return home
