# Decision record (W1E-2, 2026-11-21):
# - initialize_mobe_home enforces the outer MOBE_HOME privacy boundary as a
#   hard refusal via manysys.secure_private_directory (0o700 on POSIX, protected
#   inheritable current-user DACL on Windows), rejecting symlinks, reparse points,
#   non-directories, wrong owners, and unsafe ancestry before writing state.
# - configured_mobe_home, default_mobe_home, and configured_harness_state_dir
#   inspect the lexical abspath before calling .resolve(): any symlink or Windows
#   reparse point on the target leaf or on a non-system ancestor (outside POSIX
#   top-level /tmp, /var, /etc) preserves the unresolved lexical path so downstream
#   hard gates reject the link instead of silently following it, while normal paths
#   on macOS and POSIX still resolve canonical system prefixes.
# Decision record (boundary-gui-host admission slice, 2026-12-08):
# - ``node_owner_or_none`` reads the ``owner`` field of the MOBE home settings
#   file. It moved here from
#   ``mobe.core.domain.cells.kinds.user.onboarding.identity_record`` because it
#   is plain configuration file reading with no credential, crypto or network
#   step, which module-structure-target 6.1 assigns to ``kernel``. The GUI
#   host's admission needs the owner BEFORE any daemon request, so it cannot
#   come from the daemon: an ownerless home is told apart from a serving one by
#   this read, and the ping that follows is compared against it.
# - It lives in this already-present module, not a new one, so the
#   post-install primed module set (``post_install_surface.json``) does not
#   change. The definition lives here only; ``identity_record`` imports it.
#   Its sibling readers of the same file (``settings_path``,
#   ``resolve_node_owner``, ``write_settings_owner`` and the strict admission
#   readers) stay in the User Cell kind: they decide what an identity record
#   means, this one only reads one field.
# - ``_settings_path`` is repeated rather than shared: kernel cannot import the
#   Cell kind. Both select ``<home>/settings.json`` from the same explicit home
#   or the same ``configured_mobe_home`` rule;
#   ``test_settings_path_prefers_explicit_home`` in
#   ``tests/identity/onboarding/test_identity_record.py`` pins that they agree.
# - The lenient read is kept byte for byte: a missing file is no owner, an
#   unreadable or non-object file raises ``ValueError`` naming the path, the
#   ``MOBE_OWNER`` override outranks the file and is refused when it has an
#   exact identity id shape, and an owner containing ``':'`` is refused.
# Decision record (core boundary slice 1, 2026-12-19, #1332):
# - ``resolve_node_owner`` moved here beside ``node_owner_or_none``: it only
#   wraps ``node_owner_or_none`` with the missing-owner guidance ValueError, so
#   PAC and CLI callers can resolve the configured owner through ``mobe.kernel``
#   without importing ``core/app`` or ``domain/cells``.
"""The explicit initialization boundary for the configured MOBE home."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import mobe.kernel.impl.manysys.interface as manysys
from mobe.kernel.impl.manysys.interface import (
    PrivateAccessUnsupported,
    secure_private_directory,
)
from mobe.kernel.impl.primitives.uri import is_identity_id_segment


def _is_allowed_system_symlink(step: Path, target: Path) -> bool:
    return (
        step != target
        and step.anchor == "/"
        and step.parts in {("/", "tmp"), ("/", "var"), ("/", "etc")}
    )


def _has_unsafe_link_or_reparse(target: Path) -> bool:
    lexical = Path(os.path.abspath(os.fspath(target)))
    current = Path(lexical.anchor)
    for part in lexical.parts[1:]:
        current /= part
        try:
            observed = current.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        if manysys.path_is_reparse(observed):
            return True
        if stat.S_ISLNK(observed.st_mode):
            if not _is_allowed_system_symlink(current, lexical) or not current.is_dir():
                return True
    return False


def _normalize_configured_path(raw: Path) -> Path:
    lexical = Path(os.path.abspath(os.fspath(raw)))
    if _has_unsafe_link_or_reparse(lexical):
        return lexical
    return lexical.resolve()


class MOBEHomeNotInitialized(RuntimeError):
    """A command was pointed at a home that ``mobe init`` has not created."""

    code = "MOBE_HOME_NOT_INITIALIZED"

    def __init__(self, path: Path, source: str) -> None:
        self.path = path
        self.source = source
        self.data: dict[str, Any] = {"path": str(path), "source": source}
        super().__init__(
            f"MOBE home does not exist or is not a directory: {path} "
            f"(source: {source})"
        )


def default_mobe_home() -> tuple[Path, str]:
    """Return the implicit home."""

    return (
        _normalize_configured_path(Path.home() / ".mobe"),
        "default value (~/.mobe)",
    )


def configured_mobe_home(
    environ: Mapping[str, str] | None = None,
) -> tuple[Path, str]:
    """Return the selected absolute home and the user-visible source label."""

    env = os.environ if environ is None else environ
    configured = env.get("MOBE_HOME")
    if configured is not None:
        return (
            _normalize_configured_path(Path(configured).expanduser()),
            "MOBE_HOME environment variable",
        )
    return default_mobe_home()


def require_initialized_mobe_home() -> Path:
    """Reject a missing or linked configured home without creating directories."""

    path, source = configured_mobe_home()
    if _has_unsafe_link_or_reparse(path):
        raise PrivateAccessUnsupported("unsafe-directory")
    try:
        observed = path.lstat()
    except FileNotFoundError:
        raise MOBEHomeNotInitialized(path, source) from None
    if stat.S_ISLNK(observed.st_mode) or manysys.path_is_reparse(observed):
        raise PrivateAccessUnsupported("unsafe-directory")
    if not stat.S_ISDIR(observed.st_mode):
        raise MOBEHomeNotInitialized(path, source)
    return path


def configured_harness_state_dir(
    environ: Mapping[str, str] | None = None,
    *,
    home_selector: Callable[[], Path] | None = None,
) -> Path:
    """Select the state root without initializing it or selecting home eagerly.

    An explicit nonempty state path outranks home, including sibling roots.
    """
    env = os.environ if environ is None else environ
    configured = env.get("HARNESS_STATE_DIR")
    if configured:
        return _normalize_configured_path(Path(configured).expanduser())
    home = home_selector() if home_selector is not None else configured_mobe_home(env)[0]
    return home / "state"


def initialize_mobe_home(
    *,
    ensure_dispatch_policy: Callable[[Path], object],
) -> Path:
    """Create the selected home around required upper-layer initialization effects.

    The caller owns dispatch policy; the callback is required so an
    unassembled init cannot silently omit it.

    A node id is minted only into a home that is new (absent or empty).
    Re-running init on an existing home must not change its node id: stored
    addresses carry it, and an existing install writes its old value itself.
    """

    from mobe.kernel.impl.primitives.node_identity import mint_node_id

    path, _source = configured_mobe_home()
    if _has_unsafe_link_or_reparse(path):
        raise PrivateAccessUnsupported("unsafe-directory")
    try:
        observed = path.lstat()
    except FileNotFoundError:
        observed = None
    if observed is not None:
        if stat.S_ISLNK(observed.st_mode) or manysys.path_is_reparse(observed):
            raise PrivateAccessUnsupported("unsafe-directory")
        if not stat.S_ISDIR(observed.st_mode):
            raise NotADirectoryError(f"MOBE home is not a directory: {path}")
    new_home = observed is None or not any(path.iterdir())
    secure_private_directory(path, create=True, mode=0o700)
    if new_home:
        mint_node_id(path)
    ensure_dispatch_policy(path)
    return path


def child_state_environment(mobe_home: Path, state_dir: Path) -> dict[str, str]:
    """Environment that pins a child process to this daemon's home.

    ``MOBE_HOME`` always; ``HARNESS_STATE_DIR`` only when the state root
    really lives outside ``<home>/state`` (a service install may put it
    there).  A child that inherits only ``MOBE_HOME`` can re-point itself
    with one explicit ``MOBE_HOME`` -- the isolation boundary a test rig
    expects -- whereas an inherited ``HARNESS_STATE_DIR`` used to outrank
    that and silently aim the rig at this daemon (card 85dd41e2: 77
    fixture actors reached the production registry that way).
    """
    home = Path(mobe_home).expanduser().resolve()
    state = Path(state_dir).expanduser().resolve()
    environment = {"MOBE_HOME": str(home)}
    if state != home / "state":
        environment["HARNESS_STATE_DIR"] = str(state)
    return environment


def _settings_path(env: Mapping[str, str], mobe_home: Path | None) -> Path:
    if mobe_home is not None:
        return Path(mobe_home) / "settings.json"
    return configured_mobe_home(env)[0] / "settings.json"


def _settings_owner(path: Path) -> str | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot parse {path}: {error}") from error
    if not isinstance(record, dict):
        raise ValueError(f"cannot parse {path}: top level is not an object")
    owner = record.get("owner")
    if owner is None:
        return None
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError(f"{path} owner must be a non-empty string; got {owner!r}")
    return owner.strip()


def node_owner_or_none(
    environ: Mapping[str, str] | None = None,
    *,
    mobe_home: Path | None = None,
) -> str | None:
    """Optional node identity with the same policy as ``resolve_node_owner``."""

    env = os.environ if environ is None else environ
    owner = env.get("MOBE_OWNER", "").strip()
    if owner and is_identity_id_segment(owner.lower()):
        raise ValueError("MOBE_OWNER must not have an exact identity id shape")
    if not owner:
        owner = _settings_owner(_settings_path(env, mobe_home))
    if owner is not None and ":" in owner:
        raise ValueError(f"owner must not contain ':'; got {owner!r}")
    return owner


def resolve_node_owner(
    environ: Mapping[str, str] | None = None,
    *,
    mobe_home: Path | None = None,
) -> str:
    """The **user identity** this daemon mints into agent/adapter URIs.

    Source order: ``MOBE_OWNER`` > ``settings.json`` ``owner`` > loud
    failure.  ``settings.json`` is the one landing spot.  The manual
    pre-login owner flags were removed with U5 (D-U2-5); the ways in are
    exactly two: ``mobe login`` (the mobe service, login U2) and the
    ``MOBE_OWNER`` override below.

    ⭐ D7, pinned by U5: ``MOBE_OWNER`` is an **override for tests and
    managed deployments only**.  It outranks settings for the daemon, so a
    ``mobe login`` whose identity differs from a non-empty override errors
    **before writing anything** — writing settings would not change the
    daemon's real identity.

    ⚠️ Both surfaces below must keep naming **real** commands.
    ``test_identity_guidance.py`` asserts every command named **in this
    docstring and in the failure message below** exists -- it reads both
    surfaces, so adding a command here puts it under the check too.  See
    that test before rewording.

    ⛔ There is deliberately **no local-login fallback**.  This function used
    to end in ``getpass.getuser()``, which returns the *host* login and so
    made the owner segment a property of the machine rather than of the
    person — the exact defect this signature exists to remove.  The owner
    segment is a user identity: **one value across all of a user's machines**,
    with ``<machine>`` doing the per-node work.

    ⚠️ Consequence, and it is load-bearing: because owner is now identical
    across a user's machines, ``<owner>`` alone no longer distinguishes
    nodes.  Anything asking "is this actor mine?" must compare ``<machine>``
    as well — see ``_resolve_agent_alias``, which this change would otherwise
    have made ambiguous for every actor name the peer also uses.
    """

    env = os.environ if environ is None else environ
    owner = node_owner_or_none(env, mobe_home=mobe_home)
    if owner is None:
        path = _settings_path(env, mobe_home)
        raise ValueError(
            "user identity is not set: MOBE_OWNER is unset or empty, and "
            f"{path} has no 'owner'. Run: mobe login "
            "(or set MOBE_OWNER)"
        )
    return owner
