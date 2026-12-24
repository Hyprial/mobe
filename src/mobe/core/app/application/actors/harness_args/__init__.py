"""Effective harness arguments shared by explicit start, restore and cell members.

``interactive_cwd`` is the folder of a member that runs in a terminal. Pi then gets ``--approve`` by default (#2464),
because nobody may be there to approve the folder. A folder that now leads elsewhere is left out, except the
workspace mobe made for the agent, which Pi's own project guard checks.

``--no-approve`` in the arguments is the opposite choice and stays: no default is added, also when the row is
restored. The choice of this start replaces a stored one.
"""

from __future__ import annotations

from pathlib import Path

from mobe.identity import Agent
from mobe.kernel import (
    DaemonRequestError,
    HarnessArgValidationError,
    ipc_errors,
    managed_harness_args_supported,
    merge_harness_launch_args,
    validate_harness_launch_args,
)


_PI_APPROVAL = frozenset({"--approve", "--no-approve"})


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
        if exclude_stored_pi_approval and harness == "pi":
            stored = tuple(arg for arg in stored if arg != "--approve")
        if harness == "pi" and _PI_APPROVAL.intersection(explicit):
            stored = tuple(arg for arg in stored if arg not in _PI_APPROVAL)
        merged = merge_harness_launch_args(
            stored, explicit, harness=harness, validate=False
        )
        if (harness == "pi" and interactive_cwd is not None and not exclude_stored_pi_approval
                and not _PI_APPROVAL.intersection(merged) and self._pi_folder_unchanged(name, interactive_cwd)):
            merged = (*merged, "--approve")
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

    def _pi_folder_unchanged(self, name: str, cwd: str) -> bool:
        try:
            if str(Path(cwd).resolve(strict=True)) == cwd:
                return True
            return str(self._agent_session_domains.agent.resolve_workspace_path(name)) == cwd
        except (OSError, RuntimeError):
            return False


__all__ = ["_HarnessArgsLifecycleMixin", "harness_args_invalid"]
