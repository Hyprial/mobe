"""Effective harness arguments shared by explicit start, restore and cell members.

``interactive_cwd`` is the folder of a member that runs in a terminal. Naming a folder does not approve it (#2827):
without a choice in the arguments Pi gets ``--no-approve``, so the folder's own extensions do not run. Only the
workspace that mobe made for the Agent needs no approval; anything unclear about it counts as not approved.

An ``--approve`` stored on the Agent does not say for which folder it was meant, so it approves none; the folder in the
Agent's record is no proof, because every start writes it. An approval is remembered in the member's row, next to its
folder. The choice of this start replaces a stored one, and a restored row keeps the choice it has.

``agent.start`` saves an approved folder with all links followed. So an approval counts only while that path still leads
to itself (``pi_folder_now``), at a restore, for a cell row, for a message and for a start by the user. Not seen: another
real folder put at the same path, and a link that was changed before the approval was saved.
"""

from __future__ import annotations

import os
from pathlib import Path

from mobe.core.runtime.ports.interface import require_agent_workspace
from mobe.identity import Agent
from mobe.kernel import (
    DaemonRequestError,
    HarnessArgValidationError,
    ipc_errors,
    managed_harness_args_supported,
    merge_harness_launch_args,
    validate_harness_launch_args,
)


PI_APPROVAL = frozenset({"--approve", "--no-approve"})


def pi_folder_now(cwd: str) -> str | None:
    """Where *cwd* leads now, all links followed; None when that cannot be read."""

    try:
        return str(Path(cwd).resolve(strict=True))
    except (OSError, RuntimeError):
        return None


def harness_args_invalid(
    harness: str, error: BaseException, *, reason: str = "",
) -> DaemonRequestError:
    issues = (
        [
            {
                "code": issue.code,
                "message": issue.message,
                "token": issue.token,
            }
            for issue in error.issues
        ]
        if isinstance(error, HarnessArgValidationError)
        else [{"code": "invalid-option-value", "message": str(error), "token": None}]
    )
    return DaemonRequestError(
        ipc_errors.HARNESS_ARGS_INVALID,
        f"{harness} harness args are invalid for managed launch" + (f": {reason}" if reason else ""),
        {"harness": harness, "issues": issues},
    )


class _HarnessArgsLifecycleMixin:
    def _effective_harness_args(
        self,
        name: str,
        harness: str,
        explicit: tuple[str, ...],
        *,
        ignore_stored: bool,
        reject_invalid: bool = True,
        exclude_stored_pi_approval: bool = False,
        interactive_cwd: str | None = None,
    ) -> tuple[tuple[str, ...], Agent | None, tuple[str, ...]]:
        registered = self.agents.current(name)
        available = () if registered is None else registered.args_for(harness)
        stored = () if ignore_stored else available
        if harness == "pi" and (exclude_stored_pi_approval or interactive_cwd is not None):
            stored = tuple(arg for arg in stored if arg != "--approve")
        if harness == "pi" and interactive_cwd is not None and pi_folder_now(interactive_cwd) != interactive_cwd:
            explicit = tuple(arg for arg in explicit if arg != "--approve")
        if harness == "pi" and PI_APPROVAL.intersection(explicit):
            stored = tuple(arg for arg in stored if arg not in PI_APPROVAL)
        merged = merge_harness_launch_args(
            stored, explicit, harness=harness, validate=False
        )
        if harness == "pi" and interactive_cwd is not None and not PI_APPROVAL.intersection(merged):
            merged = (*merged, "--approve" if self._pi_own_workspace(name, interactive_cwd) else "--no-approve")
        if not managed_harness_args_supported(harness):
            # dsh and test doubles keep their own command line; only the
            # managed harnesses have a phase-one argument policy.
            return merged, registered, available
        try:
            validated = validate_harness_launch_args(harness, merged)
        except HarnessArgValidationError as error:
            if reject_invalid:
                raise harness_args_invalid(harness, error) from error
            validated = merged
        return validated, registered, available

    def _pi_own_workspace(self, name: str, cwd: str) -> bool:
        """Whether *cwd* is the workspace mobe made for this Agent, or will make at this start."""

        try:
            own = Path(self._agent_session_domains.agent.resolve_workspace_path(name))
            if Path(cwd) != own or os.path.lexists(own):
                require_agent_workspace(Path(cwd), own)
            return True
        except (OSError, RuntimeError, ValueError):
            return False


__all__ = ["PI_APPROVAL", "_HarnessArgsLifecycleMixin", "harness_args_invalid", "pi_folder_now"]
