"""Only a full-access channel lifts the Codex sandbox, on start and on resume (#1652).

The main Agent's channel carries ``full_access``. The arguments of a member
terminal are pinned as literals.
"""

from __future__ import annotations

import pytest

from tests.daemon.harnesses.codex.launch.test_member_terminals import prepare

AUTO_REVIEW = ("-c", 'approvals_reviewer="auto_review"')
BY_USER = ("-c", 'approvals_reviewer="user"')
AUTOMATIC = ("--ask-for-approval", "on-request", "--sandbox", "workspace-write", *AUTO_REVIEW)


@pytest.mark.parametrize("resume", [None, "thread-1"], ids=["start", "resume"])
@pytest.mark.parametrize("args, full_access, expected", [
    ((), False, AUTOMATIC),
    (("--approve-for-me",), False, AUTOMATIC),
    (("--approve-for-me",), True, AUTOMATIC),
    (("--sandbox=workspace-write",), True, AUTOMATIC),
    ((), True, ("--ask-for-approval", "on-request", "--sandbox", "danger-full-access", *AUTO_REVIEW)),
    (("-s", "read-only"), True, ("--ask-for-approval", "on-request", "--sandbox", "read-only", *AUTO_REVIEW)),
    (("--approve-for-me", "-s", "read-only"), False,
     ("--ask-for-approval", "on-request", "--sandbox", "read-only", *AUTO_REVIEW)),
    (("-a", "untrusted"), False, ("--ask-for-approval", "untrusted", "--sandbox", "workspace-write", *BY_USER)),
])
def test_a_member_starts_with_automatic_review_in_its_own_sandbox(tmp_path, resume, args, full_access, expected):
    argv = prepare(tmp_path, args=args, full_access=full_access, resume=resume).argv
    end = argv.index("--no-alt-screen")
    assert argv[end - len(expected):end] == expected
    options = [arg for arg in argv if arg in ("--approve-for-me", "--ask-for-approval", "--sandbox")]
    assert options == [arg for arg in expected if arg.startswith("--")]
