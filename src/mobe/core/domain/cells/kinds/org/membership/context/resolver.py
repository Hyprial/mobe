"""Resolve explicit organization selectors without changing membership authority."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mobe.identity import OrgMembership, is_canonical_uuid4
from mobe.kernel import DaemonRequestError, ipc_errors

from .settings import SelectionSnapshot, read_current, write_current


def _stable_row(row: Mapping[str, Any]) -> bool:
    org, space_id = row.get("org"), row.get("spaceId")
    return (
        isinstance(org, str)
        and isinstance(space_id, str)
        and is_canonical_uuid4(space_id)
        and org == f"group-{space_id}"
    )


class OrgContext:
    def __init__(
        self,
        home: Path,
        listing: Mapping[str, Any],
        log: Callable[..., None],
        *,
        repair_current: bool = True,
        selection: SelectionSnapshot | None = None,
    ) -> None:
        self.home = Path(home)
        self.log = log
        self.rows = [dict(row) for row in listing["orgs"]]
        self.left = list(listing.get("leftOrgs", []))
        self.notices = list(listing.get("notices", []))
        self.active = {
            row["org"]: row
            for row in self.rows
            if _stable_row(row)
            and row.get("state") == "active"
            and row["org"] not in self.left
        }
        self._selection = selection
        self.current = read_current(self.home) if selection is None else selection.value
        if self.current is not None and self.current not in self.active:
            previous = self.current
            if repair_current:
                self._change(None, reason="unavailable")
                self.notices.append(f"Cleared unavailable current org {previous}.")
            else:
                self.current = None
                self.notices.append(f"Current org {previous} is unavailable.")

    def _change(self, current: str | None, *, reason: str) -> None:
        if current == self.current:
            return
        previous = self.current
        write_current(self.home, current)
        self.current = current
        self.log(
            "info",
            "org",
            "org.current.changed",
            previous=previous,
            current=current,
            reason=reason,
        )

    def _migration_notices(self, selector: str | None = None) -> list[str]:
        notices = []
        for row in self.rows:
            org, space_id = row.get("org"), row.get("spaceId")
            if (
                row.get("state") != "active"
                or not isinstance(org, str)
                or not org.startswith("group-")
                or org in self.left
                or org == f"group-{space_id}"
                or not is_canonical_uuid4(space_id)
            ):
                continue
            if selector is not None and selector not in (org, space_id, f"group-{space_id}"):
                if not selector.startswith("id:") or not space_id.startswith(selector.removeprefix("id:")):
                    continue
            notices.append(
                f"Organization {space_id} cannot be selected. Legacy keys require migration. "
                "Keep the original home intact and check authorityDevice first. "
                "See docs/guides/migration-org-identity.md"
            )
        return notices

    def _refuse(
        self,
        message: str,
        *,
        code: str = ipc_errors.INVALID_ARGUMENT,
        extra_notices: list[str] | None = None,
    ) -> None:
        candidates = sorted(self.active)
        raise DaemonRequestError(
            code,
            message + "; candidates: " + (", ".join(candidates) or "none"),
            {"candidates": candidates, "notices": self.notices + (extra_notices or [])},
        )

    def _select(self, selector: str) -> str:
        if selector.startswith("name:"):
            name = selector.removeprefix("name:")
            if not name:
                self._refuse("name: requires a nonempty organization name")
            matches = [
                org for org, row in self.active.items() if row.get("name") == name
            ]
        elif is_canonical_uuid4(selector):
            matches = [
                org for org, row in self.active.items() if row["spaceId"] == selector
            ]
        elif selector.startswith("group-") and is_canonical_uuid4(selector.removeprefix("group-")):
            matches = [selector] if selector in self.active else []
        elif selector.startswith("id:"):
            prefix = selector.removeprefix("id:")
            if len(prefix) < 8:
                self._refuse("id: requires at least 8 characters")
            matches = [
                org
                for org, row in self.active.items()
                if row["spaceId"].startswith(prefix)
            ]
        else:
            matches = [
                org for org, row in self.active.items() if row.get("name") == selector
            ]
        if not matches:
            notices = self._migration_notices(selector)
            if notices:
                self._refuse(
                    "organization key does not match its UUID. See migration guidance",
                    extra_notices=notices,
                )
            self._refuse("organization is not active on this home")
        if len(matches) > 1:
            self._refuse("organization selector is ambiguous")
        return matches[0]

    def use(self, *, org: str | None = None, clear: bool = False) -> dict[str, Any]:
        if (org is None) == (not clear):
            self._refuse("specify an org or clear=true, not both")
        selected = None if clear else self._select(org)
        self._change(selected, reason="explicit")
        return {"ok": True, "current": self.current, "notices": self.notices}

    def resolve(
        self, *, org: str | None = None, space_id: str | None = None
    ) -> dict[str, Any]:
        selected = None if org is None else self._select(org)
        if space_id is not None:
            matches = [
                name for name, row in self.active.items() if row["spaceId"] == space_id
            ]
            if len(matches) == 1:
                if selected is not None and selected != matches[0]:
                    self._refuse(
                        "spaceId must identify the selected active organization"
                    )
                selected = matches[0]
            else:
                return self._observe_space(space_id, org=selected)
        if selected is None:
            selected = self.current
        if selected is None and len(self.active) == 1:
            selected = next(iter(self.active))
        if selected is None:
            self._refuse(
                "select an organization with --org or org use",
                code=ipc_errors.ORG_REQUIRED,
            )
        return {
            "ok": True,
            "org": selected,
            "spaceId": self.active[selected]["spaceId"],
            "notices": self.notices,
        }

    def _observe_space(self, space_id: str, *, org: str | None) -> dict[str, Any]:
        self.notices.append(
            f"spaceId {space_id} is not governed by an active organization; "
            "observe mode keeps it working unchanged."
        )
        self.log(
            "info", "org", "org.observe.space_passthrough", spaceId=space_id, org=org
        )
        return {"ok": True, "org": org, "spaceId": space_id, "notices": self.notices}

    def listing(self) -> dict[str, Any]:
        return {
            "ok": True,
            **({"selectionRevision": self._selection.revision} if self._selection is not None else {}),
            "orgs": [
                {
                    "authorityDevice": None,
                    **row,
                    "kind": OrgMembership.org_kind(row["org"]),
                    "current": row["org"] == self.current,
                }
                for row in self.rows
            ],
            "leftOrgs": self.left,
            "notices": self.notices + self._migration_notices(),
        }


def for_app(app: Any, *, repair_current: bool = True, capture_selection: bool = False) -> OrgContext:
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_list

    selection = SelectionSnapshot(Path(app.mobe_home)) if capture_selection else None
    listing = ipc_org_list(app, {})
    return OrgContext(Path(app.mobe_home), listing, app._log, repair_current=repair_current, selection=selection)


__all__ = ["OrgContext", "for_app"]
