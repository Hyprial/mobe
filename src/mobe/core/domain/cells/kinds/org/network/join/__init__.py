"""Run explicit join workflows and resume their interrupted ACL space joins."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mobe.core.domain.cells.kinds.org.network.state import clear_left_org, read_left_orgs
from mobe.identity import DeviceRecord, InviteLink, JoinIdentityError, encode_invite
from mobe.kernel import FileLockBusy, ProcessFileLock, atomic_json_write, fsync_directory

from ..tailnet.budget import JoinBudget

if TYPE_CHECKING:
    from ..service import OrgNetworkService


@dataclass(slots=True)
class JoinAttempt:
    """Local proof that this exact invitation reached the ACL space join."""

    service: OrgNetworkService
    link: InviteLink
    path: Path
    invitation_digest: str
    resuming: bool = False

    def _partial_membership(self) -> dict[str, str | bool] | None:
        spaces = {space.space_id for space in self.service._fs.spaces()}
        if self.link.space_id not in spaces or self.link.acl_space_id in spaces:
            return None
        added_at = self.service._own_member_added_at(self.link.space_id)
        if not added_at:
            return None
        return {
            "invitationDigest": self.invitation_digest,
            "memberAddedAt": added_at,
            "left": self.link.org in read_left_orgs(self.service._home),
        }

    def can_resume(self) -> bool:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        latest = self._partial_membership()
        return latest is not None and saved == latest

    def _network(self) -> dict[str, str]:
        """The inherited network of a sub-organization; empty when the organization owns its network."""

        from ..create.sub_org import link_tailnet_id

        network = link_tailnet_id(self.link)
        return {} if network == self.link.space_id else {"tailnet_id": network}

    def join_spaces(self) -> None:
        from ..service import OrgNetworkError

        network = self._network()

        if self.resuming:
            if not self.can_resume():
                raise OrgNetworkError("INVITE_CONSUMED", "join token was already consumed")
            if network:
                self.service._join_with_retry(self.link.space_id, await_reconciliation=True, **network)
        else:
            self.service._join_with_retry(self.link.space_id, await_reconciliation=True, **network)
            partial = self._partial_membership()
            if partial is not None:
                atomic_json_write(self.path, partial)
                fsync_directory(self.path.parent)
                fsync_directory(self.path.parent.parent)
        self.service._join_with_retry(self.link.acl_space_id, await_reconciliation=True, **network)
        self.path.unlink(missing_ok=True)
        fsync_directory(self.path.parent)
        self.resuming = False


@contextmanager
def _join_attempt(
    service: OrgNetworkService, link: InviteLink, device: DeviceRecord,
) -> Iterator[JoinAttempt]:
    from ..service import OrgNetworkError

    token_id = hashlib.sha256(link.token.encode("utf-8")).hexdigest()
    binding = json.dumps([
        encode_invite(link), device.owner.removeprefix("user:"), device.device_id,
        device.device_uid, device.client_public,
    ])
    directory = service._home / "org" / "join-attempts"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    attempt = JoinAttempt(
        service, link, directory / f"{token_id}.json",
        hashlib.sha256(binding.encode("utf-8")).hexdigest(),
    )
    with ProcessFileLock(attempt.path.with_suffix(".lock")) as lock:
        try:
            lock.acquire(timeout=0.0)
        except FileLockBusy as error:
            raise OrgNetworkError("INVITE_CONSUMED", "join token is already in use") from error
        try:
            consumed = service._join_tokens.is_consumed(token_id)
        except JoinIdentityError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error
        if consumed:
            if not attempt.can_resume():
                raise OrgNetworkError("INVITE_CONSUMED", "join token was already consumed")
            attempt.resuming = True
        yield attempt


def execute_join(service: OrgNetworkService, parsed: InviteLink, *, checked=None) -> dict[str, Any]:
    steps, device = service._validate_join(parsed)
    with _join_attempt(service, parsed, device) as attempt:
        if checked is not None and attempt.resuming:
            from ..preview.session import _invalid

            raise _invalid()
        service._join_budget = JoinBudget()
        try:
            service._attach_tailnet(
                parsed,
                resuming=attempt.resuming,
                **({"checked": checked} if checked is not None else {}),
                on_redeemed=lambda: service._join_tokens.consume(attempt.path.stem),
            )
            executed: list[dict[str, Any]] = []
            for step in steps:
                service._join_budget.remaining(step.kind)
                detail = service._execute_step(parsed, step.kind, attempt=attempt)
                service._join_budget.remaining(step.kind)
                executed.append({"kind": step.kind, "ok": True, "detail": detail})
                if step.kind == "join-org":
                    clear_left_org(service._home, parsed.org)
            service._log("info", "org", "org.execute", org=parsed.org, spaceId=parsed.space_id)
            return {"org": parsed.org, "spaceId": parsed.space_id, "steps": executed}
        finally:
            service._join_budget = None
