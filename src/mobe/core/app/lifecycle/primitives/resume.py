# Decision record (file header; no inline comments by repository rule):
# - ``strict_resume`` reads only ``wait_ready`` and ``session_refs`` and never
#   stops or removes anything: compensation stays with each caller.  Its
#   refusal is ``STRICT_RESUME_FAILED`` carrying the data shape that
#   ``_verify_started_resume`` publishes.  ``StrictResumeError`` adds ``ready``
#   so callers that keep their own historical wording can tell "never ready"
#   from "ready on another ref" without parsing text.
# - ``require_resumable_session`` reads no process environment and no real
#   home: the daemon passes ``Path.home()`` and ``PI_CODING_AGENT_DIR``.
# - The table of harnesses is imported inside the functions: the composition
#   package pulls the whole daemon, which the activation module (same package)
#   must stay free of.
"""Strict resume verification and the resumable-transcript pre-check."""

from __future__ import annotations

from pathlib import Path
from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol

from mobe.kernel import DaemonRequestError, ipc_errors

if TYPE_CHECKING:
    from mobe.identity import AgentRuntimeContext


class ResumeHarnesses(Protocol):
    """The harness-runtime reads strict resume needs.

    Strict resume also asks the same object whether the worker became ready
    (``wait_ready(harness, name, timeout) -> bool``).  That read is not
    declared here on purpose: the readiness wait is owned by the harness
    runtime, and this module must not define a second one.
    """

    def session_refs(self) -> Mapping[tuple[str, str, str], str]: ...


def session_ref_for(
    refs: Mapping[tuple[str, str, str], str] | Mapping[tuple[str, str], str],
    *,
    harness: str,
    name: str,
    member: str | None,
) -> str | None:
    """Read a member-scoped ref, explicitly adapting legacy two-key callers."""

    resolved_member = member or name
    scoped_key = (harness, name, resolved_member)
    if scoped_key in refs:
        return refs[scoped_key]  # type: ignore[index]
    if resolved_member == name:
        legacy_key = (harness, name)
        return refs.get(legacy_key)  # type: ignore[arg-type]
    return None


class StrictResumeError(DaemonRequestError):
    """``STRICT_RESUME_FAILED`` that also says whether the worker became ready."""

    def __init__(self, message: str, data: dict[str, object], *, ready: bool) -> None:
        super().__init__(ipc_errors.STRICT_RESUME_FAILED, message, data)
        self.ready = ready


def strict_resume(
    harnesses: ResumeHarnesses,
    *,
    harness: str,
    name: str,
    member: str | None = None,
    session_ref: str,
    timeout: float,
) -> str:
    """Return the established ref once the worker is ready ON ``session_ref``."""

    ready = harnesses.wait_ready(harness, name, timeout, **({"member": member} if member and member != name else {}))
    resumed = (
        session_ref_for(
            harnesses.session_refs(), harness=harness, name=name, member=member
        )
        if ready
        else None
    )
    if ready and resumed == session_ref:
        return resumed
    detail = (
        f"did not become ready within {timeout}s"
        if not ready
        else f"established session {resumed!r} instead"
    )
    raise StrictResumeError(
        f"resume of {harness} session {session_ref!r} for {name} did not hold: "
        f"the worker {detail}",
        {
            "harness": harness,
            "name": name,
            "sessionRef": session_ref,
            "established": resumed,
        },
        ready=bool(ready),
    )


def require_resumable_harness(harness: str, headless: bool) -> None:
    """Refuse a harness or entrypoint that cannot resume a session."""

    from mobe.core.app.composition.harness_conversations import conversation_locators

    if harness not in conversation_locators():
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"resuming a session is supported for "
            f"{', '.join(sorted(conversation_locators()))} only, not "
            f"{harness}{'' if headless else ' (interactive)'}",
        )


def require_resumable_session(
    *,
    harness: str,
    name: str,
    headless: bool,
    cwd: str,
    session_ref: str,
    home: Path,
    pi_agent_dir: str | Path | None = None,
    runtime_context: AgentRuntimeContext | None = None,
    member_folder: Path | None = None,
) -> Path:
    """Return the transcript of ``session_ref`` or refuse before anything starts.

    pi given an unknown ``--session-id`` warns and begins a fresh session
    under that very id, so a post-start id comparison passes on a cold start;
    for pi this file check is the gate that holds.
    """

    from mobe.core.app.composition.harness_conversations import conversation_locators
    from mobe.core.runtime.ports.interface import ConversationPlaces, SessionFileError, SessionFileNotFound

    require_resumable_harness(harness, headless)
    try:
        if runtime_context is not None and runtime_context.harness != harness:
            raise SessionFileError(
                f"{harness} session locator received runtime context for {runtime_context.harness}"
            )
        located = conversation_locators()[harness](cwd, session_ref, ConversationPlaces(
            home,
            session_root=None if runtime_context is None else runtime_context.roots.session_root,
            agent_dir=(
                Path(pi_agent_dir).expanduser()
                if harness == "pi" and runtime_context is None and pi_agent_dir else None
            ),
            member_folder=member_folder,
        ))
        if not located.is_file():
            raise SessionFileNotFound(f"not a regular session file: {located}")
    except (SessionFileError, OSError) as error:
        raise DaemonRequestError(
            ipc_errors.RESUME_SESSION_NOT_FOUND,
            f"cannot resume {harness} session {session_ref!r} for "
            f"{name}: {error}; nothing was started",
            {
                "harness": harness,
                "name": name,
                "sessionRef": session_ref,
                "cwd": cwd,
                "reason": (
                    "not-found" if isinstance(error, SessionFileNotFound) else "unusable"
                ),
            },
        ) from error
    return located
