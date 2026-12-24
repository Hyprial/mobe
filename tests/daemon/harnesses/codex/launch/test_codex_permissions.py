"""What a Codex member terminal may do without asking.

The exact argv of a launch without a permission policy is pinned in ``test_full_access.py``.
"""

import pytest

from tests.daemon.harnesses.codex.launch.test_member_terminals import prepare


@pytest.mark.parametrize("resume", [None, "thread-1"], ids=["start", "resume"])
@pytest.mark.parametrize("args", [
    ("-a", "never"), ("-anever",), ("-a=never",), ("--ask-for-approval", "never"), ("--ask-for-approval=never",),
    ("--dangerously-bypass-approvals-and-sandbox",), ("--yolo",),
    ("-c", 'approval_policy="never"'), ("-c", 'projects={"/"={trust_level="trusted"}}'),
])
def test_a_typed_no_ask_or_trust_flag_is_refused(tmp_path, args, resume):
    with pytest.raises(ValueError):
        prepare(tmp_path, args=args, resume=resume)
