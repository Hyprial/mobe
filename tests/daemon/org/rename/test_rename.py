"""Owner-only display-name writes keep directory identity unchanged."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network import rename as rename_module
from mobe.core.edge.adapters.storage.replicated_spaces.api import SpaceInfo
from mobe.kernel import DaemonRequestError

SPACE_ID = "12345678-1234-4234-8234-123456789abc"
ORG = f"group-{SPACE_ID}"


@dataclass
class _Fs:
    space_rows: tuple[SpaceInfo, ...]
    metadata: dict[str, dict[str, object]]
    writes: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    def spaces(self) -> tuple[SpaceInfo, ...]:
        return self.space_rows

    def update_space_meta(
        self, space_id: str, values: dict[str, object]
    ) -> dict[str, object]:
        self.writes.append((space_id, dict(values)))
        self.metadata[space_id].update(values)
        return dict(self.metadata[space_id])

    def space_meta(self, space_id: str) -> dict[str, object]:
        return dict(self.metadata[space_id])


def _service(
    *, owner: str = "user:owner", state: str = "active", bound: bool | None = True
):
    space = SpaceInfo(SPACE_ID, ORG, owner, "2026-12-15T00:00:00Z")
    return SimpleNamespace(
        _owner="user:owner",
        _fs=_Fs((space,), {SPACE_ID: {"orgName": "Old name"}}),
        _org_state=lambda org: state,
        _org_cell_bound=lambda org, space_id: bound,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  中文 名称 / group-acl  ", "中文 名称 / group-acl"),
        ("name", "name"),
        (" interior  space ", "interior  space"),
    ],
)
def test_validate_name_trims_unicode_without_path_restrictions(
    value: object, expected: str
) -> None:
    assert rename_module.validate_name(value) == expected


@pytest.mark.parametrize(
    "value", [None, 1, "", "  ", "bad\x00name", "bad\nname", "bad\x7fname"]
)
def test_validate_name_rejects_empty_non_strings_and_controls(value: object) -> None:
    with pytest.raises(ValueError):
        rename_module.validate_name(value)


def test_rename_updates_only_directory_org_name_and_verifies_readback() -> None:
    service = _service()
    result = rename_module.rename_org(service, ORG, SPACE_ID, "  新名称 / group-acl  ")
    assert result == {"spaceId": SPACE_ID, "name": "新名称 / group-acl"}
    assert service._fs.writes == [(SPACE_ID, {"orgName": "新名称 / group-acl"})]
    assert service._fs.space_rows[0].name == ORG


def test_rename_compares_real_bare_service_owner_with_canonical_space_owner() -> None:
    service = _service()
    service._owner = "owner"
    assert rename_module.rename_org(service, ORG, SPACE_ID, "New name") == {
        "spaceId": SPACE_ID,
        "name": "New name",
    }


@pytest.mark.parametrize(
    ("org", "space_id"),
    [
        ("group-old-name", SPACE_ID),
        (ORG, "12345678-1234-4234-8234-123456789abd"),
        (f"group-{SPACE_ID.upper()}", SPACE_ID.upper()),
    ],
)
def test_rename_rejects_noncanonical_or_mismatched_identity(
    org: str, space_id: str
) -> None:
    service = _service()
    with pytest.raises(Exception):
        rename_module.rename_org(service, org, space_id, "New name")
    assert service._fs.writes == []


@pytest.mark.parametrize(
    ("service", "code"),
    [
        (_service(owner="user:member"), "ORG_ACTION_NOT_AUTHORIZED"),
        (_service(state="partial"), "ORG_ACTION_NOT_AUTHORIZED"),
        (_service(bound=False), "ORG_ACTION_NOT_AUTHORIZED"),
        (_service(bound=None), "unavailable"),
    ],
)
def test_rename_requires_current_owner_active_org_and_known_binding(
    service: Any, code: str
) -> None:
    with pytest.raises(Exception) as caught:
        rename_module.rename_org(service, ORG, SPACE_ID, "New name")
    assert caught.value.code == code
    assert service._fs.writes == []


def test_rename_does_not_claim_success_when_readback_differs() -> None:
    service = _service()
    original = service._fs.space_meta

    def stale_read(space_id: str) -> dict[str, object]:
        return {"orgName": "Old name"}

    service._fs.space_meta = stale_read
    with pytest.raises(Exception) as caught:
        rename_module.rename_org(service, ORG, SPACE_ID, "New name")
    assert caught.value.code == "unavailable"
    service._fs.space_meta = original


def test_handler_invokes_actor_with_positional_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc

    calls: list[tuple[str, str]] = []

    class Actor:
        def org_rename(self, space_id: str, name: str) -> dict[str, str]:
            calls.append((space_id, name))
            return {"spaceId": space_id, "name": rename_module.validate_name(name)}

    class Actors:
        def use_org(self, org: str) -> Any:
            assert org == ORG

            class Context:
                def __enter__(self) -> Actor:
                    return Actor()

                def __exit__(self, *args: object) -> None:
                    return None

            return Context()

        def prune_if_unowned(self, org: str) -> None:
            assert org == ORG

    monkeypatch.setattr(org_ipc, "_org_actors", lambda app: Actors())
    result = rename_module.ipc_org_rename(
        object(), {"spaceId": SPACE_ID, "name": " New name "}
    )
    assert result == {"spaceId": SPACE_ID, "name": "New name"}
    assert calls == [(SPACE_ID, " New name ")]


def test_handler_rejects_undeclared_fields() -> None:
    with pytest.raises(DaemonRequestError) as caught:
        rename_module.ipc_org_rename(
            object(), {"spaceId": SPACE_ID, "name": "Name", "org": ORG}
        )
    assert caught.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "params",
    [
        {"spaceId": "not-a-uuid", "name": "Name"},
        {"spaceId": SPACE_ID, "name": "bad\nname"},
    ],
)
def test_handler_validates_before_selecting_an_actor(
    monkeypatch: pytest.MonkeyPatch, params: dict[str, str]
) -> None:
    from mobe.core.domain.cells.kinds.org.network import ipc as org_ipc

    def unexpected_actors(app: Any) -> Any:
        raise AssertionError("invalid input must not select an actor")

    monkeypatch.setattr(org_ipc, "_org_actors", unexpected_actors)
    with pytest.raises(DaemonRequestError) as caught:
        rename_module.ipc_org_rename(object(), params)
    assert caught.value.code == "INVALID_ARGUMENT"
