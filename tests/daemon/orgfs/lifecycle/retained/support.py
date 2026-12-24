"""Shared setup for leaving an organization whose permission space may still be in use."""

from contextlib import contextmanager
import json
from pathlib import Path
import shutil
from uuid import uuid4

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from tests.daemon.orgfs.runtime_state.support import Peer, Peers, eventually, text

POLICY = "keep this policy"
SHARED = "shared-acl-space"
UNREADABLE = "unreadable-acl-binding"
OTHERS = {"loaded": SHARED, "refused": SHARED, "unreadable": UNREADABLE}


class Lines:
    """The ``(level, event, space, reason)`` of departure lines, their details, and failed purge replays."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str, object, object]] = []
        self.details: list[object] = []
        self.failed_purges: list[tuple[object, object]] = []

    def __call__(self, level: str, event: str, **fields: object) -> None:
        prefix, _, name = event.rpartition(".")
        if prefix == "orgfs.member-departure":
            self.seen.append((level, name, fields.get("spaceId"), fields.get("reason")))
            self.details.append(fields.get("detail"))
        elif event == "orgfs.space-purge.resume-failed":
            self.failed_purges.append((fields.get("spaceId"), fields.get("reason")))


def bound_directory(peer: Peer, acl: str) -> str:
    directory = str(uuid4())
    peer.fs.create_space(f"group-{directory}", space_id=directory)
    peer.fs.update_space_meta(directory, {"aclSpaceId": acl})
    peer.fs.write_text(directory, "about.md", directory)
    return directory


class Departure:
    """A member that joined one organization and its permission space."""

    def __init__(self, root: Path) -> None:
        self.peers = Peers(root)
        self.owner = self.peers.add("owner", "user:a")
        self.member = self.peers.add("member", "user:b")
        self.acl = self.owner.fs.create_space("policy").space_id
        self.owner.fs.write_text(self.acl, "policy.md", POLICY)
        self.directory = bound_directory(self.owner, self.acl)
        self.shared = bound_directory(self.owner, self.acl)
        self.note = self.owner.fs.create_space("note").space_id
        for space, mode in ((self.acl, "ro"), (self.directory, "rw")):
            self.owner.fs.invite(space, self.member.author, mode)
            self.member.fs.join(space)
        eventually(self.assert_readable)

    def assert_readable(self, facade=None) -> None:
        assert text(facade or self.member.fs, self.acl, "policy.md") == POLICY

    def path(self, space: str) -> Path:
        return self.member.spaces_root / space

    @property
    def receipt_path(self) -> Path:
        return self.member.state_dir / "orgfs" / "member-departures" / f"{self.directory}.json"

    @property
    def record_path(self) -> Path:
        return self.member.state_dir / "orgfs" / "purge-intents" / f"{self.acl}.json"

    def receipt(self) -> dict[str, object]:
        return {
            "org": f"group-{self.directory}", "directory": self.directory, "acl": self.acl,
            "owner": self.owner.author, "operationId": "leave",
        }

    def completed(self) -> bool:
        return json.loads(self.receipt_path.read_text()).get("complete", False)

    def leave(self) -> None:
        self.member.runtime.discard_member_replicas(
            f"group-{self.directory}", self.directory, self.acl,
            expected_owner=self.owner.author, operation_id="leave",
        )

    def add_other(self, kind: str) -> str:
        """Add another space: loaded, or on disk only and refused at the next start."""
        if kind == "loaded":
            return bound_directory(self.member, self.acl)
        self.owner.close()
        other = self.shared if kind == "refused" else self.note
        shutil.copytree(self.owner.spaces_root / other, self.path(other))
        if kind == "refused":
            (self.path(other) / "admission.json").write_bytes(b"{")
        else:
            for name in ("meta.state", "meta.delta"):
                if (self.path(other) / name).exists():
                    (self.path(other) / name).write_bytes(b"damaged metadata")
        return other

    def interrupt(self, monkeypatch, moment: str) -> None:
        """Stop the first leave at one moment of the permission space's deletion."""
        method, state = {
            "before-record": ("_discard_member_replica", None),
            "prepared": ("_detach_space", None),
            "prepared-and-closed": ("_write_space_purge_intent", "detached"),
            "detached": ("_delete_space_storage", None),
        }[moment]
        runtime = self.member.runtime
        original = getattr(runtime, method)

        def stop(space, *args, **kwargs):
            if space == self.acl and (state is None or args == (state,)):
                raise OSError("injected interruption")
            return original(space, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(runtime, method, stop)
            with pytest.raises(OSError, match="injected interruption"):
                self.leave()
        assert not self.completed()
        assert not self.path(self.directory).exists() and self.path(self.acl).is_dir()
        recorded = json.loads(self.record_path.read_text())["state"] if self.record_path.exists() else None
        assert recorded == {"before-record": None, "detached": "detached"}.get(moment, "prepared")

    def listen(self) -> Lines:
        lines = self.member.runtime.logger = Lines()
        return lines

    @contextmanager
    def daemon(self, monkeypatch):
        """Start the daemon application on the closed member's state."""
        assert self.member.runtime is None
        lines, write = Lines(), DaemonApplication._log

        def log(app, level, component, event, **fields):
            lines(level, event, **fields)
            write(app, level, component, event, **fields)

        with monkeypatch.context() as patch:
            patch.setattr(DaemonApplication, "_log", log)
            app = DaemonApplication(
                state_dir=self.member.state_dir, socket_path=self.member.state_dir / "daemon.sock",
                mobe_home=self.member.state_dir / "home", node_id=self.member.node_id,
                owner=self.member.author.removeprefix("user:"), **daemon_dependencies(),
            )
            try:
                yield app._require_orgfs_runtime(), lines
            finally:
                app._close()
                app._close_home_lease()

    def assert_kept_over_starts(self, monkeypatch, first: list) -> None:
        """Start the daemon twice; ``first`` holds the log lines of the first start."""
        for expected in (first, []):
            with self.daemon(monkeypatch) as (runtime, lines):
                assert lines.seen == expected
                assert self.completed()
                assert not self.record_path.exists()
                assert not self.path(self.directory).exists()
                self.assert_readable(runtime.facade)


__all__ = ["OTHERS", "POLICY", "SHARED", "UNREADABLE", "Departure", "Lines", "bound_directory"]
