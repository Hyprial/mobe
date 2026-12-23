"""Every matrix entry has a single expected outcome, including unreachable waits."""

from itertools import product

from mobe.core.domain.cells.runtime.holder import Action, decide


def test_holder_matrix():
    copies = ("none", "unreadable", "live", "same", "time", "diff", "retired", "unverified", "old")
    rows = {
        (None, "any"): [1] * 9,
        (False, "none"): [2, 2, 3, 3, 3, 3, 3, 16, 17],
        (False, "existing"): [4, 4, 4, 4, 4, 4, 4, 16, 17],
        (True, "none"): [5, 14, 6, 6, 6, 6, 5, 15, 17],
        (True, "live"): [7, 14, 9, 9, 9, 10, 10, 15, 17],
        (True, "retired"): [8, 14, 9, 9, 9, 10, 10, 15, 17],
    }
    states = ("none", "clean", "dirty", "retired-unwritten", "retired-written")
    reached = set()
    for held, local, copy, wait in product((None, False, True), states, copies, (False, True)):
        if held is None:
            key = "any"
        elif local == "none":
            key = "none"
        elif not held:
            key = "existing"
        else:
            key = "retired" if local.startswith("retired") else "live"
        row = rows[held, key][copies.index(copy)]
        if row == 10 and wait:
            row = 11
        actual = decide(held, local, copy, wait)
        assert actual is Action(row), (held, local, copy, wait)
        reached.add(actual)
    for event, wait, expected in (("written", False, 12), ("edit", True, 13)):
        actual = decide(True, "dirty", event, wait)
        assert actual is Action(expected)
        reached.add(actual)
    assert reached == set(Action)
