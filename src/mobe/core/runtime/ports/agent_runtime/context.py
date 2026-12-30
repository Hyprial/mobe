# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - AgentRuntimeContext, AgentRuntimeRoots, AgentRuntimeNotice, HomeReceipt,
#   SharedCredentialBinding, AgentRuntimeError, GitAuthorUnresolvedError,
#   derive_runtime_roots, and the stateless shared-credential / Codex preflight
#   validators moved from domain.cells.kinds.agent.runtime and
#   runtime.agent.home.provisioner into core/runtime/ports/agent_runtime so
#   harness adapters consume them via the runtime.ports public face.
# - The entity-token agent-id derivation is inlined here as a pure stdlib
#   helper so AgentRuntimeContext.matches_registered_home has no import of
#   domain.cells.kinds.agent.registry._base.
# Decision record (hc-only step 2, 2026-12-24, #2463):
# - main_checkout is the one reader of a worktree's ``.git`` file for the member
#   launches.  A file that cannot be read or names no Git folder raises, because
#   its callers differ: a forecast goes on, a refusal has to refuse.
# - require_agent_workspace is the one proof, for every harness, that a folder a
#   launch calls mobe's own is this agent's workspace folder once links are
#   followed.  Any other folder in the agent's home counts as named by the user.
#   A workspace that was itself replaced by a link is refused, because it would
#   vouch for the folder it leads to.
"""Agent runtime context, roots, notices, receipts, and credential validators."""

from __future__ import annotations

import base64
import hashlib
import os
import shlex
import stat
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

from mobe.kernel import (
    ipc_errors,
    is_agent_id_segment,
    parse_agent_uri,
    posix_metadata_enforced,
    private_metadata_violation,
)

from .config import (
    NATIVE_CONFIG_MAPPING_VERSION,
    ConfigManifest,
    ConfigProjectionReceipt,
    NativeConfigProjection,
)

__all__ = [
    "AgentRuntimeContext",
    "AgentRuntimeError",
    "AgentRuntimeNotice",
    "AgentRuntimeRoots",
    "GitAuthorUnresolvedError",
    "HomeReceipt",
    "SHARED_CREDENTIAL_CONFLICT",
    "SHARED_CREDENTIAL_DIVERGED",
    "SHARED_CREDENTIAL_INVALID",
    "SHARED_CREDENTIAL_UNSUPPORTED",
    "SharedCredentialBinding",
    "derive_runtime_roots",
    "main_checkout",
    "preflight_codex_credential",
    "require_agent_workspace",
    "validate_shared_credential_binding",
    "validate_shared_credential_environment",
]

_P2_HARNESSES = frozenset({"claude", "codex", "pi", "agy"})
_RECEIPT_SCHEMA = 1

SHARED_CREDENTIAL_DIVERGED = "SHARED_CREDENTIAL_DIVERGED"
SHARED_CREDENTIAL_CONFLICT = "SHARED_CREDENTIAL_CONFLICT"
SHARED_CREDENTIAL_INVALID = "SHARED_CREDENTIAL_INVALID"
SHARED_CREDENTIAL_UNSUPPORTED = "SHARED_CREDENTIAL_UNSUPPORTED"


class AgentRuntimeError(ValueError):
    """A P2 root/profile combination cannot be represented safely."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        data: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class GitAuthorUnresolvedError(AgentRuntimeError):
    """No git author could be resolved for an agent under the mandated order."""

    code = "GIT_AUTHOR_UNRESOLVED"


@dataclass(frozen=True, slots=True)
class AgentRuntimeNotice:
    """A non-secret operator notice produced while preparing a runtime."""

    code: str
    actor: str
    message: str
    path: str

    def to_json(self) -> dict[str, str]:
        return {
            "code": self.code,
            "actor": self.actor,
            "message": self.message,
            "path": self.path,
        }


def _nonempty_receipt_field(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"home receipt {name} must be a non-empty string")
    return value


@dataclass(frozen=True, slots=True)
class HomeReceipt:
    """Non-secret provisioning metadata mirrored under ``A/state``."""

    actor: str
    entity_token: str
    resource_token: str
    path: str
    owner_uid: int
    status: str = "ready"

    def __post_init__(self) -> None:
        if not self.actor or not self.entity_token or not self.resource_token:
            raise ValueError("home receipt identity must not be blank")
        if self.status not in {"ready", "revoked", "cleaned"}:
            raise ValueError("invalid home receipt status")
        if not Path(self.path).is_absolute():
            raise ValueError("home receipt path must be absolute")

    def to_json(self) -> dict[str, object]:
        return {
            "schemaVersion": _RECEIPT_SCHEMA,
            "actor": self.actor,
            "entityToken": self.entity_token,
            "resourceToken": self.resource_token,
            "path": self.path,
            "ownerUid": self.owner_uid,
            "status": self.status,
        }

    @classmethod
    def from_json(cls, value: object) -> Self:
        if not isinstance(value, dict) or value.get("schemaVersion") != _RECEIPT_SCHEMA:
            raise ValueError("unsupported home receipt")
        owner_uid = value.get("ownerUid")
        if not isinstance(owner_uid, int):
            raise ValueError("home receipt ownerUid must be an integer")
        return cls(
            actor=_nonempty_receipt_field(value.get("actor"), "actor"),
            entity_token=_nonempty_receipt_field(value.get("entityToken"), "entityToken"),
            resource_token=_nonempty_receipt_field(value.get("resourceToken"), "resourceToken"),
            path=_nonempty_receipt_field(value.get("path"), "path"),
            owner_uid=owner_uid,
            status=_nonempty_receipt_field(value.get("status"), "status"),
        )


@dataclass(frozen=True, slots=True)
class AgentRuntimeRoots:
    """All roots for one selected harness, derived from one home receipt."""

    agent_home: Path
    config_source: Path
    projection_root: Path
    native_root: Path
    session_root: Path
    tool_home: Path
    xdg_config_home: Path
    xdg_cache_home: Path
    xdg_data_home: Path
    xdg_state_home: Path
    tool_profile_root: Path

    def __post_init__(self) -> None:
        for value in (
            self.agent_home,
            self.config_source,
            self.projection_root,
            self.native_root,
            self.session_root,
            self.tool_home,
            self.xdg_config_home,
            self.xdg_cache_home,
            self.xdg_data_home,
            self.xdg_state_home,
            self.tool_profile_root,
        ):
            if not value.is_absolute():
                raise AgentRuntimeError("runtime roots must be absolute")

    @property
    def workspace_root(self) -> Path:
        """The agent's private default workspace, sibling of its home state."""

        return self.agent_home / "workspace"


@dataclass(frozen=True, slots=True)
class SharedCredentialBinding:
    """One explicit native link-to-target claim, containing no credential value."""

    actor: str
    harness: str
    native_path: Path
    target_path: Path
    agent_cwd: Path | None


def _agent_id_for_entity_token(entity_token: str) -> str | None:
    try:
        raw = bytes.fromhex(entity_token)
    except (TypeError, ValueError):
        return None
    if len(raw) != 16:
        return None
    digest = hashlib.sha256(b"mobe-agent-id-v1" + raw).digest()[:16]
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"a.{encoded}"


def derive_runtime_roots(
    *,
    agent_home: Path,
    entity_token: str,
    harness: str,
    config_revision: str,
    tool_profile_id: str,
    config_source: Path = Path(""),
) -> AgentRuntimeRoots:
    """Compute the P2 roots without creating, reading, or verifying any of them."""

    revision_root = agent_home / "state" / "config" / entity_token / config_revision
    xdg_root = agent_home / "state" / "xdg"
    return AgentRuntimeRoots(
        agent_home=agent_home,
        config_source=config_source,
        projection_root=revision_root / "native" / harness,
        native_root=agent_home / "secrets" / "native" / harness,
        session_root=AgentRuntimeContext.session_root_for(agent_home, harness),
        tool_home=agent_home / "state" / "home",
        xdg_config_home=agent_home / "secrets" / "tools" / "xdg",
        xdg_cache_home=xdg_root / "cache",
        xdg_data_home=xdg_root / "data",
        xdg_state_home=xdg_root / "state",
        tool_profile_root=revision_root / "tools" / tool_profile_id,
    )


def require_agent_workspace(cwd: Path, workspace_root: Path) -> Path:
    """The resolved *cwd*, refused unless it is *workspace_root*, a real folder of this agent."""

    workspace, root = Path(cwd).resolve(strict=True), Path(workspace_root)
    if workspace != root.parent.resolve(strict=True) / root.name:
        raise ValueError(f"{cwd} was not made by mobe for this agent")
    return workspace


def main_checkout(root: Path) -> Path | None:
    """The main checkout of the Git worktree at *root*, or None when it is no worktree.

    Raises ValueError when ``.git`` is a file that cannot be read or has no
    ``gitdir:`` line.
    """

    marker = Path(root) / ".git"
    try:
        if not marker.is_file():
            return None
        line = marker.read_text(encoding="utf-8").strip()
        target = line.removeprefix("gitdir:")
        if target == line or not target.strip():
            raise ValueError("no gitdir line")
        git_dir = (Path(root) / target.strip()).resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise ValueError(f"{marker} cannot be read as a Git file") from error
    if git_dir.parent.name != "worktrees" or len(git_dir.parents) < 3:
        return None
    return git_dir.parents[2]


@dataclass(frozen=True, slots=True)
class AgentRuntimeContext:
    """One incarnation-bound P2 context carried to the final exec boundary."""

    actor: str
    entity_token: str = field(repr=False)
    harness: str
    manifest: ConfigManifest
    projection: NativeConfigProjection
    projection_receipt: ConfigProjectionReceipt
    roots: AgentRuntimeRoots
    tool_profile_id: str
    environment_items: tuple[tuple[str, str], ...] = field(repr=False)
    model_provider: str | None = None
    auth_method: str | None = None
    auth_revision: str | None = None
    shared_credential: SharedCredentialBinding | None = field(
        default=None, repr=False
    )
    designated_shared_credential_target: Path | None = field(
        default=None, repr=False
    )
    authority_prepared: bool = False
    home_resource_token: str | None = field(default=None, repr=False)
    launch_token: str | None = field(default=None, repr=False)
    notices: tuple[AgentRuntimeNotice, ...] = ()
    home_receipt: HomeReceipt | None = field(default=None, repr=False)

    def matches_registered_home(self, owner: str, node_id: str, name: str) -> bool:
        """Bind the registered home and native projection to the same Agent incarnation."""

        receipt = self.home_receipt
        projection = self.projection_receipt
        address = parse_agent_uri(self.actor)
        if (
            receipt is None or receipt.status != "ready" or receipt.actor != name
            or receipt.entity_token != self.entity_token or receipt.resource_token != self.home_resource_token
            or address is None or projection.actor != self.actor or projection.entity_token != self.entity_token
            or projection.harness != self.harness or projection.projection_root != str(self.roots.projection_root)
        ):
            return False
        segment = name
        if is_agent_id_segment(address[2]):
            derived = _agent_id_for_entity_token(receipt.entity_token)
            if derived is None:
                return False
            segment = derived
        return address == (owner, node_id, segment) and self.roots == derive_runtime_roots(
            agent_home=Path(receipt.path), entity_token=receipt.entity_token, harness=self.harness,
            config_revision=self.config_revision, tool_profile_id=self.tool_profile_id,
            config_source=self.roots.config_source,
        )

    @staticmethod
    def session_root_for(agent_home: Path, harness: str) -> Path:
        """The identity-owned session layout shared by derivation and admission."""

        return agent_home / "state" / "pi" if harness == "pi" else agent_home / "state" / "sessions" / harness

    def __post_init__(self) -> None:
        if self.harness not in _P2_HARNESSES:
            raise AgentRuntimeError(f"unsupported P2 harness {self.harness!r}")
        if not self.actor or not self.entity_token or not self.tool_profile_id:
            raise AgentRuntimeError("runtime context identity must not be blank")
        names = [name for name, _value in self.environment_items]
        if names != sorted(names) or len(names) != len(set(names)):
            raise AgentRuntimeError("runtime environment names must be sorted and unique")

    @property
    def config_revision(self) -> str:
        return self.manifest.revision

    def environment(self) -> dict[str, str]:
        """Return only generated roots/profile selectors; never credentials."""

        return dict(self.environment_items)

    def public_projection(self) -> dict[str, object]:
        """Non-secret CLI handoff with an opaque incarnation launch fence."""

        return {
            "mode": "agent-home-p2",
            "authorityPrepared": self.authority_prepared,
            **(
                {"launchToken": self.launch_token}
                if self.authority_prepared and self.launch_token is not None
                else {}
            ),
            "actor": self.actor,
            "harness": self.harness,
            "configRevision": self.config_revision,
            "mappingVersion": NATIVE_CONFIG_MAPPING_VERSION,
            "projectionRoot": str(self.roots.projection_root),
            "nativeRoot": str(self.roots.native_root),
            "sessionRoot": str(self.roots.session_root),
            "toolProfileId": self.tool_profile_id,
            "environment": self.environment(),
            "notices": [notice.to_json() for notice in self.notices],
            "auth": (
                {"method": self.auth_method, "revision": self.auth_revision}
                if self.auth_method is not None and self.auth_revision is not None
                else None
            ),
            "sharedCredential": (
                {
                    "authMode": "native-shared-link",
                    "nativePath": str(self.shared_credential.native_path),
                    "targetPath": str(self.shared_credential.target_path),
                }
                if self.shared_credential is not None
                else None
            ),
        }


def _raise_codex_credential_preflight(
    *,
    reason: str,
    credential: Path,
    message: str,
    remediation: dict[str, object],
) -> None:
    action = remediation.get("command") or remediation.get("instruction")
    raise AgentRuntimeError(
        f"Codex credential preflight failed ({reason}) at {credential}: {message}. "
        f"Remediation: {action}",
        code=ipc_errors.HARNESS_CREDENTIAL_MISSING,
        data={
            "reason": reason,
            "path": str(credential),
            "remediation": remediation,
        },
    )


def preflight_codex_credential(
    *,
    native_root: Path,
    actor: str,
    model_provider: str | None,
    shared_credential: SharedCredentialBinding | None = None,
) -> None:
    """Validate that Codex's credential file is present, regular, non-empty, and 0600."""

    if model_provider not in {None, "openai"}:
        return
    credential = (
        shared_credential.target_path
        if shared_credential is not None
        else native_root / "auth.json"
    )
    is_shared = shared_credential is not None
    try:
        metadata = credential.lstat()
    except FileNotFoundError:
        metadata = None
    except OSError as error:
        reason = "shared-target" if is_shared else "inaccessible"
        instruction = (
            "No mobe CLI command can repair the configured external target "
            f"{credential}. Repair access and restore it as a non-empty 0600 regular "
            "file, or remove/change config.sharedCredentials.codex."
            if is_shared
            else "No mobe CLI command can safely repair an inaccessible credential "
            f"path. Repair access to {credential} and make it a non-empty 0600 "
            "regular file."
        )
        _raise_codex_credential_preflight(
            reason=reason,
            credential=credential,
            message=f"cannot inspect it: {error.strerror or error}",
            remediation={"kind": "manual", "instruction": instruction},
        )
    if (
        metadata is not None
        and stat.S_ISREG(metadata.st_mode)
        and stat.S_IMODE(metadata.st_mode) == 0o600
        and metadata.st_size > 0
    ):
        return
    if is_shared:
        _raise_codex_credential_preflight(
            reason="shared-target",
            credential=credential,
            message="the configured shared credential target is missing or unusable",
            remediation={
                "kind": "manual",
                "instruction": "No mobe CLI command can repair the configured external "
                f"target {credential}. Restore it as a non-empty 0600 regular file, or "
                "remove/change config.sharedCredentials.codex to a usable credential path.",
            },
        )
    login = f"mobe agent provider login codex --actor {shlex.quote(actor)}"
    if metadata is None:
        reason = "missing"
        detail = "the credential file does not exist"
        remediation = {"kind": "command", "command": login}
    elif not stat.S_ISREG(metadata.st_mode):
        reason = "not-regular"
        detail = "the credential path is not a regular file"
        remediation = {
            "kind": "manual",
            "instruction": "No mobe CLI command can safely replace a non-regular "
            f"credential path. Remove or relocate {credential} manually, then install a "
            "non-empty 0600 regular file there.",
        }
    elif metadata.st_size == 0:
        reason = "empty"
        detail = "the credential file is empty"
        remediation = {"kind": "command", "command": login + " --force"}
    else:
        reason = "permissions"
        detail = (
            "the credential permissions are "
            f"{stat.S_IMODE(metadata.st_mode):04o}, not 0600"
        )
        remediation = {
            "kind": "command",
            "command": f"chmod 600 {shlex.quote(str(credential))}",
        }
    _raise_codex_credential_preflight(
        reason=reason,
        credential=credential,
        message=detail,
        remediation=remediation,
    )


def _resolved_link(link: Path) -> Path:
    """Where ``link`` leads, asked of the link itself; used on Windows only.

    ``os.readlink`` answers with the ``\\\\?\\`` form on Windows, which resolving
    keeps, so it never equals the resolved designated path.  Resolving the link
    drops that form only when the plain path names the same file.  The second
    resolve expands short names when the target is absent.
    """

    return link.resolve(strict=False).resolve(strict=False)


def validate_shared_credential_binding(binding: SharedCredentialBinding) -> None:
    """Fail closed unless the native path is the exact designated private link."""

    native = binding.native_path
    target = binding.target_path
    identity = f"agent {binding.actor} shared credential {native}"
    if binding.harness == "claude":
        raise AgentRuntimeError(
            f"{identity} is unsupported on macOS because Claude Code uses a "
            "config-scoped Keychain item; use the explicit OAuth-token grant",
            code=SHARED_CREDENTIAL_UNSUPPORTED,
        )
    try:
        native_metadata = native.lstat()
    except OSError as error:
        raise AgentRuntimeError(
            f"{identity} cannot be inspected: {error}",
            code=SHARED_CREDENTIAL_INVALID,
        ) from error
    if not stat.S_ISLNK(native_metadata.st_mode):
        code = (
            SHARED_CREDENTIAL_DIVERGED
            if stat.S_ISREG(native_metadata.st_mode)
            else SHARED_CREDENTIAL_INVALID
        )
        raise AgentRuntimeError(
            f"{identity} is no longer the designated symbolic link",
            code=code,
        )
    try:
        raw_destination = Path(os.readlink(native))
    except OSError as error:
        raise AgentRuntimeError(
            f"{identity} cannot be read: {error}",
            code=SHARED_CREDENTIAL_INVALID,
        ) from error
    destination = (
        raw_destination
        if raw_destination.is_absolute()
        else native.parent / raw_destination
    ).resolve(strict=False)
    designated = target.resolve(strict=False)
    matches = destination == designated
    if not matches and not posix_metadata_enforced():
        matches = _resolved_link(native) == designated
    if not matches:
        raise AgentRuntimeError(
            f"{identity} points to {destination}, not designated target {target}",
            code=SHARED_CREDENTIAL_DIVERGED,
        )
    try:
        target_metadata = target.lstat()
    except OSError as error:
        raise AgentRuntimeError(
            f"{identity} designated target {target} cannot be inspected: {error}",
            code=SHARED_CREDENTIAL_INVALID,
        ) from error
    if stat.S_ISLNK(target_metadata.st_mode) or not stat.S_ISREG(
        target_metadata.st_mode
    ):
        raise AgentRuntimeError(
            f"{identity} designated target {target} must be a regular file",
            code=SHARED_CREDENTIAL_INVALID,
        )
    try:
        violation = private_metadata_violation(target, target_metadata, mode=0o600)
    except OSError as error:
        raise AgentRuntimeError(
            f"{identity} designated target {target} privacy cannot be inspected: {error}",
            code=SHARED_CREDENTIAL_INVALID,
        ) from error
    if violation is not None:
        raise AgentRuntimeError(
            f"{identity} designated target {target} must be account-private ({violation})",
            code=SHARED_CREDENTIAL_INVALID,
        )
    if binding.agent_cwd is not None:
        try:
            designated.relative_to(binding.agent_cwd.resolve(strict=False))
        except ValueError:
            pass
        else:
            raise AgentRuntimeError(
                f"{identity} designated target {target} must be outside the agent cwd",
                code=SHARED_CREDENTIAL_INVALID,
            )


def validate_shared_credential_environment(
    subject: AgentRuntimeContext | SharedCredentialBinding,
    credential_environment_names: Iterable[str],
) -> None:
    """Keep grant-declared environment credentials exclusive with the link."""

    binding = (
        subject.shared_credential
        if isinstance(subject, AgentRuntimeContext)
        else subject
    )
    if binding is None:
        return
    conflicting = sorted(set(credential_environment_names))
    if conflicting:
        raise AgentRuntimeError(
            f"agent {binding.actor} native shared credential and explicit "
            f"environment credential {conflicting[0]} may not coexist",
            code=SHARED_CREDENTIAL_CONFLICT,
        )
